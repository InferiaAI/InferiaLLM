import { useCallback, useEffect, useState, type ReactNode } from "react";
import { AuthContext, type User } from "./AuthContext";
import api, { API_GATEWAY_URL } from "@/lib/api";
import { toast } from "sonner";
import { authService, endServerSession, type OrganizationBasicInfo } from "@/services/authService";
import {
    getToken,
    setToken,
    clearToken,
    getRefreshToken,
    setRefreshToken,
} from "@/lib/tokenStore";
import { isExternalAuthMode } from "@/lib/authMode";

export function AuthProvider({ children }: { children: ReactNode }) {
    const [user, setUser] = useState<User | null>(null);
    const [organizations, setOrganizations] = useState<OrganizationBasicInfo[]>([]);
    const [isLoading, setIsLoading] = useState(true);

    // Sign out of this browser only, as when the token turns out to be invalid.
    const clearLocalSession = useCallback(() => {
        clearToken(); // also clears refresh token
        setUser(null);
        setOrganizations([]);
    }, []);

    const fetchUser = useCallback(async () => {
        try {
            const { data } = await api.get("/auth/me");
            setUser(data);

            // Fetch Orgs
            const orgs = await authService.getOrganizations();
            setOrganizations(orgs);
        } catch (error) {
            console.error("Failed to fetch user", error);
            clearLocalSession(); // a failed lookup must not end the user's other sessions
        } finally {
            setIsLoading(false);
        }
    }, [clearLocalSession]);

    useEffect(() => {
        const init = async () => {
            // 1. Access token still in memory (e.g. soft navigation)
            if (getToken()) {
                await fetchUser();
                return;
            }

            // 2. Page was refreshed — try the refresh token stored in sessionStorage
            const rt = getRefreshToken();
            if (rt) {
                try {
                    const { data } = await api.post("/auth/refresh", null, {
                        headers: { Authorization: `Bearer ${rt}` },
                    });
                    setToken(data.access_token);
                    setRefreshToken(data.refresh_token);
                    await fetchUser();
                    return;
                } catch {
                    // Refresh token expired or invalid — fall through to login
                    clearToken();
                }
            }

            // 3. No usable tokens.
            // In external-auth mode there is no local refresh token — send the
            // browser back through /auth/start so the IdP's SSO cookie silently
            // re-issues a new access token. Only do this when we are on a
            // protected route; /auth/* and /login routes must not be redirected
            // to avoid an infinite loop.
            if (
                isExternalAuthMode() &&
                !window.location.pathname.startsWith("/auth/") &&
                window.location.pathname !== "/login"
            ) {
                window.location.assign(`${API_GATEWAY_URL}/auth/start`);
                return;
            }
            setIsLoading(false);
        };

        void init();
    }, [fetchUser]);

    const login = async (
        accessToken: string,
        refreshToken: string,
        orgs?: OrganizationBasicInfo[],
    ) => {
        setToken(accessToken);
        setRefreshToken(refreshToken);
        // Pre-populate organizations from login response to avoid race condition
        if (orgs?.length) {
            setOrganizations(orgs);
        }
        await fetchUser();
        toast.success("Welcome back!");
    };

    // The user's choice: ends every session they have on the gateway too.
    const logout = () => {
        endServerSession(getToken()); // before clearToken drops the token it needs
        clearLocalSession();
        toast.info("Logged out");
    };

    const hasPermission = (permission: string) => {
        if (!user) return false;
        return user.permissions.includes(permission);
    };

    return (
        <AuthContext.Provider
            value={{
                user,
                isLoading,
                login,
                logout,
                refreshUser: fetchUser,
                isAuthenticated: !!user,
                organizations,
                hasPermission,
                isSuperadmin: !!user?.is_superadmin,
            }}
        >
            {children}
        </AuthContext.Provider>
    );
}
