/**
 * Tests for api.ts URL helpers and constants.
 *
 * API_GATEWAY_URL is a module-level const captured at import time, so each
 * test group that needs a different value must call vi.resetModules() and
 * re-import api.ts dynamically after setting window.__RUNTIME_CONFIG__.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// ── helpers ────────────────────────────────────────────────────────────────

function setRuntimeConfig(cfg: Record<string, unknown>): void {
    (window as unknown as { __RUNTIME_CONFIG__?: unknown }).__RUNTIME_CONFIG__ = cfg;
}

function clearRuntimeConfig(): void {
    delete (window as unknown as { __RUNTIME_CONFIG__?: unknown }).__RUNTIME_CONFIG__;
}

/** Dynamically import api.ts AFTER setting window.__RUNTIME_CONFIG__. */
async function importApi() {
    const mod = await import("./api");
    return mod;
}

// ── SIDECAR_URL must NOT be exported ───────────────────────────────────────

describe("SIDECAR_URL", () => {
    afterEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
    });

    it("is NOT exported from api.ts (zero external consumers)", async () => {
        const mod = await importApi();
        expect((mod as Record<string, unknown>)["SIDECAR_URL"]).toBeUndefined();
    });
});

// The default routes match the single-port server. Split services may override them.

describe("COMPUTE_URL", () => {
    afterEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
    });

    it("uses the same-origin gateway mounts by default", async () => {
        vi.resetModules();
        clearRuntimeConfig();
        const mod = await importApi();
        expect(mod.COMPUTE_URL).toBe("/api/v1");
        expect(mod.INFERENCE_URL).toBe("/inf");
    });

    it("ends with /v1 when API_GATEWAY_URL is relative /api", async () => {
        vi.resetModules();
        setRuntimeConfig({ API_GATEWAY_URL: "/api" });
        const mod = await importApi();
        expect(mod.COMPUTE_URL).toBe("/api/v1");
    });

    it("ends with /v1 when API_GATEWAY_URL is absolute http://host:8000", async () => {
        vi.resetModules();
        setRuntimeConfig({ API_GATEWAY_URL: "http://host:8000" });
        const mod = await importApi();
        expect(mod.COMPUTE_URL).toBe("http://host:8000/v1");
    });
});

// ── toWsUrl ────────────────────────────────────────────────────────────────

describe("toWsUrl — relative API_GATEWAY_URL (/api)", () => {
    beforeEach(() => {
        vi.resetModules();
        setRuntimeConfig({ API_GATEWAY_URL: "/api" });
    });

    afterEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
    });

    /**
     * jsdom default origin is http://localhost/ (set in vitest.config.ts).
     * A relative /api base + http origin → ws://
     */
    it("builds ws:// URL against http page origin (localhost)", async () => {
        const mod = await importApi();
        const result = mod.toWsUrl("/v1/admin/workers/n1/logs");
        expect(result).toBe("ws://localhost/api/v1/admin/workers/n1/logs");
    });

    it("starts with ws://localhost/api/ for http origin", async () => {
        const mod = await importApi();
        const result = mod.toWsUrl("/v1/admin/workers/n1/logs");
        expect(result.startsWith("ws://localhost/api/")).toBe(true);
    });
});

describe("toWsUrl — relative API_GATEWAY_URL with https origin", () => {
    let origLocation: Location;

    beforeEach(() => {
        vi.resetModules();
        setRuntimeConfig({ API_GATEWAY_URL: "/api" });
        // Stub window.location to simulate https page
        origLocation = window.location;
        Object.defineProperty(window, "location", {
            configurable: true,
            writable: true,
            value: {
                ...origLocation,
                origin: "https://app.example.com",
                protocol: "https:",
                host: "app.example.com",
                hostname: "app.example.com",
                port: "",
                pathname: "/",
                href: "https://app.example.com/",
            },
        });
    });

    afterEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
        Object.defineProperty(window, "location", {
            configurable: true,
            writable: true,
            value: origLocation,
        });
    });

    it("builds wss:// URL against https page origin", async () => {
        const mod = await importApi();
        const result = mod.toWsUrl("/v1/admin/workers/n1/logs");
        expect(result).toBe("wss://app.example.com/api/v1/admin/workers/n1/logs");
    });
});

