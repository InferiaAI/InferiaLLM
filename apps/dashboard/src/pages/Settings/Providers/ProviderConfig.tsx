import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { useAuth } from "@/context/AuthContext";
import { hasCredentialEditor, isConfigured, useComputeProviders } from "@/hooks/useComputeProviders";
import { ConfigService } from "@/services/configService";
import { EngineAmiSection } from "./EngineAmiSection";
import { validPathName, pathNameHelp } from "@/lib/pathName";

const fieldClass = "mt-1 block w-full rounded-md border border-input bg-background px-3 py-2 text-sm font-normal";
const buttonClass = "rounded-md bg-foreground px-4 py-2 text-sm font-medium text-background disabled:opacity-50";

export default function ProviderConfigPage() {
    const { category, providerId } = useParams();
    const { isSuperadmin, hasPermission } = useAuth();
    const canRead = hasPermission("organization:view");
    const isHf = category === "huggingface" && providerId === "huggingface-token";
    const catalog = useComputeProviders(category === "cloud");
    const provider = category === "cloud" && catalog.isFetchedAfterMount && !catalog.isError
        ? catalog.data?.find(p => p.id === providerId && hasCredentialEditor(p))
        : undefined;
    const config = useQuery({
        queryKey: ["provider-config-full"],
        queryFn: () => ConfigService.getProviderConfigFull(),
        enabled: canRead && (isHf || !!provider),
    });

    if (!canRead) return <p role="alert">Ask an administrator for permission to view provider settings.</p>;
    if (!isHf && !catalog.isFetchedAfterMount && catalog.isFetching) return <p>Loading providers…</p>;
    if (!isHf && !provider) {
        return (
            <p role="alert">
                This provider has no available credential editor.{" "}
                <Link to="/dashboard/settings/providers/cloud" className="underline">View enabled providers</Link>
            </p>
        );
    }
    if (config.isError) return (
        <p role="alert">
            Could not check the saved credentials.{" "}
            <button className="underline" onClick={() => void config.refetch()}>Retry</button>
        </p>
    );
    if (!config.data) return <p>Loading configuration…</p>;

    const { providers, hf_token_from_env } = config.data;
    const configured = provider
        ? isConfigured(provider, providers)
        : !!(hf_token_from_env || providers.huggingface?.token || providers.huggingface?.tokens?.some(t => t.is_active !== false));
    return (
        <div className="mx-auto max-w-3xl space-y-6">
            <Link to="/dashboard/settings/providers" className="text-sm text-muted-foreground hover:text-foreground">← Providers</Link>
            <h1 className="text-2xl font-semibold tracking-tight">{provider?.display_name ?? "Hugging Face"}</h1>
            {!isSuperadmin ? (
                <p className="text-sm text-muted-foreground">
                    {configured ? "Credentials are configured." : "No credentials are configured."} Only a superadmin can change them.
                </p>
            ) : provider ? (
                <CloudAccount key={provider.id} configured={configured} />
            ) : (
                <ModelTokens fromEnv={hf_token_from_env} />
            )}
        </div>
    );
}

// Keep secret values out of query data and form defaults. A save only sends
// the new key pair, never masked credentials or unrelated provider settings.
function CloudAccount({ configured }: { configured: boolean }) {
    const client = useQueryClient();
    const [editing, setEditing] = useState(false);
    const [saving, setSaving] = useState(false);

    async function save(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        const form = event.currentTarget;
        const data = new FormData(form);
        const access_key_id = String(data.get("access_key_id") ?? "").trim();
        const secret_access_key = String(data.get("secret_access_key") ?? "").trim();
        if (!access_key_id || !secret_access_key) {
            toast.error("Enter both the access key ID and the secret access key.");
            return;
        }
        setSaving(true);
        try {
            await ConfigService.updateProviderConfig({ cloud: { aws: { access_key_id, secret_access_key } } });
            form.reset();
            setEditing(false);
            void client.invalidateQueries({ queryKey: ["providerConfig"] });
            void client.invalidateQueries({ queryKey: ["provider-config-full"] });
            toast.success("Credentials saved");
        } catch {
            toast.error("Could not save credentials.");
        } finally {
            setSaving(false);
        }
    }

    return (
        <>
            {configured && !editing ? (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-border bg-card p-4 text-sm">
                    Credentials are configured for this installation.
                    <button className={buttonClass} onClick={() => setEditing(true)}>Replace credentials</button>
                </div>
            ) : (
                <form onSubmit={save} className="space-y-4 rounded-md border border-border bg-card p-5 text-sm">
                    <p className="text-muted-foreground">
                        {configured ? "Enter a new key pair to replace the stored credentials." : "Use the key pair created in AWS IAM."}
                        {" "}These credentials apply to all organizations.
                    </p>
                    <label className="block font-medium">
                        Access Key ID
                        <input name="access_key_id" required autoComplete="off" className={fieldClass} />
                    </label>
                    <label className="block font-medium">
                        Secret Access Key
                        <input name="secret_access_key" required type="password" autoComplete="new-password" className={fieldClass} />
                    </label>
                    <div className="flex justify-end gap-4">
                        {configured && <button type="button" disabled={saving} onClick={() => setEditing(false)}>Cancel</button>}
                        <button type="submit" disabled={saving} className={buttonClass}>{saving ? "Saving…" : "Save Changes"}</button>
                    </div>
                </form>
            )}
            {configured && <EngineAmiSection />}
        </>
    );
}

