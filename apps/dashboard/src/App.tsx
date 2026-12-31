import { lazy } from "react";
import {
  createBrowserRouter,
  RouterProvider,
  Navigate,
  Outlet,
} from "react-router-dom";
import { LoadingScreen } from "@/components/ui/LoadingScreen";
import DashboardLayout from "@/layouts/DashboardLayout";
import AuthLayout from "@/layouts/AuthLayout";
import Login from "@/pages/Login";
import Register from "@/pages/Register";
import AcceptInvite from "@/pages/AcceptInvite";
import Setup2FA from "@/pages/Auth/Setup2FA";
import Overview from "@/pages/Overview";
import NotFound from "@/pages/NotFound";

import { useAuth } from "@/context/AuthContext";
import { AuthProvider } from "@/context/AuthProvider";
import { ThemeProvider } from "@/components/theme-provider";
import { Toaster } from "sonner";
import { PermissionGuard } from "@/components/PermissionGuard";
import { ExternalIdentityGuard } from "@/components/ExternalIdentityGuard";
import { useTokenFragmentConsumer } from "@/hooks/useTokenFragmentConsumer";

// Download editors and provider integrations only when their route is opened.
const Insights = lazy(() => import("@/pages/Insights"));
const Distribution = lazy(() => import("@/pages/Distribution"));
const Capacity = lazy(() => import("@/pages/Compute/Capacity"));
const Guide = lazy(() => import("@/pages/Guide"));
const Deployments = lazy(() => import("@/pages/Deployments"));
const NewDeployment = lazy(() => import("@/pages/NewDeployment"));
const DeploymentDetail = lazy(() => import("@/pages/DeploymentDetail"));
const ApiKeys = lazy(() => import("@/pages/ApiKeys"));
const Roles = lazy(() => import("@/pages/Settings/Roles"));
const Users = lazy(() => import("@/pages/Settings/Users"));
const Organization = lazy(() => import("@/pages/Settings/Organization"));
const AuditLogs = lazy(() => import("@/pages/Settings/AuditLogs"));
const Security = lazy(() => import("@/pages/Settings/Security"));
const ProviderCategories = lazy(() => import("@/pages/Settings/Providers/ProviderCategories"));
const ProviderList = lazy(() => import("@/pages/Settings/Providers/ProviderList"));
const ProviderConfigPage = lazy(() => import("@/pages/Settings/Providers/ProviderConfig"));
const Status = lazy(() => import("@/pages/Status"));
const Sandbox = lazy(() => import("@/pages/Sandbox"));
const MultiModel = lazy(() => import("@/pages/MultiModel"));
const Models = lazy(() => import("@/pages/Models"));
const Pools = lazy(() => import("@/pages/Compute/Pools"));
const PoolDetail = lazy(() => import("@/pages/Compute/PoolDetail"));
const NewPool = lazy(() => import("@/pages/Compute/NewPool"));
const ExtensionPage = lazy(() => import("@/pages/ExtensionPage"));

function DistributionRoute() {
  const { isSuperadmin } = useAuth();
  return isSuperadmin ? <ExternalIdentityGuard><Distribution /></ExternalIdentityGuard> : <Navigate to="/dashboard" replace />;
}

function RequireAuth() {
  const { isAuthenticated, isLoading } = useAuth();
  if (isLoading) return <LoadingScreen message="Initializing application..." />;
  if (!isAuthenticated) return <Navigate to="/auth/login" replace />;
  return <Outlet />;
}

