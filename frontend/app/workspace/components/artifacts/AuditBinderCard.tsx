"use client";

import { who } from "@/lib/format";

const gaps = (n: number) => `${n} ${n === 1 ? "gap" : "gaps"}`;
const TONE: Record<string, string> = { gaps: "text-warn", none_listed: "text-ink", not_assessed: "text-warn", not_applicable: "text-ink-muted" };

export function BinderHead({ b }: { b: any }) {
  return (
    <>
      {b.frozen && (
        <>
          <span className="chip tabular-nums text-info" data-testid="binder-reference" title={who(b.frozen.frozen_by)}>{b.frozen.reference} · frozen {b.frozen.frozen_on}</span>
          {b.frozen.fingerprint && <span className="chip font-mono text-ink-muted" data-testid="binder-fingerprint" title={b.frozen.fingerprint}>{String(b.frozen.fingerprint).slice(0, 12)}</span>}
        </>
      )}
      <span className="chip tabular-nums text-ink-muted">{b.period_from} to {b.period_to}</span>
      {b.audit && <span className="chip tabular-nums text-ink-muted">{b.audit}</span>}
      <span className={`chip tabular-nums ${b.totals.gaps ? "text-warn" : "text-ink-muted"}`} data-testid="binder-gap-total">{gaps(b.totals.gaps)}</span>
      {b.totals.not_assessed > 0 && <span className="chip tabular-nums text-warn">{b.totals.not_assessed} not assessed</span>}
    </>
  );
}

/** One section: its state, its figures and what it shows as not on file. */
export function BinderSection({ s, readOn }: { s: any; readOn: string }) {
  const more = s.gap_count - s.gaps.length;
  return (
    <details className="px-3 py-2" data-testid="binder-section">
      <summary className="flex cursor-pointer flex-wrap items-center gap-1.5">
        <span className="mr-auto text-sm text-ink">{s.label}</span>
        {s.asked && <span className="chip text-info">in sample frame</span>}
        {s.compliance_only && <span className="chip text-ink-muted">compliance only</span>}
        {s.figures.map((f: any) => <span key={f.label} className="chip tabular-nums text-ink-muted">{f.label} {f.value}</span>)}
        <span className="chip text-ink-muted">{s.basis === "period" ? "period" : `as of ${readOn}`}</span>
        <span className={`chip tabular-nums ${TONE[s.state]}`} data-testid="binder-state">{s.gap_count ? gaps(s.gap_count) : s.state_label}</span>
      </summary>
      {s.gaps.length > 0 && (
        <table className="mt-2 w-full text-xs">
          <tbody>
            {s.gaps.map((g: any, i: number) => (
              <tr key={i} className="border-t border-border-soft align-top" data-testid="binder-gap">
                <td className="w-2/5 py-1 pr-2 text-ink">{g.subject}</td>
                <td className="py-1 text-ink-muted">{g.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {more > 0 && <span className="chip mt-1 tabular-nums text-ink-muted">{more} more</span>}
    </details>
  );
}

export function BinderSections({ b }: { b: any }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="binder-sections">
      {b.sections.map((s: any) => <BinderSection key={s.key} s={s} readOn={b.read_on} />)}
      {b.not_assembled.map((n: any) => (
        <div key={n.area} className="flex flex-wrap items-center gap-1.5 px-3 py-2">
          <span className="mr-auto text-sm text-ink" title={n.note ?? undefined}>{n.area}</span>
          <span className="chip text-warn">not assembled here</span>
        </div>
      ))}
    </div>
  );
}

export function AuditBinderCard({ result }: { result: any }) {
  if (!result.applies) return null;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="audit-binder-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Audit binder</span>
        <BinderHead b={result} />
      </div>
      <BinderSections b={result} />
    </div>
  );
}
