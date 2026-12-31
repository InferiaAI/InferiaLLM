import { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/context/AuthContext";
import api from "@/lib/api";

const pageSize = 25;
const organizationPath = "/management/organizations/me";
const quotaPath = "/management/config/quota";

type OrganizationData = { id: string; name: string; log_payloads: boolean };
type Limits = { request_limit?: number; token_limit?: number };
type Settings = { name: string; logPayloads: boolean; limits: Limits };
type Usage = { key_name: string; key_prefix: string; requests: number; tokens: number };

function validLimit(value: number) {
  return Number.isSafeInteger(value) && value > 0;
}

async function loadSettings(org: string): Promise<Settings> {
  const [{ data: organization }, { data: policy }] = await Promise.all([
    api.get<OrganizationData>(organizationPath),
    api.get<{ policy_type: string; config_json: Limits }>(quotaPath),
  ]);
  const limits = policy?.config_json;
  if (organization?.id !== org || typeof organization.log_payloads !== "boolean" ||
      policy?.policy_type !== "quota" || !limits || typeof limits !== "object" || Array.isArray(limits) ||
      (limits.request_limit !== undefined && !validLimit(limits.request_limit)) ||
      (limits.token_limit !== undefined && !validLimit(limits.token_limit))) {
    throw new Error("Invalid organization settings");
  }
  // Cache only the fields this page uses. The organization response may include a key.
  return {
    name: organization.name, logPayloads: organization.log_payloads,
    limits: { request_limit: limits.request_limit, token_limit: limits.token_limit },
  };
}

export default function Organization() {
  const { user, hasPermission } = useAuth();
  if (!user?.org_id) return <p className="text-sm text-muted-foreground">Select an organization to view its settings.</p>;
  return <OrganizationPanel key={user.org_id} org={user.org_id} canEdit={hasPermission("organization:update")} />;
}

function OrganizationPanel({ org, canEdit }: { org: string; canEdit: boolean }) {
  const client = useQueryClient();
  const [offset, setOffset] = useState(0);
  const [draft, setDraft] = useState<{ requests: string; tokens: string } | null>(null);
  const [saving, setSaving] = useState<"limits" | "logging" | null>(null);
  const writing = useRef(false);
  const settingsKey = ["organization-settings", org];
  const settings = useQuery({
    queryKey: settingsKey,
    queryFn: () => loadSettings(org),
    retry: false,
    refetchOnWindowFocus: false,
  });
  const usage = useQuery({
    queryKey: ["organization-usage", org, offset],
    queryFn: async () => {
      const { data } = await api.get<Usage[]>(quotaPath + "/usage", { params: { limit: pageSize + 1, offset } });
      if (!Array.isArray(data) || data.some(row => !row ||
          typeof row.key_name !== "string" || typeof row.key_prefix !== "string" ||
          !Number.isSafeInteger(row.requests) || !Number.isSafeInteger(row.tokens))) {
        throw new Error("Invalid API key usage");
      }
      return data;
    },
    retry: false,
  });

  const current = settings.data;
  const requests = draft?.requests ?? String(current?.limits.request_limit ?? "");
  const tokens = draft?.tokens ?? String(current?.limits.token_limit ?? "");
  const valid = validLimit(Number(requests)) && validLimit(Number(tokens));
  const changed = Number(requests) !== current?.limits.request_limit || Number(tokens) !== current?.limits.token_limit;
  const refreshing = settings.isFetching || usage.isFetching;
  const disabled = !canEdit || !current || !!saving || refreshing || settings.isError || usage.isError;
  const canSave = valid && changed && !disabled;

  async function save(section: "limits" | "logging") {
    if (disabled || !current || writing.current || (section === "limits" && !canSave)) return;
    writing.current = true;
    setSaving(section);
    try {
      if (section === "limits") {
        const limits = { request_limit: Number(requests), token_limit: Number(tokens) };
        await api.post("/management/config", { policy_type: "quota", config_json: limits });
        client.setQueryData<Settings>(settingsKey, { ...current, limits });
        setDraft(null);
        toast.success("Daily limits saved");
      } else {
        const logPayloads = !current.logPayloads;
        const { data } = await api.patch<OrganizationData>(organizationPath, { log_payloads: logPayloads });
        if (data.id !== org || data.log_payloads !== logPayloads) throw new Error("Preference not confirmed");
        client.setQueryData<Settings>(settingsKey, { ...current, logPayloads });
        toast.success("Logging preference saved");
      }
    } catch {
      toast.error(section === "limits" ? "Could not save daily limits." : "Could not save the logging preference.");
    } finally {
      writing.current = false;
      setSaving(null);
    }
  }

  return (
    <div className="space-y-7">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-[27px] font-semibold tracking-[-.04em]">Organization</h1>
          {current && !settings.isError && <p className="mt-1 text-sm text-muted-foreground">{current.name}</p>}
        </div>
        <Button variant="outline" size="icon" aria-label="Refresh organization" title="Refresh organization"
          disabled={refreshing || !!saving} onClick={() => { void settings.refetch(); void usage.refetch(); }}>
          <RefreshCw size={15} className={refreshing ? "animate-spin" : ""} />
        </Button>
      </header>

      {settings.isError ? (
        <div role="alert" className="flex flex-wrap items-center gap-3 border p-5 text-sm">
          Could not load organization settings.
          <Button variant="outline" size="sm" disabled={settings.isFetching} onClick={() => void settings.refetch()}>Try again</Button>
        </div>
      ) : !current ? (
        <p role="status" className="border p-5 text-sm text-muted-foreground">Loading organization settings…</p>
      ) : (
        <section className="divide-y border bg-card">
          <form className="space-y-5 p-5 sm:p-6" onSubmit={event => { event.preventDefault(); void save("limits"); }}>
            <div>
              <h2 className="text-lg font-semibold">Daily limits per model</h2>
              <p className="mt-1 text-sm text-muted-foreground">
                Each model has its own daily allowance, shared across this organization’s API keys. Tokens include input and output.
              </p>
            </div>
            <div className="grid items-end gap-4 sm:grid-cols-[1fr_1fr_auto]">
              <label className="space-y-2 text-sm font-medium">
                <span>Requests</span>
                <Input type="number" min={1} step={1} required disabled={disabled} value={requests}
                  placeholder="Server default" onChange={event => setDraft({ requests: event.target.value, tokens })} />
              </label>
              <label className="space-y-2 text-sm font-medium">
                <span>Tokens</span>
                <Input type="number" min={1} step={1} required disabled={disabled} value={tokens}
                  placeholder="Server default" onChange={event => setDraft({ requests, tokens: event.target.value })} />
              </label>
              <Button type="submit" disabled={!canSave}>{saving === "limits" ? "Saving…" : "Save limits"}</Button>
            </div>
            {!canEdit ? <p className="text-sm text-muted-foreground">You have read-only access to these settings.</p> :
              draft && !valid && <p role="alert" className="text-sm text-destructive">Enter a positive whole number for each limit.</p>}
          </form>
          <div className="flex items-start gap-3 p-5 sm:p-6">
            <input type="checkbox" id="save-content" checked={current.logPayloads} disabled={disabled}
              onChange={() => void save("logging")} aria-describedby="content-help" className="mt-0.5 size-4 shrink-0 accent-foreground" />
            <div className="text-sm">
              <label htmlFor="save-content" className="font-medium">Save request content</label>
              <p id="content-help" className="mt-1 text-muted-foreground">
                Include prompts and responses in inference logs. They may contain sensitive data.
              </p>
              {saving === "logging" && <p role="status" className="mt-1 text-muted-foreground">Saving…</p>}
            </div>
          </div>
        </section>
      )}

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Today’s usage by API key</h2>
        {usage.isError ? (
          <div role="alert" className="flex flex-wrap items-center gap-3 border p-5 text-sm">
            Could not load API key usage.
            <Button size="sm" variant="outline" disabled={usage.isFetching} onClick={() => void usage.refetch()}>Retry usage</Button>
          </div>
        ) : !usage.data ? (
          <p role="status" className="border p-5 text-sm text-muted-foreground">Loading usage…</p>
        ) : (
          <div className="overflow-x-auto border bg-card">
            <table aria-label="Daily usage by key" className="w-full text-left text-sm tabular-nums">
              <thead className="border-b text-muted-foreground">
                <tr>
                  <th className="px-5 py-3 font-medium">API key</th><th className="px-5 py-3 font-medium">Prefix</th>
                  <th className="px-5 py-3 text-right font-medium">Requests</th><th className="px-5 py-3 text-right font-medium">Tokens</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {usage.data.slice(0, pageSize).map((row, index) => (
                  <tr key={offset + index}>
                    <th scope="row" className="px-5 py-3 font-medium">{row.key_name}</th>
                    <td className="px-5 py-3 font-mono text-xs">{row.key_prefix}</td>
                    <td className="px-5 py-3 text-right">{row.requests.toLocaleString()}</td>
                    <td className="px-5 py-3 text-right">{row.tokens.toLocaleString()}</td>
                  </tr>
                ))}
                {!usage.data.length && <tr><td colSpan={4} className="p-6 text-center text-muted-foreground">
                  {offset ? "No more API keys." : "No API keys to show."}
                </td></tr>}
              </tbody>
            </table>
          </div>
        )}
        {(offset > 0 || (usage.data?.length ?? 0) > pageSize) && (
          <nav aria-label="Usage pages" className="flex items-center justify-end gap-3 text-sm">
            <span className="mr-auto text-muted-foreground">Page {offset / pageSize + 1}</span>
            <Button size="sm" variant="outline" disabled={!offset || refreshing} onClick={() => setOffset(offset - pageSize)}>Previous</Button>
            <Button size="sm" variant="outline" disabled={refreshing || usage.isError || (usage.data?.length ?? 0) <= pageSize}
              onClick={() => setOffset(offset + pageSize)}>Next</Button>
          </nav>
        )}
      </section>
    </div>
  );
}
