"use client";

import { reviewDay } from "./ReviewsCard";

// The transaction register (B-466): what was submitted, what answered it, rejects by cause and the straight-through rate. Figures
// and chips only: the agent's message carries the sentences, and every document and note is a title. A rate with nothing to read
// says "not assessed".

const STATE_TONE: Record<string, string> = { waiting: "text-warn", confirmed: "text-ok", rejected: "text-crit" };
const SETTLEMENT: Record<string, [string, string]> = {
  break: ["settlement break", "text-crit"], not_booked: ["not booked", "text-warn"], settled: ["settled", "text-ok"], unsettled: ["unsettled", "text-ink-muted"],
};
const SHOWN = 8;
const per = (v: number | null) => (v == null ? "not assessed" : String(v));
const pct = (v: number | null) => (v == null ? "not assessed" : `${v}%`);
const words = (v: string) => v.replace(/_/g, " ");
const th = "px-3 py-1.5 font-medium";
const num = "px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-muted";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";

export function TxnFigures({ result }: { result: any }) {
  const t = result.totals;
  const tiles: [string, string, string, string][] = [
    ["Rejects per 100 submitted", per(t.rejects_per_hundred), t.submitted ? `${t.rejected} of ${t.submitted}` : "nothing submitted", "txn-reject-rate"],
    ["Straight-through", pct(t.stp_pct), t.answered ? `${t.straight_through} of ${t.answered} answered` : "nothing answered", "txn-stp"],
    ["Waiting", String(result.waiting), `${result.open_rejects} rejected, not sent again`, "txn-waiting"],
    ["Manual touches", String(t.touches), `${t.sent_again} sent again`, "txn-touches"],
  ];
  return (
    <div className="grid grid-cols-2 gap-px bg-border-soft cq-md:grid-cols-4">
      {tiles.map(([label, value, detail, id]) => (
        <div key={label} className="bg-surface px-3 py-2" data-testid={id}>
          <div className="tile-label">{label}</div>
          <div className="font-mono text-lg tabular-nums text-ink">{value}</div>
          <div className="text-[11px] tabular-nums text-ink-muted">{detail}</div>
        </div>
      ))}
    </div>
  );
}

export function TxnChips({ result }: { result: any }) {
  const unrecorded = result.not_recorded.count;
  const lost = result.beside?.sip_failures;
  return (
    <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
      {result.totals.from_fund_records > 0 && (
        <span className="chip tabular-nums text-ink-muted" title="Fund orders with a registrar's confirmation on file; no manual touch is recorded on them">
          {result.totals.from_fund_records} from fund order records
        </span>
      )}
      {unrecorded > 0 && (
        <span className="chip tabular-nums text-warn" data-testid="txn-not-recorded"
          title={`In neither rate: ${result.not_recorded.orders.map((o: any) => `${o.trade_date} ${o.side} ${o.symbol} ${o.household ?? o.account ?? ""}`).join(" | ")}`}>
          {unrecorded} order{unrecorded === 1 ? "" : "s"} not recorded
        </span>
      )}
      {result.settlement_breaks > 0 && <span className="chip text-crit">{result.settlement_breaks} settlement break{result.settlement_breaks === 1 ? "" : "s"}</span>}
      {result.nav_differs > 0 && <span className="chip text-crit">{result.nav_differs} NAV day differs</span>}
      {result.touch_classes.map((x: any) => <span key={x.touch} className="chip tabular-nums text-ink-muted">{x.label.toLowerCase()} ×{x.count}</span>)}
      {lost && <span className="chip tabular-nums text-ink-muted" title="From the SIP failure queue; not part of these rates">SIP failures {lost.total}, {lost.open} open</span>}
      <span className="chip text-ink-muted">no rail connected</span>
    </div>
  );
}

