"use client";

import { useState } from "react";
import * as Tabs from "@radix-ui/react-tabs";
import {
  BarChart3,
  CheckCircle2,
  Download,
  FileJson,
  Loader2,
  Play,
  ShieldCheck,
  ShieldX,
  Sparkles,
  Table as TableIcon,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { toast } from "sonner";
import { API_BASE_URL } from "@/lib/api-client";
import { exportToCSV, exportToJSON } from "@/lib/utils";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import type { SQLQueryResponse } from "@/types/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { CodeBlock } from "@/components/shared/CodeBlock";
import { DataTable } from "@/components/shared/DataTable";

const EXAMPLE_QUESTIONS = [
  "Show the top 10 users by total spending.",
  "Find all rides completed in the last 7 days.",
  "Show the total revenue grouped by payment method.",
  "Find drivers with an average rating above 4.5.",
];

const NODE_LABELS: Record<string, string> = {
  curate_ques: "Understanding request",
  prompt_query_context: "Inspecting database schema",
  generate_sql: "Generating SQL",
  deterministic_sql_guard: "Validating AST security",
  is_safe_sql: "Running LLM safety judge",
  execute_sql: "Executing read-only query",
  represent_final_answer: "Synthesizing answer",
  canceled_sql: "Blocked by safety guardrails",
};

const CHART_COLORS = ["#6366f1", "#22d3ee", "#22c55e", "#f59e0b", "#ec4899", "#8b5cf6"];

export function SelectWorkspace() {
  const [question, setQuestion] = useState("");
  const [isRunning, setIsRunning] = useState(false);
  const [steps, setSteps] = useState<string[]>([]);
  const [result, setResult] = useState<SQLQueryResponse | null>(null);
  const [viewMode, setViewMode] = useState<"table" | "chart">("table");
  const { actorId } = useWorkspaceStore();

  const handleRun = async () => {
    if (!question.trim()) {
      toast.warning("Enter a natural-language question first.");
      return;
    }
    setIsRunning(true);
    setSteps([]);
    setResult(null);

    try {
      const response = await fetch(`${API_BASE_URL}/sql/query/stream`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Actor-Id": actorId || "studio-operator",
        },
        credentials: "include",
        body: JSON.stringify({ question, page: 1, page_size: 100 }),
      });

      if (!response.ok || !response.body) {
        throw new Error(`Query failed (${response.status})`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const chunks = buffer.split("\n\n");
        buffer = chunks.pop() || "";

        for (const chunk of chunks) {
          const eventMatch = chunk.match(/^event:\s*(.+)$/m);
          const dataMatch = chunk.match(/^data:\s*(.+)$/m);
          if (!eventMatch || !dataMatch) continue;
          const evType = eventMatch[1].trim();
          const payload = JSON.parse(dataMatch[1]);

          if (evType === "step" && payload.node) {
            setSteps((prev) => [...prev, NODE_LABELS[payload.node] || payload.node]);
          } else if (evType === "result") {
            setResult(payload as SQLQueryResponse);
            if (payload.execution_status === "REJECTED") {
              toast.error("Query blocked by security guardrails.");
            } else {
              toast.success(`Returned ${payload.total_rows} record(s).`);
            }
          } else if (evType === "error") {
            throw new Error(payload.message || "Streaming error");
          }
        }
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to run SQL query");
    } finally {
      setIsRunning(false);
    }
  };

  const renderChart = () => {
    if (!result?.chart_hint?.recommended || !result.chart_hint.x_key || !result.chart_hint.y_keys.length) {
      return null;
    }
    const { chart_type, x_key, y_keys } = result.chart_hint;

    return (
      <div className="h-80 w-full rounded-lg border border-[var(--border)] bg-[var(--sidebar)] p-4">
        <ResponsiveContainer width="100%" height="100%">
          {chart_type === "line" ? (
            <LineChart data={result.rows}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
              <XAxis dataKey={x_key} stroke="var(--text-muted)" fontSize={11} />
              <YAxis stroke="var(--text-muted)" fontSize={11} />
              <Tooltip contentStyle={{ backgroundColor: "var(--surface-elevated)", borderColor: "var(--border)" }} />
              {y_keys.map((y, idx) => (
                <Line key={y} type="monotone" dataKey={y} stroke={CHART_COLORS[idx % CHART_COLORS.length]} strokeWidth={2} />
              ))}
            </LineChart>
          ) : chart_type === "pie" ? (
            <PieChart>
              <Tooltip contentStyle={{ backgroundColor: "var(--surface-elevated)", borderColor: "var(--border)" }} />
              <Pie data={result.rows} dataKey={y_keys[0]} nameKey={x_key} cx="50%" cy="50%" outerRadius={110} label>
                {result.rows.map((_entry, idx) => (
                  <Cell key={idx} fill={CHART_COLORS[idx % CHART_COLORS.length]} />
                ))}
              </Pie>
            </PieChart>
          ) : (
            <BarChart data={result.rows}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
              <XAxis dataKey={x_key} stroke="var(--text-muted)" fontSize={11} />
              <YAxis stroke="var(--text-muted)" fontSize={11} />
              <Tooltip contentStyle={{ backgroundColor: "var(--surface-elevated)", borderColor: "var(--border)" }} />
              {y_keys.map((y, idx) => (
                <Bar key={y} dataKey={y} fill={CHART_COLORS[idx % CHART_COLORS.length]} radius={[4, 4, 0, 0]} />
              ))}
            </BarChart>
          )}
        </ResponsiveContainer>
      </div>
    );
  };

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-[var(--accent)]" />
            <span>Natural-Language SQL Analytics (Read-Only)</span>
          </CardTitle>
          <CardDescription>
            Ask analytical questions in plain English. Queries are AST-validated by SQLGuard and executed in read-only mode.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap gap-2">
            {EXAMPLE_QUESTIONS.map((ex) => (
              <button
                key={ex}
                type="button"
                onClick={() => setQuestion(ex)}
                className="rounded-full border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-1 text-xs text-[var(--text-secondary)] hover:border-[var(--primary)] hover:text-[var(--text-main)] transition-colors cursor-pointer"
              >
                {ex}
              </button>
            ))}
          </div>

          <textarea
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            rows={3}
            placeholder="e.g. Show the top 10 users by total spending..."
            className="w-full rounded-lg border border-[var(--border)] bg-[var(--sidebar)] p-3 text-sm text-[var(--text-main)] placeholder:text-[var(--text-muted)] focus:outline-none focus:ring-2 focus:ring-[var(--primary)]"
          />

          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              {isRunning && (
                <span className="flex items-center gap-1.5 text-[var(--accent)]">
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  {steps[steps.length - 1] || "Starting SQL Analyst..."}
                </span>
              )}
              {!isRunning && steps.length > 0 && (
                <span className="text-[var(--text-muted)]">Completed {steps.length} pipeline stages</span>
              )}
            </div>

            <Button onClick={handleRun} disabled={isRunning}>
              {isRunning ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
              <span>{isRunning ? "Running..." : "Execute Query"}</span>
            </Button>
          </div>
        </CardContent>
      </Card>

      {result && (
        <Card>
          <CardHeader className="flex flex-col gap-3 border-b border-[var(--border)] sm:flex-row sm:items-center sm:justify-between">
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <CardTitle>Query Results</CardTitle>
                <Badge variant={result.execution_status === "SUCCESS" ? "success" : "destructive"}>
                  {result.execution_status}
                </Badge>
                {result.execution_status === "SUCCESS" && (
                  <span className="text-xs text-[var(--text-muted)]">
                    {result.total_rows} rows · {result.execution_time_ms} ms
                  </span>
                )}
              </div>
              {result.explanation && (
                <p className="text-xs text-[var(--text-secondary)]">{result.explanation}</p>
              )}
            </div>

            {result.execution_status === "SUCCESS" && (
              <div className="flex flex-wrap items-center gap-2">
                {result.chart_hint.recommended && (
                  <div className="flex rounded-md border border-[var(--border)] p-0.5">
                    <Button
                      size="sm"
                      variant={viewMode === "table" ? "secondary" : "ghost"}
                      onClick={() => setViewMode("table")}
                      className="h-7 px-2.5 text-xs"
                    >
                      <TableIcon className="h-3.5 w-3.5" />
                      Table
                    </Button>
                    <Button
                      size="sm"
                      variant={viewMode === "chart" ? "secondary" : "ghost"}
                      onClick={() => setViewMode("chart")}
                      className="h-7 px-2.5 text-xs"
                    >
                      <BarChart3 className="h-3.5 w-3.5" />
                      Chart
                    </Button>
                  </div>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => exportToCSV("sql_results.csv", result.columns, result.rows)}
                >
                  <Download className="h-3.5 w-3.5" />
                  CSV
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => exportToJSON("sql_results.json", result.rows)}
                >
                  <FileJson className="h-3.5 w-3.5" />
                  JSON
                </Button>
              </div>
            )}
          </CardHeader>

          <CardContent className="pt-4">
            <Tabs.Root defaultValue="results">
              <Tabs.List className="mb-4 flex flex-wrap gap-2 border-b border-[var(--border)] pb-2 text-xs">
                {[
                  { id: "results", label: "Results" },
                  { id: "sql", label: "Generated SQL" },
                  { id: "details", label: "Execution Details" },
                  { id: "security", label: "Security Audit" },
                ].map((t) => (
                  <Tabs.Trigger
                    key={t.id}
                    value={t.id}
                    className="rounded-md px-3 py-1.5 font-medium text-[var(--text-secondary)] data-[state=active]:bg-[var(--primary)]/15 data-[state=active]:text-[var(--primary)] cursor-pointer"
                  >
                    {t.label}
                  </Tabs.Trigger>
                ))}
              </Tabs.List>

              <Tabs.Content value="results">
                {result.execution_status !== "SUCCESS" ? (
                  <div className="rounded-lg border border-[var(--error)]/40 bg-[var(--error)]/10 p-4 text-sm text-[var(--error)]">
                    {result.error || "Query execution was rejected."}
                  </div>
                ) : viewMode === "chart" ? (
                  renderChart()
                ) : (
                  <DataTable columns={result.columns} rows={result.rows} pageSize={15} />
                )}
              </Tabs.Content>

              <Tabs.Content value="sql">
                <CodeBlock
                  code={result.normalized_sql || result.generated_sql}
                  language="sql"
                  title="PostgreSQL Normalized Query"
                />
              </Tabs.Content>

              <Tabs.Content value="details" className="space-y-3 text-xs">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <div className="rounded-md border border-[var(--border)] p-3">
                    <p className="text-[var(--text-muted)]">Original Question</p>
                    <p className="mt-1 font-medium">{result.question}</p>
                  </div>
                  <div className="rounded-md border border-[var(--border)] p-3">
                    <p className="text-[var(--text-muted)]">Curated Intent</p>
                    <p className="mt-1 font-medium">{result.curated_question || "—"}</p>
                  </div>
                  <div className="rounded-md border border-[var(--border)] p-3">
                    <p className="text-[var(--text-muted)]">Returned Records / Timing</p>
                    <p className="mt-1 font-mono font-medium">
                      {result.total_rows} rows ({result.execution_time_ms} ms)
                    </p>
                  </div>
                </div>
              </Tabs.Content>

              <Tabs.Content value="security" className="grid grid-cols-1 gap-4 sm:grid-cols-2 text-xs">
                <div className="rounded-lg border border-[var(--border)] p-4 space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold">1. Deterministic AST Guard (sqlglot)</span>
                    <Badge variant={result.sql_guard_passed ? "success" : "destructive"}>
                      {result.sql_guard_passed ? (
                        <CheckCircle2 className="h-3 w-3" />
                      ) : (
                        <ShieldX className="h-3 w-3" />
                      )}
                      {result.sql_guard_passed ? "PASSED" : "REJECTED"}
                    </Badge>
                  </div>
                  <p className="text-[var(--text-secondary)]">{result.sql_guard_reason}</p>
                </div>

                <div className="rounded-lg border border-[var(--border)] p-4 space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold">2. LLM Safety Judge</span>
                    <Badge variant={result.llm_is_safe === "Yes" ? "success" : "destructive"}>
                      <ShieldCheck className="h-3 w-3" />
                      {result.llm_is_safe === "Yes" ? "APPROVED" : "FLAGGED"}
                    </Badge>
                  </div>
                  <p className="text-[var(--text-secondary)]">{result.llm_comments || "No comments."}</p>
                </div>
              </Tabs.Content>
            </Tabs.Root>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
