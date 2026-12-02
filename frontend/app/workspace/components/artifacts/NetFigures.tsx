/** Net of fees beside gross, the fees taken, and each taxpayer's realised tax (B-508). Figures, tables and chips. */
import { money } from "@/lib/format";
import type { ReturnFigure } from "./ReturnFigures";

interface FeeLine {
  on: string;
  kind: "bill" | "performance" | "ledger";
  invoice_number: string | null;
  currency: string;
  taken: number;
  returned: number;
  net: number;
  gst: number | null;
  in_window: boolean;
}

export interface TaxpayerTax {
  taxpayer: string;
  realised: Record<string, number>;
  net_realised: number;
  exemption: { limit: number; used: number; left: number } | null;
  estimated_tax: { amount: number | null; status: "assessed" | "part" | "not_assessed" };
  needs: string[];
  residency: string | null;
}

export interface TaxBlock {
  applies: boolean;
  reason?: string;
  tax_year?: string;
  from?: string;
  to?: string;
  taxpayers: TaxpayerTax[];
}

export interface AfterCosts {
  basis: string;
  notes: string[];
  returns: {
    gross: { money: ReturnFigure; time: ReturnFigure };
    net: { money: ReturnFigure; time: ReturnFigure };
    drag: { money: number | null; time: number | null };
  };
  fees: {
    lines: FeeLine[];
    billed_not_taken: { currency: string; amount: number; bills: number }[];
    unmatched_returns: { on: string; amount: number; currency: string }[];
    gst_note: string | null;
  };
  tax: TaxBlock;
}

const pct = (n: number) => `${n > 0 ? "+" : ""}${(n * 100).toFixed(2)}%`;
const KIND = { bill: "Bill", performance: "Performance fee", ledger: "Fee on ledger" } as const;
const th = "px-3 py-1.5 font-medium";
const num = "px-3 py-1.5 text-right font-mono tabular-nums";

function Value({ f }: { f: ReturnFigure }) {
  return f.value !== null ? (
    <span className="font-mono tabular-nums text-ink">{pct(f.value)}</span>
  ) : (
    <span className="text-xs text-warn" title={f.reasons.join("; ")}>{f.status === "suppressed" ? "Suppressed" : "Not assessed"}</span>
  );
}

export function TaxByTaxpayer({ tax }: { tax: TaxBlock }) {
  if (!tax.applies) return tax.reason ? <div className="px-3 py-2"><span className="chip text-ink-muted">{tax.reason}</span></div> : null;
  return (
    <div className="overflow-x-auto" data-testid="tax-by-taxpayer">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className={th}>Taxpayer · {tax.tax_year}</th>
            <th className={`${th} text-right`}>Equity short</th>
            <th className={`${th} text-right`}>Equity long</th>
            <th className={`${th} text-right`}>Slab</th>
            <th className={`${th} text-right`}>Other long</th>
            <th className={`${th} text-right`}>Exemption used</th>
            <th className={`${th} text-right`}>Tax estimate</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {tax.taxpayers.map((t) => (
            <tr key={t.taxpayer} data-testid="tax-row">
              <td className="px-3 py-1.5 align-top text-ink">
                {t.taxpayer}
                <div className="mt-1 flex flex-wrap gap-1">
                  {t.needs.map((n) => <span key={n} className="chip text-warn">{n}</span>)}
                  {t.residency && <span className="chip text-warn">{t.residency}</span>}
                </div>
              </td>
              {["st_equity", "lt_equity", "st_slab", "lt_other"].map((b) => <td key={b} className={`${num} align-top text-ink`}>{money(t.realised[b], "INR")}</td>)}
              <td className={`${num} align-top text-ink`}>{t.exemption ? money(t.exemption.used, "INR") : "—"}</td>
              <td className={`${num} align-top text-ink`}>
                {t.estimated_tax.amount === null ? <span className="text-xs text-warn">Not assessed</span> : money(t.estimated_tax.amount, "INR")}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        <span className="chip text-ink-muted">Estimate</span>
        <span className="chip text-ink-muted">Per taxpayer, never netted</span>
        <span className="chip text-ink-muted">Realised {tax.from} → {tax.to}</span>
      </div>
    </div>
  );
}

export function NetFigures({ costs }: { costs: AfterCosts }) {
  const { returns: r, fees } = costs;
  const rows = [["Money-weighted", "money"], ["Time-weighted", "time"]] as const;
  return (
    <div data-testid="net-returns">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className={th}>Return</th>
            <th className={`${th} text-right`}>Gross</th>
            <th className={`${th} text-right`}>Net of fees</th>
            <th className={`${th} text-right`}>Fees, points</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map(([name, key]) => {
            const drag = r.drag[key];
            return (
              <tr key={key} data-testid={`net-row-${key}`}>
                <td className="px-3 py-1.5 text-ink">{name}</td>
                <td className="px-3 py-1.5 text-right"><Value f={r.gross[key]} /></td>
                <td className="px-3 py-1.5 text-right"><Value f={r.net[key]} /></td>
                <td className={`${num} text-ink-muted`}>{drag === null ? "—" : (drag * 100).toFixed(2)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>

      {fees.lines.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft" data-testid="fee-lines">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
                <th className={th}>Fee taken</th>
                <th className={`${th} text-right`}>Taken</th>
                <th className={`${th} text-right`}>Returned</th>
                <th className={`${th} text-right`}>Net</th>
                <th className={`${th} text-right`}>GST inside</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {fees.lines.map((f, i) => (
                <tr key={i}>
                  <td className="px-3 py-1.5 text-ink">
                    {f.on} · {KIND[f.kind]}{f.invoice_number ? ` ${f.invoice_number}` : ""}
                    {!f.in_window && <span className="chip ml-1 text-ink-muted">outside window</span>}
                  </td>
                  <td className={`${num} text-ink`}>{money(f.taken, f.currency, 2)}</td>
                  <td className={`${num} text-ink`}>{money(f.returned, f.currency, 2)}</td>
                  <td className={`${num} text-ink`}>{money(f.net, f.currency, 2)}</td>
                  <td className={`${num} text-ink-muted`}>{f.gst === null ? "—" : money(f.gst, f.currency, 2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        <span className="chip text-ink-muted">{costs.basis}</span>
        {fees.lines.length === 0 && <span className="chip text-ink-muted">No fee taken from cash</span>}
        {fees.gst_note && <span className="chip text-ink-muted">{fees.gst_note}</span>}
        {fees.billed_not_taken.map((b) => <span key={b.currency} className="chip text-warn">Billed, not taken {money(b.amount, b.currency, 2)}</span>)}
        {fees.unmatched_returns.map((u, i) => <span key={i} className="chip text-warn">Returned with no fee on file {money(u.amount, u.currency, 2)}</span>)}
        {costs.notes.map((n) => <span key={n} className="chip text-ink-muted">{n}</span>)}
      </div>

      <div className="border-t border-border-soft">
        <TaxByTaxpayer tax={costs.tax} />
      </div>
    </div>
  );
}
