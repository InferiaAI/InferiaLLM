import { useEffect, useRef, useState } from "react";
import { Copy, ExternalLink, RefreshCw } from "lucide-react";
import api from "@/lib/api";
import { cn } from "@/lib/utils";
import { AccessSummary, DistributorAccess, type ModelAccess } from "@/components/distribution/DistributorAccess";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { InfoHint } from "@/components/ui/info-hint";

type Kind = "customer" | "distributor";
type Mode = "closed" | "invite" | "public";
type Signup = { mode: Mode; pending_invitations: number };
type Invitations = { invitations: { email: string; token: string; expires_at: string }[]; skipped: string[] };
type Account = {
  account_id: string; email: string; kind: Kind; active: boolean; key_prefix: string;
  available_micros: string; total_spent_micros: string; total_requests: string;
  model_ids: ModelAccess; pending_limit: number | null;
};
type Report = {
  days: number; public_origin: string | null;
  models: { id: string; public: boolean; distributor: boolean }[];
  channels: {
    kind: Kind; requests: number; settled: number; amount_micros: string; pending: number;
    refunded: number; prompt_tokens: number; completion_tokens: number;
  }[];
};
type IssuedKey = { account_id: string; email: string; api_key: string; model_ids: ModelAccess };

const admin = "/hosted/admin";
const tabs = ["Access", "Distributors", "Traffic & charges"] as const;
const heading = "text-base font-semibold tracking-tight";
const note = "text-sm leading-6 text-muted-foreground";
const section = "space-y-4 border-t py-6";
const link = "inline-flex items-center gap-1 underline underline-offset-4";
const pageSize = 20;

function status(error: unknown) {
  return (error as { response?: { status?: number } })?.response?.status;
}

// Requests with private account data stay out of shared caches and browser storage.
function useRead<T>(path: string) {
  const [revision, setRevision] = useState(0);
  const id = path + "#" + revision;
  const [result, setResult] = useState<{ id: string; data?: T; error?: number }>();
  useEffect(() => {
    const controller = new AbortController();
    api.get<T>(admin + path, { signal: controller.signal }).then(({ data }) => {
      if (!controller.signal.aborted) setResult({ id, data });
    }).catch(error => {
      if (!controller.signal.aborted) setResult({ id, error: status(error) ?? 0 });
    });
    return () => controller.abort();
  }, [path, id]);
  const current = result?.id === id ? result : undefined;
  return { ...current, loading: !current, refresh: () => setRevision(n => n + 1) };
}

function useAction() {
  const lock = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(action: () => Promise<void>, message: string, hints: Record<number, string> = {}) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (err) {
      const code = status(err);
      setError(code === 403 ? "Local superadmin access is required." : hints[code ?? 0] ?? message);
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return { run, busy, error, clearError: () => setError("") };
}

function LoadError({ retry }: { retry: () => void }) {
  return <p role="alert">Could not load this information. <button className={link} onClick={retry}>Retry</button></p>;
}

function CopyValue({ label, value }: { label: string; value: string }) {
  const [message, setMessage] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setMessage("Copied");
    } catch {
      setMessage("Select and copy manually.");
    }
  }
  return <div className="flex min-w-0 flex-wrap items-center gap-2">
    <code className="min-w-0 break-all text-xs select-all">{value}</code>
    <Button type="button" size="icon" variant="ghost" aria-label={"Copy " + label} onClick={copy}>
      <Copy aria-hidden size={14} />
    </Button>
    {message && <span role="status" className="text-xs">{message}</span>}
  </div>;
}

function money(value: string) {
  if (typeof value !== "string" || !/^\d+$/.test(value)) return "Unavailable";
  const micros = BigInt(value);
  const cents = String(micros % 1000000n).padStart(6, "0").replace(/0+$/, "").padEnd(2, "0");
  return "$" + (micros / 1000000n).toLocaleString("en-US") + "." + cents;
}

function parseAmount(text: string) {
  if (!/^\d{1,7}(\.\d{1,6})?$/.test(text)) return null;
  const [whole, fraction = ""] = text.split(".");
  const amount = Number(whole) * 1000000 + Number(fraction.padEnd(6, "0"));
  return amount > 0 && amount <= 1000000000000 ? amount : null;
}

