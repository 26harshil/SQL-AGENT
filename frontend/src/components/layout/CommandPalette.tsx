"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Command } from "cmdk";
import {
  Activity,
  Database,
  FileCode2,
  History,
  LayoutDashboard,
  Search,
  Settings,
  ShieldCheck,
  Workflow,
} from "lucide-react";

const NAV_COMMANDS = [
  { label: "Overview Dashboard", href: "/", icon: LayoutDashboard, shortcut: "G O" },
  { label: "SQL Workspace", href: "/sql", icon: Database, shortcut: "G S" },
  { label: "ETL Workspace", href: "/etl", icon: Workflow, shortcut: "G E" },
  { label: "Database Explorer", href: "/schema", icon: FileCode2, shortcut: "G D" },
  { label: "Execution History", href: "/history", icon: History, shortcut: "G H" },
  { label: "Audit Logs", href: "/audit", icon: ShieldCheck, shortcut: "G A" },
  { label: "Settings", href: "/settings", icon: Settings, shortcut: "G ," },
];

export function CommandPalette() {
  const [open, setOpen] = useState(false);
  const router = useRouter();

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/60 pt-[18vh] backdrop-blur-xs"
      onClick={() => setOpen(false)}
    >
      <div
        className="w-full max-w-lg overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--surface-elevated)] shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <Command className="w-full">
          <div className="flex items-center border-b border-[var(--border)] px-3">
            <Search className="mr-2 h-4 w-4 text-[var(--text-muted)]" />
            <Command.Input
              autoFocus
              placeholder="Jump to workspace, schema, or audit logs..."
              className="h-11 w-full bg-transparent text-sm text-[var(--text-main)] placeholder:text-[var(--text-muted)] focus:outline-none"
            />
          </div>
          <Command.List className="max-h-72 overflow-y-auto p-2">
            <Command.Empty className="py-6 text-center text-xs text-[var(--text-secondary)]">
              No matching command found.
            </Command.Empty>
            <Command.Group heading="Navigation" className="px-2 py-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
              {NAV_COMMANDS.map((item) => {
                const Icon = item.icon;
                return (
                  <Command.Item
                    key={item.href}
                    value={item.label}
                    onSelect={() => {
                      router.push(item.href);
                      setOpen(false);
                    }}
                    className="mt-1 flex cursor-pointer items-center justify-between rounded-md px-2.5 py-2 text-sm text-[var(--text-main)] aria-selected:bg-[var(--primary)]/15 aria-selected:text-[var(--primary)]"
                  >
                    <span className="flex items-center gap-2.5">
                      <Icon className="h-4 w-4" />
                      {item.label}
                    </span>
                    <kbd className="rounded border border-[var(--border)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--text-muted)]">
                      {item.shortcut}
                    </kbd>
                  </Command.Item>
                );
              })}
            </Command.Group>
          </Command.List>
          <div className="flex items-center justify-between border-t border-[var(--border)] px-3 py-2 text-[11px] text-[var(--text-muted)]">
            <span className="flex items-center gap-1.5">
              <Activity className="h-3 w-3 text-[var(--accent)]" />
              SQL-AGENT Command Palette
            </span>
            <span>ESC to close</span>
          </div>
        </Command>
      </div>
    </div>
  );
}