describe("toWsUrl — relative API_GATEWAY_URL with http://localhost:3000 origin", () => {
    let origLocation: Location;

    beforeEach(() => {
        vi.resetModules();
        setRuntimeConfig({ API_GATEWAY_URL: "/api" });
        origLocation = window.location;
        Object.defineProperty(window, "location", {
            configurable: true,
            writable: true,
            value: {
                ...origLocation,
                origin: "http://localhost:3000",
                protocol: "http:",
                host: "localhost:3000",
                hostname: "localhost",
                port: "3000",
                pathname: "/",
                href: "http://localhost:3000/",
            },
        });
    });

    afterEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
        Object.defineProperty(window, "location", {
            configurable: true,
            writable: true,
            value: origLocation,
        });
    });

    it("starts with ws://localhost:3000/api/ for http://localhost:3000 origin", async () => {
        const mod = await importApi();
        const result = mod.toWsUrl("/v1/admin/workers/n1/logs");
        expect(result.startsWith("ws://localhost:3000/api/")).toBe(true);
    });

    it("full path correct for http://localhost:3000", async () => {
        const mod = await importApi();
        const result = mod.toWsUrl("/v1/admin/workers/n1/logs");
        expect(result).toBe("ws://localhost:3000/api/v1/admin/workers/n1/logs");
    });
});

describe("toWsUrl — absolute http API_GATEWAY_URL", () => {
    beforeEach(() => {
        vi.resetModules();
        setRuntimeConfig({ API_GATEWAY_URL: "http://host:8000" });
    });

    afterEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
    });

    it("produces ws:// URL from http base", async () => {
        const mod = await importApi();
        const result = mod.toWsUrl("/v1/x");
        expect(result).toBe("ws://host:8000/v1/x");
    });
});

describe("toWsUrl — absolute https API_GATEWAY_URL", () => {
    beforeEach(() => {
        vi.resetModules();
        setRuntimeConfig({ API_GATEWAY_URL: "https://host" });
    });

    afterEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
    });

    it("produces wss:// URL from https base", async () => {
        const mod = await importApi();
        const result = mod.toWsUrl("/v1/x");
        expect(result).toBe("wss://host/v1/x");
    });
});

describe("toWsUrl — trailing slash in API_GATEWAY_URL", () => {
    beforeEach(() => {
        vi.resetModules();
        setRuntimeConfig({ API_GATEWAY_URL: "/api/" });
    });

    afterEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
    });

    it("no double slash — /api/ + /v1/x → .../api/v1/x", async () => {
        const mod = await importApi();
        const result = mod.toWsUrl("/v1/x");
        expect(result).not.toContain("//v1");
        expect(result).toMatch(/\/api\/v1\/x$/);
    });
});

describe("toWsUrl — absolute http base with trailing slash", () => {
    beforeEach(() => {
        vi.resetModules();
        setRuntimeConfig({ API_GATEWAY_URL: "http://host:8000/" });
    });

    afterEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
    });

    it("no double slash for absolute base with trailing slash", async () => {
        const mod = await importApi();
        const result = mod.toWsUrl("/v1/x");
        expect(result).not.toContain("//v1");
        expect(result).toBe("ws://host:8000/v1/x");
    });
});

describe("toWsUrl — default same-origin base (no runtime config)", () => {
    beforeEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
    });

    afterEach(() => {
        vi.resetModules();
        clearRuntimeConfig();
    });

    it("targets the gateway mount on the page origin when no runtime config is set", async () => {
        const mod = await importApi();
        const result = mod.toWsUrl("/v1/workers/n1/logs");
        expect(result).toBe("ws://localhost/api/v1/workers/n1/logs");
    });
});