function Installation() {
  return <section className={section}>
    <h2 className={heading}>Enable hosted inference</h2>
    <p>The hosted API is unavailable. For a private installation, leave this extension disabled.</p>
    <ol className="max-w-3xl list-decimal space-y-3 pl-5 leading-6">
      <li>For Compose, add <code>hosted</code> to <code>INFERIA_BUILD_PLUGINS</code>. For a Python installation, run <code>pip install ./plugins/hosted</code> from the repository root.</li>
      <li>Copy <code>plugins/hosted/models.example.yaml</code> to <code>deploy/recipes/hosted.yaml</code> for Compose or a private file on your server. Set each deployment, price and audience. Supply its serving key through a server secret.</li>
      <li>Add <code>hosted</code> to <code>INFERIA_EXTENSIONS</code>. Set the following for the migration and server.
        <pre className="mt-2 overflow-x-auto border p-3 text-xs">{`INFERIA_HOSTED_ENABLED=true
INFERIA_HOSTED_MODELS_FILE=/etc/inferia/recipes/hosted.yaml
INFERIA_HOSTED_PUBLIC_ORIGIN=https://inference.example.com`}</pre>
      </li>
      <li>Check the file path and replace the example address with a separate HTTPS host. Keep the dashboard and admin routes private. Back up the database. Rebuild with <code>docker compose up -d --build</code> or run <code>inferiallm migrate</code> and restart a Python installation.</li>
      <li>Return to Distribution and choose Access. New installations start with signup closed.</li>
    </ol>
  </section>;
}

function publicOrigin(raw: string | null) {
  if (!raw) return null;
  try {
    const url = new URL(raw);
    if (url.protocol === "https:" && !url.password && !url.username && url.pathname === "/" && !url.search && !url.hash) return url.origin;
  } catch { /* No public links for an invalid origin. */ }
  return null;
}

function Traffic({ report, changeDays, refresh }: { report: Report; changeDays: (days: number) => void; refresh: () => void }) {
  return <section className={section}>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div className="flex items-center gap-1"><h2 className={heading}>Usage by channel</h2>
        <InfoHint label="Usage">Calendar days include today in UTC. Settled requests have a final charge. Released requests ended without a charge. Pending requests can still settle.</InfoHint>
      </div>
      <div className="flex items-center gap-2">
        <Select aria-label="Report period" value={report.days} onChange={event => changeDays(Number(event.target.value))}>
          <option value={1}>Today (UTC)</option><option value={7}>Last 7 days</option><option value={30}>Last 30 days</option>
        </Select>
        <Button variant="outline" size="icon" aria-label="Refresh report" onClick={refresh}><RefreshCw size={15} /></Button>
      </div>
    </div>
    <table className="w-full table-fixed text-right tabular-nums [overflow-wrap:anywhere]">
      <thead><tr className="border-y text-muted-foreground [&>th]:py-3 [&>th]:font-medium">
        <th className="text-left">Metric</th><th>Customers</th><th>Distributors</th>
      </tr></thead>
      <tbody>{([
        ["Requests", "requests"], ["Settled", "settled"], ["Pending", "pending"], ["Released", "refunded"],
        ["Input tokens", "prompt_tokens"], ["Output tokens", "completion_tokens"], ["Charges (USD)", "amount_micros"],
      ] as const).map(([label, key]) => <tr key={key} className="border-b last:font-semibold">
        <th scope="row" className="py-3 text-left font-normal">{label}</th>
        {["customer", "distributor"].map(kind => {
          const channel = report.channels.find(c => c.kind === kind);
          const value = channel?.[key];
          return <td key={kind}>{channel && key === "amount_micros" ? money(channel.amount_micros) :
            typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value.toLocaleString("en-US") : "Unavailable"}</td>;
        })}
      </tr>)}</tbody>
    </table>
  </section>;
}

function CustomerModels({ report }: { report: Report }) {
  const models = report.models.filter(model => model.public);
  return <p className="break-words text-sm leading-6">
    <span className="mr-2 text-muted-foreground">Customer models</span>
    {models.length ? models.map(m => m.id).join(", ") : "None enabled in the model catalog"}
  </p>;
}

