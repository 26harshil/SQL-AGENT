"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  ArrowUpRight,
  CheckCircle2,
  Clock,
  Database,
  ShieldAlert,
  Workflow,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { apiFetch } from "@/lib/api-client";
import type { DashboardSummaryResponse, HealthResponse } from "@/types/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export default function OverviewPage() {
  const { data: summary, isLoading } = useQuery({
    queryKey: ["dashboard-summary"],
    queryFn: () => apiFetch<DashboardSummaryResponse>("/dashboard/summary"),
    refetchInterval: 20_000,
  });

  const { data: health } = useQuery({
    queryKey: ["health"],
    queryFn: () => apiFetch<HealthResponse>("/health"),
  });

  const kpis = [
    {
      label: "Total SQL Executions",
      value: summary?.total_sql_executions ?? 0,
      icon: Database,
      accent: "text-[var(--primary)]",
    },
    {
      label: "Successful Queries",
      value: summary?.successful_queries ?? 0,
      icon: CheckCircle2,
      accent: "text-[var(--success)]",
    },
    {
      label: "Pending Approvals",
      value: summary?.pending_approvals_count ?? 0,
      icon: ShieldAlert,
      accent: "text-[var(--warning)]",
    },
    {
      label: "ETL Jobs Completed",
      value: summary?.etl_jobs_completed ?? 0,
      icon: Workflow,
      accent: "text-[var(--accent)]",
    },
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-2xl font-bold tracking-tight">Platform Overview</h2>
          <p className="text-sm text-[var(--text-secondary)]">
            Live telemetry across SQL analytics, HITL database mutations, and Docker-sandboxed ETL pipelines.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button asChild size="sm">
            <Link href="/sql">
              Open SQL Workspace
              <ArrowUpRight className="h-4 w-4" />
            </Link>
          </Button>
          <Button asChild variant="outline" size="sm">
            <Link href="/etl">ETL Studio</Link>
          </Button>
        </div>
      </div>

      {/* KPI Cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {kpis.map((kpi) => {
          const Icon = kpi.icon;
          return (
            <Card key={kpi.label}>
              <CardHeader className="flex flex-row items-center justify-between pb-2">
                <CardDescription>{kpi.label}</CardDescription>
                <Icon className={`h-4 w-4 ${kpi.accent}`} />
              </CardHeader>
              <CardContent>
                <div className="text-2xl font-bold tabular-nums">
                  {isLoading ? <span className="inline-block h-7 w-12 animate-pulse rounded bg-[var(--surface-elevated)]" /> : kpi.value}
                </div>
              </CardContent>
            </Card>
          );
        })}
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        {/* Activity Chart */}
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>SQL vs. ETL Activity (Last 7 Days)</CardTitle>
            <CardDescription>Recorded executions from the governance store</CardDescription>
          </CardHeader>
          <CardContent className="h-64">
            {summary?.activity_series?.length ? (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={summary.activity_series}>
                  <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                  <XAxis dataKey="date" stroke="var(--text-muted)" fontSize={11} />
                  <YAxis stroke="var(--text-muted)" fontSize={11} allowDecimals={false} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: "var(--surface-elevated)",
                      borderColor: "var(--border)",
                      borderRadius: "8px",
                      fontSize: "12px",
                    }}
                  />
                  <Bar dataKey="sql" name="SQL & Mutations" fill="#6366f1" radius={[4, 4, 0, 0]} />
                  <Bar dataKey="etl" name="ETL Jobs" fill="#22d3ee" radius={[4, 4, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            ) : (
              <div className="flex h-full flex-col items-center justify-center text-center text-sm text-[var(--text-secondary)]">
                <Activity className="mb-2 h-6 w-6 text-[var(--text-muted)]" />
                <p>No execution activity recorded yet.</p>
                <p className="text-xs text-[var(--text-muted)]">Run a SQL query or ETL job to see live metrics.</p>
              </div>
            )}
          </CardContent>
        </Card>

        {/* System Health */}
        <Card>
          <CardHeader>
            <CardTitle>Infrastructure Health</CardTitle>
            <CardDescription>Database roles, governance store &amp; sandbox</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {(health?.components || []).map((comp) => (
              <div
                key={comp.name}
                className="flex items-center justify-between rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2.5"
              >
                <div>
                  <p className="text-xs font-medium capitalize">{comp.name.replace("_", " ")}</p>
                  <p className="text-[11px] text-[var(--text-muted)]">{comp.detail}</p>
                </div>
                <Badge
                  variant={
                    comp.status === "healthy" ? "success" : comp.status === "degraded" ? "warning" : "destructive"
                  }
                >
                  {comp.status}
                </Badge>
              </div>
            ))}
          </CardContent>
        </Card>
      </div>

      {/* Pending Approvals & Recent Executions */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <div>
              <CardTitle>Pending HITL Approvals</CardTitle>
              <CardDescription>Mutations awaiting explicit operator confirmation</CardDescription>
            </div>
            <Badge variant={summary?.pending_approvals_count ? "warning" : "outline"}>
              {summary?.pending_approvals_count ?? 0} pending
            </Badge>
          </CardHeader>
          <CardContent>
            {summary?.pending_approvals?.length ? (
              <div className="space-y-2.5">
                {summary.pending_approvals.map((app) => (
                  <div
                    key={app.approval_id}
                    className="flex items-center justify-between rounded-md border border-[var(--border)] p-3"
                  >
                    <div className="space-y-0.5">
                      <div className="flex items-center gap-2">
                        <Badge variant={app.operation_type === "DELETE" ? "destructive" : "warning"}>
                          {app.operation_type}
                        </Badge>
                        <span className="font-mono text-xs font-medium">{app.target_table}</span>
                        <Badge variant="outline">{app.risk_level}</Badge>
                      </div>
                      <p className="text-[11px] text-[var(--text-muted)]">
                        Requested by {app.requested_by}
                      </p>
                    </div>
                    <Button asChild size="sm" variant="outline">
                      <Link href={`/sql?op=${app.operation_id}`}>Review</Link>
                    </Button>
                  </div>
                ))}
              </div>
            ) : (
              <div className="flex h-32 items-center justify-center text-xs text-[var(--text-muted)]">
                No pending approvals in queue.
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between">
            <div>
              <CardTitle>Recent Executions</CardTitle>
              <CardDescription>Latest SQL, mutation, and ETL runs</CardDescription>
            </div>
            <Button asChild variant="ghost" size="sm">
              <Link href="/history">View all</Link>
            </Button>
          </CardHeader>
          <CardContent>
            {summary?.recent_executions?.length ? (
              <div className="space-y-2">
                {summary.recent_executions.slice(0, 5).map((item) => (
                  <div
                    key={item.execution_id}
                    className="flex items-center justify-between rounded-md border border-[var(--border)] px-3 py-2 text-xs"
                  >
                    <div className="min-w-0 pr-3">
                      <div className="flex items-center gap-2">
                        <Badge variant="outline">{item.operation_type}</Badge>
                        <span className="truncate font-medium">{item.user_request}</span>
                      </div>
                      <p className="mt-0.5 flex items-center gap-1 text-[11px] text-[var(--text-muted)]">
                        <Clock className="h-3 w-3" />
                        {new Date(item.created_at).toLocaleString()}
                      </p>
                    </div>
                    <Badge
                      variant={
                        item.status === "SUCCESS" ? "success" : item.status === "REJECTED" ? "destructive" : "warning"
                      }
                    >
                      {item.status}
                    </Badge>
                  </div>
                ))}
              </div>
            ) : (
              <div className="flex h-32 items-center justify-center text-xs text-[var(--text-muted)]">
                No recent executions recorded yet.
              </div>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
