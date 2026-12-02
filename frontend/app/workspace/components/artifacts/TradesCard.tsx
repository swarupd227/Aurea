import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";
import { TaxByTaxpayer } from "./NetFigures";

/** The settlement chip, with the recorded holidays the day passed over beside it (B-468). */
export function SettlementChip({ t }: { t: any }) {
  if (!(t.holidays?.length > 0) || (t.settlement !== "settled" && t.settlement !== "unsettled")) return <SettlementState t={t} />;
  return (
    <span className="inline-flex flex-wrap gap-1">
      <SettlementState t={t} />
      <span className="chip tabular-nums text-ink-muted" data-testid="trade-holiday" title={`${t.holidays.map((h: any) => `${h.day} ${h.name}`).join(", ")}. ${t.settle_basis}`}>
        {t.holidays.length} holiday{t.holidays.length === 1 ? "" : "s"}
      </span>
    </span>
  );
}

/** Where a filled order stands: only one the book took reads settled. A break's reason is its chip's title. */
function SettlementState({ t }: { t: any }) {
  if (t.settlement === "break") {
    return <span className="chip text-crit" title={t.break_reason ?? "Filled at the venue and refused by the book"} data-testid="trade-break">settlement break</span>;
  }
  if (t.settlement === "not_booked") {
    return <span className="chip text-warn" title="Filled, with no book entry on record" data-testid="trade-not-booked">not booked</span>;
  }
  if (t.settlement === "settled") return <span className="chip text-ok" data-testid="trade-settled" title={t.settle_basis ?? undefined}>settled {reviewDay(t.settles_on)}</span>;
  if (t.settlement === "unsettled") return <span className="chip text-ink-muted" data-testid="trade-due" title={t.settle_basis ?? undefined}>{t.settles_on ? `due ${reviewDay(t.settles_on)}` : "no settlement date"}</span>;
  return <span className="chip text-ink-muted">{t.status.replace(/_/g, " ")}</span>;
}

/** A mutual fund order's order date and NAV date apart, with its rail, where a person recorded them. */
export function NavChips({ mf }: { mf: any }) {
  if (!mf) return null;
  return (
    <span className="flex flex-wrap gap-1" data-testid="trade-nav">
      <span className="chip tabular-nums text-ink-muted" title={`Taken at ${mf.order_time}`}>order {reviewDay(mf.order_on)}</span>
      <span className="chip tabular-nums text-ink-muted" title="As the registrar reports it">NAV {reviewDay(mf.nav_date)}</span>
      <span className="chip text-ink-muted" title={mf.folio ? `${mf.rta_label}, folio ${mf.folio}` : mf.rta_label}>{mf.rail_label}</span>
      {mf.nav_state === "differs" && <span className="chip text-crit" title={`The cut-off rule gives ${mf.expected_nav_date}`}>NAV day differs</span>}
      {mf.nav_state === "not_assessed" && <span className="chip text-warn">NAV day not assessed</span>}
    </span>
  );
}

export function TradesCard({ result }: { result: any }) {
  const s = result.summary;
  // Breaks first, so none sits below the rows the card shows.
  const rows: any[] = [...result.trades].sort((a: any, b: any) => Number(b.settlement === "break") - Number(a.settlement === "break"));
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="trades-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Trades, last {result.days} days</div>
        <div className="flex flex-wrap gap-1.5">
          <span className="chip text-ink-muted">{s.filled} filled</span>
          {s.settlement_breaks > 0 && <span className="chip text-crit" data-testid="trades-card-breaks">{s.settlement_breaks} settlement break{s.settlement_breaks === 1 ? "" : "s"}</span>}
          {s.unsettled > 0 && <span className="chip text-warn">{s.unsettled} unsettled</span>}
          {s.not_booked > 0 && <span className="chip text-warn">{s.not_booked} not booked</span>}
          {s.nav_breaks > 0 && <span className="chip text-crit">{s.nav_breaks} NAV day differs</span>}
          <span className="chip text-ink-muted">{s.direct} direct</span>
          {result.paper_venue && <span className="chip text-ink-muted">paper venue</span>}
        </div>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <tbody className="divide-y divide-border-soft">
            {rows.slice(0, 6).map((t: any) => (
              <tr key={t.id}>
                <td className="px-3 py-1.5 font-mono text-xs text-ink">{t.side.toUpperCase()} {t.quantity} {t.symbol}{t.mf && <div className="mt-1 font-sans"><NavChips mf={t.mf} /></div>}</td>
                <td className="px-3 py-1.5 text-xs text-ink-muted">{t.client}</td>
                <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-muted">{t.gross ? money(t.gross) : "—"}</td>
                <td className="px-3 py-1.5 text-xs"><SettlementChip t={t} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function TaxDocumentsCard({ result }: { result: any }) {
  const rows: any[] = Array.isArray(result?.households) ? result.households : [result];
  const expected = rows.flatMap((r) => (r.expected ?? []).map((e: any) => ({ ...e, client: r.household })));
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="tax-documents-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Tax documents {result.tax_year_label}</div>
        <span className="chip text-ink-muted">not the official form</span>
      </div>
      {expected.length === 0 ? <div className="px-3 py-2"><span className="chip text-ink-muted">none expected</span></div> : (
        <div className="divide-y divide-border-soft">
          {expected.slice(0, 8).map((e, i) => (
            <div key={i} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5">
              <span className="text-sm text-ink">{e.client}</span>
              <span className="text-xs text-ink-muted">{e.label} · {e.issuer}</span>
              <span className={`chip ${e.status === "received" ? "text-ok" : e.status === "overdue" ? "text-crit" : "text-ink-muted"}`}>{e.status}</span>
            </div>
          ))}
        </div>
      )}
      {result.by_taxpayer && (
        <div className="border-t border-border-soft">
          <TaxByTaxpayer tax={result.by_taxpayer} />
        </div>
      )}
    </div>
  );
}
