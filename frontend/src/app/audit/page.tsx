"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api-client";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

interface AuditEventItem {
  event_id: string;
  operation_id: string;
  approval_id?: string | null;
  actor_id: string;
  operation_type: string;
  target_table: string;
  normalized_sql: string;
  plan_hash: string;
  status: string;
  affected_rows: number;
  transaction_outcome: string;
  created_at: string;
}

export default function AuditLogsPage() {
  const [statusFilter, setStatusFilter] = useState("");
  const query = statusFilter ? `?status=${encodeURIComponent(statusFilter)}` : "";

  const { data, isLoading } = useQuery({
    queryKey: ["audit-logs", statusFilter],
    queryFn: () => apiFetch<{ items: AuditEventItem[]; total: number }>(`/audit${query}`),
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-2xl font-bold tracking-tight">Mutation Audit Logs</h2>
          <p className="text-sm text-[var(--text-secondary)]">
            Tamper-evident, parameter-redacted audit trail for all HITL mutation lifecycle events.
          </p>
        </div>

        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded-md border border-[var(--border)] bg-[var(--surface)] px-3 py-1.5 text-xs"
        >
          <option value="">All Lifecycle States</option>
          <option value="PENDING_APPROVAL">PENDING_APPROVAL</option>
          <option value="EXECUTED">EXECUTED</option>
          <option value="REJECTED">REJECTED</option>
          <option value="GUARD_REJECTED">GUARD_REJECTED</option>
          <option value="POLICY_BLOCKED">POLICY_BLOCKED</option>
        </select>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Audit Events ({data?.total ?? 0})</CardTitle>
        </CardHeader>
        <CardContent>
          {isLoading ? (
            <p className="text-xs text-[var(--text-muted)]">Loading audit trail...</p>
          ) : !data?.items?.length ? (
            <p className="py-8 text-center text-xs text-[var(--text-muted)]">No audit events recorded yet.</p>
          ) : (
            <div className="overflow-x-auto rounded-lg border border-[var(--border)]">
              <table className="w-full text-left text-xs">
                <thead className="bg-[var(--surface-elevated)] text-[var(--text-secondary)]">
                  <tr className="border-b border-[var(--border)]">
                    <th className="px-3 py-2.5">Status</th>
                    <th className="px-3 py-2.5">Actor</th>
                    <th className="px-3 py-2.5">Operation / Table</th>
                    <th className="px-3 py-2.5">Outcome</th>
                    <th className="px-3 py-2.5">Plan Hash</th>
                    <th className="px-3 py-2.5">Timestamp</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border)]">
                  {data.items.map((ev) => (
                    <tr key={ev.event_id} className="hover:bg-[var(--surface-elevated)]/50">
                      <td className="px-3 py-2.5">
                        <Badge
                          variant={
                            ev.status === "EXECUTED"
                              ? "success"
                              : ev.status.includes("REJECT") || ev.status.includes("BLOCK")
                                ? "destructive"
                                : "warning"
                          }
                        >
                          {ev.status}
                        </Badge>
                      </td>
                      <td className="px-3 py-2.5 font-mono">{ev.actor_id || "—"}</td>
                      <td className="px-3 py-2.5 font-mono">
                        {ev.operation_type || "—"} · {ev.target_table || "—"}
                      </td>
                      <td className="px-3 py-2.5 text-[var(--text-secondary)]">{ev.transaction_outcome}</td>
                      <td className="px-3 py-2.5 font-mono text-[var(--text-muted)]">
                        {ev.plan_hash ? `${ev.plan_hash.slice(0, 14)}...` : "—"}
                      </td>
                      <td className="px-3 py-2.5 text-[var(--text-muted)]">
                        {new Date(ev.created_at).toLocaleString()}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