describe("shared session refresh", () => {
    let location: Location;
    beforeEach(() => {
        vi.resetModules();
        location = window.location;
        Object.defineProperty(window, "location", {
            configurable: true,
            value: { ...location, pathname: "/dashboard", href: "http://localhost/dashboard" },
        });
        setRuntimeConfig({ API_GATEWAY_URL: "/api", AUTH_PROVIDER: "local" });
    });

    afterEach(async () => {
        (await import("./tokenStore")).clearToken();
        Object.defineProperty(window, "location", { configurable: true, value: location });
        vi.restoreAllMocks();
        clearRuntimeConfig();
        vi.resetModules();
    });

    it("leaves the verification step to the login form and still reports a permission denial", async () => {
        const { api } = await importApi();
        const { toast } = await import("sonner");
        const notify = vi.spyOn(toast, "error").mockReturnValue(0);
        const adapter: import("axios").AxiosAdapter = async config => {
            const detail = config.url === "/auth/login" ? "TOTP_REQUIRED" : "Denied";
            throw { config, response: { status: 403, data: { detail } } };
        };
        await expect(api.post("/auth/login", {}, { adapter })).rejects.toBeDefined();
        expect(notify).not.toHaveBeenCalled();
        await expect(api.get("/private", { adapter })).rejects.toBeDefined();
        expect(notify).toHaveBeenCalledWith("Denied");
    });

    async function concurrentRequests() {
        const { api, computeApi } = await importApi();
        const store = await import("./tokenStore");
        const { default: axios } = await import("axios");
        store.setToken("expired");
        store.setRefreshToken("refresh-only");
        let complete!: (success: boolean) => void;
        const post = vi.spyOn(axios, "post").mockImplementation(() => new Promise((resolve, reject) => {
            complete = success => {
                if (success) resolve({ data: { access_token: "renewed", refresh_token: "next" } });
                else reject(new Error("private refresh error"));
            };
        }));
        const calls: string[] = [];
        const adapter: import("axios").AxiosAdapter = async config => {
            calls.push(String(config.headers.Authorization));
            if (config.headers.Authorization === "Bearer expired") {
                throw { config, response: { status: 401 }, message: config.url };
            }
            return { config, data: config.url, headers: {}, status: 200, statusText: "OK" };
        };
        const results = Promise.allSettled([api.get("/one", { adapter }), computeApi.get("/two", { adapter })]);
        await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(1));
        expect(post).toHaveBeenCalledWith("/api/auth/refresh", null, {
            timeout: 15_000, headers: { Authorization: "Bearer refresh-only" },
        });
        expect(calls).toEqual(["Bearer expired", "Bearer expired"]);
        return { complete, results, calls, store, post };
    }

    it("rejects every waiter with its own original 401 on refresh failure", async () => {
        const { complete, results, store, calls } = await concurrentRequests();
        complete(false);
        expect(await results).toMatchObject([
            { status: "rejected", reason: { message: "/one", response: { status: 401 } } },
            { status: "rejected", reason: { message: "/two", response: { status: 401 } } },
        ]);
        expect(calls).toHaveLength(2);
        expect(store.getToken()).toBeNull();
        expect(store.getRefreshToken()).toBeNull();
        expect(window.location.href).toBe("/auth/login");
    });

    it("retries both clients with one renewed access token", async () => {
        const { complete, results, store, calls, post } = await concurrentRequests();
        complete(true);
        expect(await results).toMatchObject([
            { status: "fulfilled", value: { data: "/one" } },
            { status: "fulfilled", value: { data: "/two" } },
        ]);
        expect(calls.slice(2)).toEqual(["Bearer renewed", "Bearer renewed"]);
        expect(post).toHaveBeenCalledTimes(1);
        expect(store.getRefreshToken()).toBe("next");
    });

    it("does not restore a session after signing out during refresh", async () => {
        const { complete, results, store } = await concurrentRequests();
        store.clearToken();
        complete(true);
        expect((await results).map(r => r.status)).toEqual(["rejected", "rejected"]);
        expect(store.getToken()).toBeNull();
        expect(store.getRefreshToken()).toBeNull();
    });

    it("bounds initial session restoration and keeps its explicit authorization", async () => {
        const { api } = await importApi();
        (await import("./tokenStore")).setToken("expired");
        await api.post("/auth/refresh", null, {
            headers: { Authorization: "Bearer restore" },
            adapter: async config => {
                expect(config.timeout).toBe(15_000);
                expect(config.headers.Authorization).toBe("Bearer restore");
                return { config, data: {}, headers: {}, status: 200, statusText: "OK" };
            },
        });
    });
});
