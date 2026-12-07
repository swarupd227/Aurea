import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

/** The transition glidepath, India (B-436): figures, tables and chips only. Nothing it shows has been ordered or approved. */

const inr = (v: number) => money(v, "INR");
const units = (v: number) => v.toLocaleString("en-IN", { maximumFractionDigits: 3 });
const share = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${(v * 100).toFixed(1)}%`);
const DISTANCE = "Share of the book not where the approved model puts it, at prices held flat. Not a tracking error";
const th = "px-2 py-1 font-medium";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const SHOWN = 10;
const QUARTERS = 8;

export function TransitionTotals({ plan }: { plan: any }) {
  const t = plan.totals;
  return (
    <div className="flex flex-wrap items-center gap-1.5" data-testid="transition-totals">
      <span className="chip tabular-nums">{t.sales} sales · {t.holdings_sold} holdings</span>
      {t.years.map((y: string) => <span key={y} className="chip text-ink-muted tabular-nums">{y}</span>)}
      <span className="chip tabular-nums" title="Gain on the scheduled sales, estimate">gain {inr(t.gain)}</span>
      <span className="chip tabular-nums" title="Capital gains tax added by the scheduled sales, estimate">tax {inr(t.tax_estimate)}</span>
      <span className={`chip tabular-nums ${t.exit_load > 0 ? "text-crit" : "text-ok"}`}>exit load {inr(t.exit_load)}</span>
      {t.waited_for_load > 0 && <span className="chip text-info tabular-nums" title={`Load avoided ${inr(t.load_avoided)}`}>{t.waited_for_load} wait for load-free</span>}
      {t.load_not_recorded > 0 && <span className="chip text-warn tabular-nums">load not recorded on {t.load_not_recorded}</span>}
      {t.left_over > 0 && <span className="chip text-warn tabular-nums">{t.left_over} left over · gain {inr(t.left_over_gain)}</span>}
      {t.not_assessed > 0 && <span className="chip text-warn tabular-nums">{t.not_assessed} not assessed</span>}
      {t.unclassified > 0 && <span className="chip text-ink-muted tabular-nums">{t.unclassified} not classified</span>}
    </div>
  );
}

/** Code changes and in-kind transfers, which come first and sell nothing. */
export function TransitionFirst({ plan }: { plan: any }) {
  const done = (plan.kept?.code_change_done ?? 0) + (plan.kept?.transfer_done ?? 0);
  if (!plan.first?.length && !done) return null;
  return (
    <div className="space-y-1 px-3 py-2" data-testid="transition-first">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="tile-label">First, no sale</span>
        {plan.kept.code_change_done > 0 && <span className="chip text-ok tabular-nums">{plan.kept.code_change_done} code changes confirmed</span>}
        {plan.kept.transfer_done > 0 && <span className="chip text-ok tabular-nums">{plan.kept.transfer_done} transfers confirmed</span>}
      </div>
      {plan.first.map((r: any) => (
        <div key={r.ref} className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="mr-auto text-ink">{r.holding} <span className="text-ink-muted">· {r.taxpayer}</span></span>
          <span className="chip text-ink-muted">{r.action_label}</span>
          <span className={`chip ${r.status === "rejected" ? "text-crit" : "text-info"}`}>{r.status_label}</span>
        </div>
      ))}
    </div>
  );
}

function SaleRow({ r }: { r: any }) {
  return (
    <tr data-testid="transition-sale">
      <td className="py-1 pr-2 tabular-nums text-ink-muted">{reviewDay(r.date)}</td>
      <td className="py-1 pr-2 text-ink" title={r.reason}>{r.holding}<div className="text-ink-muted">{[r.institution, r.account].filter(Boolean).join(" · ")}</div></td>
      <td className="py-1 pr-2 text-right font-mono">{units(r.units)}</td>
      <td className="py-1 pr-2 text-right font-mono">{inr(r.value)}</td>
      <td className={`py-1 pr-2 text-right font-mono ${r.gain < 0 ? "text-ok" : ""}`} title={`Short-term ${inr(r.short_term)} · long-term ${inr(r.long_term)}`}>{inr(r.gain)}</td>
      <td className="py-1 pr-2 text-right font-mono" title={r.load_terms}>{r.exit_load === null ? <span className="chip text-warn">not recorded</span> : inr(r.exit_load)}</td>
      <td className="py-1"><div className="flex flex-wrap gap-1">
        {r.part && <span className="chip text-ink-muted" title="Oldest lot first">part</span>}
        {r.gain < 0 && <span className="chip text-ok">loss</span>}
        {r.waited_for_load && <span className="chip text-info" title={`Load avoided ${inr(r.load_avoided)}. ${r.load_terms}`}>load-free day</span>}
        {r.sold_despite_load && <span className="chip text-warn">not waiting for load</span>}
        {r.long_term_from && <span className="chip text-warn tabular-nums" title="Some units are short-term on this day">long-term {reviewDay(r.long_term_from)}</span>}
        {r.planned_on && <span className="chip text-ink-muted tabular-nums" title="The adviser's planned day: nothing is dated before it">planned {reviewDay(r.planned_on)}</span>}
        {r.switch_within && <span className="chip text-warn" title="A switch is treated as a sale and a purchase for tax (not reviewed)">switch in {r.switch_within}: sale + purchase</span>}
        {r.buys.length > 0 && <span className="chip text-ink-muted" title={r.buys.map((b: any) => `${b.name}: ${inr(b.amount)}`).join("\n")}>into {r.buys.map((b: any) => b.symbol).join(", ")}</span>}
        {r.grandfather_missing && <span className="chip text-warn" title="No 31 January 2018 value on file">no 2018 value</span>}
        {r.product_reason_label && <span className="chip text-ink-muted" title={r.reason}>{r.product_reason_label}</span>}
      </div></td>
    </tr>
  );
}

/** Each taxpayer alone: every tax year against the gain budget, with its sales. */
export function TransitionSchedule({ plan, limit }: { plan: any; limit?: number }) {
  const yearOf = (iso: string) => {
    const [y, m] = iso.split("-").map(Number);
    const start = m >= 4 ? y : y - 1;
    return `${start}-${String((start + 1) % 100).padStart(2, "0")}`;
  };
  const payers = (plan.taxpayers ?? []).filter((p: any) => p.years.length > 0);
  if (!payers.length) return <div className="px-3 py-3 text-center text-xs text-ink-muted">No sale scheduled</div>;
  return (
    <div className="divide-y divide-border-soft" data-testid="transition-schedule">
      {payers.map((p: any) => (
        <div key={p.person_id ?? p.entity_id} className="space-y-2 px-3 py-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-auto text-sm text-ink">{p.taxpayer}</span>
            {p.models.map((m: any) => <span key={m.mandate_id} className="chip text-ink-muted" title={`${m.mandate} · approved ${m.approved_on}`}>{m.model} {m.label}{m.demonstration ? " · demonstration" : ""}</span>)}
            {p.model_note && <span className="chip text-warn">{p.model_note}</span>}
          </div>
          {p.years.map((y: any) => {
            const rows = plan.sales.filter((r: any) => r.person_id === p.person_id && r.entity_id === p.entity_id && yearOf(r.date) === y.tax_year);
            const shown = rows.slice(0, limit ?? rows.length);
            return (
              <div key={y.tax_year} className="space-y-1" data-testid="transition-year">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="tile-label">{y.tax_year}</span>
                  {y.budget ? <span className="chip tabular-nums" title={y.budget.source}>budget {inr(y.budget.amount)}</span>
                    : <span className="chip text-warn">no gain budget on file</span>}
                  {(y.used > 0 || y.pending > 0) && <span className="chip text-ink-muted tabular-nums" title="Realised this year, and approved sales awaiting consent or settlement">used {inr(y.used)} · pending {inr(y.pending)}</span>}
                  <span className="chip tabular-nums" title="Realised, pending and this plan's gains, after the year's losses">counted {inr(y.counted_total)}</span>
                  {y.left !== null && (y.left < 0 ? <span className="chip text-crit tabular-nums">over by {inr(-y.left)}{y.over_before ? " before the plan" : ""}</span>
                    : <span className="chip text-ok tabular-nums">left {inr(y.left)}</span>)}
                  <span className="chip text-ink-muted tabular-nums" title="Long-term equity exemption this plan uses">exemption {inr(y.exemption.used_by_plan)} of {inr(y.exemption.limit)}</span>
                  <span className="chip tabular-nums">tax {inr(y.tax_estimate)} est.</span>
                  <span className="chip tabular-nums">load {inr(y.exit_load)}</span>
                  {(y.incomplete ?? []).map((i: string) => <span key={i} className="chip text-warn">{i.replace(/_/g, " ")} not on file</span>)}
                </div>
                {shown.length > 0 && (
                  <div className="overflow-x-auto"><table className="w-full text-xs">
                    <thead><tr className={head}><th className={th}>Day</th><th className={th}>Sell</th><th className={`${th} text-right`}>Units</th><th className={`${th} text-right`}>Value</th><th className={`${th} text-right`}>Gain</th><th className={`${th} text-right`}>Load</th><th className={th} /></tr></thead>
                    <tbody className="divide-y divide-border-soft">{shown.map((r: any) => <SaleRow key={`${r.ref}-${r.date}`} r={r} />)}</tbody>
                  </table></div>
                )}
                {rows.length > shown.length && <span className="chip text-ink-muted">+{rows.length - shown.length} more</span>}
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
}

/** What is not in the schedule, and why. */
export function TransitionLeftOut({ plan }: { plan: any }) {
  if (!plan.left_over?.length && !plan.not_assessed?.length) return null;
  return (
    <div className="space-y-1 px-3 py-2" data-testid="transition-left-out">
      {plan.left_over.map((r: any) => (
        <div key={`left-${r.ref}`} className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="mr-auto text-ink">{r.holding} <span className="text-ink-muted">· {r.taxpayer}</span></span>
          <span className="chip text-warn">left over</span>
          <span className="chip tabular-nums">{units(r.units)} units · gain {inr(r.gain)}</span>
          <span className="chip text-ink-muted">{r.why_label}</span>
        </div>
      ))}
      {plan.not_assessed.map((r: any) => (
        <div key={`na-${r.ref}`} className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="mr-auto text-ink">{r.holding} <span className="text-ink-muted">· {r.taxpayer} · {r.where}</span></span>
          <span className="chip text-warn">not assessed</span>
          {r.missing.map((m: string) => <span key={m} className="chip text-ink-muted">{m}</span>)}
        </div>
      ))}
    </div>
  );
}

/** Quarter by quarter: the gain still to be realised, and the distance from the model's weights. */
export function TransitionExhibit({ plan, limit }: { plan: any; limit?: number }) {
  const all: any[] = plan.exhibit ?? [];
  if (!all.length) return null;
  // A short card keeps today, the first quarters and the last.
  const rows = !limit || all.length <= limit ? all : [...all.slice(0, limit - 1), all[all.length - 1]];
  const most = Math.max(...all.map((q) => q.gain_to_realise), 1);
  return (
    <div className="space-y-1 px-3 py-2" data-testid="transition-exhibit">
      <div className="overflow-x-auto"><table className="w-full text-xs">
        <thead><tr className={head}>
          <th className={th}>Quarter</th><th className={`${th} text-right`}>Gain to realise</th><th className={th} />
          <th className={`${th} text-right`} title={DISTANCE}>From model, by line</th><th className={`${th} text-right`} title={DISTANCE}>By class</th>
          <th className={`${th} text-right`}>Sales</th><th className={`${th} text-right`}>Realised</th><th className={`${th} text-right`}>Load</th><th className={`${th} text-right`} title="Registered instalments, counted into underweight lines">SIP in</th>
        </tr></thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((q) => (
            <tr key={q.quarter} title={q.taxpayers.map((t: any) => `${t.taxpayer}: ${inr(t.gain_to_realise)}, ${share(t.distance_by_line)} by line`).join("\n")}>
              <td className="px-2 py-1 tabular-nums text-ink">{q.quarter}</td>
              <td className="px-2 py-1 text-right font-mono">{inr(q.gain_to_realise)}</td>
              <td className="w-24 px-2 py-1"><div className="h-1.5 rounded bg-border-soft"><div className="h-1.5 rounded bg-info" style={{ width: `${(q.gain_to_realise / most) * 100}%` }} /></div></td>
              <td className="px-2 py-1 text-right font-mono">{share(q.distance_by_line)}</td>
              <td className="px-2 py-1 text-right font-mono">{share(q.distance_by_class)}</td>
              <td className="px-2 py-1 text-right font-mono">{q.sales || ""}</td>
              <td className="px-2 py-1 text-right font-mono">{q.sales ? inr(q.gain) : ""}</td>
              <td className="px-2 py-1 text-right font-mono">{q.sales ? inr(q.exit_load) : ""}</td>
              <td className="px-2 py-1 text-right font-mono">{q.sip ? inr(q.sip) : ""}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
      <div className="flex flex-wrap gap-1.5">
        {rows.length < all.length && <span className="chip text-ink-muted">+{all.length - rows.length} quarters</span>}
        <span className="chip text-warn">prices held flat</span>
        <span className="chip text-ink-muted" title={DISTANCE}>not a tracking error</span>
        {(plan.sips?.length ?? 0) > 0 && <span className="chip text-ink-muted" title={plan.sips.map((s: any) => `${s.taxpayer}: ${s.fund}${s.simulated ? " (simulated)" : ""}`).join("\n")}>{plan.sips.length} SIPs counted at model lines</span>}
        {(plan.exhibit_left_out?.length ?? 0) > 0 && <span className="chip text-ink-muted" title={plan.exhibit_left_out.join("\n")}>{plan.exhibit_left_out.length} outside the exhibit</span>}
      </div>
    </div>
  );
}

export function TransitionBasis({ plan }: { plan: any }) {
  return (
    <div className="flex flex-wrap gap-1.5 px-3 py-2" data-testid="transition-basis">
      <span className="chip text-ink-muted">estimate</span>
      <span className="chip text-ink-muted" title={(plan.assumptions ?? []).join("\n")}>{plan.assumptions?.length ?? 0} assumptions</span>
      <span className="chip text-warn" title={(plan.not_modelled ?? []).join("\n")}>{plan.not_modelled?.length ?? 0} not modelled</span>
      {(plan.law ?? []).map((f: any) => (
        <span key={f.key} className="chip min-w-0 max-w-full text-ink-muted" title={`${f.label}. ${f.source} (as of ${f.as_of})`}>
          <span className="min-w-0 max-w-[26rem] truncate">{f.label}</span>
          <span className="shrink-0">· {f.counsel?.label ?? "Not reviewed"}</span>
        </span>
      ))}
    </div>
  );
}

function Frame({ children }: { children: React.ReactNode }) {
  return <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="transition-card">{children}</div>;
}

/** What a draft, an adoption or a read shows beside the answer. */
export function TransitionCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <Frame><div className="px-3 py-2"><span className="chip text-ink-muted" title={result.message}>No transition plan here</span></div></Frame>;
  }
  if (Array.isArray(result.households)) {
    return (
      <Frame>
        <div className="border-b border-border-soft px-3 py-2 text-sm font-medium text-ink">Adopted transition plans</div>
        {result.households.length === 0 ? <div className="px-3 py-3 text-center text-xs text-ink-muted">None adopted</div> : (
          <table className="w-full text-xs"><tbody className="divide-y divide-border-soft">
            {result.households.map((h: any) => (
              <tr key={h.household_id}>
                <td className="px-3 py-1.5 text-ink">{h.household}</td>
                <td className="px-3 py-1.5 tabular-nums text-ink-muted">v{h.version} · {reviewDay(h.adopted_on)}</td>
                <td className="px-3 py-1.5 tabular-nums">{h.sales} sales</td>
                <td className="px-3 py-1.5 text-right font-mono">{inr(h.gain)}</td>
              </tr>
            ))}
          </tbody></table>
        )}
      </Frame>
    );
  }
  const adopted = result.adopted;
  const plan = adopted ? adopted.plan : result.exhibit ? result : null;
  if (!plan) {
    return <Frame><div className="flex flex-wrap items-center gap-1.5 px-3 py-2"><span className="text-sm text-ink">{result.household}</span><span className="chip text-ink-muted">no adopted plan</span></div></Frame>;
  }
  return (
    <Frame>
      <div className="space-y-1.5 border-b border-border-soft px-3 py-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-sm font-medium text-ink">{plan.household}, transition plan</div>
          <div className="flex flex-wrap gap-1.5">
            {adopted
              ? <><span className="chip text-ok">adopted v{adopted.version}</span><span className="chip text-ink-muted tabular-nums" title={`${adopted.reason} · ${adopted.adopted_by}`}>{reviewDay(adopted.adopted_on)}</span><span className="chip text-ink-muted">{adopted.document}</span></>
              : <><span className="chip text-info">draft</span><span className="chip text-ink-muted tabular-nums">{reviewDay(plan.as_of)}</span></>}
            <span className="chip text-ink-muted">no order placed</span>
          </div>
        </div>
        <TransitionTotals plan={plan} />
        {(result.moved_since?.length ?? 0) > 0 && (
          <div className="flex flex-wrap gap-1.5" data-testid="transition-moved">
            {result.moved_since.map((m: any) => <span key={`${m.holding}-${m.what}`} className="chip text-warn" title={m.taxpayer}>{m.holding}: {m.what}</span>)}
          </div>
        )}
      </div>
      <div className="divide-y divide-border-soft">
        <TransitionFirst plan={plan} />
        <TransitionSchedule plan={plan} limit={SHOWN} />
        <TransitionLeftOut plan={plan} />
        <TransitionExhibit plan={plan} limit={QUARTERS} />
        <TransitionBasis plan={plan} />
      </div>
    </Frame>
  );
}
