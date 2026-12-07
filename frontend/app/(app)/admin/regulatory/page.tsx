"use client";
import { useState } from "react";
import { Card, ErrorState, Spinner, StatTile } from "@/components/ui";
import { RulebookView } from "@/components/views/RulebookView";
import { ConflictsTable, ObligationsTable, coverageText } from "@/app/workspace/components/artifacts/CompliancePanelCard";
import { useApi } from "@/lib/hooks";
import { api } from "@/lib/api";

type Target = { kind: "conflict" | "obligation"; id: string; name: string };

/** A review or a piece of evidence is recorded with the document it rests on. */
function RecordForm({ target, onClose, onSaved }: { target: Target; onClose: () => void; onSaved: () => Promise<unknown> }) {
  const [document, setDocument] = useState("");
  const [on, setOn] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const body = target.kind === "conflict"
        ? { mark_reviewed: true, document, reviewed_on: on || null }
        : { log_evidence: true, document, evidenced_on: on || null };
      await api(`/api/compliance-program/${target.kind === "conflict" ? "conflicts" : "wsp"}/${target.id}`, { method: "PATCH", body });
      await onSaved();
      onClose();
    } catch (e: any) {
      setError(e?.message ?? "Not recorded");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <div className="flex flex-wrap items-end gap-3" data-testid="program-record-form">
        <div className="text-sm font-medium text-ink">{target.name}</div>
        <label className="flex flex-col text-xs text-ink-muted">
          Document
          <input className="input w-72" autoFocus placeholder="Name the document, 5 characters or more" value={document}
            onChange={(e) => setDocument(e.target.value)} data-testid="program-record-document" />
        </label>
        <label className="flex flex-col text-xs text-ink-muted">
          Date (blank is today)
          <input className="input" type="date" value={on} onChange={(e) => setOn(e.target.value)} data-testid="program-record-date" />
        </label>
        <button className="btn-primary text-xs" disabled={busy || document.trim().length < 5} onClick={save} data-testid="program-record-save">
          {target.kind === "conflict" ? "Record review" : "Record evidence"}
        </button>
        <button className="btn-outline text-xs" onClick={onClose}>Cancel</button>
        {error && <span className="chip bg-crit-bg text-crit">{error}</span>}
      </div>
    </Card>
  );
}

function ConflictsAndObligations() {
  const { data, loading, error, refetch } = useApi<any>("/api/compliance-program/summary");
  const { data: conflicts, refetch: refetchConflicts } = useApi<any>("/api/compliance-program/conflicts");
  const { data: wsp, refetch: refetchWsp } = useApi<any>("/api/compliance-program/wsp");
  const [target, setTarget] = useState<Target | null>(null);

  if (error) return <div className="mt-5"><Card><ErrorState what="obligations and conflicts" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <Spinner />;

  const e = data.evidence_coverage;
  const refresh = () => Promise.all([refetch(), refetchConflicts(), refetchWsp()]);

  return (
    <div className="mt-5 space-y-5">
      <h2 className="text-lg font-semibold text-ink">Obligations and conflicts</h2>

      <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
        <StatTile label="Rows a module evidences" value={coverageText(data)} accent={e.state === "assessed" ? undefined : "warn"}
          hint={e.state === "assessed" ? `${e.manual_attestation} of ${e.total_rules} by a person · ${e.nothing_on_file} nothing on file` : undefined} />
        <StatTile label="Stale or overdue" value={e.state === "assessed" ? e.stale_evidence.length : "Not assessed"}
          accent={e.state !== "assessed" || e.stale_evidence.length ? "warn" : undefined} />
        <StatTile label="Active conflicts" value={data.conflicts.state === "assessed" ? data.conflicts.active : "Not assessed"}
          accent={data.conflicts.state === "assessed" ? undefined : "warn"} />
        <StatTile label="Reviews overdue" value={data.conflicts.state === "assessed" ? data.conflicts.overdue_review.length : "Not assessed"}
          accent={data.conflicts.state !== "assessed" || data.conflicts.overdue_review.length ? "warn" : undefined} />
      </div>

      {target && <RecordForm key={target.id} target={target} onClose={() => setTarget(null)} onSaved={refresh} />}

      <Card>
        <div className="mb-2 flex items-center justify-between">
          <div className="font-semibold text-ink">Obligations grid</div>
          {e.inactive_rules > 0 && <span className="chip bg-border-soft text-ink-muted">{e.inactive_rules} inactive</span>}
        </div>
        <div className="overflow-x-auto">
          <ObligationsTable rows={wsp?.items ?? []} action={(r) => r.state === "restricted" ? null : (
            <button className="btn-outline text-xs" data-testid="obligation-record" aria-label={`Record evidence: ${r.obligation}`}
              onClick={() => setTarget({ kind: "obligation", id: r.id, name: r.obligation })}>Record evidence</button>
          )} />
        </div>
      </Card>

      <Card>
        <div className="mb-2 flex items-center justify-between">
          <div className="font-semibold text-ink">Conflicts inventory</div>
          {data.conflicts.retired > 0 && <span className="chip bg-border-soft text-ink-muted">{data.conflicts.retired} retired</span>}
        </div>
        <div className="overflow-x-auto">
          <ConflictsTable rows={conflicts?.items ?? []} action={(c) => (
            <button className="btn-outline text-xs" data-testid="conflict-record" aria-label={`Record review: ${c.title}`}
              onClick={() => setTarget({ kind: "conflict", id: c.id, name: c.title })}>Record review</button>
          )} />
        </div>
      </Card>
    </div>
  );
}

export default function Regulatory() {
  return (
    <div>
      <RulebookView />
      <ConflictsAndObligations />
    </div>
  );
}
