import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

const STATUS_TONE: Record<string, string> = {
  returned: "text-warn", open: "text-warn", awaiting_review: "text-ink", closed: "text-ok", not_an_error: "text-ink-muted",
};
const SHOWN = 8;
const amount = (v: number | null, ccy: string) => (v == null ? "not assessed" : money(v, ccy, 2));
const words = (v: string) => v.replace(/_/g, " ");

/** The rate, the error account and the causes that repeat: figures and chips. A measure with nothing to read says so. */
export function ErrorFigures({ result }: { result: any }) {
  const r = result.rate, a = result.account;
  const tiles: [string, string, string, string][] = [
    ["Per 10,000 booked orders", r.per_ten_thousand == null ? "not assessed" : String(r.per_ten_thousand), r.why ?? `${r.errors} errors, ${r.booked_orders} booked orders`, "errors-rate"],
    ["Error account, net", amount(a.net, a.currency), a.net == null ? "no documented amount" : `cost ${money(a.cost, a.currency, 2)}, recovered ${money(a.recovery, a.currency, 2)}`, "errors-account"],
    ["Cost not assessed", String(a.errors_not_assessed), `${a.errors_with_cost} with a documented amount`, "errors-unpriced"],
    ["Found the same day", String(result.counts.found_same_day), `${result.counts.found_later} later, ${result.counts.found_not_assessed} not assessed`, "errors-same-day"],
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

export function RepeatChips({ result }: { result: any }) {
  if (!result.repeats?.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2" data-testid="errors-repeats">
      {result.repeats.map((x: any) => (
        <span key={x.root_cause} className="chip text-crit" title={x.references.join(", ")}>repeat: {x.label.toLowerCase()} ×{x.count}</span>
      ))}
    </div>
  );
}

/** One error: where it stands, its cause, its break, its orders and what a document says it cost. */
export function ErrorRow({ e, steps = false }: { e: any; steps?: boolean }) {
  const ccy = e.cost.lines[0]?.currency;
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="error-row" title={e.summary}>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto text-sm text-ink"><span className="font-mono text-xs">{e.reference}</span> · {e.class_label}{e.household ? ` · ${e.household}` : ""}</span>
        <span className={`chip ${STATUS_TONE[e.status]}`} data-testid="error-status">{e.status_label}</span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {e.occurred_on && <span className="chip tabular-nums text-ink-muted">happened {reviewDay(e.occurred_on)}</span>}
        <span className="chip tabular-nums text-ink-muted">found {reviewDay(e.found_on)}</span>
        {e.found === "same_day" && <span className="chip text-ok">same day</span>}
        {e.found === "later" && <span className="chip text-warn">{e.days_to_find} day{e.days_to_find === 1 ? "" : "s"} later</span>}
        {e.found === "not_assessed" && <span className="chip text-ink-muted">same day not assessed</span>}
        {e.root_cause ? <span className="chip text-ink" title={e.root_cause.note}>{e.root_cause.label}</span> : <span className="chip text-warn">no root cause</span>}
        {e.repeat && <span className="chip text-crit" data-testid="error-repeat">repeat cause</span>}
        <span className="chip tabular-nums text-ink-muted" data-testid="error-cost" title={e.cost.lines.map((l: any) => l.document).join("; ") || undefined}>
          {e.cost.state === "recorded" ? `net ${money(e.cost.net, ccy, 2)}` : "cost not assessed"}
        </span>
        {e.source && (
          <span className={`chip ${e.source.open ? "text-crit" : "text-ink-muted"}`} data-testid="error-break" title={`${e.source.reference ?? ""} · ${e.source.now}`}>
            {e.source.label}: {e.source.open == null ? "not found" : e.source.open ? "still open" : "no longer shows"}
          </span>
        )}
        {e.orders.map((o: any) => (
          <span key={o.number} className="chip tabular-nums text-ink-muted" title={`${o.account} · ${o.confirmation ?? o.order_id}`}>
            {o.role_label.toLowerCase()}: {o.side} {o.quantity} {o.symbol}, {o.state}
          </span>
        ))}
        {e.review && <span className="chip text-ink-muted" title={e.review.note}>{e.review.label.toLowerCase()} {reviewDay(e.review.on)} · {e.review.by}</span>}
      </div>
      {steps && e.steps.length > 0 && (
        <div className="overflow-x-auto"><table className="w-full text-xs" data-testid="error-steps">
          <tbody className="divide-y divide-border-soft">
            {e.steps.map((s: any) => (
              <tr key={s.number} className={s.withdrawn ? "line-through" : ""} title={s.note ?? undefined}>
                <td className="py-1 pr-2 font-mono tabular-nums text-ink-muted">{s.number}</td>
                <td className="py-1 pr-2 text-ink">{words(s.kind)}</td>
                <td className="py-1 pr-2 text-ink-muted">
                  {words(s.root_cause ?? s.order_role ?? s.cost_kind ?? s.outcome ?? "")}
                  {s.amount != null ? ` ${money(s.amount, ccy, 2)}` : ""}{s.withdraws ? `step ${s.withdraws}` : ""}
                </td>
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

/** The register with its figures, or one error with its steps. */
export function ErrorRegisterCard({ result }: { result: any }) {
  const c = result.counts;
  const rows: any[] = result.errors;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="error-register-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Error register</div>
        <div className="flex flex-wrap gap-1.5">
          {c.returned > 0 && <span className="chip text-warn">{c.returned} returned</span>}
          <span className="chip text-ink-muted">{c.open} open</span>
          <span className="chip text-ink-muted">{c.awaiting_review} awaiting review</span>
          <span className="chip text-ok">{c.closed} closed</span>
          {c.not_an_error > 0 && <span className="chip text-ink-muted">{c.not_an_error} not an error</span>}
          <span className="chip text-ink-muted">rate over {result.rate.days} days</span>
        </div>
      </div>
      <ErrorFigures result={result} />
      <RepeatChips result={result} />
      {rows.length === 0 ? (
        <div className="border-t border-border-soft px-3 py-2"><span className="chip text-warn" data-testid="errors-empty">none on the register: not the same as no errors</span></div>
      ) : (
        <div className="divide-y divide-border-soft border-t border-border-soft">
          {rows.slice(0, SHOWN).map((e) => <ErrorRow key={e.id} e={e} steps={result.one} />)}
          {rows.length > SHOWN && <div className="px-3 py-2"><span className="chip text-ink-muted">+{rows.length - SHOWN} more</span></div>}
        </div>
      )}
    </div>
  );
}
