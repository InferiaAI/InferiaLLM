import { type ReactNode } from "react";
import { ArrowRight } from "lucide-react";
import { Link } from "react-router-dom";
import { useAuth } from "@/context/AuthContext";
import { isExternalAuthMode } from "@/lib/authMode";

function Action({ to, title, children }: { to: string; title: string; children: ReactNode }) {
  return (
    <Link to={to} className="group flex gap-4 py-4">
      <div className="flex-1">
        <h3 className="text-sm font-medium group-hover:underline">{title}</h3>
        <p className="mt-1 text-sm leading-6 text-muted-foreground">{children}</p>
      </div>
      <ArrowRight size={16} className="mt-1 shrink-0" aria-hidden="true" />
    </Link>
  );
}

export default function Guide() {
  const { hasPermission, isSuperadmin } = useAuth();
  const external = isExternalAuthMode();
  const create = hasPermission("deployment:create");
  const monitor = hasPermission("deployment:list");
  return (
    <div className="mx-auto max-w-3xl space-y-8">
      <header>
        <h1 className="text-[27px] font-semibold tracking-tight">Setup guide</h1>
        <p className="mt-2 text-sm leading-6 text-muted-foreground">
          Applications call the gateway. It checks each key, sends the request to a model and records usage.
          You can close this console. Keep the platform and model servers running.
        </p>
      </header>
      {create && <section>
        <h2 className="border-b pb-2 text-lg font-semibold">Connect compute</h2>
        <div className="divide-y">
          <Action to="/dashboard/compute/pools/new" title="Use your own GPU servers">
            Create a pool and set the GPU limit per model copy. The pool starts empty.
            Open Workers → Add worker. Use fresh setup files on each server, then check the connection and GPU count.
          </Action>
          <Action to="/dashboard/compute/pools" title="Use a cluster">
            Ask your operator to configure the cluster connection and GPU limits.
            Check the pool before deploying. A scaling recipe can add model copies.
            Your cluster manages the number of servers.
          </Action>
          <Action to="/dashboard/deployments/new?source=endpoint" title="Connect an existing model instead">
            Enter the model ID and a stable address the gateway can reach after you sign out.
            The server owner handles GPUs and scaling. You can skip pool setup and recipe deployment.
          </Action>
        </div>
      </section>}
      {(create || monitor) && <section>
        <h2 className="border-b pb-2 text-lg font-semibold">Deploy and verify</h2>
        <div className="divide-y">
          {create && <Action to="/dashboard/deployments/new" title="Deploy a recipe">
            Choose a pool and an approved recipe. Check the model version and GPUs per copy.
            Name the deployment and wait for it to start.
          </Action>}
          {monitor && <>
            <Action to="/dashboard/sandbox" title="Test in Sandbox">
              Choose the deployment and send a typical request. For chat, check that the reply starts and finishes.
            </Action>
            <Action to="/dashboard/insights" title="Check service targets">
              Filter Usage by model. At peak load, check how many requests succeed, how quickly replies start and how fast tokens arrive.
              Compare these results with the targets you agreed with customers.
            </Action>
            <Action to="/dashboard/capacity" title="Plan capacity">
              Measure the requests one model copy handles while meeting your targets.
              Use that rate to estimate demand and reserve servers for failures.
            </Action>
          </>}
        </div>
      </section>}
      <section>
        <h2 className="border-b pb-2 text-lg font-semibold">Choose who gets access</h2>
        <p className="py-4 text-sm leading-6 text-muted-foreground">
          Keep this console private. {external ? "Your organization manages team access through its sign-in service." :
            hasPermission("member:list") ? <>Review <Link className="underline" to="/dashboard/settings/users">team members</Link> and grant only the permissions they need.</>
              : "Ask your administrator for team access."}
        </p>
        <div className="divide-y">
          {hasPermission("api_key:create") && hasPermission("api_key:list") &&
            <Action to="/dashboard/api-keys" title="Internal applications">
              Create a separate API key for each application. Store it in a secret manager and use the gateway address from the deployment.
            </Action>}
          {isSuperadmin && !external && <Action to="/dashboard/distribution" title="Customers and distributors">
            In Distribution, check which models are available. Under Access, choose invitation only for a specific group or anyone for public signup.
            Share the customer portal on its own HTTPS address. Under Distributors, issue and fund a separate key per partner, then test it before applying for a listing.
          </Action>}
        </div>
      </section>
      {hasPermission("organization:update") && <section className="space-y-2 text-sm leading-6 text-muted-foreground">
        <h2 className="text-base font-semibold text-foreground">Before launch</h2>
        <p>Test a server failure and a database restore. Verify alerts reach the person on call. Measure errors and timeouts from the client too.</p>
        {hasPermission("organization:view") && <Link className="inline-flex items-center gap-2 font-medium text-foreground hover:underline" to="/dashboard/status">Check system status <ArrowRight size={14}/></Link>}
      </section>}
    </div>
  );
}
