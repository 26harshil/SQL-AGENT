"use client";

import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import * as Tabs from "@radix-ui/react-tabs";
import { Key, Link2, Search, ShieldAlert, Table as TableIcon } from "lucide-react";
import { apiFetch } from "@/lib/api-client";
import type { SchemaListResponse, TableDetailResponse, TableSummaryListResponse } from "@/types/api";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DataTable } from "@/components/shared/DataTable";
import { ErDiagramFlow } from "@/components/schema/ErDiagramFlow";

export default function SchemaExplorerPage() {
  const [selectedSchema, setSelectedSchema] = useState("public");
  const [selectedTable, setSelectedTable] = useState<string>("");
  const [search, setSearch] = useState("");

  const { data: schemasData } = useQuery({
    queryKey: ["schemas"],
    queryFn: () => apiFetch<SchemaListResponse>("/schema"),
  });

  const { data: tablesData, isLoading: loadingTables } = useQuery({
    queryKey: ["schema-tables", selectedSchema],
    queryFn: () => apiFetch<TableSummaryListResponse>(`/schema/tables?schema=${encodeURIComponent(selectedSchema)}`),
  });

  const filteredTables = useMemo(() => {
    const list = tablesData?.tables || [];
    if (!search.trim()) return list;
    return list.filter((t) => t.name.toLowerCase().includes(search.toLowerCase()));
  }, [tablesData, search]);

  useEffect(() => {
    if (!selectedTable && filteredTables.length > 0) {
      setSelectedTable(filteredTables[0].name);
    }
  }, [filteredTables, selectedTable]);

  const { data: tableDetail, isLoading: loadingDetail } = useQuery({
    queryKey: ["schema-table-detail", selectedSchema, selectedTable],
    queryFn: () =>
      apiFetch<TableDetailResponse>(
        `/schema/tables/${encodeURIComponent(selectedTable)}?schema=${encodeURIComponent(selectedSchema)}&include_sample=true`
      ),
    enabled: Boolean(selectedTable),
  });

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-2xl font-bold tracking-tight">Database Schema Explorer</h2>
        <p className="text-sm text-[var(--text-secondary)]">
          Live PostgreSQL metadata, constraints, foreign-key relationships, and bounded sample data.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-4">
        {/* Left Schema Tree */}
        <Card className="lg:col-span-1">
          <CardHeader className="pb-3">
            <CardTitle>Tables</CardTitle>
            <div className="mt-2 space-y-2">
              <select
                value={selectedSchema}
                onChange={(e) => {
                  setSelectedSchema(e.target.value);
                  setSelectedTable("");
                }}
                className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-2.5 py-1.5 text-xs"
              >
                {(schemasData?.schemas || ["public"]).map((s) => (
                  <option key={s} value={s}>
                    schema: {s}
                  </option>
                ))}
              </select>
              <div className="relative">
                <Search className="absolute left-2.5 top-2 h-3.5 w-3.5 text-[var(--text-muted)]" />
                <input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Filter tables..."
                  className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] py-1.5 pl-8 pr-2.5 text-xs focus:outline-none focus:ring-1 focus:ring-[var(--primary)]"
                />
              </div>
            </div>
          </CardHeader>
          <CardContent className="space-y-1 max-h-[520px] overflow-y-auto">
            {loadingTables ? (
              <div className="space-y-2">
                {[1, 2, 3, 4].map((i) => (
                  <div key={i} className="h-8 animate-pulse rounded bg-[var(--surface-elevated)]" />
                ))}
              </div>
            ) : filteredTables.length === 0 ? (
              <p className="py-4 text-center text-xs text-[var(--text-muted)]">No tables found.</p>
            ) : (
              filteredTables.map((tbl) => (
                <button
                  key={tbl.name}
                  type="button"
                  onClick={() => setSelectedTable(tbl.name)}
                  className={`flex w-full items-center justify-between rounded-md px-2.5 py-2 text-left text-xs transition-colors cursor-pointer ${
                    selectedTable === tbl.name
                      ? "bg-[var(--primary)]/15 text-[var(--primary)] font-medium"
                      : "text-[var(--text-secondary)] hover:bg-[var(--surface-elevated)] hover:text-[var(--text-main)]"
                  }`}
                >
                  <span className="flex items-center gap-2 truncate font-mono">
                    <TableIcon className="h-3.5 w-3.5 shrink-0" />
                    {tbl.name}
                  </span>
                  <span className="text-[10px] text-[var(--text-muted)]">{tbl.column_count}</span>
                </button>
              ))
            )}
          </CardContent>
        </Card>

        {/* Right Detail Panel */}
        <Card className="lg:col-span-3">
          {loadingDetail || !tableDetail ? (
            <CardContent className="flex h-64 items-center justify-center text-sm text-[var(--text-secondary)]">
              {selectedTable ? "Loading table metadata..." : "Select a table from the schema tree."}
            </CardContent>
          ) : (
            <>
              <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between border-b border-[var(--border)]">
                <div>
                  <CardTitle className="font-mono text-base">
                    {tableDetail.schema_name}.{tableDetail.name}
                  </CardTitle>
                  <CardDescription>
                    {tableDetail.columns.length} columns · {tableDetail.foreign_keys.length} foreign keys ·{" "}
                    {tableDetail.referenced_by.length} inbound references
                  </CardDescription>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {tableDetail.primary_keys.map((pk) => (
                    <Badge key={pk} variant="accent">
                      <Key className="h-3 w-3" /> PK: {pk}
                    </Badge>
                  ))}
                  {tableDetail.enabled_triggers.length > 0 && (
                    <Badge variant="warning">
                      <ShieldAlert className="h-3 w-3" /> {tableDetail.enabled_triggers.length} Triggers
                    </Badge>
                  )}
                </div>
              </CardHeader>

              <CardContent className="pt-4">
                <Tabs.Root defaultValue="columns">
                  <Tabs.List className="mb-4 flex gap-2 border-b border-[var(--border)] pb-2 text-xs">
                    {["columns", "relationships", "sample"].map((tab) => (
                      <Tabs.Trigger
                        key={tab}
                        value={tab}
                        className="rounded-md px-3 py-1.5 font-medium text-[var(--text-secondary)] data-[state=active]:bg-[var(--primary)]/15 data-[state=active]:text-[var(--primary)] cursor-pointer capitalize"
                      >
                        {tab === "sample" ? "Sample Data" : tab}
                      </Tabs.Trigger>
                    ))}
                  </Tabs.List>

                  <Tabs.Content value="columns">
                    <div className="overflow-x-auto rounded-lg border border-[var(--border)]">
                      <table className="w-full text-left text-xs">
                        <thead className="bg-[var(--surface-elevated)] text-[var(--text-secondary)]">
                          <tr className="border-b border-[var(--border)]">
                            <th className="px-3 py-2">Column</th>
                            <th className="px-3 py-2">Type</th>
                            <th className="px-3 py-2">Constraints</th>
                            <th className="px-3 py-2">Default</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[var(--border)]">
                          {tableDetail.columns.map((col) => (
                            <tr key={col.name} className="hover:bg-[var(--surface-elevated)]/50">
                              <td className="px-3 py-2 font-mono font-medium">{col.name}</td>
                              <td className="px-3 py-2 font-mono text-[var(--accent)]">{col.data_type}</td>
                              <td className="px-3 py-2">
                                <div className="flex flex-wrap gap-1">
                                  {col.is_primary_key && <Badge variant="accent">PK</Badge>}
                                  {col.foreign_key && (
                                    <Badge variant="default">
                                      <Link2 className="h-2.5 w-2.5" /> FK → {col.foreign_key.target_table}
                                    </Badge>
                                  )}
                                  {!col.is_nullable && <Badge variant="outline">NOT NULL</Badge>}
                                  {col.is_unique && !col.is_primary_key && <Badge variant="outline">UNIQUE</Badge>}
                                </div>
                              </td>
                              <td className="px-3 py-2 font-mono text-[var(--text-muted)]">
                                {col.column_default || "—"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </Tabs.Content>

                  <Tabs.Content value="relationships" className="space-y-4">
                    <ErDiagramFlow table={tableDetail} />
                  </Tabs.Content>

                  <Tabs.Content value="sample">
                    <DataTable
                      columns={tableDetail.columns.map((c) => c.name)}
                      rows={tableDetail.sample_rows}
                      pageSize={10}
                      emptyMessage="Table has no sample rows."
                    />
                  </Tabs.Content>
                </Tabs.Root>
              </CardContent>
            </>
          )}
        </Card>
      </div>
    </div>
  );
}
