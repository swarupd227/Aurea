"use client";

import { useState } from "react";
import { Card } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { withRef } from "@/lib/refs";
import { CertificateBody, QueueBody, type BreakQueue, type QueueBreak } from "@/app/workspace/components/artifacts/ReconQueueCard";
import { useViewNav, ViewLink } from "./ViewNav";

const name = (b: QueueBreak) => `the ${b.symbol ?? "cash"} break on ${b.account ?? "its account"}`;

/** The break queue and certificates on the Reconciliation view (B-472). A follow-up, a review and a certificate are the
 * conversation's tools behind their Confirm cards, so the controls are offered beside the conversation only. */
export function BreakQueuePanel() {
  const nav = useViewNav();
  const { data } = useApi<BreakQueue & { can_act: boolean }>("/api/reconciliation/queue");
  const [open, setOpen] = useState("");
  const { data: shown } = useApi<any>(open ? `/api/reconciliation/certificates/${open}` : null, [open]);
  const [follow, setFollow] = useState({ break_id: "", owner: "", note: "", expected_by: "" });
  const [review, setReview] = useState("");
  const [cert, setCert] = useState({ source: "", start: "", end: "" });

  if (!data) return null;
  const canAsk = Boolean(nav.say) && data.can_act;

  function askFollow() {
    const b = data!.queue.find((x) => x.id === follow.break_id);
    if (!b) return;
    nav.say?.(withRef(
      `Follow up ${name(b)}.${follow.owner ? ` Owner: ${follow.owner}.` : ""}${follow.note.trim() ? ` Where it stands: ${follow.note.trim()}` : ""}`
      + `${follow.expected_by ? ` Expected to clear by ${follow.expected_by}.` : ""}`, "break", b.id));
    setFollow({ break_id: "", owner: "", note: "", expected_by: "" });
  }

  function askReview() {
    nav.say?.(`Record today's review of the aged reconciliation breaks: ${review.trim()}`);
    setReview("");
  }

  function askCertificate() {
    const s = data!.sources.find((x) => x.key === cert.source);
    nav.say?.(`Issue a reconciliation certificate for the source "${s?.label ?? cert.source}" for the period ${cert.start} to ${cert.end}.`);
    setCert({ source: "", start: "", end: "" });
  }

  return (
    <div className="mb-4" data-testid="break-queue">
      <h2 className="mb-2 text-sm font-medium text-ink">Break queue</h2>
      <Card className="mb-3 overflow-hidden p-0">
        <QueueBody data={data} limit={50} onCertificate={(r) => setOpen(open === r ? "" : r)} />
      </Card>
      {!nav.say && data.can_act && (
        <ViewLink href="/workspace?view=/studio/reconciliation" className="btn-outline text-xs">Work the queue in the conversation</ViewLink>
      )}
      {canAsk && (
        <Card className="mb-3 space-y-4">
          {data.queue.length > 0 && (
            <div className="grid gap-3 cq-md:grid-cols-4" data-testid="recon-follow-up-form">
              <select className="input w-full" value={follow.break_id} aria-label="Break to follow up" onChange={(e) => setFollow({ ...follow, break_id: e.target.value })}>
                <option value="">Break</option>
                {data.queue.map((b) => <option key={b.id} value={b.id}>{b.symbol ?? "Cash"} · {b.household ? `${b.household} · ` : ""}{b.account} · {b.age_days}d</option>)}
              </select>
              <select className="input w-full" value={follow.owner} aria-label="Break owner" onChange={(e) => setFollow({ ...follow, owner: e.target.value })}>
                <option value="">Owner unchanged</option>
                {data.owners.map((o) => <option key={o.id} value={o.email}>{o.name}</option>)}
              </select>
              <input className="input w-full" value={follow.note} aria-label="Where the break stands" placeholder="Where it stands"
                onChange={(e) => setFollow({ ...follow, note: e.target.value })} />
              <input type="date" className="input w-full" value={follow.expected_by} aria-label="Expected to clear by"
                onChange={(e) => setFollow({ ...follow, expected_by: e.target.value })} />
              <button className="btn-outline text-xs cq-md:col-span-4 cq-md:justify-self-start" data-testid="recon-follow-up-ask"
                disabled={!follow.break_id || (!follow.owner && !follow.note.trim()) || Boolean(follow.expected_by && !follow.note.trim())}
                onClick={askFollow}>Ask Astra to follow up</button>
            </div>
          )}
          <div className="flex flex-wrap gap-2" data-testid="recon-review-form">
            <input className="input min-w-0 flex-1" value={review} aria-label="Review note" placeholder="What the review found or decided"
              onChange={(e) => setReview(e.target.value)} />
            <button className="btn-outline text-xs" data-testid="recon-review-ask" disabled={review.trim().length < 10} onClick={askReview}>Ask Astra to record the review</button>
          </div>
          {data.sources.length > 0 && (
            <div className="grid gap-3 cq-md:grid-cols-4" data-testid="recon-certificate-form">
              <select className="input w-full" value={cert.source} aria-label="Certificate source" onChange={(e) => setCert({ ...cert, source: e.target.value })}>
                <option value="">Source</option>
                {data.sources.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
              </select>
              <input type="date" className="input w-full" value={cert.start} aria-label="Period from" onChange={(e) => setCert({ ...cert, start: e.target.value })} />
              <input type="date" className="input w-full" value={cert.end} max={data.as_of} aria-label="Period to" onChange={(e) => setCert({ ...cert, end: e.target.value })} />
              <button className="btn-primary text-xs" data-testid="recon-certificate-ask" disabled={!cert.source || !cert.start || !cert.end} onClick={askCertificate}>Ask Astra to certify</button>
            </div>
          )}
        </Card>
      )}
      {data.certificates.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1.5" data-testid="recon-certificates">
          {data.certificates.map((c) => (
            <button key={c.reference} aria-pressed={open === c.reference} onClick={() => setOpen(open === c.reference ? "" : c.reference)}
              className={`chip tabular-nums hover:underline ${c.coverage === "full" ? "text-ink" : "text-warn"}`}>
              {c.reference} · {c.source_label} · to {c.period_end} · {c.coverage}
            </button>
          ))}
        </div>
      )}
      {open && shown && <Card className="mt-3 overflow-hidden p-0"><CertificateBody result={shown} /></Card>}
    </div>
  );
}
