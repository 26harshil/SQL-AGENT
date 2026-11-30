"use client";

import type { EditableField } from "@/types/api";
import { Badge } from "@/components/ui/badge";

interface DynamicFieldRendererProps {
  field: EditableField;
  value: unknown;
  onChange: (val: unknown) => void;
  error?: string;
}

export function DynamicFieldRenderer({ field, value, onChange, error }: DynamicFieldRendererProps) {
  const isRequired = !field.is_nullable && !field.has_default;
  const dtype = field.data_type.toLowerCase();

  const renderControl = () => {
    if (field.foreign_key_table && field.fk_options.length > 0) {
      return (
        <select
          value={value === null || value === undefined ? "" : String(value)}
          onChange={(e) => {
            const raw = e.target.value;
            if (raw === "") return onChange(null);
            const num = Number(raw);
            onChange(Number.isNaN(num) || !dtype.includes("int") ? raw : num);
          }}
          className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm text-[var(--text-main)] focus:outline-none focus:ring-2 focus:ring-[var(--primary)]"
        >
          <option value="">Select {field.foreign_key_table}...</option>
          {field.fk_options.map((opt) => (
            <option key={String(opt.value)} value={String(opt.value)}>
              {opt.label}
            </option>
          ))}
        </select>
      );
    }

    if (dtype === "boolean") {
      return (
        <label className="flex items-center gap-2.5 py-1.5 text-sm cursor-pointer">
          <input
            type="checkbox"
            checked={Boolean(value)}
            onChange={(e) => onChange(e.target.checked)}
            className="h-4 w-4 rounded border-[var(--border)] accent-[var(--primary)]"
          />
          <span className="text-[var(--text-secondary)]">{Boolean(value) ? "true" : "false"}</span>
        </label>
      );
    }

    if (dtype.includes("int") || dtype === "numeric" || dtype === "real" || dtype === "double precision") {
      return (
        <input
          type="number"
          step={dtype.includes("int") ? "1" : "any"}
          value={value === null || value === undefined ? "" : String(value)}
          onChange={(e) => {
            const raw = e.target.value;
            if (raw === "") return onChange(null);
            onChange(dtype.includes("int") ? parseInt(raw, 10) : parseFloat(raw));
          }}
          placeholder={`Enter ${field.name} (${field.data_type})`}
          className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm font-mono text-[var(--text-main)] focus:outline-none focus:ring-2 focus:ring-[var(--primary)]"
        />
      );
    }

    if (dtype === "date") {
      return (
        <input
          type="date"
          value={value ? String(value).slice(0, 10) : ""}
          onChange={(e) => onChange(e.target.value || null)}
          className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm font-mono text-[var(--text-main)] focus:outline-none focus:ring-2 focus:ring-[var(--primary)]"
        />
      );
    }

    if (dtype.includes("timestamp")) {
      return (
        <input
          type="datetime-local"
          value={value ? String(value).slice(0, 16) : ""}
          onChange={(e) => onChange(e.target.value || null)}
          className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm font-mono text-[var(--text-main)] focus:outline-none focus:ring-2 focus:ring-[var(--primary)]"
        />
      );
    }

    return (
      <input
        type="text"
        value={value === null || value === undefined ? "" : String(value)}
        onChange={(e) => onChange(e.target.value)}
        placeholder={`Enter ${field.name}...`}
        className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm text-[var(--text-main)] focus:outline-none focus:ring-2 focus:ring-[var(--primary)]"
      />
    );
  };

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2">
        <label className="text-xs font-medium text-[var(--text-main)] font-mono">
          {field.name}
          {isRequired && <span className="ml-1 text-[var(--error)]">*</span>}
        </label>
        <div className="flex items-center gap-1">
          <Badge variant="outline" className="text-[10px] px-1.5 py-0">
            {field.data_type}
          </Badge>
          {field.foreign_key_table && (
            <Badge variant="accent" className="text-[10px] px-1.5 py-0">
              FK → {field.foreign_key_table}
            </Badge>
          )}
        </div>
      </div>
      {renderControl()}
      {field.column_default && (
        <p className="text-[11px] text-[var(--text-muted)]">Default: {field.column_default}</p>
      )}
      {error && <p className="text-xs text-[var(--error)]">{error}</p>}
    </div>
  );
}
