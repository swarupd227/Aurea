"use client";

import { useState } from "react";
import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { API_BASE, getToken } from "@/lib/api";
import { who } from "@/lib/format";
import { BinderHead, BinderSections } from "@/app/workspace/components/artifacts/AuditBinderCard";
import { useViewNav } from "./ViewNav";
import { ViewHeader } from "./ViewHeader";

function download(reference: string) {
  return fetch(`${API_BASE}/api/audit-binder/${reference}/download`, { headers: { Authorization: `Bearer ${getToken()}` } })
    .then((r) => (r.ok ? r.blob() : Promise.reject(r.status)))
    .then((blob) => {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `audit-binder-${reference}.csv`;
      a.click();
      URL.revokeObjectURL(a.href);
    });
}

/** The audit binder for a period, and the frozen ones to open or download. Freezing is handed to the conversation, so it
 * goes through its tool and Confirm card. */
export function AuditBinderView() {
  const nav = useViewNav();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [draft, setDraft] = useState<{ from?: string; to?: string }>({});
  const [reference, setReference] = useState("");
  const [failed, setFailed] = useState("");
  const query = new URLSearchParams(Object.entries(reference ? { reference } : { period_from: from, period_to: to }).filter(([, v]) => v)).toString();
  const { data, loading, error, refetch } = useApi<any>(`/api/audit-binder${query ? `?${query}` : ""}`, [query]);
  if (error) return <div className="view-container"><Card><ErrorState what="the audit binder" message={error} onRetry={() => { setFrom(""); setTo(""); setDraft({}); setReference(""); refetch(); }} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={3} /></div>;
  if (!data.applies) return <div className="view-container"><ViewHeader title="Audit binder" /><Empty>No Indian licence on file.</Empty></div>;
  const say = nav.say;
  const start = draft.from ?? data.period_from;
  const end = draft.to ?? data.period_to;
  const backwards = !!start && !!end && start > end;
  const unread = start !== data.period_from || end !== data.period_to;
  return (
    <div className="view-container" data-testid="audit-binder">
      <ViewHeader title="Audit binder" meta={<BinderHead b={data} />} />
      <div className="mb-3 flex flex-wrap items-center gap-1.5">
        {reference ? (
          <button className="btn-outline text-xs" data-testid="binder-live" onClick={() => setReference("")}>As it reads now</button>
        ) : (
          <>
            <input type="date" className="input text-xs" aria-label="From" data-testid="binder-from" value={start} onChange={(e) => setDraft({ ...draft, from: e.target.value })} />
            <input type="date" className="input text-xs" aria-label="To" data-testid="binder-to" value={end} onChange={(e) => setDraft({ ...draft, to: e.target.value })} />
            <button className="btn-outline text-xs" data-testid="binder-read" disabled={backwards}
              onClick={() => { setFrom(start); setTo(end); }}>Read</button>
            {say && data.can_freeze && (
              <button className="btn-outline text-xs" data-testid="binder-freeze" disabled={unread}
                onClick={() => say(`Freeze the audit binder from ${data.period_from} to ${data.period_to}.`)}>Freeze</button>
            )}
            {backwards ? <span className="chip text-warn">From is after To</span> : unread && <span className="chip text-warn">Dates changed: Read first</span>}
          </>
        )}
      </div>
      <Card className="mb-4 overflow-hidden p-0"><BinderSections b={data} /></Card>

      <div className="mb-2 flex flex-wrap items-center gap-1.5">
        <span className="tile-label">Frozen binders</span>
        {failed && <span className="chip text-crit" role="alert">{failed} not downloaded</span>}
      </div>
      {data.snapshots.length === 0 ? <Empty>None frozen.</Empty> : (
        <Card className="overflow-hidden p-0">
          <div className="divide-y divide-border-soft">
            {data.snapshots.map((r: any) => (
              <div key={r.reference} className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="binder-snapshot">
                <span className="mr-auto text-sm tabular-nums text-ink" title={r.fingerprint}>{r.reference} · {r.period_from} to {r.period_to}</span>
                <span className="chip tabular-nums text-ink-muted" title={who(r.frozen_by)}>frozen {r.frozen_on}</span>
                {r.audit && <span className="chip tabular-nums text-ink-muted">{r.audit}</span>}
                <button className="btn-outline text-xs" data-testid="binder-open" aria-label={`Open ${r.reference}`} onClick={() => setReference(r.reference)}>Open</button>
                <button className="btn-outline text-xs" data-testid="binder-download" aria-label={`Download ${r.reference} as CSV`}
                  onClick={() => { setFailed(""); download(r.reference).catch(() => setFailed(r.reference)); }}>Download CSV</button>
              </div>
            ))}
          </div>
        </Card>
      )}
    </div>
  );
}
