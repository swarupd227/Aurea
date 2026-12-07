"use client";

import { who } from "@/lib/format";
import { CapacityChips } from "./AdvicePracticeCard";

const STATE_TEXT: Record<string, string> = { open: "Open", awaiting_closure: "Awaiting closure", closed: "Closed" };
const STATE_TONE: Record<string, string> = { open: "text-ink", awaiting_closure: "text-warn", closed: "text-ok" };
const SHOWN = 8;

export function FindingCounts({ c }: { c: any }) {
  return (
    <>
      {c.overdue > 0 && <span className="chip tabular-nums text-crit">{c.overdue} overdue</span>}
      <span className="chip tabular-nums text-ink-muted">{c.open} open</span>
      {c.awaiting_closure > 0 && <span className="chip tabular-nums text-warn">{c.awaiting_closure} awaiting closure</span>}
      <span className="chip tabular-nums text-ok">{c.closed} closed</span>
    </>
  );
}

/** One finding: who owns it, by when, where it stands and the evidence on it. */
export function FindingRow({ f, actions }: { f: any; actions?: React.ReactNode }) {
  const remedies = (f.steps ?? []).filter((s: any) => s.kind === "remediation");
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="finding-row">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto text-sm text-ink" title={f.words}>{f.reference} · {f.title}</span>
        <span className={`chip ${STATE_TONE[f.state]}`} data-testid="finding-state">{STATE_TEXT[f.state]}</span>
        {f.overdue && <span className="chip tabular-nums text-crit">{f.days_over} days over</span>}
        {actions}
      </div>
      <div className="flex flex-wrap gap-1.5">
        <span className="chip text-ink-muted">{f.owner}</span>
        <span className="chip tabular-nums text-ink-muted" title={`Found ${f.found_on}`}>due {f.due_on}</span>
        {f.due_on !== f.first_due_on && <span className="chip tabular-nums text-warn">first due {f.first_due_on}</span>}
        <span className="chip text-ink-muted" title={f.document}>{f.source}</span>
        {f.audit && <span className="chip tabular-nums text-ink-muted">{f.audit}</span>}
        {f.adverse && <span className="chip text-warn">Adverse</span>}
        {remedies.map((s: any) => <span key={s.seq} className="chip text-ink-muted" title={`${s.words} (${s.document})`} data-testid="finding-evidence">evidence {s.on}</span>)}
        {f.closed_on && <span className="chip text-ok" title={who(f.closed_by)}>closed {f.closed_on}</span>}
      </div>
    </div>
  );
}

export function EngagementRow({ a }: { a: any }) {
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="audit-engagement">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto text-sm text-ink" title={a.document}>{a.reference} · {a.kind_label} · {a.by_whom}</span>
        {a.open_requests.length > 0 && (
          <span className={`chip tabular-nums ${a.open_requests.some((r: any) => r.overdue) ? "text-crit" : "text-warn"}`}
            title={a.open_requests.map((r: any) => `${r.seq}: ${r.words}`).join(" · ")}>{a.open_requests.length} unanswered</span>
        )}
        <span className="chip tabular-nums text-ink-muted">{a.findings_open} of {a.findings} findings open</span>
        {a.adverse > 0 && <span className="chip tabular-nums text-warn">{a.adverse} adverse</span>}
        <span className={`chip ${a.concluded_on ? "text-ok" : "text-ink-muted"}`}>{a.concluded_on ? `concluded ${a.concluded_on}` : "not concluded"}</span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        <span className="chip tabular-nums text-ink-muted">{a.period_from} to {a.period_to}</span>
        {a.sample_frame.length === 0
          ? <span className="chip text-warn">sample frame not recorded</span>
          : a.sample_frame.map((f: any) => <span key={f.area} className="chip text-ink-muted" title={f.note ?? undefined}>{f.label}</span>)}
        {(a.filings ?? []).map((f: any) => (
          <span key={f.obligation} className={`chip ${f.filed_on ? "text-ok" : "text-warn"}`} title={`${f.label} ${f.period}`}>
            {f.obligation === "compliance_audit" ? "audit filing" : "IAASB report"} {f.filed_on ?? "not recorded"}
          </span>
        ))}
      </div>
    </div>
  );
}

export function ActionRow({ a }: { a: any }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="regulator-action">
      <span className="mr-auto text-sm text-ink" title={a.words}>{a.label} · {a.authority} · {a.reference}</span>
      {a.amount_text && <span className="chip tabular-nums text-warn">{a.amount_text}</span>}
      <span className="chip tabular-nums text-ink-muted" title={a.document}>{a.dated_on}</span>
      {a.audit && <span className="chip tabular-nums text-ink-muted">{a.audit}</span>}
    </div>
  );
}

export function AuditFindingsCard({ result }: { result: any }) {
  if (!result.applies) return null;
  const rows: any[] = result.findings;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="audit-findings-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{result.full ? "Audits and findings" : "Your findings"}</div>
        <div className="flex flex-wrap gap-1.5">
          <FindingCounts c={result.counts} />
          {result.not_carried.length > 0 && <span className="chip tabular-nums text-warn">{result.not_carried.length} not carried in</span>}
        </div>
      </div>
      <div className="divide-y divide-border-soft">
        {rows.slice(0, SHOWN).map((f) => <FindingRow key={f.id} f={f} />)}
        {rows.length === 0 && <div className="px-3 py-2"><span className="chip text-warn">none on file: not the same as none</span></div>}
        {rows.length > SHOWN && <div className="px-3 py-2"><span className="chip tabular-nums text-ink-muted">+{rows.length - SHOWN} more</span></div>}
        {result.audits.slice(0, 3).map((a: any) => <EngagementRow key={a.id} a={a} />)}
        {result.actions.slice(0, 3).map((a: any) => <ActionRow key={a.id} a={a} />)}
        {result.client_line && <div className="px-3 py-2"><CapacityChips c={result.client_line} /></div>}
      </div>
    </div>
  );
}
