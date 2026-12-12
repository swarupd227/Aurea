/** After-tax results (aurea_core/after_tax.py, B-585): over the last twelve months, the gains the taxable accounts realised
 * by term and the dividends, the estimated tax at the household's own rates as a range (whether dividends are qualified is
 * not on file), and the return before tax beside the return after it. An estimate; tables and chips. */
import { money } from "@/lib/format";

const usd = (v: number | null | undefined) => (v == null ? "—" : money(v, "USD"));
const pct = (v: number | null | undefined, d = 1) => (v == null ? "—" : `${(v * 100).toFixed(d)}%`);

function Row({ label, value, muted = false, testId }: { label: string; value: React.ReactNode; muted?: boolean; testId?: string }) {
  return (
    <tr data-testid={testId}>
      <td className="px-3 py-1.5 text-ink">{label}</td>
      <td className={`whitespace-nowrap px-3 py-1.5 text-right font-mono text-xs tabular-nums ${muted ? "text-ink-muted" : "text-ink"}`}>{value}</td>
    </tr>
  );
}

export function HouseholdAfterTaxChips({ result }: { result: any }) {
  const r = result.rates;
  return (
    <>
      <span className="chip text-ink-muted">estimate</span>
      {result.window && <span className="chip tabular-nums text-ink-muted">{result.window.from} to {result.window.to}</span>}
      {result.status !== "assessed" && <span className="chip text-warn">not assessed</span>}
      {r && <span className="chip tabular-nums text-ink-muted">{r.return_year} return · ordinary {pct(r.ordinary, 0)} · long-term {pct(r.long_term, 0)}{r.niit ? ` · NIIT ${pct(r.niit)}` : ""}</span>}
      {result.accounts && <span className="chip tabular-nums text-ink-muted">{result.accounts.taxable} taxable · {result.accounts.sheltered} sheltered</span>}
      {(result.assumed ?? []).map((a: string) => <span key={a} className="chip text-warn">{a}</span>)}
    </>
  );
}

export function HouseholdAfterTaxTable({ result }: { result: any }) {
  const b = result.book ?? {};
  const t = result.tax ?? {};
  const a = result.after_tax ?? {};
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" data-testid="after-tax-table">
        <tbody className="divide-y divide-border-soft">
          <Row label="Short-term gains realised" value={usd(b.short_term)} muted />
          <Row label="Long-term gains realised" value={usd(b.long_term)} muted />
          <Row label="Dividends and distributions" value={usd(b.dividends)} muted />
          <Row label="Estimated tax" value={`${usd(t.tax_low)} to ${usd(t.tax_high)}`} testId="after-tax-tax" />
          {t.loss_carried_forward > 0 && <Row label="Loss carried forward" value={usd(t.loss_carried_forward)} muted />}
          <Row label="Return before tax" value={pct(result.before_tax)} />
          <Row label="Return after tax" value={a.low == null ? "—" : `${pct(a.low)} to ${pct(a.high)}`} testId="after-tax-return" />
        </tbody>
      </table>
      {b.unlotted > 0 && <div className="px-3 py-2"><span className="chip text-warn">{b.unlotted} sale(s) with no lots on file · left out</span></div>}
    </div>
  );
}

export function HouseholdAfterTaxCard({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="after-tax-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">After tax · {result.household}</div>
        <HouseholdAfterTaxChips result={result} />
      </div>
      {result.status === "assessed"
        ? <HouseholdAfterTaxTable result={result} />
        : <div className="px-3 py-2 text-xs text-ink-muted">{result.reason}</div>}
      {(result.not_modelled ?? []).length > 0 && (
        <div className="flex flex-wrap gap-1 border-t border-border-soft px-3 py-2">
          {result.not_modelled.map((k: string) => <span key={k} className="chip text-ink-muted">{k.replace(/_/g, " ")} not modelled</span>)}
        </div>
      )}
    </div>
  );
}
