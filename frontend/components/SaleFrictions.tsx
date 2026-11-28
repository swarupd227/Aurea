import { money, units as fmtUnits } from "@/lib/format";
import { CounselChip } from "@/app/workspace/components/artifacts/GovernanceCard";

/** India: what trading costs besides tax (B-434): exit load, securities transaction tax, the short-term lots a sale takes
 *  and what waiting changes at today's price held flat. Figures, tables and chips only: a reason is a chip's title. */

const inr = (v: number | null | undefined) => (v == null ? "—" : money(v, "INR", 2));
const pct = (v: number) => `${+(v * 100).toFixed(4)}%`;
const LOTS_SHOWN = 8;

function LoadChip({ load }: { load: any }) {
  if (load.state === "purchase") return <span className="chip text-ink-muted" title="The units bought carry the scheme's terms">buys carry: {load.terms}</span>;
  const [text, tone] =
    load.state === "charged" ? [`exit load ${inr(load.amount)}`, "text-warn"]
    : load.state === "free" ? ["exit load nil today", "text-ok"]
    : load.state === "none" ? ["exit load: none stated", "text-ink-muted"]
    : load.state === "exchange" ? ["no fund load (exchange)", "text-ink-muted"]
    : ["exit load not assessed", "text-warn"];
  return <span className={`chip tabular-nums ${tone}`} title={load.needs ?? [load.terms, load.document].filter(Boolean).join(" · ")} data-testid="sale-friction-load">{text}</span>;
}

function SttChip({ stt }: { stt: any }) {
  return stt.amount != null
    ? <span className="chip tabular-nums" title={stt.said} data-testid="sale-friction-stt">STT {inr(stt.amount)} · {pct(stt.rate)}</span>
    : <span className="chip text-warn" title={stt.needs} data-testid="sale-friction-stt">STT not assessed</span>;
}

function Lots({ rows }: { rows: any[] }) {
  const shown = rows.filter((l) => l.short_term || l.load_rate !== 0);
  if (!shown.length) return null;
  return (
    <table className="w-full text-xs" data-testid="sale-friction-lots">
      <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
        <th className="py-1 font-medium">Lot bought</th><th className="py-1 text-right font-medium">Units</th>
        <th className="py-1 text-right font-medium">Gain</th><th className="py-1 text-right font-medium">Load today</th>
        <th className="py-1 text-right font-medium">Load-free</th><th className="py-1 text-right font-medium">Long-term</th>
      </tr></thead>
      <tbody className="divide-y divide-border-soft font-mono tabular-nums">
        {shown.slice(0, LOTS_SHOWN).map((l, i) => (
          <tr key={`${l.acquired_on}-${i}`}>
            <td className="py-1 text-ink-soft">{l.acquired_on}</td>
            <td className="py-1 text-right text-ink-muted">{fmtUnits(l.units)}</td>
            <td className="py-1 text-right text-ink-muted">{inr(l.gain)}</td>
            <td className={`py-1 text-right ${l.load_rate ? "text-warn" : "text-ink-muted"}`}>{l.load_rate == null ? "not assessed" : l.load_rate ? inr(l.load_today) : "nil"}</td>
            <td className="py-1 text-right text-ink-muted">{l.load_rate == null ? "—" : l.load_rate ? l.load_free_on ?? "never" : "now"}</td>
            <td className={`py-1 text-right ${l.short_term ? "text-warn" : "text-ink-muted"}`}>{!l.short_term ? "now" : l.long_term_from ?? "never"}</td>
          </tr>
        ))}
        {shown.length > LOTS_SHOWN && <tr><td colSpan={6} className="py-1"><span className="chip text-ink-muted">+{shown.length - LOTS_SHOWN} more lots</span></td></tr>}
      </tbody>
    </table>
  );
}

function Waits({ row }: { row: any }) {
  if (!row.waits?.length) return null;
  return (
    <table className="w-full text-xs" data-testid="sale-friction-waits">
      <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
        <th className="py-1 font-medium">If sold</th><th className="py-1 text-right font-medium">Exit load</th>
        <th className="py-1 text-right font-medium">Short-term units</th><th className="py-1 text-right font-medium">Tax, this sale</th>
        <th className="py-1 text-right font-medium">Change</th>
      </tr></thead>
      <tbody className="divide-y divide-border-soft font-mono tabular-nums">
        <tr>
          <td className="py-1 text-ink-soft">today</td>
          <td className="py-1 text-right text-ink-muted">{inr(row.exit_load.amount)}</td>
          <td className="py-1 text-right text-ink-muted">{fmtUnits(row.short_term?.units ?? 0)}</td>
          <td className="py-1 text-right text-ink-muted" title={row.tax_needs ?? undefined}>{row.tax_today == null ? "not assessed" : inr(row.tax_today)}</td>
          <td />
        </tr>
        {row.waits.map((w: any) => (
          <tr key={w.on}>
            <td className="py-1 text-ink-soft">{w.on}</td>
            <td className="py-1 text-right text-ink">{inr(w.exit_load)}</td>
            <td className="py-1 text-right text-ink-muted">{fmtUnits(w.short_term_units)}</td>
            <td className="py-1 text-right text-ink" title={w.tax_needs ?? undefined}>{w.tax == null ? "not assessed" : inr(w.tax)}</td>
            <td className={`py-1 text-right ${w.tax_change == null ? "text-ink-muted" : w.tax_change < 0 ? "text-ok" : w.tax_change > 0 ? "text-warn" : "text-ink-muted"}`}>
              {w.tax_change == null ? "—" : `${w.tax_change > 0 ? "+" : ""}${inr(w.tax_change)}`}
            </td>
          </tr>
        ))}
        {row.waits_not_shown > 0 && <tr><td colSpan={5} className="py-1"><span className="chip text-ink-muted">+{row.waits_not_shown} more dates</span></td></tr>}
      </tbody>
    </table>
  );
}

