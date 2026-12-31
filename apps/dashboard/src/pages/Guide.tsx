import { ArrowRight } from "lucide-react";
import { Link } from "react-router-dom";
import { useAuth } from "@/context/AuthContext";
import { isExternalAuthMode } from "@/lib/authMode";

const steps = [
  { title: "Connect compute", permission: "deployment:create", href: "/dashboard/compute/pools/new",
    body: "Create a pool for your servers. Open the pool and add a worker on each host. For an existing service, choose a connection enabled by your operator." },
  { title: "Deploy a model", permission: "deployment:create", href: "/dashboard/deployments/new",
    body: "Choose a pool and an approved recipe. Review its settings, name the deployment and wait for Running." },
  { title: "Try a request", permission: "deployment:list", href: "/dashboard/sandbox",
    body: "Choose the deployment in Sandbox and send a short message. Check the response before sharing access." },
  { title: "Combine models", permission: "deployment:list", href: "/dashboard/multi-model",
    body: "Compare two responses, ask a second model to review a draft, or connect speech and chat for a voice agent." },
  { title: "Create an API key", permission: "api_key:create", href: "/dashboard/api-keys",
    body: "Create a separate key for each application. Limit it to the deployment it needs and store the key in a secret manager." },
  { title: "Check performance", permission: "deployment:list", href: "/dashboard/insights",
    body: "Open Usage to check request counts, errors and response times. Test with typical prompts and peak traffic before raising limits." },
  { title: "Estimate capacity", permission: "deployment:list", href: "/dashboard/capacity",
    body: "Use the measured request rate for one model copy. Reserve hosts for failures and check how many users you can serve at peak." },
];

export default function Guide() {
  const { hasPermission, isSuperadmin } = useAuth();
  const visible = steps.filter(item => hasPermission(item.permission) &&
    (item.href !== "/dashboard/api-keys" || hasPermission("api_key:list")));
  const external = isExternalAuthMode();
  return (
    <div className="mx-auto max-w-3xl space-y-7">
      <h1 className="text-[27px] font-semibold">Setup guide</h1>
      {visible.length > 0 && <ol className="divide-y border-y">
        {visible.map(({ title, body, href }, i) => (
          <li key={href}>
            <Link to={href} className="group flex items-start gap-4 py-5">
              <span className="grid size-7 shrink-0 place-items-center border bg-sidebar text-xs font-medium">{i + 1}</span>
              <div className="flex-1">
                <h2 className="font-semibold group-hover:underline">{title}</h2>
                <p className="mt-1 text-sm leading-6 text-muted-foreground">{body}</p>
              </div>
              <ArrowRight size={16} className="mt-1.5 shrink-0"/>
            </Link>
          </li>
        ))}
      </ol>}
      <section className="space-y-2 text-sm leading-6 text-muted-foreground">
        <h2 className="text-base font-semibold text-foreground">Team access</h2>
        {external ? <p>Your organization manages access through its sign-in service.</p> :
          hasPermission("member:list") ? <p>Review <Link className="underline" to="/dashboard/settings/users">users</Link> and grant only the access each person needs.</p>
            : <p>Ask an administrator for any access you need.</p>}
        <p>Keep this console private. Give customers a separate address for signup and API keys.</p>
        {isSuperadmin && !external && <p>In <Link className="underline" to="/dashboard/distribution">Distribution</Link>, choose who can sign up, issue a distributor key or review charges. Leave the portal off for a private installation.</p>}
      </section>
      {hasPermission("organization:update") && <section className="space-y-2 text-sm leading-6 text-muted-foreground">
        <h2 className="text-base font-semibold text-foreground">Before launch</h2>
        <p>Confirm the capacity of each pool, test a server failure and rehearse a database restore. Agree on response times, availability and who handles alerts.</p>
        {hasPermission("organization:view") && <Link className="inline-flex items-center gap-2 font-medium text-foreground hover:underline" to="/dashboard/status">Check system status <ArrowRight size={14}/></Link>}
      </section>}
    </div>
  );
}
