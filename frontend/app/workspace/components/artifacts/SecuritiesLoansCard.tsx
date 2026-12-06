"use client";

import { money } from "@/lib/format";
import { CardHead, CardShell, Chip, Tile, obj } from "./CanvasCardParts";

// A loan against securities (B-547). Figures and chips only: the agent's message carries the sentences and each caveat is a chip's title.
// The advance rate and the margin call level are the lender's, from its sanction letter; a figure the terms or the prices cannot give reads
// "not assessed", and the fall to a call is arithmetic at today's prices, not a forecast.

const inr = (v: number | null | undefined, ccy = "INR") => (v == null ? "Not assessed" : money(v, ccy));
const pc = (v: number | null | undefined, dp = 0) => (v == null ? "Not assessed" : `${v.toFixed(dp)}%`);

export function isMyLoans(r: any): boolean {
  return obj(r) && Array.isArray(r.loans) && (r.applies === true || r.applies === false);
}

/** Whether the platform earns on the loan, in the figures a client reads: a chip, never a sentence. */
export function PlatformChip({ platform, staff = false }: { platform: any; staff?: boolean }) {
  if (!platform?.recorded) {
    return <span className={`chip ${staff ? "text-warn" : "text-ink-muted"}`} data-testid="loan-platform-not-recorded" title="Nobody has recorded, from a document, whether the platform earns on this loan">{staff ? "Platform earnings not recorded" : "Platform earnings not confirmed"}</span>;
  }
  return platform.earns === "yes"
    ? <span className={`chip ${staff ? "text-warn" : "text-ink"}`} data-testid="loan-platform-earns" title={platform.what ?? undefined}>{`Platform earns${platform.what ? `: ${platform.what}` : ""}`}</span>
    : <span className="chip text-ink-muted" data-testid="loan-platform-none" title="Stated by a document">Platform does not earn</span>;
}

