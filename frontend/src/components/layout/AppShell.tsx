"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTheme } from "next-themes";
import { useQuery } from "@tanstack/react-query";
import {
  ChevronLeft,
  ChevronRight,
  Database,
  FileCode2,
  History,
  LayoutDashboard,
  Menu,
  Moon,
  Search,
  Settings,
  ShieldCheck,
  Sun,
  Terminal,
  Workflow,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { apiFetch } from "@/lib/api-client";
import { cn } from "@/lib/utils";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import type { HealthResponse } from "@/types/api";
import { Button } from "@/components/ui/button";
import { CommandPalette } from "@/components/layout/CommandPalette";

const NAV_ITEMS = [
  { label: "Overview", href: "/", icon: LayoutDashboard },
  { label: "SQL Workspace", href: "/sql", icon: Database },
  { label: "ETL Workspace", href: "/etl", icon: Workflow },
  { label: "Database Explorer", href: "/schema", icon: FileCode2 },
  { label: "Execution History", href: "/history", icon: History },
  { label: "Audit Logs", href: "/audit", icon: ShieldCheck },
  { label: "Settings", href: "/settings", icon: Settings },
];

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const { resolvedTheme, setTheme } = useTheme();
  const { sidebarCollapsed, toggleSidebar, actorId } = useWorkspaceStore();
  const [mobileOpen, setMobileOpen] = useState(false);

  const { data: health } = useQuery({
    queryKey: ["health"],
    queryFn: () => apiFetch<HealthResponse>("/health"),
    refetchInterval: 30_000,
  });

  const pgStatus = health?.components.find((c) => c.name === "postgresql")?.status;
  const pageTitle = NAV_ITEMS.find((i) => i.href === pathname)?.label || "SQL-AGENT";

  const sidebarContent = (
    <div className="flex h-full flex-col justify-between bg-[var(--sidebar)] border-r border-[var(--border)]">
      <div>
        <div className="flex h-14 items-center justify-between border-b border-[var(--border)] px-3.5">
          <Link href="/" className="flex items-center gap-2.5 overflow-hidden">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[var(--primary)] text-white shadow-sm">
              <Terminal className="h-4 w-4" />
            </div>
            {!sidebarCollapsed && (
              <div className="flex flex-col">
                <span className="text-sm font-bold tracking-tight text-[var(--text-main)]">SQL-AGENT</span>
                <span className="text-[10px] font-medium text-[var(--accent)]">AI Data Intelligence</span>
              </div>
            )}
          </Link>
          <Button
            variant="ghost"
            size="icon"
            onClick={toggleSidebar}
            className="hidden lg:inline-flex h-7 w-7"
            title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            {sidebarCollapsed ? <ChevronRight className="h-4 w-4" /> : <ChevronLeft className="h-4 w-4" />}
          </Button>
        </div>

        <nav className="space-y-1 p-2.5">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = pathname === item.href;
            return (
              <Link
                key={item.href}
                href={item.href}
                onClick={() => setMobileOpen(false)}
                title={sidebarCollapsed ? item.label : undefined}
                className={cn(
                  "flex items-center gap-3 rounded-md px-3 py-2 text-[13px] font-medium transition-colors",
                  active
                    ? "bg-[var(--primary)]/15 text-[var(--primary)] border border-[var(--primary)]/25"
                    : "text-[var(--text-secondary)] hover:bg-[var(--surface-elevated)] hover:text-[var(--text-main)] border border-transparent"
                )}
              >
                <Icon className="h-4 w-4 shrink-0" />
                {!sidebarCollapsed && <span className="truncate">{item.label}</span>}
              </Link>
            );
          })}
        </nav>
      </div>

      <div className="space-y-2 border-t border-[var(--border)] p-3 text-xs">
        <div className="flex items-center justify-between gap-2 rounded-md bg-[var(--surface)] px-2.5 py-2 border border-[var(--border)]">
          <div className="flex items-center gap-2 min-w-0">
            <span
              className={cn(
                "h-2 w-2 shrink-0 rounded-full",
                pgStatus === "healthy" ? "bg-[var(--success)]" : pgStatus === "degraded" ? "bg-[var(--warning)]" : "bg-[var(--error)]"
              )}
            />
            {!sidebarCollapsed && (
              <span className="truncate text-[var(--text-secondary)]">
                PG: {pgStatus || "checking..."}
              </span>
            )}
          </div>
          {!sidebarCollapsed && (
            <span className="font-mono text-[10px] text-[var(--text-muted)]">
              {health?.auth_mode === "demo" ? "DEMO" : "JWT"}
            </span>
          )}
        </div>
        {!sidebarCollapsed && (
          <div className="flex items-center justify-between px-1 text-[11px] text-[var(--text-muted)]">
            <span className="truncate">Operator: {actorId}</span>
          </div>
        )}
      </div>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-[var(--bg)] text-[var(--text-main)]">
      <CommandPalette />

      {/* Desktop Sidebar */}
      <aside className={cn("hidden lg:block shrink-0 transition-all duration-200", sidebarCollapsed ? "w-16" : "w-[248px]")}>
        <div className="sticky top-0 h-screen">{sidebarContent}</div>
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="fixed inset-0 bg-black/60" onClick={() => setMobileOpen(false)} />
          <div className="fixed inset-y-0 left-0 w-64 z-50">{sidebarContent}</div>
        </div>
      )}

      {/* Main Content Area */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b border-[var(--border)] bg-[var(--bg)]/85 px-4 backdrop-blur-md lg:px-6">
          <div className="flex items-center gap-3">
            <Button variant="ghost" size="icon" className="lg:hidden" onClick={() => setMobileOpen(true)}>
              <Menu className="h-5 w-5" />
            </Button>
            <div className="flex items-center gap-2 text-sm">
              <span className="text-[var(--text-muted)] hidden sm:inline">SQL-AGENT</span>
              <span className="text-[var(--text-muted)] hidden sm:inline">/</span>
              <h1 className="font-semibold text-[var(--text-main)]">{pageTitle}</h1>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", ctrlKey: true }))}
              className="hidden sm:flex items-center gap-2 rounded-md border border-[var(--border)] bg-[var(--surface)] px-3 py-1.5 text-xs text-[var(--text-secondary)] hover:text-[var(--text-main)] cursor-pointer"
            >
              <Search className="h-3.5 w-3.5" />
              <span>Quick Jump</span>
              <kbd className="rounded border border-[var(--border)] px-1 font-mono text-[10px]">Ctrl+K</kbd>
            </button>

            <Button
              variant="ghost"
              size="icon"
              onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}
              title="Toggle theme"
            >
              <Sun className="h-4 w-4 hidden dark:block" />
              <Moon className="h-4 w-4 block dark:hidden" />
            </Button>
          </div>
        </header>

        <main className="flex-1 p-4 lg:p-6">
          <div className="mx-auto max-w-7xl">{children}</div>
        </main>
      </div>
    </div>
  );
}