function PartnerGuide({ report }: { report: Report }) {
  const origin = publicOrigin(report.public_origin);
  const base = origin + "/api/hosted/v1";
  return <section className={section}>
    <h2 className={heading}>Connect to OpenRouter</h2>
    <p className={note}>Use the distributor’s key to check its listings. Only models enabled for that account appear.</p>
    {origin ? <dl>{[
      ["Public origin", origin], ["Base URL", base], ["Models · GET", base + "/models"],
      ["Chat · POST", base + "/chat/completions"], ["Services · GET", base + "/services"],
    ].map(([label, url]) => <div className="grid items-center border-b py-1 sm:grid-cols-[9rem_1fr]" key={label}>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0"><CopyValue label={label} value={url} /></dd>
    </div>)}</dl> :
      <p className={note}>Set <code className="break-all">INFERIA_HOSTED_PUBLIC_ORIGIN</code> to a dedicated HTTPS origin to get partner URLs. Keep admin routes private.</p>}
    <p className={note}>Use the models feed for chat. For fixed-price tasks such as OCR or reranking, fetch the services feed with the partner key.
      Append the returned <code>path</code> to <code>/api/hosted</code> on the public origin. Each listing includes the price and limits.</p>
    <ol className="list-decimal space-y-2 pl-5 leading-6">
      <li>Check the model feed against the <a className={link} href="https://openrouter.ai/docs/guides/providers/integration" target="_blank" rel="noreferrer">integration guide <ExternalLink size={13} /></a>. Verify pricing, limits, capabilities and regions.</li>
      <li>Test ordinary and streaming chat with a funded distributor key. Check final token usage for both.</li>
      <li>Publish a privacy policy and arrange monthly invoicing separately. Manual credits only fund usage.</li>
      <li><a className={link} href="https://openrouter.ai/providers/apply" target="_blank" rel="noreferrer">Apply with a work email <ExternalLink size={13} /></a>. OpenRouter reviews applications before listing. Share the key only through a secure channel.</li>
    </ol>
  </section>;
}

function parseAddresses(input: string) {
  const addresses = input.split(/[,;\s]+/).filter(Boolean).map(s => s.replace(/^"([^"]+)"$/, "$1").toLowerCase());
  if (addresses[0] === "email") addresses.shift();
  return [...new Set(addresses)];
}

