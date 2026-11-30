"use client";

import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import * as Tabs from "@radix-ui/react-tabs";
import { Download, Loader2, Play, ShieldCheck, ShieldX, Terminal, Workflow } from "lucide-react";
import { toast } from "sonner";
import { API_BASE_URL, apiFetch } from "@/lib/api-client";
import type {
  DatasetInfo,
  DatasetPreviewResponse,
  ETLJobCreatedResponse,
  ETLJobStatusResponse,
} from "@/types/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { CodeBlock } from "@/components/shared/CodeBlock";
import { DataTable } from "@/components/shared/DataTable";

export default function ETLWorkspacePage() {
  const queryClient = useQueryClient();

  // Extraction State
  const [url, setUrl] = useState("https://pokeapi.co/api/v2/pokemon");
  const [method, setMethod] = useState<"GET" | "POST">("GET");
  const [extFilename, setExtFilename] = useState("pokemon_extract");
  const [extFormat, setExtFormat] = useState<"csv" | "json" | "parquet">("csv");
  const [extractJobId, setExtractJobId] = useState<string | null>(null);

  // Transformation State
  const [selectedDatasetId, setSelectedDatasetId] = useState("");
  const [transformPrompt, setTransformPrompt] = useState("");
  const [trFilename, setTrFilename] = useState("transformed_output");
  const [trFormat, setTrFormat] = useState<"csv" | "json" | "parquet">("csv");
  const [transformJobId, setTransformJobId] = useState<string | null>(null);

  const { data: datasets = [] } = useQuery({
    queryKey: ["etl-datasets"],
    queryFn: () => apiFetch<DatasetInfo[]>("/etl/datasets"),
  });

  useEffect(() => {
    if (!selectedDatasetId && datasets.length > 0) {
      setSelectedDatasetId(datasets[0].dataset_id);
    }
  }, [datasets, selectedDatasetId]);

  const { data: inputPreview } = useQuery({
    queryKey: ["etl-preview", selectedDatasetId],
    queryFn: () => apiFetch<DatasetPreviewResponse>(`/etl/datasets/${selectedDatasetId}/preview?limit=25`),
    enabled: Boolean(selectedDatasetId),
  });

  const { data: extractJob } = useQuery({
    queryKey: ["etl-job", extractJobId],
    queryFn: () => apiFetch<ETLJobStatusResponse>(`/etl/jobs/${extractJobId}/status`),
    enabled: Boolean(extractJobId),
    refetchInterval: (query) =>
      query.state.data && ["COMPLETED", "FAILED"].includes(query.state.data.status) ? false : 1000,
  });

  const { data: transformJob } = useQuery({
    queryKey: ["etl-job", transformJobId],
    queryFn: () => apiFetch<ETLJobStatusResponse>(`/etl/jobs/${transformJobId}/status`),
    enabled: Boolean(transformJobId),
    refetchInterval: (query) =>
      query.state.data && ["COMPLETED", "FAILED"].includes(query.state.data.status) ? false : 1000,
  });

  const { data: extractPreview } = useQuery({
    queryKey: ["etl-preview", extractJob?.output_dataset_id],
    queryFn: () => apiFetch<DatasetPreviewResponse>(`/etl/datasets/${extractJob?.output_dataset_id}/preview?limit=25`),
    enabled: Boolean(extractJob?.output_dataset_id),
  });

  const { data: transformPreview } = useQuery({
    queryKey: ["etl-preview", transformJob?.output_dataset_id],
    queryFn: () => apiFetch<DatasetPreviewResponse>(`/etl/datasets/${transformJob?.output_dataset_id}/preview?limit=25`),
    enabled: Boolean(transformJob?.output_dataset_id),
  });

  useEffect(() => {
    if (extractJob?.status === "COMPLETED" || transformJob?.status === "COMPLETED") {
      queryClient.invalidateQueries({ queryKey: ["etl-datasets"] });
    }
  }, [extractJob?.status, transformJob?.status, queryClient]);

  const handleExtract = async () => {
    try {
      const res = await apiFetch<ETLJobCreatedResponse>("/etl/extract", {
        method: "POST",
        body: JSON.stringify({
          url,
          method,
          params: {},
          output_filename: extFilename,
          output_format: extFormat,
        }),
      });
      setExtractJobId(res.job_id);
      toast.info("Extraction job queued.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to start extraction");
    }
  };

  const handleTransform = async () => {
    if (!selectedDatasetId || !transformPrompt.trim()) {
      toast.warning("Select an input dataset and enter a transformation prompt.");
      return;
    }
    try {
      const res = await apiFetch<ETLJobCreatedResponse>("/etl/transform", {
        method: "POST",
        body: JSON.stringify({
          dataset_id: selectedDatasetId,
          prompt: transformPrompt,
          output_filename: trFilename,
          output_format: trFormat,
        }),
      });
      setTransformJobId(res.job_id);
      toast.info("Transformation job queued in Docker sandbox.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to start transformation");
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-2xl font-bold tracking-tight">ETL Operations Studio</h2>
        <p className="text-sm text-[var(--text-secondary)]">
          Extract REST API payloads into normalized datasets and transform them inside a network-isolated Docker sandbox.
        </p>
      </div>

      <Tabs.Root defaultValue="extract" className="space-y-6">
        <Tabs.List className="flex gap-2 border-b border-[var(--border)] pb-2 text-sm">
          <Tabs.Trigger
            value="extract"
            className="rounded-md px-4 py-2 font-medium text-[var(--text-secondary)] data-[state=active]:bg-[var(--primary)]/15 data-[state=active]:text-[var(--primary)] cursor-pointer"
          >
            1. Data Extraction
          </Tabs.Trigger>
          <Tabs.Trigger
            value="transform"
            className="rounded-md px-4 py-2 font-medium text-[var(--text-secondary)] data-[state=active]:bg-[var(--primary)]/15 data-[state=active]:text-[var(--primary)] cursor-pointer"
          >
            2. Sandboxed Transformation
          </Tabs.Trigger>
        </Tabs.List>

        {/* EXTRACTION TAB */}
        <Tabs.Content value="extract" className="space-y-6">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <Workflow className="h-4 w-4 text-[var(--accent)]" />
                <span>REST API Ingestion</span>
              </CardTitle>
              <CardDescription>
                Public HTTP/HTTPS endpoints only. SSRF and arbitrary filesystem paths are blocked on the backend.
              </CardDescription>
            </CardHeader>
            <CardContent className="grid grid-cols-1 gap-4 sm:grid-cols-12">
              <div className="sm:col-span-2">
                <label className="mb-1 block text-xs text-[var(--text-secondary)]">Method</label>
                <select
                  value={method}
                  onChange={(e) => setMethod(e.target.value as "GET" | "POST")}
                  className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm"
                >
                  <option value="GET">GET</option>
                  <option value="POST">POST</option>
                </select>
              </div>
              <div className="sm:col-span-5">
                <label className="mb-1 block text-xs text-[var(--text-secondary)]">API Endpoint URL</label>
                <input
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm font-mono"
                />
              </div>
              <div className="sm:col-span-3">
                <label className="mb-1 block text-xs text-[var(--text-secondary)]">Output Filename</label>
                <input
                  value={extFilename}
                  onChange={(e) => setExtFilename(e.target.value)}
                  className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm font-mono"
                />
              </div>
              <div className="sm:col-span-2">
                <label className="mb-1 block text-xs text-[var(--text-secondary)]">Format</label>
                <select
                  value={extFormat}
                  onChange={(e) => setExtFormat(e.target.value as "csv" | "json" | "parquet")}
                  className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm uppercase"
                >
                  <option value="csv">CSV</option>
                  <option value="json">JSON</option>
                  <option value="parquet">Parquet</option>
                </select>
              </div>
              <div className="sm:col-span-12 flex justify-end">
                <Button onClick={handleExtract} disabled={extractJob?.status === "RUNNING"}>
                  {extractJob?.status === "RUNNING" ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Play className="h-4 w-4" />
                  )}
                  <span>Extract &amp; Save Dataset</span>
                </Button>
              </div>
            </CardContent>
          </Card>

          {extractJob && (
            <Card>
              <CardHeader className="flex flex-row items-center justify-between">
                <div>
                  <CardTitle>Extraction Status: {extractJob.current_step}</CardTitle>
                  <CardDescription>
                    Job ID: {extractJob.job_id}
                    {extractJob.after_row_count !== null && ` · ${extractJob.after_row_count} rows extracted`}
                  </CardDescription>
                </div>
                <div className="flex items-center gap-2">
                  <Badge
                    variant={
                      extractJob.status === "COMPLETED"
                        ? "success"
                        : extractJob.status === "FAILED"
                          ? "destructive"
                          : "accent"
                    }
                  >
                    {extractJob.status}
                  </Badge>
                  {extractJob.output_dataset_id && (
                    <Button asChild size="sm" variant="outline">
                      <a href={`${API_BASE_URL}/etl/datasets/${extractJob.output_dataset_id}/download`}>
                        <Download className="h-3.5 w-3.5" />
                        Download
                      </a>
                    </Button>
                  )}
                </div>
              </CardHeader>
              <CardContent>
                {extractJob.error ? (
                  <p className="text-sm text-[var(--error)]">{extractJob.error}</p>
                ) : extractPreview ? (
                  <DataTable columns={extractPreview.columns} rows={extractPreview.rows} pageSize={10} />
                ) : null}
              </CardContent>
            </Card>
          )}
        </Tabs.Content>

        {/* TRANSFORMATION TAB */}
        <Tabs.Content value="transform" className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          <Card className="lg:col-span-5">
            <CardHeader>
              <CardTitle>Transformation Input</CardTitle>
              <CardDescription>Select a registered dataset and describe the Pandas transformation.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <label className="mb-1 block text-xs text-[var(--text-secondary)]">Input Dataset</label>
                <select
                  value={selectedDatasetId}
                  onChange={(e) => setSelectedDatasetId(e.target.value)}
                  className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm"
                >
                  <option value="">Select dataset...</option>
                  {datasets.map((ds) => (
                    <option key={ds.dataset_id} value={ds.dataset_id}>
                      {ds.name} ({ds.row_count} rows · {ds.format})
                    </option>
                  ))}
                </select>
              </div>

              {inputPreview && (
                <div className="flex flex-wrap gap-1">
                  {inputPreview.columns.map((col) => (
                    <Badge key={col} variant="outline" className="font-mono text-[10px]">
                      {col}
                    </Badge>
                  ))}
                </div>
              )}

              <div>
                <label className="mb-1 block text-xs text-[var(--text-secondary)]">Transformation Prompt</label>
                <textarea
                  rows={4}
                  value={transformPrompt}
                  onChange={(e) => setTransformPrompt(e.target.value)}
                  placeholder="e.g. Remove duplicate records and keep rows where..."
                  className="w-full rounded-lg border border-[var(--border)] bg-[var(--sidebar)] p-3 text-sm"
                />
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="mb-1 block text-xs text-[var(--text-secondary)]">Output Name</label>
                  <input
                    value={trFilename}
                    onChange={(e) => setTrFilename(e.target.value)}
                    className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-2.5 py-1.5 text-xs font-mono"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-[var(--text-secondary)]">Format</label>
                  <select
                    value={trFormat}
                    onChange={(e) => setTrFormat(e.target.value as "csv" | "json" | "parquet")}
                    className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-2.5 py-1.5 text-xs uppercase"
                  >
                    <option value="csv">CSV</option>
                    <option value="json">JSON</option>
                    <option value="parquet">Parquet</option>
                  </select>
                </div>
              </div>

              <Button
                className="w-full"
                onClick={handleTransform}
                disabled={transformJob?.status === "RUNNING"}
              >
                {transformJob?.status === "RUNNING" ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Terminal className="h-4 w-4" />
                )}
                <span>Run in Docker Sandbox</span>
              </Button>
            </CardContent>
          </Card>

          <Card className="lg:col-span-7">
            <CardHeader className="flex flex-row items-center justify-between border-b border-[var(--border)]">
              <div>
                <CardTitle>Sandbox Execution Studio</CardTitle>
                <CardDescription>
                  {transformJob
                    ? `${transformJob.current_step}${
                        transformJob.before_row_count !== null && transformJob.after_row_count !== null
                          ? ` · Rows: ${transformJob.before_row_count} → ${transformJob.after_row_count}`
                          : ""
                      }`
                    : "Preview input data or run a transformation to inspect generated code and output."}
                </CardDescription>
              </div>
              {transformJob?.output_dataset_id && (
                <Button asChild size="sm" variant="outline">
                  <a href={`${API_BASE_URL}/etl/datasets/${transformJob.output_dataset_id}/download`}>
                    <Download className="h-3.5 w-3.5" />
                    Download Output
                  </a>
                </Button>
              )}
            </CardHeader>

            <CardContent className="pt-4">
              <Tabs.Root defaultValue="output">
                <Tabs.List className="mb-4 flex flex-wrap gap-2 border-b border-[var(--border)] pb-2 text-xs">
                  {["input", "code", "validation", "output", "logs"].map((tab) => (
                    <Tabs.Trigger
                      key={tab}
                      value={tab}
                      className="rounded-md px-3 py-1.5 font-medium capitalize text-[var(--text-secondary)] data-[state=active]:bg-[var(--primary)]/15 data-[state=active]:text-[var(--primary)] cursor-pointer"
                    >
                      {tab}
                    </Tabs.Trigger>
                  ))}
                </Tabs.List>

                <Tabs.Content value="input">
                  <DataTable
                    columns={inputPreview?.columns || []}
                    rows={inputPreview?.rows || []}
                    pageSize={10}
                    emptyMessage="Select a dataset to preview input rows."
                  />
                </Tabs.Content>

                <Tabs.Content value="code">
                  <CodeBlock
                    code={transformJob?.generated_code || "# Run a transformation to view generated Pandas code."}
                    language="python"
                    title="Generated Pandas Script"
                  />
                </Tabs.Content>

                <Tabs.Content value="validation" className="space-y-3 text-xs">
                  {transformJob ? (
                    <div className="rounded-lg border border-[var(--border)] p-4 space-y-2">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold">PythonGuard AST Security Check</span>
                        <Badge variant={transformJob.python_guard_passed ? "success" : "destructive"}>
                          {transformJob.python_guard_passed ? (
                            <ShieldCheck className="h-3 w-3" />
                          ) : (
                            <ShieldX className="h-3 w-3" />
                          )}
                          {transformJob.python_guard_passed ? "PASSED" : "REJECTED"}
                        </Badge>
                      </div>
                      <p className="text-[var(--text-secondary)]">
                        {transformJob.python_guard_reason || "Pending validation."}
                      </p>
                    </div>
                  ) : (
                    <p className="text-[var(--text-muted)]">No validation run yet.</p>
                  )}
                </Tabs.Content>

                <Tabs.Content value="output">
                  {transformJob?.error ? (
                    <div className="rounded-lg border border-[var(--error)]/40 bg-[var(--error)]/10 p-4 text-xs text-[var(--error)]">
                      {transformJob.error}
                    </div>
                  ) : transformPreview ? (
                    <DataTable columns={transformPreview.columns} rows={transformPreview.rows} pageSize={10} />
                  ) : (
                    <p className="text-xs text-[var(--text-muted)]">No transformed output yet.</p>
                  )}
                </Tabs.Content>

                <Tabs.Content value="logs">
                  <pre className="rounded-lg border border-[var(--border)] bg-[var(--sidebar)] p-3 font-mono text-xs whitespace-pre-wrap">
                    {transformJob?.sandbox_stdout || transformJob?.error || "No sandbox stdout recorded."}
                  </pre>
                </Tabs.Content>
              </Tabs.Root>
            </CardContent>
          </Card>
        </Tabs.Content>
      </Tabs.Root>
    </div>
  );
}
