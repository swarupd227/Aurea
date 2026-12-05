import { firmLocale, mandateUnder } from "@/lib/format";

/** An adviser family's yearly fee cap as it reads on its bills, from `aurea_core/fee_gates.family_caps` (B-501). */
export interface FeeCap {
  year: string | null;
  cap: number | null;
  basis: string;
  billed_this_year: number | null;
  this_bill: number | null;
  yearly_charge: number | null;
  second_opinion_fee: number | null;
  over: boolean;
  exempt: boolean;
  excludes_gst?: boolean;
  members: string[];
  households: string[];
  household_ids: string[];
  mandates?: string[];
  figures: { key: string; label: string; source: string; as_of: string; status: string }[];
}

/** A fee already taken that a check now in force would not have let go. Listed for a person; nothing is rewritten. */
export interface TakenWithoutGate {
  id: string;
  number: string | null;
  mandate_name: string;
  household_name: string | null;
  amount: number;
  currency: string;
  taken_on: string | null;
  why: string[];
}

const figure = (n: number | null | undefined) => (n == null ? "—" : n.toLocaleString(firmLocale(), { maximumFractionDigits: 0 }));
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";

export function FeeCapTable({ caps }: { caps: FeeCap[] }) {
  if (!caps.length) return null;
  const law = caps.flatMap((c) => c.figures).filter((f, n, all) => all.findIndex((x) => x.key === f.key) === n);
  return (
    <div className="overflow-x-auto" data-testid="billing-fee-caps">
      <table className="w-full text-sm">
        <thead>
          <tr className={head}>
            <th className="px-3 py-1.5 font-medium">Family fee cap</th>
            <th className="px-3 py-1.5 text-right font-medium">Cap</th>
            <th className="px-3 py-1.5 text-right font-medium">Billed</th>
            <th className="px-3 py-1.5 text-right font-medium">This bill</th>
            <th className="px-3 py-1.5 text-right font-medium">A year</th>
            <th className="px-3 py-1.5 font-medium">Standing</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {caps.map((c) => (
            <tr key={`${c.households.join()}-${c.mandates?.join()}-${c.year}-${c.exempt}-${c.cap}`}>
              <td className="px-3 py-1.5">
                <div className="text-ink">{c.households.join(", ")}</div>
                {!!c.mandates?.length && <div className="text-xs text-ink-muted" data-testid="fee-cap-mandates">{c.mandates.join(", ")}</div>}
                <div className="font-mono text-[10px] text-ink-muted">{c.year ? `${c.year} · ` : ""}{c.basis}</div>
              </td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">{figure(c.cap)}</td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted">{figure(c.billed_this_year)}</td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted">{figure(c.this_bill)}</td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted">{figure(c.yearly_charge)}</td>
              <td className="px-3 py-1.5">
                <div className="flex flex-wrap gap-1">
                  <span className={`chip ${c.exempt ? "text-ink-muted" : c.over ? "text-crit" : "text-ok"}`}>
                    {c.exempt ? "not capped" : c.over ? "over the cap" : "within"}
                  </span>
                  {!!c.second_opinion_fee && <span className="chip text-ink-muted">second opinion {figure(c.second_opinion_fee)}</span>}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        {caps.some((c) => c.excludes_gst) && <span className="chip text-ink-muted" data-testid="fee-cap-excludes-gst">excludes GST · unreviewed</span>}
        {law.map((f) => (
          <span key={f.key} className="chip text-ink-muted" title={f.source}>{f.label} · as of {f.as_of} · unreviewed</span>
        ))}
      </div>
    </div>
  );
}

export function TakenWithoutGateTable({ rows }: { rows: TakenWithoutGate[] }) {
  if (!rows.length) return null;
  return (
    <div className="overflow-x-auto" data-testid="billing-taken-without-gate">
      <table className="w-full text-sm">
        <thead>
          <tr className={head}>
            <th className="px-3 py-1.5 font-medium">Taken without a check</th>
            <th className="px-3 py-1.5 font-medium">Taken on</th>
            <th className="px-3 py-1.5 text-right font-medium">Amount</th>
            <th className="px-3 py-1.5 font-medium">Missing</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((r) => (
            <tr key={r.id}>
              <td className="px-3 py-1.5">
                <div className="text-ink">{r.number}</div>
                <div className="text-xs text-ink-muted">{r.household_name ?? r.mandate_name}{mandateUnder(r.household_name, r.mandate_name) && ` · ${r.mandate_name}`}</div>
              </td>
              <td className="px-3 py-1.5 font-mono text-xs text-ink-muted whitespace-nowrap">{r.taken_on}</td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums whitespace-nowrap text-ink">
                {r.currency} {r.amount.toLocaleString(firmLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
              </td>
              <td className="px-3 py-1.5">
                <div className="flex flex-wrap gap-1">
                  {r.why.map((w) => <span key={w} className="chip text-warn">{w}</span>)}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
