"use client";

import { useState } from "react";
import { useTheme } from "next-themes";
import { toast } from "sonner";
import { useWorkspaceStore } from "@/stores/useWorkspaceStore";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export default function SettingsPage() {
  const { actorId, setActorId } = useWorkspaceStore();
  const [draftActor, setDraftActor] = useState(actorId);
  const { resolvedTheme, setTheme } = useTheme();

  const handleSave = () => {
    const clean = draftActor.trim() || "studio-operator";
    setActorId(clean);
    toast.success(`Operator audit label updated to '${clean}'.`);
  };

  return (
    <div className="space-y-6 max-w-2xl">
      <div>
        <h2 className="text-2xl font-bold tracking-tight">Settings</h2>
        <p className="text-sm text-[var(--text-secondary)]">
          Configure operator identity label and appearance preferences.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Operator Identity</CardTitle>
          <CardDescription>
            Used for audit logging in demo mode. In production JWT mode, identity is derived strictly from the signed session token.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex gap-3">
          <input
            value={draftActor}
            onChange={(e) => setDraftActor(e.target.value)}
            className="flex-1 rounded-md border border-[var(--border)] bg-[var(--surface-elevated)] px-3 py-2 text-sm font-mono"
          />
          <Button onClick={handleSave}>Save</Button>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Appearance</CardTitle>
          <CardDescription>Switch between Midnight Navy dark theme and Slate light theme.</CardDescription>
        </CardHeader>
        <CardContent className="flex gap-3">
          <Button
            variant={resolvedTheme === "dark" ? "default" : "outline"}
            onClick={() => setTheme("dark")}
          >
            Dark (Midnight Navy)
          </Button>
          <Button
            variant={resolvedTheme === "light" ? "default" : "outline"}
            onClick={() => setTheme("light")}
          >
            Light (Slate)
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
