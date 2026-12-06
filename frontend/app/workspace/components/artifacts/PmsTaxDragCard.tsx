"use client";

import { money } from "@/lib/format";

// A PMS manager's tax drag (B-546). Figures and chips only: the agent's message carries the sentences and each caveat is a chip's title.
// Each taxpayer's realised gains by tax year, recorded from the manager's statement or the demat, and the estimated tax in rupees beside the
// reported return. Per taxpayer, never across a family. A client with no statement reads "not assessed".

const inr = (v: number | null | undefined) => (v == null ? "Not assessed" : money(v, "INR"));
const pct = (v: number | null | undefined, dp = 2) => (v == null ? "Not assessed" : `${(v * 100).toFixed(dp)}%`);
const BUCKETS: [string, string][] = [["st_equity", "ST equity"], ["lt_equity", "LT equity"], ["st_slab", "ST slab"], ["lt_other", "LT other"]];

/** One taxpayer's year: the gains by bucket, the estimated tax, the drag in points and the return beside it. */
export function PmsTaxDragRows({ data }: { data: any }) {
  const rows: any[] = data.taxpayers ?? [];
  const missing: any[] = (data.clients ?? []).filter((c: any) => c.state === "not_assessed");
  return (
    <div className="divide-y divide-border-soft" data-testid="pms-tax-drag">
      {rows.map((t) => (
        <div key={`${t.taxpayer}-${t.tax_year}`} className="px-3 py-2" data-testid="pms-tax-drag-row">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-auto min-w-0 flex-1 text-sm text-ink">{t.taxpayer}<span className="ml-2 text-xs text-ink-muted">{t.tax_year}</span></span>
            <span className={`chip tabular-nums ${t.tax == null ? "text-warn" : "text-ink"}`} title="Estimated tax on the PMS gains alone, per taxpayer, for a qualified person to check" data-testid="pms-tax-drag-tax">{`Tax ${inr(t.tax)}`}</span>
            <span className={`chip tabular-nums ${t.drag_points == null ? "text-warn" : "text-ink-muted"}`} title="Tax as points of the portfolio's opening value; needs the statement's opening value" data-testid="pms-tax-drag-points">{`Drag ${pct(t.drag_points)}`}</span>
            <span className="chip tabular-nums text-ink-muted" title={data.return_basis} data-testid="pms-tax-drag-return">{`Reported ${pct(t.reported_return)}${t.reported_return_rupees != null ? ` · ${inr(t.reported_return_rupees)}` : ""}`}</span>
            <span className={`chip tabular-nums ${t.after_tax_return == null ? "text-warn" : "text-ink-muted"}`} title="The reported return less the drag" data-testid="pms-tax-drag-after">{`After tax ${pct(t.after_tax_return)}`}</span>
            {(t.tax_incomplete ?? []).map((m: string) => <span key={m} className="chip text-warn" title="Not on the taxpayer's profile, so the tax is partial">{`${m.replace("_", " ")} not on file`}</span>)}
          </div>
          <div className="mt-1 flex flex-wrap gap-1.5">
            {BUCKETS.map(([k, label]) => <span key={k} className={`chip tabular-nums ${t.gains[k] < 0 ? "text-crit" : "text-ink-muted"}`} title="Realised in the year, a loss negative">{`${label} ${inr(t.gains[k])}`}</span>)}
            {t.set_off?.carry_forward && (t.set_off.carry_forward.short_term > 0 || t.set_off.carry_forward.long_term > 0) && (
              <span className="chip tabular-nums text-warn" title="Loss left after set-off within this taxpayer">{`Carry forward ${inr(t.set_off.carry_forward.short_term + t.set_off.carry_forward.long_term)}`}</span>
            )}
            {(t.not_stated ?? []).length > 0 && <span className="chip text-warn" title={(t.not_stated as string[]).join("; ")}>{`${t.not_stated.length} not stated`}</span>}
            {(t.clients ?? []).map((c: any) => (
              <span key={c.mandate_id} className="chip tabular-nums text-ink-muted" title={`${c.client}, ${c.source}: ${c.document}`} data-testid="pms-tax-drag-turnover">
                {c.turnover_ratio == null ? "Turnover not stated" : `Turnover ${c.turnover_ratio.toFixed(2)}x`}
              </span>
            ))}
          </div>
        </div>
      ))}
      {missing.map((c) => (
        <div key={c.mandate_id} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="pms-tax-drag-missing">
          <span className="mr-auto min-w-0 flex-1 text-sm text-ink">{c.client}</span>
          <span className="chip text-warn" title={c.message}>No statement: not assessed</span>
        </div>
      ))}
      {(data.clients ?? []).filter((c: any) => c.book_to_date).map((c: any) => (
        <div key={`book-${c.mandate_id}`} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="pms-tax-drag-book">
          <span className="mr-auto min-w-0 flex-1 text-xs text-ink-soft">{c.client}</span>
          <span className="chip tabular-nums text-ink-muted" title={c.book_to_date.basis}>{`Book ${c.book_to_date.tax_year} to date ${inr(c.book_to_date.net_total)}`}</span>
        </div>
      ))}
    </div>
  );
}

/** What the estimate leaves out, as chips: each item is visible, the whole sentence is its title. */
export function TaxDragCaveats({ data }: { data: any }) {
  const items: string[] = data.not_modelled ?? [];
  if (!items.length) return null;
  return (
    <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="pms-tax-drag-not-modelled">
      <span className="tile-label">Not modelled</span>
      {items.map((m) => <span key={m} className="chip max-w-[22rem] truncate text-ink-muted" title={m}>{m}</span>)}
    </div>
  );
}

export function PmsTaxDragCard({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="pms-tax-drag-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="tile-label mr-auto">PMS tax drag</span>
        <span className="chip text-ink-muted" title={(result.not_modelled ?? []).join("; ")} data-testid="pms-tax-drag-estimate">Estimate: for a qualified person to check</span>
        <span className="chip text-ink-muted" title={result.basis}>As recorded</span>
        {result.counts && <span className={`chip ${result.counts.not_assessed ? "text-warn" : "text-ok"}`}>{`${result.counts.not_assessed} not assessed`}</span>}
      </div>
      <PmsTaxDragRows data={result} />
      <TaxDragCaveats data={result} />
    </div>
  );
}