/** The loans as rows: each with its terms, what the pledged units are worth, the headroom and the fall to a call. */
export function LoanRows({ loans, staff = false }: { loans: any[]; staff?: boolean }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="securities-loans">
      {loans.map((l) => {
        const lines = l.collateral?.lines ?? l.collateral ?? [];
        const missing: string[] = l.not_assessed ?? [];
        return (
          <div key={l.id} className="px-3 py-2" data-testid="securities-loan">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="mr-auto text-sm text-ink">{l.lender}{l.borrower ? ` · ${l.borrower}` : ""}{staff && l.household ? ` · ${l.household}` : ""}</span>
              <span className="chip tabular-nums text-ink-muted" title="Amount sanctioned">{`Sanctioned ${inr(l.sanctioned_amount)}`}</span>
              <span className="chip tabular-nums text-ink-muted" title={l.drawn_on ? `As at ${l.drawn_on}` : "Not recorded"} data-testid="loan-drawn">
                {l.drawn_amount == null ? "Drawn not recorded" : `Drawn ${inr(l.drawn_amount)}`}
              </span>
              <span className="chip tabular-nums text-ink-muted" title="The lender's advance rate, from its sanction letter" data-testid="loan-advance">{staff ? `Advance ${l.advance_rate}%` : `Lends up to ${l.advance_rate}% of value`}</span>
              <span className="chip tabular-nums text-ink-muted" title={l.rate_type ? `Rate is ${l.rate_type}` : "Fixed or floating not recorded"}>{`${l.interest_rate}% a year`}</span>
              {l.margin_call_ltv != null
                ? <span className="chip tabular-nums text-ink-muted" title="The lender's margin call level, from its letter" data-testid="loan-call-level">{staff ? `Call at ${l.margin_call_ltv}%` : `Lender asks for more at ${l.margin_call_ltv}% borrowed`}</span>
                : <span className={`chip ${staff ? "text-warn" : "text-ink-muted"}`} data-testid="loan-call-level-missing" title="No margin call level recorded, so the distance to a call is not assessed">{staff ? "Call level not recorded" : "Call level not confirmed"}</span>}
              <PlatformChip platform={l.platform} staff={staff} />
            </div>
            <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
              <span className="chip tabular-nums text-ink" data-testid="loan-collateral" title="Units under lien at this lender, at their real latest price">{`Units worth ${inr(l.collateral_value)}`}</span>
              <span className="chip tabular-nums text-ink-muted" title="The lower of the sanction and the advance rate times the units' value">{`${staff ? "Drawing power" : "Borrowing limit"} ${inr(l.drawing_power)}`}</span>
              {l.shortfall > 0
                ? <span className="chip tabular-nums text-crit" data-testid="loan-shortfall" title="What is drawn is over the limit">{staff ? `Shortfall ${inr(l.shortfall)}` : `Over the limit by ${inr(l.shortfall)}`}</span>
                : <span className="chip tabular-nums text-ok" data-testid="loan-headroom" title="The limit less what is drawn">{staff ? `Headroom ${inr(l.headroom)}` : `Room to borrow ${inr(l.headroom)}`}</span>}
              <span className="chip tabular-nums text-ink-muted" title="What is drawn over the units' value">{staff ? `LTV ${pc(l.ltv_now, 1)}` : `Borrowed ${pc(l.ltv_now, 1)} of value`}</span>
              <span className={`chip tabular-nums ${l.at_call ? "text-crit" : "text-ink-muted"}`} data-testid="loan-fall-to-call"
                title="The fall in the pledged units' value that reaches the lender's call level, at today's prices. Arithmetic, not a forecast; the lender may call on its own terms.">
                {l.at_call ? (staff ? "At or past the call level" : "At the lender's call level") : staff ? `Fall to a call ${pc(l.fall_to_call_pct, 1)}` : `Value can fall ${pc(l.fall_to_call_pct, 1)} before a call`}
              </span>
              {missing.length > 0 && <span className={`chip ${staff ? "text-warn" : "text-ink-muted"}`} data-testid="loan-not-assessed" title={staff ? missing.join("; ") : undefined}>{staff ? `${missing.length} not assessed` : "Some figures not available"}</span>}
              <span className="chip text-ink-muted" data-testid="loan-not-forecast" title="The fall to a call is arithmetic at today's prices; the lender may call on its own terms">at today's prices · not a forecast</span>
            </div>
            {lines.length > 0 && (
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {lines.map((c: any) => (
                  <span key={c.symbol ?? c.name} className="chip tabular-nums text-ink-muted" title={c.priced_on ? `Priced ${c.priced_on}` : "No real price"}>
                    {`${c.symbol ?? c.name} ${c.units} units${c.value != null ? ` · ${inr(c.value)}` : staff ? " · no real price" : " · price not available"}`}
                  </span>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

/** Selling today beside borrowing until the units are long-term: the same amount, laid out. Nothing here is advice. */
export function BorrowOrSell({ result }: { result: any }) {
  const sell = result.sell_now;
  const wait = result.wait;
  return (
    <div data-testid="borrow-or-sell">
      <div className="grid grid-cols-3 divide-x divide-border-soft border-b border-border-soft">
        <Tile label="To raise" value={inr(result.amount)} sub={`${result.symbol} · ${result.units_to_sell ?? "?"} units`} />
        <Tile label="Sell today: tax" value={sell ? inr(sell.tax.amount) : "Not assessed"} sub={sell?.tax.slab_gain_not_assessed ? "a slab-taxed gain is not assessed" : "estimate"} />
        <Tile label="Borrow at" value={`${result.rate}%`} sub={result.rate_type ?? "rate type not recorded"} />
      </div>
      {result.clock && (
        <div className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="clock">
          <span className="chip tabular-nums text-ink-muted">{`${result.clock.short_term_units} units still short-term`}</span>
          {result.clock.all_long_term_on && <span className="chip tabular-nums text-ink-muted" title="Every unit sold is long-term from this day">{`Long-term from ${result.clock.all_long_term_on}`}</span>}
          {result.clock.wait_days > 0 && <span className="chip tabular-nums text-ink-muted">{`${result.clock.wait_days} days to wait`}</span>}
        </div>
      )}
      {wait && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="wait">
          <span className="chip tabular-nums text-ink-muted" title={wait.basis}>{`Sell on ${wait.sell_on}: tax ${inr(wait.tax.amount)}`}</span>
          <span className="chip tabular-nums text-ink-muted">{`Tax saved ${inr(wait.tax_saved)}`}</span>
          <span className="chip tabular-nums text-ink-muted">{`Interest to wait ${inr(wait.interest_to_wait)}`}</span>
          <span className={`chip tabular-nums ${wait.net_of_interest >= 0 ? "text-ink" : "text-warn"}`} data-testid="net-of-interest" title="Tax saved less the interest: arithmetic, not a recommendation">{`Net of interest ${inr(wait.net_of_interest)}`}</span>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2">
        {result.borrow && (result.borrow.headroom_not_assessed
          ? <span className="chip text-warn">Headroom not assessed</span>
          : <span className={`chip tabular-nums ${result.borrow.covers ? "text-ok" : "text-warn"}`} data-testid="borrow-headroom">{`Headroom ${inr(result.borrow.headroom)}${result.borrow.covers ? "" : " does not cover it"}`}</span>)}
        {result.pledged_note && <span className="chip text-warn" title={result.pledged_note}>Units under lien</span>}
        {(result.not_assessed ?? []).map((m: string) => <span key={m} className="chip text-warn" title={m}>Not assessed</span>)}
        <span className="chip text-ink-muted" title={(result.not_modelled ?? []).join("; ")}>Not modelled</span>
      </div>
    </div>
  );
}

/** The conversation's card for the staff tools: the loans, a loan just recorded or closed, or the comparison. */
export function SecuritiesLoansCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <CardShell testid="securities-loans-card"><div className="px-3 py-2"><span className="chip text-ink-muted">Not an Indian firm</span></div></CardShell>;
  }
  if (result.sell_now !== undefined || result.units_held !== undefined) {
    return (
      <CardShell testid="securities-loans-card">
        <CardHead title={`Borrow or sell · ${result.lender}`}><Chip>laid out, not advised on</Chip></CardHead>
        <BorrowOrSell result={result} />
      </CardShell>
    );
  }
  const loans = result.loans ?? [];
  return (
    <CardShell testid="securities-loans-card">
      <CardHead title="Loans against securities">
        <Chip>{`${loans.length} on file`}</Chip>
        {result.earning > 0 && <Chip tone="text-warn">{`${result.earning} the platform earns on`}</Chip>}
        {result.earning_not_recorded > 0 && <Chip tone="text-warn">{`${result.earning_not_recorded} earnings not recorded`}</Chip>}
      </CardHead>
      {loans.length === 0 ? <div className="px-3 py-2"><span className="chip text-ink-muted">None on file</span></div> : <LoanRows loans={loans} staff />}
    </CardShell>
  );
}

/** The client's own loans (`read_my_securities_loans`): the terms, the units' value, the headroom, the fall to a call, and whether the platform earns. */
export function MyLoansCard({ result }: { result: any }) {
  return (
    <CardShell testid="my-securities-loans-card">
      <CardHead title="Loans against my securities">
        {result.applies === false ? <Chip>India only</Chip> : <Chip>{`${result.loans.length} on file`}</Chip>}
      </CardHead>
      {result.loans.length === 0
        ? <div className="px-3 py-2"><span className="chip text-ink-muted" data-testid="my-loans-none">none on file here</span></div>
        : <LoanRows loans={result.loans} />}
    </CardShell>
  );
}
