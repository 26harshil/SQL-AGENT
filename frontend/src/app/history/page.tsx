"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api-client";
import type { ExecutionHistoryItem } from "@/types/api";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

export default function ExecutionHistoryPage() {
  const [opFilter, setOpFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");

  const queryParams = new URLSearchParams();
  if (opFilter) queryParams.set("operation_type", opFilter);
  if (statusFilter) queryParams.set("status", statusFilter);

  const { data, isLoading } = useQuery({
    queryKey: ["execution-history", opFilter, statusFilter],
    queryFn: () =>
      apiFetch<{ items: ExecutionHistoryItem[]; total: number }>(`/history?${queryParams.toString()}`),
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-2xl font-bold tracking-tight">Execution History</h2>
          <p className="text-sm text-[var(--text-secondary)]">
            Unified log of SQL queries, controlled database mutations, and ETL pipeline jobs.
          </p>
        </div>

        <div className="flex gap-2 text-xs">
          <select
            value={opFilter}
            onChange={(e) => setOpFilter(e.target.value)}
            className="rounded-md border border-[var(--border)] bg-[var(--surface)] px-3 py-1.5"
          >
            <option value="">All Operations</option>
            <option value="SELECT">SELECT</option>
            <option value="INSERT">INSERT</option>
            <option value="UPDATE">UPDATE</option>
            <option value="DELETE">DELETE</option>
            <option value="EXTRACT">EXTRACT</option>
            <option value="TRANSFORM">TRANSFORM</option>
          </select>

          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="rounded-md border border-[var(--border)] bg-[var(--surface)] px-3 py-1.5"
          >
            <option value="">All Statuses</option>
            <option value="SUCCESS">SUCCESS</option>
            <option value="REJECTED">REJECTED</option>
            <option value="CANCELLED">CANCELLED</option>
            <option value="FAILED">FAILED</option>
          </select>
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Recorded Runs ({data?.total ?? 0})</CardTitle>
        </CardHeader>
        <CardContent>
          {isLoading ? (
            <p className="text-xs text-[var(--text-muted)]">Loading execution history...</p>
          ) : !data?.items?.length ? (
            <p className="py-8 text-center text-xs text-[var(--text-muted)]">No matching executions found.</p>
          ) : (
            <div className="overflow-x-auto rounded-lg border border-[var(--border)]">
              <table className="w-full text-left text-xs">
                <thead className="bg-[var(--surface-elevated)] text-[var(--text-secondary)]">
                  <tr className="border-b border-[var(--border)]">
                    <th className="px-3 py-2.5">Operation</th>
                    <th className="px-3 py-2.5">Request</th>
                    <th className="px-3 py-2.5">Target</th>
                    <th className="px-3 py-2.5">Status</th>
                    <th className="px-3 py-2.5">Rows</th>
                    <th className="px-3 py-2.5">Duration</th>
                    <th className="px-3 py-2.5">Timestamp</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border)]">
                  {data.items.map((item) => (
                    <tr key={item.execution_id} className="hover:bg-[var(--surface-elevated)]/50">
                      <td className="px-3 py-2.5">
                        <Badge variant="outline">{item.operation_type}</Badge>
                      </td>
                      <td className="max-w-xs truncate px-3 py-2.5 font-medium">{item.user_request}</td>
                      <td className="px-3 py-2.5 font-mono text-[var(--text-secondary)]">
                        {item.target_name || "—"}
                      </td>
                      <td className="px-3 py-2.5">
                        <Badge
                          variant={
                            item.status === "SUCCESS"
                              ? "success"
                              : item.status === "REJECTED" || item.status === "FAILED"
                                ? "destructive"
                                : "warning"
                          }
                        >
                          {item.status}
                        </Badge>
                      </td>
                      <td className="px-3 py-2.5 font-mono">{item.affected_rows}</td>
                      <td className="px-3 py-2.5 font-mono">{Math.round(item.duration_ms)} ms</td>
                      <td className="px-3 py-2.5 text-[var(--text-muted)]">
                        {new Date(item.created_at).toLocaleString()}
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
