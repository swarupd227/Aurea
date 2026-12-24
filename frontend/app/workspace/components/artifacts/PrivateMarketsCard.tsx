/** Private fund commitments (aurea_core/private_markets.py, B-590): each commitment as its documents state it, the
 * cash its calls need by year from the manager's own schedule, and this year's need against liquid assets less cash held
 * back. Figures, tables and chips; it moves no money. */
import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

export function PrivateMarketsCard({ result }: { result: any }) {
  const rows: any[] = result.commitments ?? [];
  const ccy = result.currency;
  const t = result.totals ?? {};
  const y = result.this_year ?? {};
  const pace: any[] = result.pacing?.by_year ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="private-markets-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Private commitments</div>
        <span className="chip text-ink-soft">{result.household}</span>
        <span className="chip tabular-nums text-ink-muted">{rows.length} on file</span>
        {t.not_valued > 0 && <span className="chip tabular-nums text-warn">{t.not_valued} not valued</span>}
        <span className="chip text-ink-muted">beside net worth, not in it</span>
      </div>
      {rows.length ? (
        <>
          <div className="grid grid-cols-2 gap-px border-b border-border-soft bg-border-soft cq-md:grid-cols-4">
            {[["Committed", t.committed], ["Called", t.called], ["Distributed", t.distributed], ["Unfunded", t.unfunded]].map(([label, v]) => (
              <div key={label as string} className="bg-surface px-3 py-2">
                <div className="text-xs text-ink-muted">{label}</div>
                <div className="font-mono text-sm tabular-nums text-ink">{money(v as number, ccy)}</div>
              </div>
            ))}
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm" data-testid="private-markets-table">
              <thead>
                <tr className="text-left text-xs text-ink-muted">
                  <th className="px-3 py-1.5 font-normal">Fund</th>
                  <th className="px-3 py-1.5 text-right font-normal">Committed</th>
                  <th className="px-3 py-1.5 text-right font-normal">Called</th>
                  <th className="px-3 py-1.5 text-right font-normal">Unfunded</th>
                  <th className="px-3 py-1.5 text-right font-normal">NAV</th>
                  <th className="px-3 py-1.5 font-normal">Open calls</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-soft">
                {rows.map((r) => (
                  <tr key={r.id} className={r.counted ? "" : "text-ink-muted"}>
                    <td className="px-3 py-1.5">
                      <div className="text-ink">{r.fund}</div>
                      <div className="flex flex-wrap gap-1 pt-0.5">
                        {r.vintage && <span className="chip tabular-nums text-ink-muted">{r.vintage}</span>}
                        {r.holder && <span className="chip text-ink-muted">{r.holder}</span>}
                        {!r.counted && <span className="chip text-warn">not counted · {r.why_not_counted}</span>}
                      </div>
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums">{money(r.committed, r.currency)}</td>
                    <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums">
                      {money(r.called, r.currency)}
                      {r.called_share != null && <span className="ml-1 text-ink-muted">{Math.round(r.called_share * 100)}%</span>}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums">{money(r.unfunded, r.currency)}</td>
                    <td className="whitespace-nowrap px-3 py-1.5 text-right font-mono text-xs tabular-nums">
                      {r.nav ? <>{money(r.nav.amount, r.currency)}<span className="ml-1 text-ink-muted">{reviewDay(r.nav.as_of)}</span></>
                        : <span className="chip text-warn">not assessed</span>}
                      {r.multiple != null && <div className="text-ink-muted" title="value plus distributions, over what was called">{r.multiple}×</div>}
                    </td>
                    <td className="px-3 py-1.5">
                      <div className="flex flex-wrap gap-1">
                        {(r.open_calls ?? []).map((c: any) => (
                          <span key={c.id} className={`chip tabular-nums ${c.overdue ? "text-crit" : "text-ink-soft"}`}>
                            {c.overdue ? "overdue · " : ""}{money(c.amount, r.currency)} · {c.due_on ? reviewDay(c.due_on) : "no date"}
                          </span>
                        ))}
                        {!(r.open_calls ?? []).length && <span className="chip text-ink-muted">none</span>}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="private-markets-pacing">
            <span className="text-xs text-ink-muted">Calls by year</span>
            {pace.map((p) => <span key={p.year} className="chip tabular-nums text-ink-soft">{p.year} · {money(p.need, ccy)}</span>)}
            {pace.length === 0 && !(result.pacing?.unscheduled > 0) && <span className="chip text-ink-muted">no call scheduled</span>}
            {result.pacing?.unscheduled > 0 && <span className="chip tabular-nums text-warn">{money(result.pacing.unscheduled, ccy)} callable · no schedule stated</span>}
          </div>
          <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="private-markets-liquidity">
            <span className="text-xs text-ink-muted">This year</span>
            <span className="chip tabular-nums">{money(y.need, ccy)} needed</span>
            <span className="chip tabular-nums text-ink-soft">{money(y.available, ccy)} available</span>
            <span className="chip tabular-nums text-ink-muted">{money(result.liquidity?.held_back, ccy)} held back</span>
            {y.short_by > 0 ? <span className="chip tabular-nums text-warn">short by {money(y.short_by, ccy)}</span>
              : y.need > 0 ? <span className="chip text-ok">covered</span> : <span className="chip text-ink-muted">no call due this year</span>}
          </div>
        </>
      ) : (
        <div className="px-3 py-2"><span className="chip text-ink-muted">none on file</span></div>
      )}
    </div>
  );
}
