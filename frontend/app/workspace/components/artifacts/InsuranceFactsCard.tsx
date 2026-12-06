import { money } from "./ProtectionCard";

/** B-538: the insurance facts a person recorded from a document: a unit-linked policy's charge lines and the 2021 premium line,
 * commercial annuity quotes, a health policy's restoration, bonus and port, and an insurer's claim-settlement ratio.
 * Figures, tables and chips only. A fact not on file reads "not recorded", never nil. */

export interface ChargeLine { kind: string; basis: "percent_of_premium" | "percent_of_fund" | "amount_a_year"; value: number; label?: string }
export interface Charges { status: "recorded" | "not_recorded"; lines: ChargeLine[]; missing: string[]; above_cap: { kind: string; stated: number; cap: number }[] }
export interface UlipTax {
  status: "above" | "within" | "issued_before" | "not_assessed";
  aggregate?: number; threshold: number; from?: string; policies?: number; missing?: string[];
}
export interface InsurerRatio { status?: "not_recorded"; ratio_percent?: number; fiscal_year?: string; insurer?: string; line?: string; source_document?: string }

const words = (keys: string[] | undefined) => (keys ?? []).join(" · ").replace(/_/g, " ");

export function ratioText(r: InsurerRatio | undefined) {
  return r && r.ratio_percent != null ? `claims settled ${r.ratio_percent}% · ${r.fiscal_year}` : "claim-settlement ratio not recorded";
}

export function RatioChip({ ratio }: { ratio: InsurerRatio | undefined }) {
  const has = ratio?.ratio_percent != null;
  return (
    <span className={`chip tabular-nums ${has ? "text-ink-muted" : "text-warn"}`} title={has ? ratio?.source_document : undefined} data-testid="insurer-ratio">
      {ratioText(ratio)}
    </span>
  );
}

export function ChargeChips({ charges, tax }: { charges: Charges | null | undefined; tax: UlipTax | undefined }) {
  if (!charges) return null;
  const line = (l: ChargeLine) =>
    `${l.label ?? l.kind.replace(/_/g, " ")} ${l.basis === "amount_a_year" ? `${money(l.value)} a year` : `${l.value}% of ${l.basis === "percent_of_premium" ? "premium" : "fund"}`}`;
  return (
    <div className="mt-1.5 flex flex-wrap gap-1.5" data-testid="ulip-charges">
      {charges.status === "not_recorded"
        ? <span className="chip text-warn">charge lines not recorded</span>
        : (
          <>
            {charges.lines.map((l, i) => <span key={`${l.kind}${i}`} className="chip tabular-nums text-ink-muted">{line(l)}</span>)}
            {charges.missing.length > 0 && <span className="chip text-warn" data-testid="ulip-missing">{words(charges.missing)} not recorded</span>}
          </>
        )}
      {charges.above_cap.map((a) => (
        <span key={a.kind} className="chip tabular-nums text-warn" title="the cap is an assumed figure, not reviewed by counsel" data-testid="ulip-above-cap">
          fund management {a.stated}% is over the assumed cap of {a.cap}%
        </span>
      ))}
      {tax && <TaxChip tax={tax} />}
    </div>
  );
}

export function TaxChip({ tax }: { tax: UlipTax }) {
  const note = "the line is an assumed figure, not reviewed by counsel; no tax is worked out";
  if (tax.status === "above") return <span className="chip tabular-nums text-warn" title={note} data-testid="ulip-tax">premiums from {tax.from} {money(tax.aggregate)} a year · above {money(tax.threshold)}</span>;
  if (tax.status === "within") return <span className="chip tabular-nums text-ink-muted" title={note} data-testid="ulip-tax">premiums from {tax.from} {money(tax.aggregate)} a year · within {money(tax.threshold)}</span>;
  if (tax.status === "issued_before") return <span className="chip text-ink-muted" title={note} data-testid="ulip-tax">issued before {tax.from} · outside the 2021 line</span>;
  return <span className="chip text-warn" title={note} data-testid="ulip-tax">2021 premium line not assessed · {words(tax.missing)} not on file</span>;
}

export interface AnnuityQuote {
  id: string; person: string | null; insurer: string; variant: string; return_of_purchase_price: boolean; joint_life: boolean;
  joint_with: string | null; purchase_price: number | null; quoted_rate: number; quoted_on: string; source_document: string;
}

