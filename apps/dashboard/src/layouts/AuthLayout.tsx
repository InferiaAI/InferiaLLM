import { Outlet } from "react-router-dom";
import { Moon, Sun } from "lucide-react";
import { useTheme } from "@/hooks/useTheme";

export default function AuthLayout() {
  const { setTheme } = useTheme();

  return (
    <div className="flex min-h-dvh flex-col bg-background text-foreground">
      <header className="flex h-16 shrink-0 items-center gap-3 px-5 sm:h-20 sm:px-10">
        <img src="/logo.svg" alt="InferiaLLM" width="148" height="38" className="h-auto w-32 shrink-0 mix-blend-multiply sm:w-40 dark:mix-blend-screen dark:invert" />
        <span className="border-l border-border pl-3 text-xs text-muted-foreground sm:text-sm">
          Operator console
        </span>
        <button
          type="button"
          onClick={() => setTheme(document.documentElement.classList.contains("dark") ? "light" : "dark")}
          className="console-icon ml-auto size-10"
          aria-label="Toggle theme"
        >
          <Moon className="size-4 dark:hidden" aria-hidden />
          <Sun className="hidden size-4 dark:block" aria-hidden />
        </button>
      </header>
      <main className="flex flex-1 items-center justify-center px-6 pb-16 pt-8 sm:pb-28">
        <div className="w-full min-w-0 max-w-sm space-y-7">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
