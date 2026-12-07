"use client";

import { reviewDay } from "./ReviewsCard";

/** B-569: the distributor's ARN and each person's EUIN with the validity recorded, and each order's EUIN read against them. */

const TONE: Record<string, string> = {
  valid: "text-ok", due_soon: "text-warn", expired: "text-crit", suspended: "text-crit", cancelled: "text-crit", not_on_file: "text-warn",
};
export const READING_TONE: Record<string, string> = {
  matched: "text-ok", not_valid: "text-crit", other_arn: "text-crit", nobody: "text-warn", not_assessed: "text-warn",
};

function NumberRow({ row, name, kind }: { row: any; name: string; kind: "ARN" | "EUIN" }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="distributor-number">
      <span className="mr-auto text-sm text-ink">{name}</span>
      <span className="chip tabular-nums text-ink-muted" title={row.document ?? undefined}>{row.number ? `${kind} ${row.number}` : kind}</span>
      {kind === "EUIN" && row.arn && <span className="chip tabular-nums text-ink-muted">{row.arn}</span>}
      {row.valid_to && <span className="chip tabular-nums text-ink-muted">to {reviewDay(row.valid_to)}</span>}
      <span className={`chip ${TONE[row.state] ?? "text-ink-muted"}`} data-testid="distributor-number-state">{row.state_label}</span>
    </div>
  );
}

export function DistributorNumberRows({ data }: { data: any }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="distributor-numbers">
      {(data.arns ?? []).map((a: any) => <NumberRow key={`${a.holder}-${a.number}`} row={a} name={a.holder} kind="ARN" />)}
      {(data.people ?? []).map((p: any) => <NumberRow key={p.user_id ?? p.person} row={p} name={p.person} kind="EUIN" />)}
      {(data.orders ?? []).length > 0 && <div className="px-3 py-1.5"><span className="tile-label">Orders read against them</span></div>}
      {(data.orders ?? []).slice(0, 8).map((o: any) => (
        <div key={o.order_id} className="flex flex-wrap items-center gap-1.5 px-3 py-1" data-testid="distributor-order" title={o.reading.why}>
          <span className="mr-auto text-xs text-ink-soft">{[o.household, o.symbol].filter(Boolean).join(" · ")}</span>
          {o.on && <span className="chip tabular-nums text-ink-muted">{reviewDay(o.on)}</span>}
          <span className="chip tabular-nums text-ink-muted">{o.euin}{o.reading.person ? ` · ${o.reading.person}` : ""}</span>
          <span className={`chip ${READING_TONE[o.reading.state]}`} data-testid="distributor-order-reading">{o.reading.label}</span>
        </div>
      ))}
      {(data.orders ?? []).length > 8 && <div className="px-3 py-1"><span className="chip text-ink-muted">+{data.orders.length - 8} more</span></div>}
      {!(data.arns ?? []).length && !(data.people ?? []).length && <div className="px-3 py-1.5"><span className="chip text-warn">No ARN or EUIN on file</span></div>}
    </div>
  );
}

export function DistributorNumbersCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2"><span className="chip text-ink-muted">Not an Indian firm</span></div>;
  }
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="distributor-numbers-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Distributor numbers</div>
        {result.counts?.order_problems > 0 && <span className="chip text-warn">{result.counts.order_problems} {result.counts.order_problems === 1 ? "order" : "orders"} to look at</span>}
      </div>
      <DistributorNumberRows data={result} />
    </div>
  );
}