/** The set's totals as chips. A total of nothing assessed is not nil. */
export function FrictionTotals({ found }: { found: any }) {
  const t = found?.totals;
  if (!t) return null;
  return (
    <div className="flex flex-wrap items-center gap-1" data-testid="sale-frictions-totals">
      {t.sales > 0 && t.exit_load != null && <span className={`chip tabular-nums ${t.exit_load > 0 ? "text-warn" : ""}`}>exit load {inr(t.exit_load)}</span>}
      {t.exit_load_not_assessed > 0 && <span className="chip text-warn tabular-nums">exit load not assessed: {t.exit_load_not_assessed}</span>}
      {t.stt != null && <span className="chip tabular-nums">STT {inr(t.stt)}</span>}
      {t.stt_not_assessed > 0 && <span className="chip text-warn tabular-nums">STT not assessed: {t.stt_not_assessed}</span>}
      {t.sales_with_short_term > 0 && <span className="chip text-warn tabular-nums">short-term in {t.sales_with_short_term} sale(s)</span>}
      {t.lots_not_assessed > 0 && <span className="chip text-warn tabular-nums">lots not assessed: {t.lots_not_assessed}</span>}
      {t.next_clear_on && <span className="chip text-ink-muted tabular-nums">next clears {t.next_clear_on}</span>}
    </div>
  );
}

/** What a hold on loaded units kept out of a proposal's orders. */
export function LoadHeld({ hold }: { hold: any }) {
  if (!hold) return null;
  return (
    <div className="flex flex-wrap gap-1" data-testid="load-held">
      <span className="chip text-ink-muted" title={hold.reason}>holds loaded units</span>
      {(hold.held ?? []).map((h: any) => (
        <span key={h.holding_id} className="chip text-warn tabular-nums" title={h.why}>{h.symbol} {fmtUnits(h.units)} held · {inr(h.value)}</span>
      ))}
    </div>
  );
}

export function SaleFrictions({ found, compact = false }: { found: any; compact?: boolean }) {
  if (!found?.orders?.length) return null;
  return (
    <div className="space-y-2" data-testid="sale-frictions">
      <div className="flex flex-wrap items-center gap-1">
        <FrictionTotals found={found} />
        <span className="chip text-ink-muted tabular-nums" title={found.basis}>{found.price_note} · {found.as_of}</span>
        <span className="chip text-ink-muted" title={(found.not_modelled ?? []).join(" · ")}>estimate</span>
        {found.orders_changed > 0 && <span className="chip text-warn">{found.orders_changed} order(s) changed since</span>}
        {found.law?.length > 0 && <span className="chip text-ink-muted" title={found.law.map((f: any) => f.source).join(" · ")}>STT rates from a research note</span>}
        {/* Counsel's word on those rates, one chip for each state among them. */}
        {Array.from(new Map((found.law ?? []).filter((f: any) => f.counsel).map((f: any) => [f.counsel.state, f.counsel])).values())
          .map((c: any) => <CounselChip key={c.state} counsel={c} />)}
      </div>
      {found.orders.map((r: any) => (
        <div key={`${r.side}-${r.instrument_id}-${r.account_id}`} className="space-y-1 border-t border-border-soft pt-1.5" data-testid="sale-friction">
          <div className="flex flex-wrap items-center gap-1">
            <span className={`mr-1 font-mono text-xs ${r.side === "sell" ? "text-crit" : "text-ok"}`}>{r.side === "sell" ? "Sell" : "Buy"} {fmtUnits(r.quantity)} {r.symbol}</span>
            <span className="text-xs text-ink-muted">{r.account}</span>
            {r.price == null && <span className="chip text-warn">no real price</span>}
            <LoadChip load={r.exit_load} />
            <SttChip stt={r.stt} />
            {r.short_term && <span className="chip text-warn tabular-nums" data-testid="sale-friction-short">
              short-term {fmtUnits(r.short_term.units)} units · {r.short_term.lots} lot(s){r.short_term.gain != null ? ` · ${inr(r.short_term.gain)}` : ""}
              {r.short_term.clears_from ? ` · long-term ${r.short_term.clears_from}${r.short_term.clears_to !== r.short_term.clears_from ? ` to ${r.short_term.clears_to}` : ""}` : ""}
            </span>}
            {r.short_term?.never_long_units > 0 && <span className="chip text-ink-muted tabular-nums">{fmtUnits(r.short_term.never_long_units)} never long-term</span>}
            {r.lots_needs && <span className="chip text-warn" title={r.lots_needs}>lots not assessed</span>}
            {r.long_term_from_if_bought_today && <span className="chip text-ink-muted tabular-nums">long-term from {r.long_term_from_if_bought_today}</span>}
          </div>
          {!compact && r.lots && <Lots rows={r.lots} />}
          {!compact && <Waits row={r} />}
        </div>
      ))}
    </div>
  );
}
