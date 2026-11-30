"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { Database, Edit3, PlusCircle, Trash2 } from "lucide-react";
import { cn } from "@/lib/utils";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import type { OperationType } from "@/types/api";
import { SelectWorkspace } from "@/components/sql/SelectWorkspace";
import { MutationWorkspace } from "@/components/sql/MutationWorkspace";

const OPERATIONS: {
  id: OperationType;
  label: string;
  desc: string;
  icon: typeof Database;
  accentClass: string;
}[] = [
  {
    id: "SELECT",
    label: "SELECT",
    desc: "Natural-language analytics",
    icon: Database,
    accentClass: "border-[var(--primary)] bg-[var(--primary)]/10 text-[var(--primary)]",
  },
  {
    id: "INSERT",
    label: "INSERT",
    desc: "Schema-driven creation",
    icon: PlusCircle,
    accentClass: "border-[var(--success)] bg-[var(--success)]/10 text-[var(--success)]",
  },
  {
    id: "UPDATE",
    label: "UPDATE",
    desc: "Dynamic field editing",
    icon: Edit3,
    accentClass: "border-[var(--warning)] bg-[var(--warning)]/10 text-[var(--warning)]",
  },
  {
    id: "DELETE",
    label: "DELETE",
    desc: "Impact-checked removal",
    icon: Trash2,
    accentClass: "border-[var(--error)] bg-[var(--error)]/10 text-[var(--error)]",
  },
];

function SQLWorkspaceContent() {
  const { activeOperation, setActiveOperation } = useWorkspaceStore();
  const searchParams = useSearchParams();
  const recoveryOpId = searchParams.get("op");

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-2xl font-bold tracking-tight">SQL Operations Workspace</h2>
        <p className="text-sm text-[var(--text-secondary)]">
          Choose an operation mode. Read-only analytics run immediately; mutations require schema validation and HITL approval.
        </p>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {OPERATIONS.map((op) => {
          const Icon = op.icon;
          const isActive = activeOperation === op.id;
          return (
            <button
              key={op.id}
              type="button"
              onClick={() => setActiveOperation(op.id)}
              className={cn(
                "flex items-start gap-3 rounded-lg border p-3.5 text-left transition-all cursor-pointer",
                isActive
                  ? op.accentClass
                  : "border-[var(--border)] bg-[var(--surface)] text-[var(--text-secondary)] hover:bg-[var(--surface-elevated)] hover:text-[var(--text-main)]"
              )}
            >
              <Icon className="mt-0.5 h-4 w-4 shrink-0" />
              <div>
                <div className="font-mono text-xs font-bold">{op.label}</div>
                <div className="text-[11px] opacity-80">{op.desc}</div>
              </div>
            </button>
          );
        })}
      </div>

      {activeOperation === "SELECT" ? (
        <SelectWorkspace />
      ) : (
        <MutationWorkspace
          key={activeOperation}
          operationType={activeOperation}
          recoveryOperationId={recoveryOpId}
        />
      )}
    </div>
  );
}

export default function SQLPage() {
  return (
    <Suspense fallback={<div className="text-sm text-[var(--text-secondary)]">Loading SQL Workspace...</div>}>
      <SQLWorkspaceContent />
    </Suspense>
  );
}
