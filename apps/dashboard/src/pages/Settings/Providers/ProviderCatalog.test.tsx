import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Routes, Route } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { computeApi } from "@/lib/api";
import { ConfigService, type ProvidersConfig } from "@/services/configService";
import ProviderList from "./ProviderList";
import ProviderConfig from "./ProviderConfig";

vi.mock("@/lib/api", () => ({ default: {}, computeApi: { get: vi.fn() } }));
const permissions = vi.hoisted(() => ({ create: true, list: true, superadmin: true, view: true }));
vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({
    isSuperadmin: permissions.superadmin,
    hasPermission: (permission: string) => permission === "deployment:create" ? permissions.create :
        permission === "organization:view" ? permissions.view : permissions.list,
}) }));
vi.mock("./EngineAmiSection", () => ({ EngineAmiSection: () => null }));

const initialProviderConfig: ProvidersConfig = {
    cloud: { aws: {} },
    huggingface: { token: "", tokens: [] }
};

const operator = {
    display_name: "Site B", credential_mode: "operator", pool_mode: "direct",
    adapter_type: "cloud", description: "External capacity", capabilities: {},
};
const aws = { ...operator, display_name: "AWS", credential_mode: "managed", pool_mode: "aws" };

function renderProviders(path: string, providers: Record<string, unknown>, cached = false) {
    vi.mocked(computeApi.get).mockResolvedValue({ data: { providers } });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    if (cached) client.setQueryData(["registeredProviders"], [{ ...aws, id: "aws" }]);
    return render(
        <QueryClientProvider client={client}>
            <MemoryRouter initialEntries={[path]}>
                <Routes>
                    <Route path="/:category" element={<ProviderList />} />
                    <Route path="/:category/:providerId" element={<ProviderConfig />} />
                </Routes>
            </MemoryRouter>
        </QueryClientProvider>,
    );
}

afterEach(() => {
    vi.restoreAllMocks();
    Object.assign(permissions, { create: true, list: true, superadmin: true, view: true });
});

