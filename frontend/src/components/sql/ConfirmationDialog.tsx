"use client";

import { AlertTriangle, CheckCircle2, Loader2, ShieldAlert } from "lucide-react";
import type { OperationPreviewResponse } from "@/types/api";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { CodeBlock } from "@/components/shared/CodeBlock";

interface ConfirmationDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  preview: OperationPreviewResponse;
  onConfirm: () => void;
  onCancel: () => void;
  isSubmitting: boolean;
}

export function ConfirmationDialog({
  open,
  onOpenChange,
  preview,
  onConfirm,
  onCancel,
  isSubmitting,
}: ConfirmationDialogProps) {
  const isDelete = preview.operation_type === "DELETE";

  const titleText =
    preview.operation_type === "UPDATE"
      ? "Are you sure you want to update this record?"
      : preview.operation_type === "DELETE"
        ? "Are you sure you want to delete this record? This operation may affect related records."
        : "Are you sure you want to insert this record?";

  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent className="max-h-[85vh] overflow-y-auto">
        <AlertDialogHeader>
          <div className="flex items-center justify-between gap-2">
            <AlertDialogTitle className="flex items-center gap-2">
              {isDelete ? (
                <AlertTriangle className="h-5 w-5 text-[var(--error)]" />
              ) : (
                <ShieldAlert className="h-5 w-5 text-[var(--warning)]" />
              )}
              <span>{titleText}</span>
            </AlertDialogTitle>
            <Badge variant={isDelete || preview.risk_level === "HIGH" ? "destructive" : "warning"}>
              {preview.operation_type} · RISK: {preview.risk_level}
            </Badge>
          </div>
          <AlertDialogDescription>
            Target table: <span className="font-mono font-semibold">{preview.target_table}</span> · Affected rows:{" "}
            <span className="font-semibold">{preview.affected_row_count}</span>
          </AlertDialogDescription>
        </AlertDialogHeader>

        <div className="space-y-4 py-2 text-xs">
          {preview.foreign_key_warnings.length > 0 && (
            <div className="rounded-md border border-[var(--warning)]/40 bg-[var(--warning)]/10 p-3 text-[var(--warning)]">
              {preview.foreign_key_warnings.map((w, idx) => (
                <p key={idx}>• {w}</p>
              ))}
            </div>
          )}

          {preview.before_after_diff.length > 0 && (
            <div className="overflow-x-auto rounded-md border border-[var(--border)]">
              <table className="w-full text-left">
                <thead className="bg-[var(--surface)] text-[var(--text-secondary)]">
                  <tr className="border-b border-[var(--border)]">
                    <th className="px-3 py-2">Field</th>
                    <th className="px-3 py-2">Old Value</th>
                    <th className="px-3 py-2">New Value</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border)]">
                  {preview.before_after_diff.flatMap((row) =>
                    Object.entries(row.changes).map(([col, ch]) => (
                      <tr key={`${row.primary_key}-${col}`}>
                        <td className="px-3 py-2 font-mono font-medium">{col}</td>
                        <td className="px-3 py-2 font-mono text-[var(--text-muted)] line-through">
                          {String(ch.before ?? "null")}
                        </td>
                        <td className="px-3 py-2 font-mono font-semibold text-[var(--warning)]">
                          {String(ch.after ?? "null")}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          )}

          {preview.proposed_insert_records.length > 0 && (
            <div className="overflow-x-auto rounded-md border border-[var(--border)] p-3 bg-[var(--surface)]">
              <p className="mb-1.5 font-medium text-[var(--text-secondary)]">Proposed Insert Values:</p>
              <pre className="font-mono text-xs">{JSON.stringify(preview.proposed_insert_records, null, 2)}</pre>
            </div>
          )}

          {preview.preview_records.length > 0 && isDelete && (
            <div className="overflow-x-auto rounded-md border border-[var(--error)]/30 bg-[var(--error)]/5 p-3">
              <p className="mb-1.5 font-medium text-[var(--error)]">Records to be Deleted:</p>
              <pre className="font-mono text-xs">{JSON.stringify(preview.preview_records, null, 2)}</pre>
            </div>
          )}

          <CodeBlock code={preview.normalized_sql} language="sql" title="Validated SQL Preview" />
        </div>

        <AlertDialogFooter>
          <AlertDialogCancel onClick={onCancel} disabled={isSubmitting}>
            Cancel
          </AlertDialogCancel>
          <AlertDialogAction
            onClick={(e) => {
              e.preventDefault();
              onConfirm();
            }}
            disabled={isSubmitting}
            className={isDelete ? "bg-[var(--error)] hover:bg-[var(--error)]/90 text-white" : ""}
          >
            {isSubmitting ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <CheckCircle2 className="h-4 w-4" />
            )}
            <span>
              {isDelete ? "Yes, Delete" : preview.operation_type === "UPDATE" ? "Confirm Update" : "Confirm Insert"}
            </span>
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
