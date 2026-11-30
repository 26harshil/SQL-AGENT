"use client";

import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Eye, Loader2, Plus, Sparkles } from "lucide-react";
import { toast } from "sonner";
import { apiFetch } from "@/lib/api-client";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import type {
  EditableField,
  OperationDraftResponse,
  OperationExecutionResponse,
  OperationPreviewResponse,
  TableDetailResponse,
  TableSummaryListResponse,
} from "@/types/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { CodeBlock } from "@/components/shared/CodeBlock";
import { DataTable } from "@/components/shared/DataTable";
import { DynamicFieldRenderer } from "@/components/sql/DynamicFieldRenderer";
import { ConfirmationDialog } from "@/components/sql/ConfirmationDialog";

interface MutationWorkspaceProps {
  operationType: "INSERT" | "UPDATE" | "DELETE";
  recoveryOperationId?: string | null;
}

const EXAMPLES: Record<"INSERT" | "UPDATE" | "DELETE", string> = {
  INSERT: "Add a new user with first name Harshil, last name Solanki, email harshil@example.com, phone 9876543210, and city Rajkot.",
  UPDATE: "Update the phone number of the user whose email is harshil@example.com to 9999999999.",
  DELETE: "Delete the user whose email is harshil@example.com.",
};

export function MutationWorkspace({ operationType, recoveryOperationId }: MutationWorkspaceProps) {
  const [prompt, setPrompt] = useState("");
  const [selectedTable, setSelectedTable] = useState("");
  const [filterValues, setFilterValues] = useState<Record<string, string>>({});
  const [selectedRowIndices, setSelectedRowIndices] = useState<number[]>([]);
  const [draft, setDraft] = useState<OperationDraftResponse | null>(null);
  const [formValues, setFormValues] = useState<Record<string, unknown>>({});
  const [extraFields, setExtraFields] = useState<EditableField[]>([]);
  const [preview, setPreview] = useState<OperationPreviewResponse | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [outcome, setOutcome] = useState<OperationExecutionResponse | null>(null);
  const [loadingDraft, setLoadingDraft] = useState(false);
  const [loadingStage, setLoadingStage] = useState(false);
  const [loadingDecision, setLoadingDecision] = useState(false);

  const { pendingOperationId, setPendingOperationId } = useWorkspaceStore();

  const { data: tablesData } = useQuery({
    queryKey: ["schema-tables", "public"],
    queryFn: () => apiFetch<TableSummaryListResponse>("/schema/tables?schema=public"),
  });

  const { data: selectedTableDetail } = useQuery({
    queryKey: ["schema-table-detail", "public", selectedTable],
    queryFn: () =>
      apiFetch<TableDetailResponse>(`/schema/tables/${encodeURIComponent(selectedTable)}?schema=public&include_sample=false`),
    enabled: Boolean(selectedTable) && operationType === "DELETE",
  });

  // Recover pending operation after browser refresh without auto-approving
  useEffect(() => {
    const targetId = recoveryOperationId || pendingOperationId;
    if (!targetId) return;
    let active = true;
    apiFetch<OperationPreviewResponse>(`/database/operations/${targetId}/status`)
      .then((res) => {
        if (!active) return;
        if (res.operation_type === operationType && res.status === "PENDING_APPROVAL") {
          setPreview(res);
          toast.info("Recovered pending operation awaiting your explicit confirmation.");
        }
      })
      .catch(() => {
        // Expired or settled
      });
    return () => {
      active = false;
    };
  }, [recoveryOperationId, pendingOperationId, operationType]);

  const activeFilters = Object.fromEntries(
    Object.entries(filterValues).filter(([, v]) => v !== undefined && String(v).trim() !== "")
  );
  const hasActiveFilters = Boolean(selectedTable) && Object.keys(activeFilters).length > 0;

  const handleDraft = async () => {
    if (!prompt.trim() && !hasActiveFilters) {
      toast.warning(
        operationType === "DELETE"
          ? "Describe the DELETE request or select a table and enter at least one field filter."
          : `Describe the ${operationType} operation first.`
      );
      return;
    }
    setLoadingDraft(true);
    setDraft(null);
    setPreview(null);
    setOutcome(null);
    setExtraFields([]);
    setSelectedRowIndices([]);
    try {
      const res = await apiFetch<OperationDraftResponse>("/database/operations/draft", {
        method: "POST",
        body: JSON.stringify({
          operation_type: operationType,
          prompt,
          table_name: selectedTable || null,
          filters: hasActiveFilters ? activeFilters : {},
        }),
      });
      setDraft(res);
      const initialVals: Record<string, unknown> = {};
      for (const f of res.editable_fields) {
        initialVals[f.name] = f.proposed_value ?? f.current_value ?? "";
      }
      setFormValues(initialVals);
      if (operationType === "DELETE" && res.existing_records.length > 0) {
        setSelectedRowIndices(res.existing_records.map((_, idx) => idx));
      }
      if (res.needs_clarification) {
        toast.info("Additional details required before staging.");
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to parse operation");
    } finally {
      setLoadingDraft(false);
    }
  };

  const handleStage = async () => {
    if (!draft) return;
    let selectedPks: Record<string, unknown>[] = [];
    if (operationType === "DELETE" && draft.existing_records.length > 0 && draft.primary_key_columns.length > 0) {
      if (selectedRowIndices.length === 0) {
        toast.warning("Select at least one matching record to delete.");
        return;
      }
      selectedPks = selectedRowIndices
        .map((idx) => draft.existing_records[idx])
        .filter(Boolean)
        .map((row) => {
          const pkObj: Record<string, unknown> = {};
          for (const pkCol of draft.primary_key_columns) {
            pkObj[pkCol] = row[pkCol];
          }
          return pkObj;
        });
    }
    setLoadingStage(true);
    try {
      const res = await apiFetch<OperationPreviewResponse>("/database/operations/stage", {
        method: "POST",
        body: JSON.stringify({
          draft_id: draft.draft_id,
          field_values: operationType === "DELETE" ? {} : formValues,
          selected_pks: selectedPks,
        }),
      });
      setPreview(res);
      if (res.status === "PENDING_APPROVAL") {
        setPendingOperationId(res.operation_id);
        setDialogOpen(true);
      } else {
        toast.error(res.blocked_reasons[0] || res.sql_guard_reason || "Operation blocked by policy.");
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to stage operation");
    } finally {
      setLoadingStage(false);
    }
  };

  const handleApprove = async () => {
    if (!preview?.approval_id || !preview?.plan_hash) return;
    setLoadingDecision(true);
    try {
      const res = await apiFetch<OperationExecutionResponse>(
        `/database/operations/${preview.operation_id}/approve`,
        {
          method: "POST",
          body: JSON.stringify({
            approval_id: preview.approval_id,
            plan_hash: preview.plan_hash,
          }),
        }
      );
      setOutcome(res);
      setDialogOpen(false);
      setPendingOperationId(null);
      if (res.success) {
        toast.success(res.message);
      } else {
        toast.error(res.message);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Approval execution failed");
    } finally {
      setLoadingDecision(false);
    }
  };

  const handleCancel = async () => {
    if (!preview?.approval_id) {
      setDialogOpen(false);
      return;
    }
    setLoadingDecision(true);
    try {
      const res = await apiFetch<OperationExecutionResponse>(
        `/database/operations/${preview.operation_id}/cancel`,
        {
          method: "POST",
          body: JSON.stringify({
            approval_id: preview.approval_id,
            reason: "Cancelled by operator in confirmation dialog",
          }),
        }
      );
      setOutcome(res);
      setDialogOpen(false);
      setPendingOperationId(null);
      toast.info("Operation cancelled. No database mutation occurred.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Cancellation failed");
    } finally {
      setLoadingDecision(false);
    }
  };

  const allUpdateFields = [...(draft?.editable_fields || []), ...extraFields];
  const remainingOptionalColumns = (draft?.all_columns || []).filter(
    (c) => !c.is_primary_key && !c.is_generated && !allUpdateFields.some((f) => f.name === c.name)
  );

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-[var(--primary)]" />
            <span>
              {operationType === "INSERT"
                ? "Schema-Driven Record Insertion"
                : operationType === "UPDATE"
                  ? "Dynamic Database Record Editing"
                  : "Controlled Deletion & Impact Analysis"}
            </span>
          </CardTitle>
          <CardDescription>
            Describe your {operationType} request. Nothing executes without deterministic SQLGuard validation, impact preview, and explicit HITL approval.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setPrompt(EXAMPLES[operationType])}
              className="rounded-full border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-1 text-xs text-[var(--text-secondary)] hover:border-[var(--primary)] hover:text-[var(--text-main)] cursor-pointer"
            >
              Use example: {EXAMPLES[operationType].slice(0, 68)}...
            </button>
            {tablesData?.tables && (
              <select
                value={selectedTable}
                onChange={(e) => {
                  setSelectedTable(e.target.value);
                  setFilterValues({});
                }}
                className="rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-2.5 py-1 text-xs"
              >
                <option value="">Auto-detect target table</option>
                {tablesData.tables.map((t) => (
                  <option key={t.name} value={t.name}>
                    Table: {t.name}
                  </option>
                ))}
              </select>
            )}
          </div>

          {operationType === "DELETE" && selectedTableDetail?.columns && (
            <div className="space-y-3 rounded-lg border border-[var(--border)] bg-[var(--sidebar)] p-3.5">
              <div className="flex items-center justify-between">
                <p className="text-xs font-semibold text-[var(--text-secondary)]">
                  Instant Column Filter for <span className="font-mono text-[var(--text-main)]">{selectedTable}</span> (any field)
                </p>
                {Object.keys(activeFilters).length > 0 && (
                  <button
                    type="button"
                    onClick={() => setFilterValues({})}
                    className="text-[11px] text-[var(--primary)] hover:underline cursor-pointer"
                  >
                    Clear filters
                  </button>
                )}
              </div>
              <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
                {selectedTableDetail.columns.map((col) => (
                  <div key={col.name} className="space-y-1">
                    <label className="block font-mono text-[11px] text-[var(--text-muted)]">
                      {col.name} <span className="opacity-60">({col.udt_name})</span>
                    </label>
                    <input
                      type="text"
                      value={filterValues[col.name] || ""}
                      onChange={(e) =>
                        setFilterValues((prev) => ({ ...prev, [col.name]: e.target.value }))
                      }
                      placeholder={`Filter by ${col.name}...`}
                      className="w-full rounded-md border border-[var(--border)] bg-[var(--surface)] px-2.5 py-1.5 font-mono text-xs text-[var(--text-main)] focus:outline-none focus:ring-1 focus:ring-[var(--primary)]"
                    />
                  </div>
                ))}
              </div>
            </div>
          )}

          <textarea
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            rows={2}
            placeholder={EXAMPLES[operationType]}
            className="w-full rounded-lg border border-[var(--border)] bg-[var(--sidebar)] p-3 text-sm text-[var(--text-main)] focus:outline-none focus:ring-2 focus:ring-[var(--primary)]"
          />

          <div className="flex justify-end">
            <Button onClick={handleDraft} disabled={loadingDraft}>
              {loadingDraft && <Loader2 className="h-4 w-4 animate-spin" />}
              <span>
                {operationType === "UPDATE"
                  ? "Inspect Record & Build Form"
                  : operationType === "INSERT"
                    ? "Analyze Schema & Build Form"
                    : "Analyze Deletion Impact"}
              </span>
            </Button>
          </div>
        </CardContent>
      </Card>

      {draft?.needs_clarification && (
        <Card className="border-[var(--warning)]/50">
          <CardContent className="flex items-start gap-3 pt-5 text-sm">
            <AlertTriangle className="h-5 w-5 shrink-0 text-[var(--warning)]" />
            <div>
              <p className="font-semibold text-[var(--warning)]">Clarification Required</p>
              <p className="mt-1 text-[var(--text-secondary)]">{draft.clarification_question}</p>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Dynamic Form for UPDATE (2-column old vs new) or INSERT */}
      {draft && !draft.needs_clarification && (
        <Card>
          <CardHeader className="flex flex-row items-center justify-between border-b border-[var(--border)]">
            <div>
              <CardTitle className="font-mono">
                {operationType} · {draft.target_table}
              </CardTitle>
              <CardDescription>{draft.human_explanation}</CardDescription>
            </div>
            {draft.existing_records.length > 0 && (
              <Badge variant="outline">{draft.existing_records.length} matching record(s)</Badge>
            )}
          </CardHeader>

          <CardContent className="space-y-6 pt-5">
            {operationType === "UPDATE" && draft.existing_records.length > 0 && (
              <div className="space-y-4">
                <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                  {/* Left: Existing Values */}
                  <div className="space-y-3 rounded-lg border border-[var(--border)] bg-[var(--sidebar)] p-4">
                    <h4 className="text-xs font-semibold uppercase tracking-wider text-[var(--text-secondary)]">
                      Existing Database Values
                    </h4>
                    <div className="divide-y divide-[var(--border)] text-xs">
                      {Object.entries(draft.existing_records[0]).map(([k, v]) => (
                        <div key={k} className="flex items-center justify-between py-2">
                          <span className="font-mono text-[var(--text-muted)]">{k}</span>
                          <span className="font-mono font-medium">{String(v ?? "null")}</span>
                        </div>
                      ))}
                    </div>
                  </div>

                  {/* Right: Editable Fields */}
                  <div className="space-y-4 rounded-lg border border-[var(--warning)]/30 bg-[var(--surface-elevated)]/40 p-4">
                    <div className="flex items-center justify-between">
                      <h4 className="text-xs font-semibold uppercase tracking-wider text-[var(--warning)]">
                        Editable Fields
                      </h4>
                      {remainingOptionalColumns.length > 0 && (
                        <select
                          defaultValue=""
                          onChange={(e) => {
                            const colName = e.target.value;
                            const col = remainingOptionalColumns.find((c) => c.name === colName);
                            if (!col) return;
                            const curVal = draft.existing_records[0]?.[col.name] ?? null;
                            setExtraFields((prev) => [
                              ...prev,
                              {
                                name: col.name,
                                data_type: col.data_type,
                                udt_name: col.udt_name,
                                is_nullable: col.is_nullable,
                                has_default: col.has_default,
                                column_default: col.column_default,
                                is_primary_key: col.is_primary_key,
                                is_unique: col.is_unique,
                                current_value: curVal,
                                proposed_value: curVal,
                                foreign_key_table: col.foreign_key?.target_table || null,
                                fk_options: draft.fk_options_by_column[col.name] || [],
                              },
                            ]);
                            setFormValues((prev) => ({ ...prev, [col.name]: curVal }));
                            e.target.value = "";
                          }}
                          className="rounded border border-[var(--border)] bg-[var(--surface)] px-2 py-1 text-[11px]"
                        >
                          <option value="">+ Add field to edit</option>
                          {remainingOptionalColumns.map((c) => (
                            <option key={c.name} value={c.name}>
                              {c.name}
                            </option>
                          ))}
                        </select>
                      )}
                    </div>

                    {allUpdateFields.map((field) => (
                      <DynamicFieldRenderer
                        key={field.name}
                        field={field}
                        value={formValues[field.name]}
                        onChange={(val) => setFormValues((prev) => ({ ...prev, [field.name]: val }))}
                      />
                    ))}
                  </div>
                </div>
              </div>
            )}

            {operationType === "INSERT" && (
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                {draft.editable_fields.map((field) => (
                  <DynamicFieldRenderer
                    key={field.name}
                    field={field}
                    value={formValues[field.name]}
                    onChange={(val) => setFormValues((prev) => ({ ...prev, [field.name]: val }))}
                  />
                ))}
              </div>
            )}

            {operationType === "DELETE" && draft.existing_records.length > 0 && (
              <div className="space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-xs font-medium text-[var(--error)]">
                    Target records matching deletion criteria ({draft.existing_records.length} found · {selectedRowIndices.length} selected):
                  </p>
                  {draft.existing_records.length > 1 && (
                    <div className="flex items-center gap-2 text-[11px]">
                      <button
                        type="button"
                        onClick={() => setSelectedRowIndices(draft.existing_records.map((_, i) => i))}
                        className="text-[var(--primary)] hover:underline cursor-pointer"
                      >
                        Select all
                      </button>
                      <span className="text-[var(--border)]">|</span>
                      <button
                        type="button"
                        onClick={() => setSelectedRowIndices([])}
                        className="text-[var(--text-secondary)] hover:underline cursor-pointer"
                      >
                        Clear
                      </button>
                    </div>
                  )}
                </div>
                <div className="max-h-[340px] overflow-auto rounded-lg border border-[var(--border)]">
                  <table className="w-full border-collapse text-left text-xs">
                    <thead className="sticky top-0 z-10 bg-[var(--surface-elevated)] text-[var(--text-secondary)]">
                      <tr className="border-b border-[var(--border)]">
                        <th className="w-10 px-3 py-2">Select</th>
                        {Object.keys(draft.existing_records[0]).map((col) => (
                          <th key={col} className="whitespace-nowrap px-3 py-2 font-medium">
                            {col}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[var(--border)]">
                      {draft.existing_records.map((row, idx) => {
                        const checked = selectedRowIndices.includes(idx);
                        return (
                          <tr
                            key={idx}
                            onClick={() =>
                              setSelectedRowIndices((prev) =>
                                prev.includes(idx) ? prev.filter((i) => i !== idx) : [...prev, idx]
                              )
                            }
                            className={`cursor-pointer transition-colors ${
                              checked ? "bg-[var(--error)]/10" : "hover:bg-[var(--surface-elevated)]/60"
                            }`}
                          >
                            <td className="px-3 py-2">
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => {}}
                                aria-label={`Select row ${idx + 1}`}
                              />
                            </td>
                            {Object.keys(draft.existing_records[0]).map((col) => (
                              <td key={col} className="max-w-[240px] truncate whitespace-nowrap px-3 py-2 font-mono">
                                {row[col] === null || row[col] === undefined ? (
                                  <span className="italic text-[var(--text-muted)]">null</span>
                                ) : (
                                  String(row[col])
                                )}
                              </td>
                            ))}
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            <div className="flex justify-end">
              <Button
                onClick={handleStage}
                disabled={
                  loadingStage ||
                  (operationType === "DELETE" && draft.existing_records.length > 0 && selectedRowIndices.length === 0)
                }
                variant={operationType === "DELETE" ? "destructive" : "default"}
              >
                {loadingStage ? <Loader2 className="h-4 w-4 animate-spin" /> : <Eye className="h-4 w-4" />}
                <span>
                  {operationType === "DELETE" ? "Calculate Impact & Review Delete" : "Validate & Preview Changes"}
                </span>
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Pending / Blocked Preview Panel */}
      {preview && (
        <Card className={preview.status === "BLOCKED" ? "border-[var(--error)]/50" : "border-[var(--warning)]/50"}>
          <CardHeader className="flex flex-row items-center justify-between">
            <div>
              <CardTitle>
                {preview.status === "PENDING_APPROVAL"
                  ? "Pending Human Approval"
                  : "Operation Blocked by Policy"}
              </CardTitle>
              <CardDescription>{preview.impact_summary}</CardDescription>
            </div>
            <Badge variant={preview.status === "PENDING_APPROVAL" ? "warning" : "destructive"}>
              {preview.status}
            </Badge>
          </CardHeader>
          <CardContent className="space-y-4">
            {preview.blocked_reasons.length > 0 && (
              <div className="rounded-md border border-[var(--error)]/40 bg-[var(--error)]/10 p-3 text-xs text-[var(--error)]">
                {preview.blocked_reasons.map((r, i) => (
                  <p key={i}>• {r}</p>
                ))}
              </div>
            )}
            <CodeBlock code={preview.normalized_sql} language="sql" title="Validated SQL Preview" />
            {preview.status === "PENDING_APPROVAL" && (
              <div className="flex justify-end">
                <Button onClick={() => setDialogOpen(true)}>
                  <Plus className="h-4 w-4" />
                  Open Confirmation Dialog
                </Button>
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* Execution Outcome */}
      {outcome && (
        <Card className={outcome.success ? "border-[var(--success)]/40" : "border-[var(--border)]"}>
          <CardContent className="space-y-3 pt-5">
            <div className="flex items-center gap-2 text-sm font-semibold">
              <CheckCircle2
                className={`h-5 w-5 ${outcome.success ? "text-[var(--success)]" : "text-[var(--warning)]"}`}
              />
              <span>{outcome.message}</span>
            </div>
            <p className="text-xs text-[var(--text-muted)] font-mono">
              Status: {outcome.status} · Affected Rows: {outcome.affected_rows} · Audit Ref: {outcome.audit_reference || "—"}
            </p>
            {outcome.returned_records.length > 0 && (
              <DataTable
                columns={Object.keys(outcome.returned_records[0])}
                rows={outcome.returned_records}
                pageSize={5}
              />
            )}
          </CardContent>
        </Card>
      )}

      {preview && (
        <ConfirmationDialog
          open={dialogOpen}
          onOpenChange={setDialogOpen}
          preview={preview}
          onConfirm={handleApprove}
          onCancel={handleCancel}
          isSubmitting={loadingDecision}
        />
      )}
    </div>
  );
}
