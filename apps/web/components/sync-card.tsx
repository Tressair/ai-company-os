"use client";

import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { SyncResult } from "@/lib/types";
import { Button, Card, ErrorNote, useAction } from "@/components/ui";

/** Reads Company-Brain/ again (Knowledge Base and Obsidian pages). */
export function SyncCard({ onDone }: { onDone?: () => void } = {}) {
  const [result, setResult] = useState<SyncResult | null>(null);
  const act = useAction();

  function sync() {
    act.run(async () => {
      try {
        setResult(await api<SyncResult>("/brain/sync", { method: "POST" }));
        onDone?.();
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          const r = e.body as SyncResult;
          setResult(r);
          act.setError(`Sync stopped (${r?.error ?? "incomplete scan"}). Nothing changed: the last valid index is kept.`);
          return;
        }
        throw e;
      }
    });
  }

  return (
    <Card title="Vault sync">
      <p className="text-xs text-slate-400">
        Read <code className="font-mono">Company-Brain/</code> again after editing notes in Obsidian. All or nothing: if a
        note cannot be read, nothing changes.
      </p>
      <Button className="mt-3" variant="ghost" busy={act.busy} onClick={sync}>Sync now</Button>
      <div className="mt-3"><ErrorNote error={act.error} /></div>
      {result && (
        <ul className="mt-3 space-y-1 text-xs text-slate-300">
          {!result.error && <li>{result.added.length} added · {result.updated.length} updated · {result.renamed.length} moved · {result.removed.length} removed · {result.unchanged} unchanged</li>}
          {result.errors?.map((x) => <li key={x.path} className="text-rose-300">Could not read {x.path} ({x.error})</li>)}
          {result.refused.length > 0 && <li className="text-amber-300">Refused (looks like a credential): {result.refused.join(", ")}</li>}
        </ul>
      )}
    </Card>
  );
}
