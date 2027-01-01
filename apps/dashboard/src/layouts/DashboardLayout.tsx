import { Suspense, useEffect, useState } from "react";
import { Link, Navigate, NavLink, Outlet } from "react-router-dom";
import {
  Activity, BarChart3, BookOpen, Boxes, Building2, CircleUserRound,
  Clock, Cpu, FlaskConical, KeyRound, Layers3, LayoutGrid, LogOut, Menu, Moon,
  PanelLeft, Plug, Plus, Puzzle, Search, Shield, ShieldCheck, Sun, Users, Wallet,
  Calculator, Combine, X, type LucideIcon,
} from "lucide-react";
import { SpotlightSearch, type PageLink } from "@/components/SpotlightSearch";
import { useTheme } from "@/hooks/useTheme";
import { useAuth } from "@/context/AuthContext";
import { extensionPagePath, useExtensionPages, type ExtensionSection } from "@/hooks/useExtensionPages";
import { isExternalAuthMode } from "@/lib/authMode";
import { cn } from "@/lib/utils";
import { logout as endSession } from "@/services/authService";

type Item = PageLink & { permission?: string; localOnly?: boolean; superadminOnly?: boolean };
type Group = { title: string; label: string; section: ExtensionSection | "internal"; links: Item[] };

const groups: Group[] = [
  { title: "Workspace", label: "Primary navigation", section: "monitor", links: [
    { href: "/dashboard", label: "Overview", icon: LayoutGrid, permission: "organization:view" },
    { href: "/dashboard/compute/pools", label: "Compute pools", icon: Cpu, permission: "deployment:list", keywords: "gpu hosts servers" },
    { href: "/dashboard/deployments", label: "Deployments", icon: Layers3, permission: "deployment:list", keywords: "models recipes endpoints" },
    { href: "/dashboard/insights", label: "Usage", icon: BarChart3, permission: "deployment:list", keywords: "insights latency requests tokens ttft tpot throughput targets" },
    { href: "/dashboard/distribution", label: "Distribution", icon: Wallet, superadminOnly: true, localOnly: true, keywords: "customer portal partner router invitations revenue credits" },
  ] },
  { title: "Tools", label: "Build navigation", section: "build", links: [
    { href: "/dashboard/sandbox", label: "Sandbox", icon: FlaskConical, permission: "deployment:list", keywords: "playground test chat" },
    { href: "/dashboard/multi-model", label: "Multi-model", icon: Combine, permission: "deployment:list", keywords: "voice agent speech compare review workflows" },
    { href: "/dashboard/api-keys", label: "API keys", icon: KeyRound, permission: "api_key:list" },
  ] },
  { title: "Administration", label: "Settings navigation", section: "admin", links: [
    { href: "/dashboard/settings/organization", label: "Organization", icon: Building2, permission: "organization:view", localOnly: true },
    { href: "/dashboard/settings/users", label: "Users", icon: Users, permission: "member:list", localOnly: true, keywords: "invite members team" },
    { href: "/dashboard/settings/roles", label: "Roles", icon: Shield, permission: "role:list", localOnly: true, keywords: "permissions access" },
    { href: "/dashboard/settings/audit-logs", label: "Audit log", icon: Clock, permission: "audit_log:list" },
  ] },
  { title: "Internal", label: "Internal navigation", section: "internal", links: [
    { href: "/dashboard/capacity", label: "Capacity planner", icon: Calculator, permission: "deployment:list", keywords: "gpu tuning servers size forecast users" },
    { href: "/dashboard/settings/providers", label: "Integrations", icon: Plug, permission: "organization:update", keywords: "providers configure cloud" },
    { href: "/dashboard/models", label: "Model cache", icon: Boxes, permission: "model:list", superadminOnly: true, keywords: "models storage downloads" },
    { href: "/dashboard/status", label: "System status", icon: Activity, permission: "organization:view" },
  ] },
];

