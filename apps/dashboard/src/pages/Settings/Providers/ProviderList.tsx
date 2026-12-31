import { Link, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Check, ChevronRight, Boxes } from "lucide-react";
import { hasCredentialEditor, isConfigured, useComputeProviders, usesWorkerRegistration } from "@/hooks/useComputeProviders";
import { useAuth } from "@/context/AuthContext";
import { ConfigService } from "@/services/configService";

export default function ProviderList() {
    const { category } = useParams();
    const isHf = category === "huggingface";
    const isCompute = category === "cloud";
    const { hasPermission, isSuperadmin } = useAuth();
    const canCreate = hasPermission("deployment:create");
    const canList = hasPermission("deployment:list");
    const canReadConfig = hasPermission("organization:view");
    const catalog = useComputeProviders(isCompute);
    const readConfig = canReadConfig && (isHf || (isCompute && (canCreate || isSuperadmin) &&
        catalog.isFetchedAfterMount && !catalog.isError && catalog.data?.some(hasCredentialEditor) === true));
    const credentials = useQuery({
        queryKey: ["provider-config-full"],
        queryFn: () => ConfigService.getProviderConfigFull(),
        enabled: readConfig,
    });
    const config = readConfig && credentials.isSuccess ? credentials.data : undefined;

    if (!isHf && !isCompute) return <Link className="underline" to="/dashboard/settings/providers">View providers</Link>;

    const providers = isHf ? [{
        id: "huggingface-token",
        name: "Hugging Face Token",
        description: "Access token for gated or private models on Hugging Face Hub",
        configured: !!(config?.providers.huggingface?.token || config?.providers.huggingface?.tokens?.some(t => t.is_active !== false) || config?.hf_token_from_env),
        editable: true,
        ready: false,
        note: "",
    }] : (catalog.data ?? []).map(provider => ({
        id: provider.id,
        name: provider.display_name,
        description: provider.description,
        configured: provider.credential_mode === "managed" && isConfigured(provider, config?.providers),
        editable: canReadConfig && isSuperadmin && hasCredentialEditor(provider),
        ready: isConfigured(provider, config?.providers),
        note: provider.capabilities.features?.existing_endpoint
            ? "Ask your operator for the resource ID assigned to your organization and model."
            : usesWorkerRegistration(provider) ? "Create a pool, then register one worker on each server."
            : provider.credential_mode === "operator" ? "Credentials managed by the operator"
            : provider.credential_mode === "none" ? "No credentials required"
            : "A superadmin manages these credentials.",
    }));

    return (
        <div className="max-w-4xl mx-auto space-y-6">
            <div>
                <h1 className="text-2xl font-semibold tracking-tight mb-1">{isHf ? "Hugging Face" : "Compute providers"}</h1>
                <p className="text-muted-foreground">
                    {isHf ? "Manage your model access tokens." : "These providers are enabled for this installation."}
                </p>
            </div>
            {readConfig && credentials.isError && <p role="alert">Could not verify credential status.{" "}
                <button className="underline" onClick={() => void credentials.refetch()}>Retry</button>
            </p>}
            {!isHf && !catalog.isFetchedAfterMount && catalog.isFetching ? <p>Loading providers…</p> :
             !isHf && catalog.isError ? (
                <div role="alert">
                    Could not load enabled providers.{" "}
                    <button className="underline" onClick={() => void catalog.refetch()}>Retry</button>
                </div>
            ) : (
                <div className="divide-y border-y">
                    {providers.map(provider => {
                        const editor = `/dashboard/settings/providers/${category}/${provider.id}`;
                        const create = canCreate && provider.ready;
                        const target = create ? "/dashboard/compute/pools/new?provider=" + encodeURIComponent(provider.id)
                            : provider.editable ? editor : canList ? "/dashboard/compute/pools" : null;
                        const action = create ? "New pool" : provider.editable ? "Credentials" : "View pools";
                        const content = (
                            <div className="flex min-w-0 items-center gap-4 [overflow-wrap:anywhere]">
                                <div className="text-muted-foreground">
                                    <Boxes className="w-5 h-5" />
                                </div>
                                <div>
                                    <div className="font-semibold flex items-center gap-2">
                                        {provider.name}
                                        {provider.configured && (
                                            <span className="text-xs text-muted-foreground flex items-center gap-1">
                                                <Check className="w-3 h-3" /> Configured
                                            </span>
                                        )}
                                    </div>
                                    <p className="text-sm text-muted-foreground">{provider.description}</p>
                                    {!provider.editable && provider.note && (
                                        <p className="mt-1 text-xs text-muted-foreground">{provider.note}</p>
                                    )}
                                </div>
                            </div>
                        );
                        return target ? (
                            <div key={provider.id} className="flex flex-wrap items-center gap-x-4 px-3 hover:bg-muted/40">
                                <Link to={target} aria-label={provider.name + " · " + action}
                                    className="grid min-w-0 flex-1 items-center gap-3 py-4 sm:grid-cols-[minmax(0,1fr)_auto]">
                                    {content}
                                    <span className="inline-flex items-center gap-1 text-sm font-medium">
                                        {action}<ChevronRight size={16} aria-hidden />
                                    </span>
                                </Link>
                                {create && provider.editable && <Link className="py-3 text-sm underline underline-offset-4"
                                    to={editor} aria-label={provider.name + " credentials"}>Credentials</Link>}
                            </div>
                        ) : (
                            <details key={provider.id} className="p-4">
                                <summary className="cursor-pointer font-semibold">{provider.name} · Setup details</summary>
                                <p className="mt-3 text-sm">{provider.description} {provider.note}</p>
                                <p className="mt-1 text-sm text-muted-foreground">Ask an administrator with pool access to set this up for your organization.</p>
                            </details>
                        );
                    })}
                    {providers.length === 0 && <p className="p-12 text-center text-muted-foreground">No compute providers enabled.</p>}
                </div>
            )}
        </div>
    );
}
