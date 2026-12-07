"use client";

import { useState } from "react";
import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { API_BASE, getToken } from "@/lib/api";
import { BinderHead, BinderSections } from "@/app/workspace/components/artifacts/AuditBinderCard";
import { useViewNav } from "./ViewNav";
import { ViewHeader } from "./ViewHeader";

function download(reference: string) {
  fetch(`${API_BASE}/api/audit-binder/${reference}/download`, { headers: { Authorization: `Bearer ${getToken()}` } })
    .then((r) => (r.ok ? r.blob() : Promise.reject(r.status)))
    .then((blob) => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `audit-binder-${reference}.csv`;
      a.click();
    })
    .catch(() => {});
}

/** The audit binder for a period, and the frozen ones to open or download. Freezing is handed to the conversation, so it
 * goes through its tool and Confirm card. */
export function AuditBinderView() {
  const nav = useViewNav();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [draft, setDraft] = useState<{ from?: string; to?: string }>({});
  const [reference, setReference] = useState("");
  const query = new URLSearchParams(Object.entries(reference ? { reference } : { period_from: from, period_to: to }).filter(([, v]) => v)).toString();
  const { data, loading, error, refetch } = useApi<any>(`/api/audit-binder${query ? `?${query}` : ""}`, [query]);
  if (error) return <div className="view-container"><Card><ErrorState what="the audit binder" message={error} onRetry={() => { setFrom(""); setTo(""); setDraft({}); setReference(""); refetch(); }} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={3} /></div>;
  if (!data.applies) return <div className="view-container"><ViewHeader title="Audit binder" /><Empty>No Indian licence on file.</Empty></div>;
  const say = nav.say;
  return (
    <div className="view-container" data-testid="audit-binder">
      <ViewHeader title="Audit binder" meta={<BinderHead b={data} />} />
      <div className="mb-3 flex flex-wrap items-center gap-1.5">
        {reference ? (
          <button className="btn-outline text-xs" data-testid="binder-live" onClick={() => setReference("")}>As it reads now</button>
        ) : (
          <>
            <input type="date" className="input text-xs" aria-label="From" data-testid="binder-from" value={draft.from ?? data.period_from} onChange={(e) => setDraft({ ...draft, from: e.target.value })} />
            <input type="date" className="input text-xs" aria-label="To" data-testid="binder-to" value={draft.to ?? data.period_to} onChange={(e) => setDraft({ ...draft, to: e.target.value })} />
            <button className="btn-outline text-xs" data-testid="binder-read"
              onClick={() => { setFrom(draft.from ?? data.period_from); setTo(draft.to ?? data.period_to); }}>Read</button>
            {say && data.can_freeze && (
              <button className="btn-outline text-xs" data-testid="binder-freeze"
                onClick={() => say(`Freeze the audit binder from ${data.period_from} to ${data.period_to}.`)}>Freeze</button>
            )}
          </>
        )}
      </div>
      <Card className="mb-4 overflow-hidden p-0"><BinderSections b={data} /></Card>

      <div className="tile-label mb-2">Frozen binders</div>
      {data.snapshots.length === 0 ? <Empty>None frozen.</Empty> : (
        <Card className="overflow-hidden p-0">
          <div className="divide-y divide-border-soft">
            {data.snapshots.map((r: any) => (
              <div key={r.reference} className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="binder-snapshot">
                <span className="mr-auto text-sm tabular-nums text-ink" title={r.fingerprint}>{r.reference} · {r.period_from} to {r.period_to}</span>
                <span className="chip tabular-nums text-ink-muted" title={r.frozen_by}>frozen {r.frozen_on}</span>
                {r.audit && <span className="chip tabular-nums text-ink-muted">{r.audit}</span>}
                <button className="btn-outline text-xs" data-testid="binder-open" onClick={() => setReference(r.reference)}>Open</button>
                <button className="btn-outline text-xs" data-testid="binder-download" onClick={() => download(r.reference)}>Download CSV</button>
              </div>
            ))}
          </div>
        </Card>
      )}
    </div>
  );
}
