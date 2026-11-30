import "@testing-library/jest-dom";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DynamicFieldRenderer } from "@/components/sql/DynamicFieldRenderer";
import { ConfirmationDialog } from "@/components/sql/ConfirmationDialog";
import type { EditableField, OperationPreviewResponse } from "@/types/api";

describe("DynamicFieldRenderer", () => {
  it("renders a foreign-key dropdown when fk_options are provided", () => {
    const field: EditableField = {
      name: "user_id",
      data_type: "integer",
      udt_name: "int4",
      is_nullable: false,
      has_default: false,
      is_primary_key: false,
      is_unique: false,
      current_value: null,
      proposed_value: null,
      foreign_key_table: "users",
      fk_options: [
        { value: 1, label: "1 — Harshil Solanki" },
        { value: 2, label: "2 — Rahul Patel" },
      ],
    };
    const onChange = vi.fn();
    render(<DynamicFieldRenderer field={field} value="" onChange={onChange} />);
    const select = screen.getByRole("combobox");
    fireEvent.change(select, { target: { value: "2" } });
    expect(onChange).toHaveBeenCalledWith(2);
  });

  it("renders numeric input for integer fields", () => {
    const field: EditableField = {
      name: "fare",
      data_type: "numeric",
      udt_name: "numeric",
      is_nullable: false,
      has_default: false,
      is_primary_key: false,
      is_unique: false,
      current_value: 100,
      proposed_value: 120,
      fk_options: [],
    };
    const onChange = vi.fn();
    render(<DynamicFieldRenderer field={field} value={120} onChange={onChange} />);
    const input = screen.getByRole("spinbutton");
    fireEvent.change(input, { target: { value: "250.5" } });
    expect(onChange).toHaveBeenCalledWith(250.5);
  });
});

describe("ConfirmationDialog", () => {
  it("displays old vs new values for UPDATE and fires confirm/cancel", () => {
    const preview: OperationPreviewResponse = {
      operation_id: "op-1",
      thread_id: "th-1",
      approval_id: "app-1",
      plan_hash: "hash-1",
      operation_type: "UPDATE",
      target_table: "users",
      status: "PENDING_APPROVAL",
      normalized_sql: "UPDATE users SET phone = %(u_0)s WHERE user_id = %(w_0)s RETURNING user_id",
      redacted_parameters: { u_0: "9999999999" },
      human_explanation: "Update phone number",
      risk_level: "LOW",
      affected_row_count: 1,
      approved_max_rows: 1,
      impact_summary: "1 row affected",
      before_after_diff: [
        { primary_key: 1, changes: { phone: { before: "9876543210", after: "9999999999" } } },
      ],
      preview_records: [],
      proposed_insert_records: [],
      foreign_key_warnings: [],
      blocked_reasons: [],
      sql_guard_passed: true,
      sql_guard_reason: "OK",
    };

    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <ConfirmationDialog
        open={true}
        onOpenChange={() => {}}
        preview={preview}
        onConfirm={onConfirm}
        onCancel={onCancel}
        isSubmitting={false}
      />
    );

    expect(screen.getByText("Are you sure you want to update this record?")).toBeInTheDocument();
    expect(screen.getByText("9876543210")).toBeInTheDocument();
    expect(screen.getByText("9999999999")).toBeInTheDocument();

    fireEvent.click(screen.getByText("Confirm Update"));
    expect(onConfirm).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByText("Cancel"));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});
