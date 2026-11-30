"use client";

import { useMemo, useState } from "react";
import {
  flexRender,
  getCoreRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import { ArrowUpDown, ChevronLeft, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";

interface DataTableProps {
  columns: string[];
  rows: Record<string, unknown>[];
  pageSize?: number;
  emptyMessage?: string;
}

export function DataTable({
  columns,
  rows,
  pageSize = 15,
  emptyMessage = "No records returned.",
}: DataTableProps) {
  const [sorting, setSorting] = useState<SortingState>([]);

  const colDefs = useMemo<ColumnDef<Record<string, unknown>>[]>(
    () =>
      columns.map((col) => ({
        accessorKey: col,
        header: ({ column }) => (
          <button
            type="button"
            className="flex items-center gap-1 font-medium text-left hover:text-[var(--text-main)] cursor-pointer"
            onClick={() => column.toggleSorting(column.getIsSorted() === "asc")}
          >
            <span>{col}</span>
            <ArrowUpDown className="h-3 w-3 opacity-60" />
          </button>
        ),
        cell: ({ getValue }) => {
          const val = getValue();
          if (val === null || val === undefined) {
            return <span className="italic text-[var(--text-muted)]">null</span>;
          }
          if (typeof val === "object") {
            return <span className="font-mono text-xs">{JSON.stringify(val)}</span>;
          }
          return <span className="font-mono text-xs">{String(val)}</span>;
        },
      })),
    [columns]
  );

  const table = useReactTable({
    data: rows,
    columns: colDefs,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    initialState: { pagination: { pageSize } },
  });

  if (!columns.length || !rows.length) {
    return (
      <div className="flex h-36 items-center justify-center rounded-lg border border-dashed border-[var(--border)] text-sm text-[var(--text-secondary)]">
        {emptyMessage}
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <div className="max-h-[420px] overflow-auto rounded-lg border border-[var(--border)]">
        <table className="w-full border-collapse text-left text-xs">
          <thead className="sticky top-0 z-10 bg-[var(--surface-elevated)] text-[var(--text-secondary)]">
            {table.getHeaderGroups().map((hg) => (
              <tr key={hg.id} className="border-b border-[var(--border)]">
                {hg.headers.map((header) => (
                  <th key={header.id} className="whitespace-nowrap px-3 py-2.5 font-medium">
                    {header.isPlaceholder ? null : flexRender(header.column.columnDef.header, header.getContext())}
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody className="divide-y divide-[var(--border)]">
            {table.getRowModel().rows.map((row) => (
              <tr key={row.id} className="hover:bg-[var(--surface-elevated)]/60 transition-colors">
                {row.getVisibleCells().map((cell) => (
                  <td key={cell.id} className="max-w-[280px] truncate whitespace-nowrap px-3 py-2 text-[var(--text-main)]">
                    {flexRender(cell.column.columnDef.cell, cell.getContext())}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {table.getPageCount() > 1 && (
        <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
          <span>
            Page {table.getState().pagination.pageIndex + 1} of {table.getPageCount()} ({rows.length} rows)
          </span>
          <div className="flex items-center gap-1.5">
            <Button
              variant="outline"
              size="sm"
              onClick={() => table.previousPage()}
              disabled={!table.getCanPreviousPage()}
            >
              <ChevronLeft className="h-3.5 w-3.5" />
              Prev
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={() => table.nextPage()}
              disabled={!table.getCanNextPage()}
            >
              Next
              <ChevronRight className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
