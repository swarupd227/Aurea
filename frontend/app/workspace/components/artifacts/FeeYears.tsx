import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

/** Every fee charged, by financial year, with performance fees taken from cash listed on their own, and where the firm
 * stands on GST (`aurea_core/fees_taken`, `aurea_core/gst`, B-506). */
export interface FeeYear {
  financial_year: string;
  currency: string;
  fees: number;
  gst: number;
  performance: number;
  total: number;
  taken: number;
}

export interface PerformanceFee {
  id: string;
  mandate_name: string | null;
  period_start: string;
  period_end: string;
  amount: number;
  currency: string;
  taken_on: string;
}

export interface GstStanding {
  applies: boolean;
  recorded: boolean;
  rate?: number | null;
  said?: string | null;
  gstin?: string | null;
  place_of_supply?: string | null;
}

export function GstChips({ gst }: { gst?: GstStanding | null }) {
  if (!gst?.applies) return null;
  if (!gst.recorded) return <span className="chip text-warn" data-testid="gst-none">no GSTIN on file · no GST line</span>;
  return (
    <>
      <span className="chip text-ink-muted" data-testid="gst-rate">GST {((gst.rate ?? 0) * 100).toFixed(0)}% · rate assumed, not reviewed</span>
      {gst.gstin && <span className="chip text-ink-muted" data-testid="gst-number">GSTIN {gst.gstin} · {gst.place_of_supply}</span>}
    </>
  );
}

const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const num = "px-3 py-1.5 text-right font-mono text-xs tabular-nums whitespace-nowrap";

export function FeeYearsTable({ years }: { years?: FeeYear[] }) {
  if (!years?.length) return null;
  const gst = years.some((y) => y.gst !== 0);
  const performance = years.some((y) => y.performance !== 0);
  return (
    <div className="overflow-x-auto" data-testid="fee-years">
      <table className="w-full text-sm">
        <thead>
          <tr className={head}>
            <th className="px-3 py-1.5 font-medium">Year</th>
            <th className="px-3 py-1.5 text-right font-medium">Fees</th>
            {gst && <th className="px-3 py-1.5 text-right font-medium">GST</th>}
            {performance && <th className="px-3 py-1.5 text-right font-medium">Performance</th>}
            <th className="px-3 py-1.5 text-right font-medium">Charged</th>
            <th className="px-3 py-1.5 text-right font-medium">Taken</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {years.map((y) => (
            <tr key={`${y.financial_year}-${y.currency}`}>
              <td className="px-3 py-1.5 font-mono text-xs text-ink whitespace-nowrap">{y.financial_year}</td>
              <td className={`${num} text-ink-muted`}>{money(y.fees, y.currency, 2)}</td>
              {gst && <td className={`${num} text-ink-muted`}>{money(y.gst, y.currency, 2)}</td>}
              {performance && <td className={`${num} text-ink-muted`}>{money(y.performance, y.currency, 2)}</td>}
              <td className={`${num} text-ink`}>{money(y.total, y.currency, 2)}</td>
              <td className={`${num} text-ink-muted`}>{money(y.taken, y.currency, 2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function PerformanceFeeTable({ rows }: { rows?: PerformanceFee[] }) {
  if (!rows?.length) return null;
  return (
    <div className="overflow-x-auto" data-testid="performance-fees">
      <table className="w-full text-sm">
        <thead>
          <tr className={head}>
            <th className="px-3 py-1.5 font-medium">Performance fee</th>
            <th className="px-3 py-1.5 font-medium">Taken on</th>
            <th className="px-3 py-1.5 text-right font-medium">Amount</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((p) => (
            <tr key={p.id}>
              <td className="px-3 py-1.5">
                <div className="text-ink">{p.mandate_name}</div>
                <div className="font-mono text-[10px] text-ink-muted">{reviewDay(p.period_start)} – {reviewDay(p.period_end)}</div>
              </td>
              <td className="px-3 py-1.5 font-mono text-xs text-ink-muted whitespace-nowrap">{reviewDay(p.taken_on)}</td>
              <td className={`${num} text-ink`}>{money(p.amount, p.currency, 2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export interface MandateFee {
  mandate_id: string;
  mandate_name: string;
  balance: number;
  fee_schedule_name: string | null;
  currency: string | null;
  annual_fee: number | null;
  fee_bps: number | null;
  terms_ended_on?: string | null;
}

/** Each mandate on its own schedule, shown where there is more than one reading to make. */
export function MandateFeeTable({ rows, currency }: { rows?: MandateFee[]; currency?: string | null }) {
  if (!rows?.length || (rows.length < 2 && rows.every((r) => r.annual_fee != null))) return null;
  return (
    <div className="overflow-x-auto" data-testid="mandate-fees">
      <table className="w-full text-sm">
        <thead>
          <tr className={head}>
            <th className="px-3 py-1.5 font-medium">Mandate</th>
            <th className="px-3 py-1.5 text-right font-medium">Balance</th>
            <th className="px-3 py-1.5 text-right font-medium">A year</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((m) => (
            <tr key={m.mandate_id}>
              <td className="px-3 py-1.5">
                <div className="text-ink">{m.mandate_name}</div>
                {m.fee_schedule_name && <div className="font-mono text-[10px] text-ink-muted">{m.fee_schedule_name}{m.fee_bps != null ? ` · ${m.fee_bps} bps` : ""}</div>}
              </td>
              <td className={`${num} text-ink-muted`}>{money(m.balance, currency ?? undefined)}</td>
              <td className={`${num} text-ink`}>
                {m.terms_ended_on ? <span className="chip text-ink-muted">terms ended {reviewDay(m.terms_ended_on)}</span>
                  : m.annual_fee == null ? <span className="chip text-warn">no rate on file</span> : money(m.annual_fee, m.currency ?? currency ?? undefined, 2)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