const extensionIcons: Record<string, LucideIcon> = {
  puzzle: Puzzle, chart: BarChart3, activity: Activity, wallet: Wallet, shield: ShieldCheck,
};
const guide = { href: "/dashboard/guide", label: "Setup guide", icon: BookOpen };
const account = { href: "/dashboard/settings/security", label: "Security", icon: CircleUserRound, keywords: "password 2fa account" };

export default function DashboardLayout() {
  const { logout, user, organizations, isLoading, hasPermission, isSuperadmin } = useAuth();
  const { setTheme } = useTheme();
  const { pages } = useExtensionPages();
  const [menu, setMenu] = useState(false);
  const [search, setSearch] = useState(false);
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem("sidebarCollapsed") === "true");
  const external = isExternalAuthMode();

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key === "k") {
        event.preventDefault();
        setSearch(open => !open);
        setMenu(false);
      } else if (event.key === "Escape") setMenu(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  if (!isLoading && user && !user.totp_enabled && !external) {
    return <Navigate to="/auth/setup-2fa" replace />;
  }

  const org = organizations?.find(o => o.id === user?.org_id);
  const role = external
    ? (hasPermission("organization:update") ? "Administrator" : "Member")
    : (org?.role ?? user?.roles?.[0] ?? "member").replace(/^admin$/, "Administrator").replace(/[_-]/g, " ");
  const sections = groups.map(group => ({
    ...group,
    links: [
      ...group.links.filter(link =>
        (!link.localOnly || !external) &&
        (!link.superadminOnly || isSuperadmin) &&
        (!link.permission || hasPermission(link.permission))),
      ...pages.filter(p => p.section === group.section)
        .map(p => ({ href: extensionPagePath(p), label: p.title, icon: extensionIcons[p.icon] ?? Puzzle })),
    ],
  }));
  const searchItems = [...sections.flatMap(section => section.links), guide, account];
  if (hasPermission("deployment:create")) {
    searchItems.push(
      { href: "/dashboard/deployments/new", label: "New deployment", icon: Plus },
      { href: "/dashboard/compute/pools/new", label: "New compute pool", icon: Plus },
    );
  }

  const compact = collapsed && !menu;
  const toggle = () => {
    localStorage.setItem("sidebarCollapsed", String(!collapsed));
    setCollapsed(!collapsed);
  };
  const closeMenu = () => setMenu(false);

  return (
    <div className="min-h-dvh bg-background text-foreground">
      {menu && <button className="fixed inset-0 z-40 bg-black/30 lg:hidden" onClick={closeMenu} aria-label="Close navigation menu" />}
      <aside id="console-sidebar" aria-label="Console" className={cn(
        "fixed inset-y-0 left-0 z-50 flex w-60 flex-col border-r bg-sidebar lg:translate-x-0",
        !menu && "invisible -translate-x-full lg:visible", compact && "lg:w-16",
      )}>
        <div className={cn("flex h-14 shrink-0 items-center justify-between px-5", compact && "px-4")}>
          <Link to="/dashboard" onClick={closeMenu} aria-label="InferiaLLM" className="flex items-center gap-2.5">
            <img
              src={compact ? "/logo.svg#mark" : "/logo.svg"}
              alt=""
              className={cn("mix-blend-multiply dark:mix-blend-screen dark:invert", compact ? "size-8" : "h-auto w-36")}
            />
          </Link>
          <button className="console-icon lg:hidden" aria-label="Close sidebar" onClick={closeMenu}><X size={18}/></button>
        </div>
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-3 py-2 [@media(min-height:900px)]:gap-5 [@media(min-height:900px)]:py-4">
          {sections.map(section => section.links.length > 0 && (
            <nav key={section.section} aria-label={section.label} className={cn(
              "shrink-0 space-y-0.5", section.section === "internal" && "mt-auto border-t pt-3",
            )}>
              {!compact && <p className="mb-1 px-3 text-xs font-medium text-muted-foreground">{section.title}</p>}
              {section.links.map(({ href, label, icon: Icon }) => (
                <NavLink key={href} to={href} end={href === "/dashboard"} onClick={closeMenu}
                  title={compact ? label : undefined} aria-label={label}
                  className={({ isActive }) => cn(
                    "flex h-10 lg:h-8 [@media(min-height:900px)_and_(min-width:1024px)]:h-9 items-center gap-3 px-3 text-[14px] tracking-[-.01em] transition-colors",
                    isActive ? "bg-primary font-medium text-primary-foreground" : "text-secondary-foreground hover:bg-accent/60",
                    compact && "justify-center px-0",
                  )}>
                  <Icon size={16} strokeWidth={1.7} className="shrink-0"/>
                  {!compact && <span className="truncate">{label}</span>}
                </NavLink>
              ))}
            </nav>
          ))}
        </div>
        <div className={cn("flex shrink-0 items-center gap-2 border-t px-4 py-3", compact && "flex-col px-2")}>
          <Link to={account.href} aria-label="Account security" title="Account security" onClick={closeMenu}
            className="flex min-w-0 flex-1 items-center gap-2.5 hover:text-muted-foreground">
            <span className="grid size-8 shrink-0 place-items-center border bg-background text-xs font-semibold">
              {user?.email?.charAt(0).toUpperCase()}
            </span>
            {!compact && <div className="min-w-0 text-[13px]">
              <p className="truncate font-medium">{user?.email}</p>
              <p className="truncate text-xs capitalize text-muted-foreground">{role}</p>
            </div>}
          </Link>
          <button aria-label="Sign out" title="Sign out" className="console-icon" onClick={() => { logout(); void endSession(); }}><LogOut size={16}/></button>
        </div>
      </aside>

      <div className={cn("min-w-0", compact ? "lg:ml-16" : "lg:ml-60")}>
        <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b bg-background px-3 sm:px-6">
          <button className="console-icon lg:hidden" aria-label="Open navigation menu" aria-controls="console-sidebar" aria-expanded={menu} onClick={() => setMenu(true)}><Menu size={18}/></button>
          <button className="console-icon hidden lg:inline-flex" aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} onClick={toggle}><PanelLeft size={17}/></button>
          <span className="hidden h-4 border-l sm:block" />
          <span className="min-w-0 flex-1 truncate text-sm font-medium">{org?.name || "Workspace"}</span>
          <button className="console-button h-8 w-8 border-transparent px-0 text-muted-foreground sm:w-48 sm:justify-start sm:border-border sm:px-2.5"
            onClick={() => setSearch(true)} aria-label="Open search">
            <Search size={15}/><span className="hidden sm:inline">Search</span>
            <kbd className="ml-auto hidden text-xs sm:inline">{/Mac/.test(navigator.platform) ? "⌘" : "Ctrl+"}K</kbd>
          </button>
          <Link className="flex items-center gap-2 text-sm text-muted-foreground hover:text-foreground" to={guide.href} aria-label={guide.label}>
            <BookOpen size={16}/><span className="hidden md:block">Guide</span>
          </Link>
          <button aria-label="Toggle theme" className="console-icon" onClick={() => setTheme(document.documentElement.classList.contains("dark") ? "light" : "dark")}>
            <Sun size={17} className="hidden dark:block"/><Moon size={17} className="dark:hidden"/>
          </button>
        </header>
        <main className="mx-auto w-full max-w-[1500px] px-4 py-6 sm:px-7 lg:px-9 lg:py-8">
          <Suspense fallback={<p role="status" className="text-sm text-muted-foreground">Loading…</p>}><Outlet /></Suspense>
        </main>
      </div>
      {search && <SpotlightSearch items={searchItems} onClose={() => setSearch(false)} />}
    </div>
  );
}
