import { who } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

const REVIEW_TONE: Record<string, string> = { overdue: "text-crit", due_soon: "text-warn", upcoming: "text-ink-muted", not_set: "text-warn" };
const SHOWN = 6;

/** What is on the register: active and paid arrangements, reviews past their day, and missing registrations. */
export function AssociationFigures({ result }: { result: any }) {
  const c = result.counts;
  const none = result.state === "not_assessed";
  const warn: Record<string, boolean> = { "association-overdue": c?.review_overdue > 0 || c?.review_not_set > 0, "association-unstated": c?.to_read > 0 };
  const tiles: [string, string, string, string][] = [
    ["Active", none ? "not assessed" : String(c.active), none ? "nothing on file" : `${c.paid} paid · ${c.ended} ended`, "association-active"],
    ["Reviews overdue", none ? "not assessed" : String(c.review_overdue), none ? "nothing on file" : `${c.review_not_set} with no review day`, "association-overdue"],
    ["No registration stated", none ? "not assessed" : String(c.to_read), "creators and referrers", "association-unstated"],
  ];
  return (
    <div className="grid grid-cols-1 gap-px bg-border-soft cq-md:grid-cols-3" data-testid="association-figures">
      {tiles.map(([label, value, detail, id]) => (
        <div key={label} className="bg-surface px-3 py-2" data-testid={id}>
          <div className="tile-label">{label}</div>
          <div className={`font-mono text-lg tabular-nums ${none || warn[id] ? "text-warn" : "text-ink"}`}>{value}</div>
          <div className="text-[11px] tabular-nums text-ink-muted">{detail}</div>
        </div>
      ))}
    </div>
  );
}

/** One arrangement: who it is with, the registration and payment as the document states them, and its review. */
export function AssociationRow({ a, steps = false }: { a: any; steps?: boolean }) {
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="association-row">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto min-w-0 text-sm text-ink" title={a.document}>
          <span className="font-mono text-xs">{a.reference}</span> · {a.party}
        </span>
        <span className={`chip ${a.state === "active" ? "text-ok" : "text-ink-muted"}`} data-testid="association-state">
          {a.state_label}{a.ended_on ? ` ${reviewDay(a.ended_on)}` : ""}
        </span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        <span className="chip text-ink">{a.kind_label}</span>
        <span className="chip text-ink-muted">{a.form_label}</span>
        <span className={`chip ${a.to_read ? "text-warn" : "text-ink-muted"}`} data-testid="association-registration">
          {a.registration_detail ? `${a.registration_detail} (as stated)` : a.registration_label}
        </span>
        <span className="chip text-ink-muted" title={a.payment_terms ?? undefined} data-testid="association-payment">
          {a.payment_label}{a.payment_terms ? `: ${a.payment_terms}` : ""}
        </span>
        <span className="chip tabular-nums text-ink-muted">dated {reviewDay(a.agreed_on)}</span>
        {a.reviewed_on && <span className="chip tabular-nums text-ink-muted">reviewed {reviewDay(a.reviewed_on)}</span>}
        {a.review_state && (
          <span className={`chip tabular-nums ${REVIEW_TONE[a.review_state]}`} data-testid="association-review">
            {a.review_on ? `review ${reviewDay(a.review_on)}${a.review_state === "overdue" ? " · overdue" : ""}` : "no review day"}
          </span>
        )}
      </div>
      {steps && a.steps.length > 0 && (
        <div className="overflow-x-auto"><table className="w-full text-xs" data-testid="association-steps">
          <tbody className="divide-y divide-border-soft">
            {a.steps.map((s: any) => (
              <tr key={s.number} className={s.withdrawn ? "line-through" : ""} title={s.note ?? undefined}>
                <td className="py-1 pr-2 font-mono tabular-nums text-ink-muted">{s.number}</td>
                <td className="py-1 pr-2 text-ink">{s.label}{s.withdraws ? ` ${s.withdraws}` : ""}</td>
                <td className="py-1 pr-2 tabular-nums text-ink-muted">{reviewDay(s.on)}</td>
                <td className="py-1 pr-2 text-ink-muted">{s.document}</td>
                <td className="py-1 text-ink-muted">{who(s.by)}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
    </div>
  );
}

export function AssociationsCard({ result }: { result: any }) {
  const rows: any[] = result.associations;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="association-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Associations and referrals</div>
        <span className="chip text-ink-muted">permitted forms not read by counsel</span>
      </div>
      <AssociationFigures result={result} />
      {rows.length === 0 ? (
        <div className="border-t border-border-soft px-3 py-2"><span className="chip text-warn" data-testid="association-empty">nothing on file: not the same as no arrangement</span></div>
      ) : (
        <div className="divide-y divide-border-soft border-t border-border-soft">
          {rows.slice(0, SHOWN).map((a) => <AssociationRow key={a.id} a={a} steps={result.one} />)}
          {rows.length > SHOWN && <div className="px-3 py-2"><span className="chip text-ink-muted">+{rows.length - SHOWN} more</span></div>}
        </div>
      )}
    </div>
  );
}
