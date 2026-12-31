import path from "path";
import { configDefaults, defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "./src"),
    },
  },
  test: {
    environment: "jsdom",
    environmentOptions: {
      jsdom: {
        url: "http://localhost/",
      },
    },
    globals: true,
    setupFiles: ["./src/setupTests.ts"],
    exclude: [...configDefaults.exclude, "playwright/**"],
    css: false,
    coverage: {
      provider: "v8",
      include: [
        "src/lib/api.ts",
        "src/lib/authMode.ts",
        "src/services/authService.ts",
        "src/lib/tokenStore.ts",
        "src/App.tsx",
        "src/pages/Login.tsx",
        "src/lib/sandboxChatStore.ts",
        "src/lib/parseThinking.ts",
        "src/hooks/useSandboxChat.ts",
        "src/components/sandbox/MarkdownMessage.tsx",
        "src/components/sandbox/CodeBlock.tsx",
        "src/components/sandbox/ThinkingBlock.tsx",
        "src/components/sandbox/markdownUtils.ts",
        "src/components/sandbox/ChatInterface.tsx",
        "src/components/nodes/metricsUtils.ts",
        "src/components/nodes/NodeMetrics.tsx",
        "src/components/nodes/NodeShell.tsx",
        "src/components/nodes/NodeLogs.tsx",
        "src/components/deployment/TerminalLogs.tsx",
        "src/components/deployment/DeploymentOverview.tsx",
        "src/pages/newDeploymentSpec.ts",
      ],
      exclude: ["src/main.tsx", "src/setupTests.ts", "**/*.test.{ts,tsx}", "**/__tests__/**"],
      reporter: ["text", "html"],
    },
  },
});
