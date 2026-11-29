import { money } from "@/lib/format";
import { SwitchRuleChip } from "./SwitchRuleChip";

// Systematic transfers from a liquid fund (B-439): figures, tables and chips only.

const SHOWN = 8;

const units = (n: number) => Number(n).toLocaleString("en-IN", { maximumFractionDigits: 3 });

function LoadChip({ load, ccy, title }: { load: any; ccy?: string; title?: string }) {
  if (!load || load.amount === null || load.amount === undefined) {
    return <span className="chip text-ink-muted" data-testid="stp-load" title={load?.needs ?? "Not worked for this household"}>exit load not assessed</span>;
  }
  return (
    <span className={`chip ${load.amount > 0 ? "text-warn" : "text-ink-muted"}`} data-testid="stp-load" title={[load.terms, title].filter(Boolean).join(". ")}>
      exit load {money(load.amount, ccy)}{load.amount > 0 ? " · not booked" : ""}
    </span>
  );
}

export function StpCard({ result }: { result: any }) {
  const ccy: string | undefined = result.currency || undefined;
  const rows: any[] = result.stps.slice(0, SHOWN);
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="stp-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">STPs</div>
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="chip text-ink-muted">{result.active} active</span>
          <span className="chip text-ink-muted">{money(result.monthly, ccy)} a month</span>
          <SwitchRuleChip rules={result.law} />
          <span className="chip text-ink-muted" title="Real NAVs and book entries; no registrar or exchange reached">paper venue</span>
        </div>
      </div>
      {rows.length === 0 && <div className="px-3 py-2"><span className="chip text-ink-muted">None on file</span></div>}
      {rows.map((r) => (
        <div key={r.id} className="border-b border-border-soft px-3 py-2 last:border-b-0" data-testid="stp-row">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <div className="text-sm text-ink">{r.source.scheme ?? r.source.fund} → {r.target.scheme ?? r.target.fund}</div>
              <div className="text-xs text-ink-muted">{r.account}</div>
            </div>
            <div className="text-right font-mono text-xs tabular-nums text-ink-muted">
              {money(r.amount, ccy)} · day {r.day_of_month}
              <div>{r.next_transfer ?? "—"}</div>
              {r.next_runs_on && <div data-testid="stp-runs-on" title={(r.next_waits_for ?? []).map((h: any) => `${h.day} ${h.name}`).join(", ") || result.calendar?.said}>runs {r.next_runs_on}</div>}
            </div>
          </div>
          <div className="mt-1 flex flex-wrap gap-1">
            {r.target.plan && <span className="chip text-ink-muted">{r.target.plan}</span>}
            {r.simulated && <span className="chip text-warn">simulated</span>}
            {r.status === "ended" && <span className="chip text-ink-muted" title={r.end_reason ?? undefined}>ended</span>}
            <span className="chip text-ink-muted">{r.transferred}/{r.tried} transferred</span>
            {r.gain !== null && <span className="chip text-ink-muted">gain booked {money(r.gain, ccy)}</span>}
            {r.held && (
              <span className={`chip ${r.held.covers === 0 ? "text-warn" : "text-ink-muted"}`} data-testid="stp-held"
                title={r.held.nav_on ? `NAV of ${r.held.nav_on}, held flat` : "No real NAV"}>
                {units(r.held.units)} units held{r.held.covers !== null ? ` · covers ${r.held.covers}` : " · not valued"}
              </span>
            )}
          </div>
          {r.history.length > 0 && (
            <div className="mt-2 overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="text-ink-muted">
                  <tr>
                    <th className="py-1 pr-2 text-left font-normal">Month</th>
                    <th className="py-1 pr-2 text-right font-normal">Redeemed</th>
                    <th className="py-1 pr-2 text-right font-normal">Bought</th>
                    <th className="py-1 pr-2 text-right font-normal">Gain</th>
                    <th className="py-1 text-left font-normal">Load and tax</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-soft">
                  {[...r.history].reverse().map((h: any) => h.status === "missed" ? (
                    <tr key={h.month} data-testid="stp-leg">
                      <td className="py-1 pr-2 font-mono text-ink-muted">{h.month}</td>
                      <td className="py-1" colSpan={4}><span className="chip text-crit" data-testid="stp-missed" title={h.reason}>missed, not retried</span></td>
                    </tr>
                  ) : (
                    <tr key={h.month} data-testid="stp-leg">
                      <td className="py-1 pr-2 font-mono text-ink-muted">{h.month}</td>
                      <td className="py-1 pr-2 text-right font-mono tabular-nums text-ink">
                        {money(h.redeem.gross, ccy)}
                        <div className="text-ink-muted" title={`NAV of ${h.redeem.nav_on}`}>{units(h.redeem.units)} at {h.redeem.nav}</div>
                      </td>
                      <td className="py-1 pr-2 text-right font-mono tabular-nums text-ink">
                        {money(h.purchase.gross, ccy)}
                        <div className="text-ink-muted" title={`NAV of ${h.purchase.nav_on}`}>{units(h.purchase.units)} at {h.purchase.nav}</div>
                      </td>
                      <td className="py-1 pr-2 text-right font-mono tabular-nums text-ink" data-testid="stp-gain">
                        {money(h.gain, ccy)}
                        {h.short_term_gain !== null && h.short_term_gain !== undefined && (
                          <div className="text-ink-muted" title="From the lots taken, oldest first, before fees">
                            short {money(h.short_term_gain, ccy)} · long {money(h.long_term_gain, ccy)}
                          </div>
                        )}
                      </td>
                      <td className="py-1">
                        <div className="flex flex-wrap gap-1">
                          <LoadChip load={h.exit_load} ccy={ccy} title={result.load_note} />
                          {(["redemption", "purchase"] as const).map((side) => h.stt?.[side] && (
                            <span key={side} className="chip text-ink-muted" title={h.stt[side].needs ?? "An estimate; no STT is booked"}>
                              STT {side}: {h.stt[side].amount === null ? "not assessed" : money(h.stt[side].amount, ccy)}
                            </span>
                          ))}
                          {(h.flags ?? []).length > 0 && <span className="chip text-warn" title={h.flags.join("; ")}>review</span>}
                          {(h.notes ?? []).length > 0 && <span className="chip text-ink-muted" title={h.notes.join("; ")}>note</span>}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      ))}
      {result.stps.length > SHOWN && (
        <div className="border-t border-border-soft px-3 py-1.5 text-xs text-ink-muted">+{result.stps.length - SHOWN} more</div>
      )}
    </div>
  );
}