const router = createBrowserRouter([
  {
    path: "/",
    element: <Navigate to="/dashboard" replace />,
  },
  {
    path: "/auth",
    element: <AuthLayout />,
    children: [
      {
        path: "login",
        element: <Login />,
      },
      {
        path: "register",
        element: <Register />,
      },
      {
        path: "accept-invite",
        element: <AcceptInvite />,
      },
      {
        path: "setup-2fa",
        element: <Setup2FA />,
      },
    ],
  },
  {
    path: "/dashboard",
    element: <RequireAuth />,
    children: [
      {
        element: <DashboardLayout />,
        children: [
          { path: "guide", element: <Guide /> },
          { path: "distribution", element: <DistributionRoute /> },
          {
            element: <PermissionGuard permission="organization:view" />,
            children: [
              {
                index: true,
                element: <Overview />,
              },
            ],
          },
          {
            element: <PermissionGuard permission="deployment:list" />,
            children: [
              {
                path: "capacity",
                element: <Capacity />,
              },
              {
                path: "insights",
                element: <Insights />,
              },
            ]
          },
          {
            element: <PermissionGuard permission="deployment:list" />,
            children: [
              {
                path: "sandbox",
                element: <Sandbox />,
              },
              {
                path: "multi-model",
                element: <MultiModel />,
              },
              {
                path: "workflows",
                element: <Navigate to="/dashboard/multi-model" replace />,
              },
              {
                path: "deployments",
                element: <Deployments />,
              },
              {
                path: "deployments/:id",
                element: <DeploymentDetail />,
              },
              // Pool-first routes (canonical)
              {
                path: "compute/pools",
                element: <Pools />,
              },
              {
                path: "compute/pools/:id/*",
                element: <PoolDetail />,
              },
              // Legacy node routes — redirect to pools
              {
                path: "compute/nodes",
                element: <Navigate to="/dashboard/compute/pools" replace />,
              },
              {
                path: "compute/nodes/:id",
                element: <Navigate to="/dashboard/compute/pools" replace />,
              },
            ]
          },
          {
            element: <PermissionGuard permission="deployment:create" />,
            children: [
              {
                path: "deployments/new",
                element: <NewDeployment />,
              },
              {
                path: "compute/new",
                element: <NewDeployment />,
              },
              {
                path: "compute/pools/new",
                element: <NewPool />,
              },
              // Legacy redirect
              {
                path: "compute/nodes/new",
                element: <Navigate to="/dashboard/compute/pools/new" replace />,
              },
            ]
          },
          {
            element: <PermissionGuard permission="model:list" />,
            children: [
              { path: "models", element: <Models /> },
              { path: "models/new", element: <Navigate to="/dashboard/models" replace /> },
            ],
          },
          {
            element: <PermissionGuard permission="api_key:list" />,
            children: [
              {
                path: "api-keys",
                element: <ApiKeys />,
              },
            ]
          },
          {
            path: "settings/roles",
            element: <PermissionGuard permission="role:list" />,
            children: [{ index: true, element: <ExternalIdentityGuard><Roles /></ExternalIdentityGuard> }]
          },
          {
            path: "settings/users",
            element: <PermissionGuard permission="member:list" />,
            children: [{ index: true, element: <ExternalIdentityGuard><Users /></ExternalIdentityGuard> }]
          },
          {
            path: "settings/organization",
            element: <PermissionGuard permission="organization:view" />,
            children: [{ index: true, element: <ExternalIdentityGuard><Organization /></ExternalIdentityGuard> }]
          },
          {
            path: "settings/audit-logs",
            element: <PermissionGuard permission="audit_log:list" />,
            children: [{ index: true, element: <AuditLogs /> }]
          },
          {
            path: "settings/providers",
            element: <PermissionGuard permission="organization:update" />,
            children: [
              { index: true, element: <ProviderCategories /> },
              { path: ":category", element: <ProviderList /> },
              { path: ":category/:providerId", element: <ProviderConfigPage /> },
            ]
          },
          {
            path: "settings/security",
            element: <Security />,
          },
          {
            path: "compute",
            element: <Navigate to="pools" replace />,
          },
          {
            path: "settings",
            element: <Navigate to="organization" replace />,
          },
          {
            path: "status",
            element: <PermissionGuard permission="organization:view" />,
            children: [{ index: true, element: <Status /> }]
          },
          {
            // Pages from installed extensions. The listing only offers pages the
            // user may open, and the gateway checks again when serving the script.
            path: "ext/:plugin/:page",
            element: <ExtensionPage />,
          },
        ],
      },
    ],
  },
  {
    path: "*",
    element: <NotFound />,
  },
]);

function App() {
  // Consume `#access_token=<jwt>` left by the gateway's /auth/callback redirect
  // before AuthProvider's passive effect reads the in-memory token.
  useTokenFragmentConsumer();

  return (
    <AuthProvider>
      <ThemeProvider defaultTheme="light" storageKey="vite-ui-theme">
        <Toaster position="top-center" toastOptions={{ style: { borderRadius: 0, background: "hsl(var(--card))", color: "hsl(var(--foreground))", borderColor: "hsl(var(--border))" } }} />
        <RouterProvider router={router} />
      </ThemeProvider>
    </AuthProvider>
  );
}

export default App;
