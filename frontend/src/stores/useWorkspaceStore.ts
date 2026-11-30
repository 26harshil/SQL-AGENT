import { create } from "zustand";
import { persist } from "zustand/middleware";
import type { OperationType } from "@/types/api";

interface WorkspaceState {
  sidebarCollapsed: boolean;
  activeOperation: OperationType;
  pendingOperationId: string | null;
  actorId: string;
  toggleSidebar: () => void;
  setActiveOperation: (op: OperationType) => void;
  setPendingOperationId: (id: string | null) => void;
  setActorId: (actor: string) => void;
}

export const useWorkspaceStore = create<WorkspaceState>()(
  persist(
    (set) => ({
      sidebarCollapsed: false,
      activeOperation: "SELECT",
      pendingOperationId: null,
      actorId: "studio-operator",
      toggleSidebar: () => set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
      setActiveOperation: (activeOperation) => set({ activeOperation }),
      setPendingOperationId: (pendingOperationId) => set({ pendingOperationId }),
      setActorId: (actorId) => set({ actorId }),
    }),
    {
      name: "sql-agent-workspace",
    }
  )
);