function ModelTokens({ fromEnv }: { fromEnv: boolean }) {
    const client = useQueryClient();
    const [saving, setSaving] = useState(false);
    const [tokenName, setTokenName] = useState("");
    const invalidName = !validPathName(tokenName);
    const tokens = useQuery({
        queryKey: ["hf-tokens"],
        queryFn: () => ConfigService.listHfTokens(),
    });

    function refresh() {
        for (const key of ["hf-tokens", "hf-token-names", "provider-config-full"]) {
            void client.invalidateQueries({ queryKey: [key] });
        }
    }

    async function add(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        const form = event.currentTarget;
        const data = new FormData(form);
        const name = String(data.get("name") ?? "").trim();
        const value = String(data.get("token") ?? "").trim();
        if (!validPathName(name) || !value) {
            toast.error("Enter a token name and value.");
            return;
        }
        setSaving(true);
        try {
            await ConfigService.addHfToken(name, value);
            form.reset();
            setTokenName("");
            refresh();
            toast.success("Token added");
        } catch {
            toast.error("Could not add the token. Check that its name is unique.");
        } finally {
            setSaving(false);
        }
    }

    async function remove(name: string) {
        if (!window.confirm(`Delete token “${name}”? Recipes that use this token may fail to download models. This cannot be undone.`)) return;
        setSaving(true);
        try {
            await ConfigService.deleteHfToken(name);
            refresh();
            toast.success("Token deleted");
        } catch {
            toast.error("Could not delete the token.");
        } finally {
            setSaving(false);
        }
    }

    return (
        <div className="space-y-4 text-sm">
            <p>Approved recipes can use a named token to download private or gated models.</p>
            {fromEnv && <p className="text-muted-foreground">A default token is available through <code>INFERIA_HF_TOKEN</code>.</p>}
            {tokens.isLoading ? <p>Loading tokens…</p> : tokens.isError ? (
                <p role="alert">Could not load tokens. <button className="underline" onClick={() => void tokens.refetch()}>Retry</button></p>
            ) : tokens.data?.length ? (
                <ul className="divide-y rounded-md border border-border bg-card">
                    {tokens.data.map(t => (
                        <li key={t.name} className="flex items-center justify-between gap-3 p-4">
                            <span className="break-all">{t.name} {!t.is_active && "(inactive)"}</span>
                            <button disabled={saving} className="text-destructive" onClick={() => void remove(t.name)} aria-label={`Delete token ${t.name}`}>Delete</button>
                        </li>
                    ))}
                </ul>
            ) : <p className="text-muted-foreground">No named tokens yet.</p>}
            <form onSubmit={add} className="space-y-4 rounded-md border border-border bg-card p-5">
                <label className="block font-medium">
                    Token name
                    <input name="name" autoComplete="off" required className={fieldClass}
                        value={tokenName} onChange={event => setTokenName(event.target.value)}
                        aria-invalid={!!tokenName && invalidName}
                        aria-describedby={tokenName && invalidName ? "token-name-error" : undefined} />
                </label>
                {tokenName && invalidName && <p id="token-name-error" role="alert" className="text-xs text-destructive">{pathNameHelp}</p>}
                <label className="block font-medium">
                    Hugging Face token
                    <input name="token" type="password" autoComplete="new-password" required className={fieldClass} />
                </label>
                <button type="submit" disabled={saving || invalidName} className={buttonClass}>Add token</button>
            </form>
        </div>
    );
}
