import { createContext, useContext } from "react";
import type { OrganizationBasicInfo } from "@/services/authService";

export interface User {
    user_id: string;
    username: string;
    email: string;
    roles: string[];
    permissions: string[];
    org_id?: string;
    totp_enabled: boolean;
    is_superadmin?: boolean;
}

interface AuthContextType {
    user: User | null;
    isLoading: boolean;
    login: (
        accessToken: string,
        refreshToken: string,
        organizations?: OrganizationBasicInfo[],
    ) => Promise<void>;
    logout: () => void;
    refreshUser: () => Promise<void>;
    isAuthenticated: boolean;
    organizations: OrganizationBasicInfo[];
    hasPermission: (permission: string) => boolean;
    // Roles, provider credentials and the model cache are shared by every
    // org, so only the superadmin can change them.
    isSuperadmin: boolean;
}

export const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function useAuth() {
    const context = useContext(AuthContext);
    if (context === undefined) {
        throw new Error("useAuth must be used within an AuthProvider");
    }
    return context;
}