describe("Provider settings", () => {
    it("only lists enabled adapters and never requests secrets for operator-managed plugins", async () => {
        const read = vi.spyOn(ConfigService, "getProviderConfigFull");
        renderProviders("/cloud", { dc2: operator });
        expect(await screen.findByText("Site B")).toBeInTheDocument();
        expect(screen.getByText("Credentials managed by the operator")).toBeInTheDocument();
        expect(screen.getByRole("link")).toHaveAttribute("href", "/dashboard/compute/pools/new?provider=dc2");
        expect(screen.queryByText(/AWS|Wallet/)).not.toBeInTheDocument();
        expect(read).not.toHaveBeenCalled();
    });

    it("opens the matching host or endpoint setup without guessing provider credentials", async () => {
        const read = vi.spyOn(ConfigService, "getProviderConfigFull");
        renderProviders("/cloud", {
            worker: { ...operator, display_name: "Self-hosted", pool_mode: "worker", credential_mode: "none" },
            services: { ...operator, display_name: "Managed endpoints", capabilities: { features: { existing_endpoint: true } } },
        });
        expect(await screen.findByRole("link", { name: /Self-hosted/ })).toHaveAttribute("href", "/dashboard/compute/pools/new?provider=worker");
        expect(screen.getByRole("link", { name: /Managed endpoints/ })).toHaveAttribute("href", "/dashboard/compute/pools/new?provider=services");
        expect(screen.getByText(/resource ID assigned to your organization/)).toBeInTheDocument();
        expect(read).not.toHaveBeenCalled();
    });

    it("offers pools or setup details according to list permission", async () => {
        Object.assign(permissions, { create: false, superadmin: false });
        const read = vi.spyOn(ConfigService, "getProviderConfigFull");
        const first = renderProviders("/cloud", { dc2: operator, aws });
        expect(await screen.findByRole("link", { name: /Site B/ })).toHaveAttribute("href", "/dashboard/compute/pools");
        expect(screen.getByRole("link", { name: /AWS/ })).toHaveAttribute("href", "/dashboard/compute/pools");
        first.unmount();
        permissions.list = false;
        renderProviders("/cloud", { dc2: operator });
        fireEvent.click(await screen.findByText(/Setup details/));
        expect(screen.getByText(/Ask an administrator/)).toBeVisible();
        expect(screen.queryByRole("link")).toBeNull();
        expect(read).not.toHaveBeenCalled();
    });

    it("retains a credential link only for a supported editor", async () => {
        vi.spyOn(ConfigService, "getProviderConfigFull").mockResolvedValue({
            providers: initialProviderConfig, hf_token_from_env: false,
        });
        renderProviders("/cloud", { aws, other: { ...operator, credential_mode: "managed" } });
        expect(await screen.findByRole("link", { name: /AWS/ })).toHaveAttribute("href", "/dashboard/settings/providers/cloud/aws");
        expect(screen.getByRole("link", { name: /Site B/ })).toHaveAttribute("href", "/dashboard/compute/pools");
    });

    it.each(["aws", "dc2"])("blocks stale or operator-managed editor links for %s", async id => {
        const read = vi.spyOn(ConfigService, "getProviderConfigFull");
        renderProviders("/cloud/" + id, { dc2: operator });
        expect(await screen.findByRole("alert")).toHaveTextContent("no available credential editor");
        expect(read).not.toHaveBeenCalled();
    });

    it("does not fetch credentials for a cached adapter disabled since the last visit", async () => {
        const read = vi.spyOn(ConfigService, "getProviderConfigFull");
        renderProviders("/cloud/aws", {}, true);
        expect(await screen.findByRole("alert")).toHaveTextContent("no available credential editor");
        expect(read).not.toHaveBeenCalled();
    });

    it("skips credential requests for a role without organization view permission", async () => {
        permissions.view = false;
        const read = vi.spyOn(ConfigService, "getProviderConfigFull");
        renderProviders("/cloud/aws", { aws });
        expect(await screen.findByRole("alert")).toHaveTextContent("permission to view");
        expect(read).not.toHaveBeenCalled();
    });

    it("does not open a credential editor on provider name alone", async () => {
        const read = vi.spyOn(ConfigService, "getProviderConfigFull");
        renderProviders("/cloud/aws", { aws: { ...aws, pool_mode: "direct" } });
        expect(await screen.findByRole("alert")).toHaveTextContent("no available credential editor");
        expect(read).not.toHaveBeenCalled();
    });

    it("keeps model tokens separate from compute credentials", async () => {
        vi.spyOn(ConfigService, "getProviderConfigFull").mockResolvedValue({
            providers: initialProviderConfig, hf_token_from_env: true,
        });
        vi.spyOn(ConfigService, "listHfTokens").mockResolvedValue([]);
        const add = vi.spyOn(ConfigService, "addHfToken").mockResolvedValue({ name: "models" });
        const save = vi.spyOn(ConfigService, "updateProviderConfig");
        renderProviders("/huggingface/huggingface-token", {});
        const name = await screen.findByLabelText("Token name");
        expect(screen.getByText(/Approved recipes can use a named token/)).toBeInTheDocument();
        const input = screen.getByLabelText("Hugging Face token");
        fireEvent.change(input, { target: { value: "example-token" } });
        for (const value of ["a/b", "..", "   "]) {
            fireEvent.change(name, { target: { value } });
            expect(screen.getByRole("button", { name: "Add token" })).toBeDisabled();
            fireEvent.submit(input.closest("form")!);
        }
        expect(add).not.toHaveBeenCalled();
        fireEvent.change(name, { target: { value: "  models  " } });
        fireEvent.click(screen.getByRole("button", { name: "Add token" }));
        await waitFor(() => expect(input).toHaveValue(""));
        expect(add).toHaveBeenCalledWith("models", "example-token");
        expect(save).not.toHaveBeenCalled();
    });

    it("does not prefill replacement credentials with returned masks", async () => {
        vi.spyOn(ConfigService, "getProviderConfigFull").mockResolvedValue({
            providers: { ...initialProviderConfig, cloud: { aws: { access_key_id: "abcd...1234", secret_access_key: "********" } } },
            hf_token_from_env: false,
        });
        renderProviders("/cloud/aws", { aws });
        fireEvent.click(await screen.findByRole("button", { name: "Replace credentials" }));
        expect(screen.getByLabelText("Access Key ID")).toHaveValue("");
        expect(screen.getByLabelText("Secret Access Key")).toHaveValue("");
    });

    it("only sends the currently edited account when saving managed credentials", async () => {
        vi.spyOn(ConfigService, "getProviderConfigFull").mockResolvedValue({
            providers: {
                ...initialProviderConfig,
                huggingface: { token: "********" },
            },
            hf_token_from_env: false,
        });
        const save = vi.spyOn(ConfigService, "updateProviderConfig").mockResolvedValue();
        renderProviders("/cloud/aws", { aws });
        fireEvent.change(await screen.findByLabelText("Access Key ID"), { target: { value: "id" } });
        fireEvent.change(screen.getByLabelText("Secret Access Key"), { target: { value: "example" } });
        fireEvent.click(screen.getByRole("button", { name: "Save Changes" }));
        await waitFor(() => expect(save).toHaveBeenCalledWith({
            cloud: { aws: { access_key_id: "id", secret_access_key: "example" } },
        }));
    });
});