function Access({ report }: { report: Report }) {
  const settings = useRead<Signup>("/signup");
  const [choice, choose] = useState<Mode>();
  const [text, setText] = useState("");
  const [fileIssue, setFileIssue] = useState("");
  const [reading, setReading] = useState(false);
  const [codes, setCodes] = useState<Invitations>();
  const save = useAction();
  const generate = useAction();
  const origin = publicOrigin(report.public_origin);
  const local = ["localhost", "127.0.0.1"].includes(window.location.hostname);
  const emails = parseAddresses(text);
  const valid = emails.length <= 250 && emails.every(email => /^[^@"\s]+@[^@"\s]+\.[^@"\s]+$/.test(email));
  const current = settings.data?.mode;
  const selected = choice ?? current;
  const busy = save.busy || generate.busy || reading;
  return <section className={section}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className={heading}>Customer signup</h2>
      {(origin || local) && <a href={origin ? origin + "/api/hosted/" : "/api/hosted/"} target="_blank" rel="noreferrer" className={link}>
        {origin ? "Open customer portal" : "Open local portal"} <ExternalLink size={13} />
      </a>}
    </div>
    <CustomerModels report={report} />
    {settings.loading ? <p role="status">Loading signup settings…</p> :
      !current || !["closed", "invite", "public"].includes(current) ? <LoadError retry={settings.refresh} /> :
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-3">
            <Select aria-label="Who can sign up" className="w-full sm:w-56" value={selected} disabled={busy || !!codes}
              onChange={event => choose(event.target.value as Mode)}>
              <option value="closed">Closed</option><option value="invite">Invitation only</option><option value="public">Anyone</option>
            </Select>
            <Button disabled={busy || !!codes || selected === current} onClick={() => {
              if (selected === "public" && !window.confirm("Allow anyone to sign up and invalidate all pending invitation codes?")) return;
              void save.run(async () => {
                await api.put(admin + "/signup", { mode: selected });
                choose(undefined);
                settings.refresh();
              }, "Could not update signup settings. Refresh and check the current mode.");
            }}>Save access</Button>
            <span className="text-muted-foreground">Pending invitations · {settings.data?.pending_invitations ?? "Unavailable"}</span>
          </div>
          <p className={note}>
            {selected === "closed" ? "Closed pauses all signups, including invitations." :
              selected === "invite" ? "New customers need their invited email and code." :
                "Anyone can register. Opening signup invalidates unused codes."} Existing accounts keep access until suspended.
          </p>
          {save.error && <p role="alert">{save.error}</p>}
          {current !== "public" && !codes && selected === current && <div className="max-w-2xl space-y-3 pt-3">
            <h3 className="flex items-center gap-1 font-medium">Invite customers
              <InfoHint label="Invitation codes">Codes expire after seven days. Reissuing replaces an unused code. Existing accounts are skipped. Send each code privately yourself.</InfoHint>
            </h3>
            <label className="block space-y-1">
              <span>Paste up to 250 email addresses or import a single email column.</span>
              <textarea value={text} onChange={event => { setText(event.target.value); setFileIssue(""); }}
                disabled={busy} maxLength={131072} aria-label="Invitation emails" placeholder="person@example.com"
                autoComplete="off" spellCheck={false} className="block min-h-24 w-full border bg-background p-3" />
            </label>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <Input className="h-auto w-auto max-w-full min-w-0 border-none p-0 file:mr-2 file:cursor-pointer file:border file:bg-background file:px-3 file:py-2" type="file"
                aria-label="Import email CSV or text" accept=".csv,.txt,text/plain,text/csv" disabled={busy}
                onChange={async event => {
                  const file = event.target.files?.[0];
                  event.target.value = "";
                  if (!file) return;
                  setFileIssue("");
                  setReading(true);
                  try {
                    if (file.size > 131072) throw new Error();
                    setText(await file.text());
                  } catch {
                    setFileIssue("Choose a readable CSV or text file up to 128 KB.");
                  } finally { setReading(false); }
                }} />
              <Button disabled={busy || !emails.length || !valid || !!fileIssue}
                onClick={() => void generate.run(async () => {
                  const { data } = await api.post<Invitations>(admin + "/invitations", { emails });
                  setCodes(data);
                  setText("");
                  settings.refresh();
                }, "Could not generate codes. Check the email addresses and try again.", {
                  409: "Signup changed. Refresh the page before generating codes.",
                })}>
                Generate codes{emails.length ? " (" + emails.length + ")" : ""}
              </Button>
            </div>
            <p className={note}>Codes last seven days and replace earlier codes. No email is sent.</p>
            {(fileIssue || !valid || generate.error) && <p role="alert">{fileIssue || (!valid ? "Use up to 250 valid email addresses." : generate.error)}</p>}
          </div>}
        </div>}
    {codes && <div className="space-y-3 border p-4">
      <h3 className="font-semibold">Invitation codes</h3>
      <p>Copy each code now and send it privately. Codes disappear when you leave this section.</p>
      {codes.invitations.map(invite => <div key={invite.email} className="border-t pt-3">
        <p className="break-all">{invite.email}</p>
        <span className="text-xs text-muted-foreground">Expires {new Date(invite.expires_at).toLocaleString()}</span>
        <CopyValue label={"code for " + invite.email} value={invite.token} />
      </div>)}
      {codes.skipped.length > 0 && <p className="break-all">Already registered · {codes.skipped.join(", ")}</p>}
      <Button variant="outline" onClick={() => setCodes(undefined)}>Done</Button>
    </div>}
  </section>;
}

function Statement({ account }: { account: Account }) {
  const now = new Date().toISOString().slice(0, 7);
  const [month, setMonth] = useState(now);
  const download = useAction();
  return <div className="space-y-2">
    <div className="flex flex-wrap items-end gap-3">
      <label className="grid gap-1">Usage statement (UTC)
        <Input type="month" value={month} max={now} onChange={event => setMonth(event.target.value)} />
      </label>
      <Button variant="outline" disabled={download.busy || !/^\d{4}-(0[1-9]|1[0-2])$/.test(month) || month > now}
        onClick={() => void download.run(async () => {
          const { data } = await api.get<Blob>(admin + "/distributors/" + encodeURIComponent(account.account_id) + "/statement",
            { params: { month }, responseType: "blob" });
          const url = URL.createObjectURL(data);
          const a = document.createElement("a");
          a.href = url;
          a.download = "usage-" + month + ".csv";
          a.click();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
        }, "Could not download the statement.")}>Download CSV</Button>
    </div>
    <p className={note}>Reconcile pending requests and invoice the distributor separately.</p>
    {download.error && <p role="alert">{download.error}</p>}
  </div>;
}

function RequestLimit({ account, busy, save }: {
  account: Account; busy: boolean; save: (limit: number | null) => void;
}) {
  const current = account.pending_limit;
  const [text, setText] = useState(current?.toString() ?? "");
  const valid = /^[1-9]\d{0,5}$/.test(text) && Number(text) <= 100000;
  const disabled = busy || !valid || Number(text) === current;
  return <details className="space-y-2">
    <summary className="cursor-pointer font-medium">Open request limit · {current?.toLocaleString("en-US") ?? "None"}</summary>
    <p className={note}>Counts open requests across all gateways, including unfinished videos and pending charges.
      At the limit, new requests are rejected. Existing work can finish.</p>
    <form className="flex flex-wrap items-end gap-3" onSubmit={event => {
      event.preventDefault();
      if (!disabled) save(Number(text));
    }}>
      <label className="grid gap-1">Maximum open requests
        <Input inputMode="numeric" value={text} disabled={busy} onChange={event => setText(event.target.value)}
          placeholder="1 to 100,000" aria-invalid={!!text && !valid} />
      </label>
      <Button disabled={disabled}>Save limit</Button>
      {current !== null && <Button type="button" variant="outline" disabled={busy} onClick={() => {
        if (window.confirm("Remove the open request limit for " + account.email + "?")) save(null);
      }}>Remove limit</Button>}
    </form>
    {text && !valid && <p role="alert">Enter a whole number from 1 to 100,000.</p>}
  </details>;
}

function ManageAccount({ account, models, refresh, issued }: {
  account: Account; models: string[]; refresh: (message: string) => void; issued: (key: IssuedKey) => void;
}) {
  const [amount, setAmount] = useState("");
  const [reference, setReference] = useState("");
  const [editing, setEditing] = useState(false);
  const action = useAction();
  const id = encodeURIComponent(account.account_id);
  const partner = account.kind === "distributor";
  const micros = parseAmount(amount);
  const validRef = /^[a-zA-Z0-9_.:/-]{1,128}$/.test(reference);
  if (editing) return <div className="space-y-3 border-l-2 pl-4">
    <DistributorAccess models={models} busy={action.busy}
      edit={{ email: account.email, ids: account.model_ids, cancel: () => { action.clearError(); setEditing(false); } }}
      submit={(_, model_ids) => void action.run(async () => {
        await api.put(admin + "/distributors/" + id + "/models", { model_ids });
        refresh("Model access updated for " + account.email + ".");
      }, "Could not confirm access. Refresh and check this account.", {
        422: "Check the selected models. Reload to see the latest list.",
      })}
    />
    {action.error && <p role="alert">{action.error}</p>}
  </div>;
  return <div className="space-y-4 border-l-2 pl-4">
    <div><span className="text-muted-foreground">Account ID</span><CopyValue label="account ID" value={account.account_id} /></div>
    {account.active && <>
      {partner && <div className="flex flex-wrap items-center gap-2">
        <AccessSummary ids={account.model_ids} />
        {account.model_ids !== undefined && <Button variant="outline" size="sm" disabled={action.busy}
          onClick={() => { action.clearError(); setEditing(true); }}>Edit access</Button>}
      </div>}
      {account.pending_limit !== undefined && <RequestLimit account={account} busy={action.busy}
        save={pending_limit => void action.run(async () => {
          await api.put(admin + "/accounts/" + id + "/limit", { pending_limit });
          refresh((pending_limit === null ? "Limit removed for " : "Limit updated for ") + account.email + ".");
        }, "Could not confirm the request limit. Refresh and check this account.", {
          404: "This account is inactive or unavailable. Refresh the page.",
          422: "Enter a whole number from 1 to 100,000.",
        })} />}
      <form className="space-y-2" onSubmit={event => {
        event.preventDefault();
        if (!micros || !validRef || !window.confirm("Add " + money(String(micros)) + " in credit to " + account.email + "?")) return;
        void action.run(async () => {
          const { data } = await api.post<{ credited: boolean }>(admin + "/credits", {
            account_id: account.account_id, amount_micros: micros, reference,
          });
          refresh(data.credited ? "Credit added." : "Already credited. No additional credit was applied.");
        }, "Could not confirm the credit. Retry with the same amount and reference.", {
          409: "Reference already used with different details.",
        });
      }}>
        <div className="flex flex-wrap items-end gap-3">
          <label className="grid gap-1">Amount (USD)
            <Input inputMode="decimal" value={amount} disabled={action.busy} onChange={event => setAmount(event.target.value)} />
          </label>
          <label className="grid gap-1">Unique reference
            <Input maxLength={128} placeholder="order-123" value={reference} disabled={action.busy} onChange={event => setReference(event.target.value)} />
          </label>
          <Button disabled={action.busy || !micros || !validRef}>Add credit</Button>
        </div>
        <p className={note}>No payment is processed. Fund a limited balance and reuse the same reference for retries.</p>
        {amount && !micros && <p>Enter a positive amount up to $1,000,000 with at most six decimal places.</p>}
        {reference && !validRef && <p>Use letters, numbers, periods, underscores, colons, slashes or hyphens.</p>}
      </form>
      <div className="flex flex-wrap gap-2">
        {partner && <Button variant="outline" disabled={action.busy} onClick={() => {
          if (!window.confirm("Replace the key for " + account.email + "? The old key will stop working immediately.")) return;
          void action.run(async () => {
            const { data } = await api.post<Pick<IssuedKey, "api_key" | "model_ids">>(admin + "/distributors/" + id + "/keys/rotate");
            issued({ email: account.email, account_id: account.account_id, api_key: data.api_key, model_ids: data.model_ids });
          }, "Could not confirm rotation. Check the current key prefix before retrying.");
        }}>Rotate key</Button>}
        <Button variant="outline" disabled={action.busy} onClick={() => {
          if (!window.confirm("Permanently suspend " + account.email + "? This cannot be undone. In-flight requests may still settle.")) return;
          void action.run(async () => {
            await api.post(admin + "/accounts/" + id + "/suspend");
            refresh("Account suspended.");
          }, "Could not confirm suspension. Refresh the account list.");
        }}>Suspend account</Button>
      </div>
      {action.error && <p role="alert">{action.error}</p>}
    </>}
    {partner && <Statement account={account} />}
  </div>;
}

function Directory({ kind, models = [] }: { kind: Kind; models?: string[] }) {
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState({ q: "", offset: 0 });
  const [selected, select] = useState("");
  const [message, setMessage] = useState("");
  const [key, setKey] = useState<IssuedKey>();
  const issue = useAction();
  const { offset, q } = filter;
  const directory = useRead<{ accounts: Account[]; total: number }>(
    "/directory?kind=" + kind + "&limit=" + pageSize + "&offset=" + offset + (q ? "&q=" + encodeURIComponent(q) : ""),
  );
  const data = directory.data;
  function refresh(notice: string) {
    setMessage(notice);
    select("");
    directory.refresh();
  }
  function issued(value: IssuedKey) {
    setKey(value);
    refresh("");
  }
  function page(offset: number, query = q) {
    select("");
    setMessage("");
    setFilter({ offset, q: query });
  }
  return <section className={section}>
    <h2 className={heading}>{kind === "customer" ? "Customer accounts" : "Distributor accounts"}</h2>
    {kind === "distributor" && (key ? <div className="space-y-2 border p-4">
      <h3 className="break-all font-semibold">Key for {key.email}</h3>
      <AccessSummary ids={key.model_ids} />
      <p>Save this key now. You cannot retrieve it after leaving this section. Share it privately.</p>
      <CopyValue label="distributor key" value={key.api_key} />
      <span className="text-muted-foreground">Account ID</span><CopyValue label="account ID" value={key.account_id} />
      <Button variant="outline" onClick={() => setKey(undefined)}>Done</Button>
    </div> : <div hidden={!!selected}>
      <DistributorAccess models={models} busy={issue.busy} submit={(email, model_ids) => void issue.run(async () => {
        const { data } = await api.post<IssuedKey>(admin + "/distributors", model_ids === null ? { email } : { email, model_ids });
        issued(data);
        setSearch("");
        page(0, "");
      }, "Could not confirm key creation. Check the account list before retrying.", {
        409: "Email already registered. Find the account below.",
        422: "Check the email and selected models. Reload to see the latest list.",
      })} />
      {issue.error && <p role="alert">{issue.error}</p>}
    </div>)}
    {message && <p role="status">{message}</p>}
    <form className="flex max-w-sm gap-2" onSubmit={event => {
      event.preventDefault();
      page(0, search.trim());
    }}>
      <Input aria-label="Search accounts" type="search" placeholder="Search by email" maxLength={128}
        value={search} onChange={event => setSearch(event.target.value)} />
      <Button variant="outline">Search</Button>
    </form>
    {directory.loading ? <p role="status">Loading accounts…</p> :
      !Array.isArray(data?.accounts) || !Number.isSafeInteger(data.total) ? <LoadError retry={directory.refresh} /> : <>
        <ul className="divide-y border-y">
          {data.accounts.map(account => <li key={account.account_id} className="space-y-3 py-4">
            <div className="grid grid-cols-2 items-center gap-3 [overflow-wrap:anywhere] sm:grid-cols-[2fr_1fr_1fr_auto]">
              <div className="col-span-2 min-w-0 sm:col-span-1"><p className="font-medium">{account.email}</p>
                <span className="text-xs text-muted-foreground">{account.active ? "Key " + account.key_prefix + "…" : "Suspended"}</span>
              </div>
              <div className="tabular-nums"><p className="text-xs text-muted-foreground">Available</p>{money(account.available_micros)}</div>
              <div className="tabular-nums"><p className="text-xs text-muted-foreground">Total charges</p>{money(account.total_spent_micros)}</div>
              <Button className="col-span-2 sm:col-span-1" variant="outline" disabled={!!key || issue.busy} aria-expanded={selected === account.account_id}
                onClick={() => { select(selected === account.account_id ? "" : account.account_id); setMessage(""); }}>
                {selected === account.account_id ? "Close" : "Manage"}
              </Button>
            </div>
            {!key && selected === account.account_id && <ManageAccount account={account} models={models} refresh={refresh} issued={issued} />}
          </li>)}
        </ul>
        {!data.accounts.length && <p className={note}>{q ? "No matching accounts." : "No accounts yet."}</p>}
        {(offset > 0 || data.total > pageSize) && <div className="flex items-center justify-between">
          <span>{data.total} accounts</span>
          <div className="flex gap-2">
            <Button variant="outline" disabled={!offset} onClick={() => page(offset - pageSize)}>Previous</Button>
            <Button variant="outline" disabled={offset + pageSize >= data.total} onClick={() => page(offset + pageSize)}>Next</Button>
          </div>
        </div>}
      </>}
  </section>;
}

export default function Distribution() {
  const [tab, setTab] = useState<typeof tabs[number]>("Access");
  const [days, setDays] = useState(7);
  const report = useRead<Report>("/report?days=" + days);
  const data = report.data;
  return <div className="min-w-0 space-y-5 text-sm">
    <h1 className="text-[27px] font-semibold tracking-[-.04em]">Distribution</h1>
    {report.loading ? <p role="status">Loading distribution…</p> :
      report.error === 404 ? <Installation /> :
      report.error === 403 ? <p role="alert">Sign in as the local superadmin to manage distribution.</p> :
      !data || data.days !== days || !Array.isArray(data.models) || !Array.isArray(data.channels) ?
        <LoadError retry={report.refresh} /> :
        <div>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-1">
            {tabs.map(item => <button key={item} type="button" aria-pressed={tab === item}
              className={cn("border-b-2 py-3 font-medium", item === tab ? "border-foreground" : "border-transparent text-muted-foreground hover:text-foreground")}
              onClick={() => setTab(item)}>{item}</button>)}
          </div>
          {tab === "Access" && <><Access report={data} /><Directory kind="customer" /></>}
          {tab === "Distributors" && <>
            <Directory kind="distributor" models={data.models.filter(model => model.distributor).map(model => model.id)} />
            <PartnerGuide report={data} />
          </>}
          {tab === "Traffic & charges" && <Traffic report={data} changeDays={setDays} refresh={report.refresh} />}
        </div>}
  </div>;
}
