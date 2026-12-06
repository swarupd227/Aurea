"use client";

import { money } from "@/lib/format";

// A listed bond's facts and a REIT or InvIT distribution's parts (B-541). Figures and chips only: the agent's message carries the
// sentences, and every source and caveat is a chip's title. A rating and a yield are what a person recorded, never fetched.

const inr = (v: number) => money(v, "INR");
const PARTS: Record<string, string> = { interest: "Interest", dividend: "Dividend", repayment_of_capital: "Repayment of capital", other: "Other" };

/** One bond: its value, its coupon and stated yield, its rating with agency and date, its platform, and each fact not on file. */
export function BondRows({ bonds }: { bonds: any[] }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="bond-facts">
      {bonds.map((b) => (
        <div key={b.id} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="bond-fact" title={b.note ?? b.document}>
          <span className="mr-auto text-sm text-ink">{b.issuer ?? b.label ?? "Listed bond"}{b.isin ? ` · ${b.isin}` : ""}{b.owner ? ` · ${b.owner}` : ""}</span>
          {b.institution && <span className="chip text-ink-muted">{b.institution}</span>}
          {b.value != null && <span className="chip tabular-nums text-ink-muted" title={b.value_on ? `As at ${b.value_on}` : undefined}>{inr(b.value)}</span>}
          {b.face_value != null && <span className="chip tabular-nums text-ink-muted" title="Face value of one bond">{`Face ${inr(b.face_value)}${b.units != null ? ` x ${b.units}` : ""}`}</span>}
          {b.coupon_rate != null && <span className="chip tabular-nums text-ink-muted" title="Coupon as the document states it">{`Coupon ${b.coupon_rate}%`}</span>}
          {b.annual_coupon != null && <span className="chip tabular-nums text-ink-muted" title="Face value x bonds x coupon">{`${inr(b.annual_coupon)} a year`}</span>}
          {b.stated_yield != null && <span className="chip tabular-nums text-ink-muted" title="Stated by the document; not worked out here" data-testid="bond-yield">{`Yield ${b.stated_yield}%`}</span>}
          {b.rating
            ? <span className={`chip tabular-nums ${b.rating.age_days > 365 ? "text-warn" : "text-ink-muted"}`} data-testid="bond-rating" title={`Given ${b.rating.age_days} days ago`}>{`${b.rating.rating} · ${b.rating.agency} · ${b.rating.rated_on}`}</span>
            : <span className="chip text-warn" data-testid="bond-rating-missing" title="No rating recorded from a document">Rating not assessed</span>}
          {b.maturity_on && <span className={`chip tabular-nums ${b.matured ? "text-warn" : "text-ink-muted"}`} title="Maturity day">{b.matured ? `Matured ${b.maturity_on}` : `Matures ${b.maturity_on}`}</span>}
          {b.platform && <span className="chip text-ink-muted" title={b.bought_on ? `Bought ${b.bought_on}` : "The platform it was bought on"}>{b.platform}</span>}
          {(b.not_assessed ?? []).filter((x: string) => x !== "rating").map((x: string) => <span key={x} className="chip text-warn" data-testid="bond-not-assessed" title={b.note}>{`${x}: not assessed`}</span>)}
        </div>
      ))}
    </div>
  );
}

/** Each distribution split into its parts, and the totals by tax year. */
export function DistributionRows({ rows, years }: { rows: any[]; years?: any[] }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="reit-distributions">
      {rows.map((r) => (
        <div key={r.id} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="reit-distribution" title={r.document}>
          <span className="mr-auto text-sm text-ink">{r.unit_name} · {r.trust}{r.owner ? ` · ${r.owner}` : ""}</span>
          <span className="chip tabular-nums text-ink-muted">{r.paid_on}</span>
          {Object.keys(PARTS).filter((k) => r.parts[k] > 0).map((k) => (
            <span key={k} className="chip tabular-nums text-ink-muted" data-testid={`dist-${k}`} title={`${PARTS[k]}: ${r.shares[k]}% of the distribution`}>{`${PARTS[k]} ${inr(r.parts[k])}`}</span>
          ))}
          <span className="chip tabular-nums text-ink" data-testid="dist-total">{inr(r.total)}</span>
          {r.corrects_id && <span className="chip text-warn" title={r.reason}>Corrected</span>}
        </div>
      ))}
      {(years ?? []).map((y) => (
        <div key={y.label} className="flex flex-wrap items-center gap-1.5 px-3 py-1" data-testid="dist-year">
          <span className="mr-auto text-xs text-ink-soft">Tax year {y.label}</span>
          {Object.keys(PARTS).filter((k) => y.parts[k] > 0).map((k) => <span key={k} className="chip tabular-nums text-ink-muted">{`${PARTS[k]} ${inr(y.parts[k])}`}</span>)}
          <span className="chip tabular-nums text-ink-muted">{inr(y.total)}</span>
        </div>
      ))}
    </div>
  );
}

function Group({ label }: { label: string }) {
  return <div className="tile-label border-t border-border-soft px-3 pb-0.5 pt-2 first:border-t-0">{label}</div>;
}

/** The bonds and the distributions as one block. A bond line from the savings view carries its facts under `bond`. */
export function BondsReits({ bonds, distributions, years }: { bonds: any[]; distributions: any[]; years?: any[] }) {
  return (
    <div data-testid="bonds-reits">
      {bonds.length > 0 && <><Group label="Listed bonds" /><BondRows bonds={bonds} /></>}
      {distributions.length > 0 && <><Group label="REIT and InvIT distributions" /><DistributionRows rows={distributions} years={years} /></>}
    </div>
  );
}

/** A tool result for the conversation: the reading, a bond just recorded, or a distribution just recorded. */
export function BondsReitsCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2"><span className="chip text-ink-muted">Not an Indian firm</span></div>;
  }
  const holdings = (result.holdings ?? []).filter((h: any) => h.kind === "listed_bond").map((h: any) => ({ ...h, ...h.bond, label: h.account_label, isin: h.details?.isin, issuer: h.details?.issuer }));
  const bonds = Array.isArray(result.bonds) ? result.bonds : holdings;
  const title = result.recorded ? "Distribution recorded" : result.bond ? "Bond recorded" : "Bonds and REIT distributions";
  const rows = result.recorded ? [result.recorded] : (result.distributions ?? []);
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="bonds-reits-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{title}</div>
        <span className="chip text-ink-muted" title="Ratings and yields are what a person recorded from a document; nothing is fetched">As recorded</span>
      </div>
      {bonds.length === 0 && rows.length === 0 ? <div className="px-3 py-2"><span className="chip text-warn">Nothing recorded to read</span></div>
        : <BondsReits bonds={result.bond ? [{ ...result.bond, ...result.bond.bond, label: result.bond.account_label, isin: result.bond.details?.isin, issuer: result.bond.details?.issuer }] : bonds}
            distributions={rows} years={result.years} />}
    </div>
  );
}