export function AnnuityTable({ rows }: { rows: AnnuityQuote[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" data-testid="annuity-quotes">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="px-3 py-1.5 font-medium">Person</th>
            <th className="px-3 py-1.5 font-medium">Insurer</th>
            <th className="px-3 py-1.5 font-medium">Terms as quoted</th>
            <th className="px-3 py-1.5 text-right font-medium">Rate</th>
            <th className="px-3 py-1.5 text-right font-medium">Price</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((a) => (
            <tr key={a.id} className="align-top">
              <td className="px-3 py-1.5 text-ink">{a.person ?? "—"}</td>
              <td className="px-3 py-1.5"><div className="text-ink">{a.insurer}</div><div className="text-xs text-ink-muted" title={a.source_document}>quoted {a.quoted_on}</div></td>
              <td className="px-3 py-1.5">
                <div className="flex flex-wrap gap-1">
                  <span className="chip text-ink-muted">{a.variant}</span>
                  <span className="chip text-ink-muted">{a.return_of_purchase_price ? "price returned" : "price not returned"}</span>
                  <span className="chip text-ink-muted">{a.joint_life ? `joint life${a.joint_with ? ` · ${a.joint_with}` : ""}` : "single life"}</span>
                </div>
              </td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">{a.quoted_rate}%</td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">{a.purchase_price != null ? money(a.purchase_price) : <span className="text-xs text-ink-muted">not on the quote</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function RatioTable({ rows }: { rows: InsurerRatio[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" data-testid="claim-ratios">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="px-3 py-1.5 font-medium">Insurer</th>
            <th className="px-3 py-1.5 font-medium">Line</th>
            <th className="px-3 py-1.5 text-right font-medium">Claims settled</th>
            <th className="px-3 py-1.5 text-right font-medium">Year</th>
            <th className="px-3 py-1.5 font-medium">Source</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((r) => (
            <tr key={`${r.insurer}${r.line}`}>
              <td className="px-3 py-1.5 text-ink">{r.insurer}</td>
              <td className="px-3 py-1.5 text-xs text-ink-muted">{r.line}</td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink">{r.ratio_percent}%</td>
              <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-muted">{r.fiscal_year}</td>
              <td className="max-w-[16rem] truncate px-3 py-1.5 text-xs text-ink-muted" title={r.source_document}>{r.source_document ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function InsuranceFactsBody({ result }: { result: any }) {
  const homes: any[] = Array.isArray(result?.households) ? result.households : result?.unit_linked ? [result] : [];
  const ulips = homes.flatMap((h) => (h.unit_linked ?? []).filter((p: any) => p.status === "in_force").map((p: any) => ({ ...p, home: h.household })));
  const annuities: AnnuityQuote[] = homes.flatMap((h) => h.annuities ?? []);
  const health = homes.flatMap((h) => (h.health ?? []).filter((p: any) => p.restoration || p.no_claim_bonus_percent != null || p.ported_from).map((p: any) => ({ ...p, home: h.household })));
  const ratios: InsurerRatio[] = Array.isArray(result?.ratios) ? result.ratios : [];
  const empty = !ulips.length && !annuities.length && !health.length && !ratios.length;
  return (
    <>
      {empty && <div className="px-3 py-2"><span className="chip text-warn" title="Not on file does not mean none">Nothing recorded</span></div>}
      {ulips.length > 0 && (
        <div className="divide-y divide-border-soft" data-testid="insurance-ulips">
          {ulips.map((p: any) => (
            <div key={p.policy_id} className="px-3 py-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-sm text-ink">{p.person}</span>
                {homes.length > 1 && <span className="text-xs text-ink-muted">{p.home}</span>}
                <span className="chip text-ink-muted">Unit-linked · {p.provider}</span>
                <RatioChip ratio={p.insurer_ratio} />
              </div>
              <ChargeChips charges={p.charges} tax={p.ulip_tax} />
            </div>
          ))}
        </div>
      )}
      {annuities.length > 0 && <div className="border-t border-border-soft"><AnnuityTable rows={annuities} /></div>}
      {health.length > 0 && (
        <div className="divide-y divide-border-soft border-t border-border-soft" data-testid="insurance-health">
          {health.map((p: any) => (
            <div key={p.id} className="flex flex-wrap items-center gap-1.5 px-3 py-2">
              <span className="text-sm text-ink">{p.provider}</span>
              <span className="chip text-ink-muted">{p.kind_label}</span>
              {p.restoration && <span className="chip text-ink-muted">restoration: {p.restoration}</span>}
              {p.no_claim_bonus_percent != null && <span className="chip tabular-nums text-ink-muted">no-claim bonus {p.no_claim_bonus_percent}% a year{p.no_claim_bonus_max_percent != null ? ` · up to ${p.no_claim_bonus_max_percent}%` : ""}</span>}
              {p.ported_from && <span className="chip text-ink-muted">ported from {p.ported_from}{p.ported_credit_months != null ? ` · ${p.ported_credit_months} months credited` : ""}</span>}
              <RatioChip ratio={p.insurer_ratio} />
            </div>
          ))}
        </div>
      )}
      {ratios.length > 0 && <div className="border-t border-border-soft"><RatioTable rows={ratios} /></div>}
    </>
  );
}

export function InsuranceFactsCard({ result }: { result: any }) {
  // A recorded ratio or quote is one fact; a read is a household's or the book's.
  const one: any = result?.ratio_percent != null && result?.insurer ? { ratios: [result] } : result?.quoted_rate != null ? { households: [{ annuities: [{ ...result, id: result.record_id, person: null, source_document: "" }] }] } : result;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="insurance-facts-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Insurance facts{result?.household ? ` · ${result.household}` : ""}</div>
        <span className="chip text-ink-muted">as recorded · nothing sold or recommended</span>
      </div>
      <InsuranceFactsBody result={one} />
      <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
        {Array.isArray(result?.law) && result.law.length > 0 && <span className="chip text-warn">assumed legal figures · not reviewed by counsel</span>}
        {Array.isArray(result?.not_modelled) && <span className="chip text-ink-muted">not modelled: {words(result.not_modelled.slice(0, 5))}</span>}
      </div>
    </div>
  );
}
