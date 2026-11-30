"use client";

import { useMemo } from "react";
import { Background, Controls, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { TableDetailResponse } from "@/types/api";

export function ErDiagramFlow({ table }: { table: TableDetailResponse }) {
  const { nodes, edges } = useMemo(() => {
    const n: Node[] = [];
    const e: Edge[] = [];

    // Center node: selected table
    n.push({
      id: table.name,
      position: { x: 280, y: 120 },
      data: {
        label: `${table.name} (${table.columns.length} cols)`,
      },
      style: {
        background: "var(--surface-elevated)",
        color: "var(--text-main)",
        border: "1.5px solid var(--primary)",
        borderRadius: "8px",
        padding: "10px 14px",
        fontSize: "12px",
        fontWeight: 600,
      },
    });

    // Parent tables (outbound FKs)
    const parents = Array.from(new Set(table.foreign_keys.map((fk) => fk.target_table)));
    parents.forEach((p, idx) => {
      const id = `parent-${p}`;
      n.push({
        id,
        position: { x: 20, y: 40 + idx * 80 },
        data: { label: p },
        style: {
          background: "var(--surface)",
          color: "var(--text-main)",
          border: "1px solid var(--accent)",
          borderRadius: "8px",
          padding: "8px 12px",
          fontSize: "12px",
        },
      });
      e.push({
        id: `e-${table.name}-${id}`,
        source: table.name,
        target: id,
        label: "FK",
        animated: true,
        style: { stroke: "#22d3ee" },
      });
    });

    // Child tables (inbound FKs)
    const children = Array.from(new Set(table.referenced_by.map((fk) => fk.source_table)));
    children.forEach((c, idx) => {
      const id = `child-${c}`;
      n.push({
        id,
        position: { x: 560, y: 40 + idx * 80 },
        data: { label: c },
        style: {
          background: "var(--surface)",
          color: "var(--text-main)",
          border: "1px solid var(--border)",
          borderRadius: "8px",
          padding: "8px 12px",
          fontSize: "12px",
        },
      });
      e.push({
        id: `e-${id}-${table.name}`,
        source: id,
        target: table.name,
        label: "ref",
        style: { stroke: "#6366f1" },
      });
    });

    return { nodes: n, edges: e };
  }, [table]);

  return (
    <div className="h-[340px] w-full rounded-lg border border-[var(--border)] bg-[var(--sidebar)]">
      <ReactFlow nodes={nodes} edges={edges} fitView>
        <Background gap={16} size={1} color="var(--border)" />
        <Controls />
      </ReactFlow>
    </div>
  );
}