export function TxnMonths({ result }: { result: any }) {
  return (
    <div className="overflow-x-auto border-t border-border-soft">
      <table className="w-full text-sm" data-testid="txn-register-months">
        <thead><tr className={head}>
          <th className={th}>Month sent</th><th className={`${th} text-right`}>Submitted</th><th className={`${th} text-right`}>Rejected</th>
          <th className={`${th} text-right`}>Per 100</th><th className={`${th} text-right`}>Straight-through</th><th className={th}>Causes</th>
        </tr></thead>
        <tbody className="divide-y divide-border-soft">
          {result.months.map((m: any) => (
            <tr key={m.month} data-testid="txn-month">
              <td className="px-3 py-1.5 text-xs text-ink">{m.label}</td>
              {m.state === "not_assessed" ? <td colSpan={5} className="px-3 py-1.5"><span className="chip text-ink-muted">not assessed</span></td> : (
                <>
                  <td className={num}>{m.submitted}</td><td className={num}>{m.rejected}</td><td className={num}>{per(m.rejects_per_hundred)}</td>
                  <td className={num}>{pct(m.stp_pct)}</td>
                  <td className="px-3 py-1.5"><span className="flex flex-wrap gap-1">
                    {m.causes.map((c: any) => <span key={c.cause} className="chip tabular-nums text-ink-muted" title={`${c.share_pct}% of rejects, ${c.cumulative_pct}% running`}>{c.label} {c.count}</span>)}
                  </span></td>
                </>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function TxnPareto({ result }: { result: any }) {
  if (!result.causes.length) return null;
  return (
    <div className="overflow-x-auto border-t border-border-soft">
      <table className="w-full text-sm" data-testid="txn-register-pareto">
        <thead><tr className={head}>
          <th className={th}>Reject cause</th><th className={`${th} text-right`}>Rejects</th><th className={`${th} text-right`}>Share</th>
          <th className={`${th} text-right`}>Running</th><th className={th} />
        </tr></thead>
        <tbody className="divide-y divide-border-soft">
          {result.causes.map((c: any) => (
            <tr key={c.cause}>
              <td className="px-3 py-1.5 text-xs text-ink">{c.label}</td><td className={num}>{c.count}</td><td className={num}>{c.share_pct}%</td>
              <td className={num}>{c.cumulative_pct}%</td>
              <td className="w-1/3 px-3 py-1.5"><div className="h-1.5 rounded-full bg-border-soft"><div className="h-1.5 rounded-full bg-crit" style={{ width: `${c.share_pct}%` }} /></div></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** One submission: whose it is, where it stands, its cause, its touches and what its order shows elsewhere. */
export function TxnRow({ i, steps = false }: { i: any; steps?: boolean }) {
  const o = i.order;
  const settlement = o?.settlement ? SETTLEMENT[o.settlement] : null;
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="txn-row" title={i.document}>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto min-w-0 text-sm text-ink">
          <span className="font-mono text-xs">{i.reference ?? o?.confirmation ?? "fund order"}</span> · {i.kind_label}
          {i.household ? ` · ${i.household}` : ""}
        </span>
        <span className={`chip ${STATE_TONE[i.state]}`} data-testid="txn-state" title={i.answer_document ?? undefined}>
          {i.state_label}{i.answered_on ? ` ${reviewDay(i.answered_on)}` : ""}
        </span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        <span className="chip tabular-nums text-ink-muted">sent {reviewDay(i.submitted_on)}</span>
        <span className="chip text-ink-muted" title={i.rail_reference ?? undefined}>{i.rail_label}</span>
        {i.folio_or_demat && <span className="chip font-mono text-ink-muted">{i.folio_or_demat}</span>}
        {i.source === "fund_order_record" && <span className="chip text-ink-muted">from the fund order record</span>}
        {i.source === "register" && i.answer_from === "fund_order_record" && <span className="chip text-ink-muted">answer from the fund order record</span>}
        {i.waiting_days != null && <span className="chip tabular-nums text-warn">{i.waiting_days} d waiting</span>}
        {i.cause_label && <span className="chip text-crit" title={i.reason ?? undefined} data-testid="txn-cause">{i.cause_label}</span>}
        {i.resubmits && <span className="chip text-ink-muted">sends {i.resubmits} again</span>}
        {i.resubmitted_as && <span className="chip text-ink-muted">sent again: {i.resubmitted_as}</span>}
        {i.straight_through === true && <span className="chip text-ok">straight through</span>}
        {i.touches.map((t: any) => <span key={t.number} className="chip text-warn" title={t.note ?? undefined} data-testid="txn-touch">{t.label.toLowerCase()}</span>)}
        {o && <span className="chip tabular-nums text-ink-muted" title={o.confirmation ?? o.order_id}>{o.side} {o.symbol}</span>}
        {settlement && <span className={`chip ${settlement[1]}`}>{settlement[0]}</span>}
        {o?.nav_state === "differs" && <span className="chip text-crit">NAV day differs</span>}
        {o?.nav_state === "not_assessed" && <span className="chip text-warn">NAV day not assessed</span>}
        {o?.errors?.map((ref: string) => <span key={ref} className="chip font-mono text-crit">{ref}</span>)}
      </div>
      {steps && i.steps.length > 0 && (
        <div className="overflow-x-auto"><table className="w-full text-xs" data-testid="txn-steps">
          <tbody className="divide-y divide-border-soft">
            {i.steps.map((s: any) => (
              <tr key={s.number} className={s.withdrawn ? "line-through" : ""} title={s.note ?? undefined}>
                <td className="py-1 pr-2 font-mono tabular-nums text-ink-muted">{s.number}</td>
                <td className="py-1 pr-2 text-ink">{words(s.kind)}</td>
                <td className="py-1 pr-2 text-ink-muted">{words(s.cause ?? s.touch ?? "")}{s.withdraws != null ? (s.withdraws ? `step ${s.withdraws}` : "submission") : ""}</td>
                <td className="py-1 pr-2 text-ink-muted">{s.document}</td>
                <td className="py-1 pr-2 tabular-nums text-ink-muted">{reviewDay(s.on)}</td>
                <td className="py-1 text-ink-muted">{s.by}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
    </div>
  );
}

export function TxnRows({ items, limit, steps = false }: { items: any[]; limit: number; steps?: boolean }) {
  if (!items.length) return null;
  return (
    <div className="divide-y divide-border-soft border-t border-border-soft" data-testid="txn-register-rows">
      {items.slice(0, limit).map((i) => <TxnRow key={i.reference ?? i.order?.order_id} i={i} steps={steps} />)}
      {items.length > limit && <div className="px-3 py-2"><span className="chip text-ink-muted">+{items.length - limit} more</span></div>}
    </div>
  );
}

/** A tool result for the conversation: the rates, the months, the causes and the submissions, or one with its steps. */
export function TransactionRegisterCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2"><span className="chip text-ink-muted">Not an Indian firm</span></div>;
  }
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="txn-register-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Transaction register{result.household ? ` · ${result.household}` : ""}</div>
        <div className="flex flex-wrap gap-1.5">
          <span className="chip tabular-nums text-ink-muted">{result.totals.submitted} submitted</span>
          <span className="chip tabular-nums text-ink-muted">{result.totals.confirmed} confirmed</span>
          {result.totals.rejected > 0 && <span className="chip tabular-nums text-crit">{result.totals.rejected} rejected</span>}
        </div>
      </div>
      {result.empty ? <div className="px-3 py-2"><span className="chip text-warn" data-testid="txn-register-empty">nothing recorded: not assessed</span></div> : null}
      {result.one ? <TxnRows items={result.items} limit={1} steps /> : (
        <>
          <TxnFigures result={result} />
          <TxnChips result={result} />
          {!result.empty && <TxnMonths result={result} />}
          <TxnPareto result={result} />
          <TxnRows items={result.items} limit={SHOWN} />
        </>
      )}
    </div>
  );
}
