/** The AI register (B-606, B-607, B-608): every AI use the code holds, what the firm recorded beside it, where its
 * evaluation stands on what it runs on now, and what is awaiting acceptance. Figures, tables and chips only. */

import { useViewNav } from "@/components/views/ViewNav";
import { money, units } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

const th = "px-3 py-1.5 font-medium";
const td = "px-3 py-1.5 align-top";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";

const STATE: Record<string, [string, string]> = {
  pass: ["Pass", "text-ok"], fail: ["Fail", "text-crit"], not_assessed: ["Not assessed", "text-warn"],
  stale: ["Stale", "text-warn"], none: ["None on file", "text-ink-muted"],
};
const ORIGIN: Record<string, string> = {
  first_seen: "First seen", detected: "Detected", accepted: "Accepted", routing: "Changed", typed: "Typed", rebased: "Same code",
};
const OUTCOME: Record<string, [string, string]> = {
  pass: ["Pass", "text-ok"], fail: ["Fail", "text-crit"], not_run: ["Not run", "text-warn"],
};
/** The figures a bar is measured from, in the order they are shown, each with its own reason when it is missing. */
const FIGURES: [string, string][] = [
  ["p50_ms", "latency"], ["first_token_p50_ms", "first token"], ["cost_per_call_usd", "cost a call"],
  ["cost_per_turn_usd", "cost a turn"], ["cost_per_proposal_usd", "cost a proposal"], ["approval_rate", "approval rate"],
];

/** A tier, and whether it is the seed's: one nobody decided holds nothing until compliance confirms it (B-626). */
function TierChips({ use, prefix = "" }: { use: any; prefix?: string }) {
  return (
    <>
      <span className={`chip ${use.risk_tier ? TIER[use.risk_tier] : "text-warn"}`} data-testid="ai-use-tier">{prefix}{use.risk_tier ?? "not recorded"}</span>
      {use.tier_seeded && <span className="chip ml-1 text-warn" data-testid="ai-use-tier-seeded">{use.would_hold_if_confirmed ? "seeded · holds nothing until confirmed" : "seeded"}</span>}
      {use.held && <span className="chip ml-1 text-crit" data-testid="ai-use-held">held</span>}
    </>
  );
}
const TIER: Record<string, string> = { high: "text-ink", medium: "text-ink-muted", low: "text-ink-muted" };

const pct = (v: number | null | undefined) => (v === null || v === undefined ? "not assessed" : `${Math.round(v * 100)}%`);
const fp = (v: string | null | undefined) => (v ? v.slice(0, 12) : "—");
const day = (v: string | null | undefined) => (v ? reviewDay(v.slice(0, 10)) : "—");

const BAR: Record<string, [string, string]> = {
  met: ["Meets bar", "text-ok"], not_met: ["Below bar", "text-crit"], not_assessed: ["Not assessed", "text-warn"],
};
const ms = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${v.toLocaleString()} ms`);
const usd = (v: number | null | undefined) => (v === null || v === undefined ? "—" : money(v, "USD", 4));

/** A use against its stated bar. With no bar it reads "no bar": nothing is compared with a figure nobody stated. */
export function BarChip({ use }: { use: any }) {
  if (!use.against_bar) return <span className="text-ink-muted">—</span>;
  if (!use.bar) return <span className="chip text-ink-muted" data-testid="ai-use-bar">no bar stated</span>;
  const [label, tone] = BAR[use.against_bar.state] ?? [use.against_bar.state, "text-ink-muted"];
  return <span className={`chip ${tone}`} data-testid="ai-use-bar">{label}</span>;
}

/** One use's bar, part by part: what was stated, what was measured over the window, and how the one reads against the other. */
export function AiBar({ use, bars }: { use: any; bars?: any[] }) {
  const m = use.measured;
  if (!m) return null;
  const parts: any[] = use.against_bar?.parts ?? [];
  const shown = (p: any) => (p.measured === null || p.measured === undefined ? "not assessed"
    : p.key === "cost" ? usd(p.measured) : typeof p.measured === "number" ? ms(p.measured) : String(p.measured).replace(/_/g, " "));
  return (
    <div className="border-t border-border-soft" data-testid="ai-bar">
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
        <span className="mr-auto text-xs text-ink">Good-enough bar</span>
        <BarChip use={use} />
        <span className="chip tabular-nums text-ink-muted" data-testid="ai-bar-window" title={m.figures_basis ? `${m.figures_basis.window_days} window` : undefined}>last {m.window_days} days · {m.calls} calls · {m.timed_calls} timed</span>
        <span className="chip tabular-nums text-ink-muted" data-testid="ai-bar-latency">median {ms(m.p50_ms)} · p95 {ms(m.p95_ms)}</span>
        <span className="chip tabular-nums text-ink-muted" data-testid="ai-bar-first-token">first token {ms(m.first_token_p50_ms)}</span>
        <span className={`chip tabular-nums ${m.unpriced_models.length ? "text-warn" : "text-ink-muted"}`} data-testid="ai-bar-cost">
          {m.unpriced_models.length ? `no price for ${m.unpriced_models.join(", ")}` : `${usd(m.cost_per_call_usd)} a call`}
        </span>
        {m.cost_per_turn_usd != null && <span className="chip tabular-nums text-ink-muted" data-testid="ai-bar-cost-turn">{usd(m.cost_per_turn_usd)} a turn · {units(m.turns)} turns</span>}
        {m.cost_per_proposal_usd != null && <span className="chip tabular-nums text-ink-muted" data-testid="ai-bar-cost-proposal">{usd(m.cost_per_proposal_usd)} a proposal · {units(m.proposals_raised)} raised</span>}
        <span className="chip tabular-nums text-ink-muted" data-testid="ai-bar-approval">{m.approval_rate === null ? `${m.decided} decided` : `${Math.round(m.approval_rate * 100)}% approved of ${m.decided}`}</span>
        {m.rolled_back > 0 && <span className="chip tabular-nums text-warn" data-testid="ai-bar-rolled-back">{m.rolled_back} rolled back</span>}
        <span className="chip tabular-nums text-ink-muted" data-testid="ai-bar-floors">
          needs at least {m.min_calls} calls · {m.min_decided} decided
          {m.figures_basis && ` · ${Object.values(m.figures_basis).every((b) => b === "the firm's") ? "the firm's figures" : Object.values(m.figures_basis).some((b) => b === "the firm's") ? "partly the firm's figures" : "the product's default figures"}`}
        </span>
      </div>
      {m.reasons && FIGURES.some(([k]) => m.reasons[k]) && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="ai-bar-reasons">
          <span className="text-[10px] uppercase tracking-wide text-ink-muted">Not assessed</span>
          {FIGURES.filter(([k]) => m.reasons[k]).map(([k, label]) => (
            <span key={k} className="chip max-w-full whitespace-normal text-left text-warn" data-testid="ai-bar-reason">{label} · {m.reasons[k]}</span>
          ))}
        </div>
      )}
      {parts.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs" data-testid="ai-bar-parts">
            <thead><tr className={head}><th className={th}>Measure</th><th className={th}>Stated</th><th className={th}>Measured</th><th className={th}>Reads</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {parts.map((p) => (
                <tr key={p.key} data-testid="ai-bar-part">
                  <td className={`${td} text-ink`}>{p.label}</td>
                  <td className={`${td} min-w-[9rem] text-ink-muted`}>{p.bar}</td>
                  <td className={`${td} tabular-nums text-ink-muted`}>{shown(p)}</td>
                  <td className={td}>
                    <span className={`chip ${(BAR[p.state] ?? ["", "text-ink-muted"])[1]}`}>{(BAR[p.state] ?? [p.state])[0]}</span>
                    {p.why && <span className="ml-1.5 text-ink-muted">{p.why}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {bars && bars.length > 0 && (
        <ul className="divide-y divide-border-soft border-t border-border-soft" data-testid="ai-bar-history">
          {bars.map((b) => (
            <li key={b.id} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5">
              <span className={`chip tabular-nums ${b.stands ? "text-ink" : "text-ink-muted"}`}>
                {b.stands ? "stands" : "replaced"} · {b.stated_by} · {day(b.stated_at)}
              </span>
              {b.reason && <span className="min-w-0 text-xs text-ink-muted">{b.reason}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function StateChip({ state }: { state: string }) {
  const [label, tone] = STATE[state] ?? [state, "text-ink-muted"];
  return <span className={`chip ${tone}`} data-testid="ai-evaluation-state">{label}</span>;
}

/** The four measures, as chips. A share with nothing to divide by reads "not assessed". */
export function AiMeasures({ measures }: { measures: any }) {
  const inv = measures.inventory_currency, ev = measures.evaluation, vi = measures.violations, evd = measures.evidence;
  return (
    <div className="flex flex-wrap items-center gap-1.5" data-testid="ai-register-measures">
      <span className="chip tabular-nums text-ink-muted" data-testid="ai-measure-inventory">inventory {inv.uses_on_inventory}/{inv.uses_in_code} · {pct(inv.share)}</span>
      <span className="chip tabular-nums text-ink-muted" data-testid="ai-measure-owners">{inv.with_named_owner} named owners</span>
      <span className={`chip tabular-nums ${ev.pass_rate === null ? "text-warn" : "text-ink-muted"}`} data-testid="ai-measure-evaluation">
        evaluated {ev.evaluated}/{ev.uses_calling_a_model} · pass rate {pct(ev.pass_rate)}
      </span>
      <span className={`chip tabular-nums ${ev.held_without_a_pass ? "text-crit" : "text-ink-muted"}`} data-testid="ai-measure-held">
        {ev.held_without_a_pass}/{ev.held_uses} high tier without a pass
      </span>
      <span className={`chip tabular-nums ${vi.in_window ? "text-crit" : "text-ink-muted"}`} data-testid="ai-measure-violations">{vi.in_window} violations · {vi.total} ever</span>
      <span className="chip tabular-nums text-ink-muted" data-testid="ai-measure-evidence">calls with fingerprint {evd.calls_with_fingerprint}/{evd.calls} · {pct(evd.calls_share)}</span>
      {measures.bars && (
        <span className={`chip tabular-nums ${measures.bars.not_met ? "text-crit" : "text-ink-muted"}`} data-testid="ai-measure-bars">
          bars {measures.bars.stated}/{measures.bars.uses_calling_a_model} · {measures.bars.met} met · {measures.bars.not_met} below · {measures.bars.not_assessed} not assessed
        </span>
      )}
      <span className="chip tabular-nums text-ink-muted" data-testid="ai-measure-proposals">proposals stamped {evd.proposals_stamped}/{evd.proposals} · {pct(evd.proposals_share)}</span>
      {inv.seeded_tiers > 0 && (
        <span className="chip tabular-nums text-warn" data-testid="ai-measure-seeded" title="A tier the seed wrote holds nothing until compliance confirms it">
          {inv.seeded_tiers} seeded tiers · {inv.seeded_high_tiers} high
        </span>
      )}
      {measures.cut_offs && (
        <span className={`chip tabular-nums ${measures.cut_offs.calls ? "text-warn" : "text-ink-muted"}`} data-testid="ai-measure-cut-offs">{measures.cut_offs.calls} answers cut off</span>
      )}
      <span className="chip text-ink-muted" data-testid="ai-register-certifies">certifies nothing</span>
    </div>
  );
}

/** What runs now that nobody has accepted. */
export function AiAwaiting({ rows }: { rows: any[] }) {
  const nav = useViewNav();
  if (!rows?.length) return null;
  return (
    <div className="overflow-x-auto" data-testid="ai-awaiting">
      <table className="w-full text-xs">
        <thead><tr className={head}><th className={th}>Awaiting acceptance</th><th className={th}>Changed</th><th className={th}>Accepted</th><th className={th}>Runs now</th><th className={th}>Detected</th>{nav.say && <th className={th}><span className="sr-only">Action</span></th>}</tr></thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((a) => (
            <tr key={`${a.use_key}-${a.kind}`} data-testid="ai-awaiting-row">
              <td className={`${td} text-warn`}>{a.name}</td>
              <td className={`${td} text-ink-muted`}>{a.kind_label}</td>
              <td className={`${td} font-mono text-ink-muted`}>{a.accepted}</td>
              <td className={`${td} font-mono text-ink`}>{a.now}</td>
              <td className={`${td} tabular-nums text-ink-muted`}>{a.detected_at ? day(a.detected_at) : "not yet called"}</td>
              {nav.say && (
                <td className={td}>
                  <button type="button" className="btn-outline px-2 py-0.5 text-[11px]" data-testid="ai-awaiting-accept" aria-label={`Accept the change to ${a.name}`}
                    onClick={() => nav.say?.(`Accept the change to ${a.name} (${a.kind_label}): it was ${a.accepted} and now runs ${a.now}.`)}>Accept</button>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Every use, one row each. */
export function AiUses({ uses, onlyModel = false }: { uses: any[]; onlyModel?: boolean }) {
  const rows = onlyModel ? uses.filter((u) => u.calls_model) : uses;
  return (
    <div className="overflow-x-auto" data-testid="ai-uses">
      <table className="w-full text-xs">
        <thead>
          <tr className={head}>
            <th className={th}>Use</th><th className={th}>Kind</th><th className={th}>Model</th><th className={th}>Tier</th><th className={th}>Owner</th>
            <th className={th}>Evaluation</th><th className={th}>Bar</th><th className={th}>Instructions</th><th className={th}>Tools</th><th className={`${th} text-right`}>Calls</th><th className={th}>Review due</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((u) => (
            <tr key={u.key} data-testid="ai-use-row">
              <td className={`${td} min-w-[10rem] text-ink`} title={u.module ?? undefined}>
                {u.name}
                {u.awaiting_acceptance?.length > 0 && <span className="chip ml-1 text-warn" data-testid="ai-use-awaiting">awaiting acceptance</span>}
                {u.cut_off_calls > 0 && <span className="chip ml-1 tabular-nums text-warn" data-testid="ai-use-cut-offs">{u.cut_off_calls} cut off</span>}
                {!u.on_inventory && <span className="chip ml-1 text-ink-muted" data-testid="ai-use-unlisted">not on inventory</span>}
              </td>
              <td className={`${td} text-ink-muted`}>{u.kind_label}</td>
              <td className={`${td} font-mono text-ink-muted`}>
                {u.calls_model ? Array.from(new Set(Object.values(u.models as Record<string, string>))).join(", ") : <span className="chip text-ink-muted">no model</span>}
              </td>
              <td className={`${td} whitespace-nowrap`}><TierChips use={u} /></td>
              <td className={`${td} text-ink-muted`} title={u.owner_title ?? undefined}>{u.owner ?? <span className="chip text-ink-muted">not named</span>}</td>
              <td className={td}>{u.evaluation ? <StateChip state={u.evaluation.state} /> : <span className="text-ink-muted">—</span>}</td>
              <td className={td}><BarChip use={u} /></td>
              <td className={`${td} whitespace-nowrap font-mono text-ink-muted`} title={u.prompt_basis ?? undefined}>{fp(u.prompt_fp)}</td>
              <td className={`${td} whitespace-nowrap font-mono text-ink-muted`}>{u.tools_fp ? `${fp(u.tools_fp)} · ${u.tools}` : "—"}</td>
              <td className={`${td} text-right tabular-nums text-ink-muted`}>{u.calls}</td>
              <td className={`${td} whitespace-nowrap tabular-nums ${u.review_overdue ? "text-warn" : "text-ink-muted"}`}>{day(u.review_due_on)}</td>
            </tr>
          ))}
          {rows.length === 0 && <tr><td className={td} colSpan={11}><span className="chip text-ink-muted">no AI use found</span></td></tr>}
        </tbody>
      </table>
    </div>
  );
}

/** The change log: what was first seen, detected, accepted or changed, newest first. */
export function AiChanges({ rows }: { rows: any[] }) {
  if (!rows?.length) return null;
  return (
    <div className="overflow-x-auto" data-testid="ai-changes">
      <table className="w-full text-xs">
        <thead><tr className={head}><th className={th}>Change</th><th className={th}>Entry</th><th className={th}>Before</th><th className={th}>After</th><th className={th}>By</th><th className={th}>Reason</th><th className={th}>On</th></tr></thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((c) => (
            <tr key={c.id} data-testid="ai-change-row">
              <td className={`${td} text-ink`}>{c.name ?? c.description}<span className="chip ml-1 text-ink-muted">{c.kind}</span></td>
              <td className={td}><span className={`chip ${c.origin === "detected" ? "text-warn" : c.origin === "accepted" ? "text-ok" : "text-ink-muted"}`}>{ORIGIN[c.origin] ?? c.origin}</span></td>
              <td className={`${td} font-mono text-ink-muted`}>{c.before ?? "—"}</td>
              <td className={`${td} font-mono text-ink`}>{c.after ?? "—"}</td>
              <td className={`${td} text-ink-muted`}>{c.by}</td>
              <td className={`${td} max-w-[16rem] text-ink-muted`}><span className="line-clamp-2" title={c.reason ?? undefined}>{c.reason ?? "—"}</span></td>
              <td className={`${td} tabular-nums text-ink-muted`}>{day(c.at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** One use: its evaluations as recorded, and its latest calls as their record holds them. */
export function AiUseDetail({ detail, runs }: { detail: any; runs?: { uses: string[]; pass_mark: number | null } }) {
  const u = detail.use;
  const nav = useViewNav();
  // The latest evaluation Astra ran, case by case (B-631).
  const ran = detail.evaluations.find((e: any) => e.run_by_astra && !e.withdrawn && e.run);
  return (
    <div data-testid="ai-use-detail">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">{u.name}</span>
        <TierChips use={u} prefix="tier " />
        {u.evaluation && <StateChip state={u.evaluation.state} />}
        {runs?.uses.includes(u.key) && (
          <span className="chip tabular-nums text-ink-muted" data-testid="ai-eval-pass-mark">pass mark {runs.pass_mark == null ? "none set" : `${Math.round(runs.pass_mark * 100)}%`}</span>
        )}
        {runs?.uses.includes(u.key) && nav.say && (
          <button type="button" className="btn-outline px-2 py-0.5 text-[11px]" data-testid="ai-eval-run" aria-label={`Run evaluation cases for ${u.name}`}
            onClick={() => nav.say?.(`Run Astra's evaluation cases for ${u.name}.`)}>Run cases</button>
        )}
      </div>
      {detail.evaluations.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full text-xs" data-testid="ai-evaluations">
            <thead>
              <tr className={head}>
                <th className={th}>Evaluated</th><th className={th}>Model</th><th className={th}>Result</th>
                {detail.families.map((f: any) => <th key={f.key} className={th}>{f.label}</th>)}
                <th className={th}>Document</th><th className={th}>Recorded by</th><th className={th}>Stands</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {detail.evaluations.map((e: any) => (
                <tr key={e.id} data-testid="ai-evaluation-row">
                  <td className={`${td} whitespace-nowrap tabular-nums text-ink-muted`}>{day(e.evaluated_on)}</td>
                  <td className={`${td} font-mono text-ink-muted`}>{e.model}</td>
                  <td className={td}><StateChip state={e.result} /></td>
                  {detail.families.map((f: any) => <td key={f.key} className={td}><StateChip state={e.cases?.[f.key] ?? "not_assessed"} /></td>)}
                  <td className={`${td} max-w-[14rem] text-ink-muted`}><span className="line-clamp-2" title={e.document}>{e.document}</span></td>
                  <td className={`${td} text-ink-muted`}>{e.recorded_by}{e.run_by_astra && <span className="chip ml-1 text-ink-muted" data-testid="ai-evaluation-run-by-astra">run by Astra</span>}</td>
                  <td className={td}>
                    {e.withdrawn ? <span className="chip text-ink-muted" title={e.withdrawal_reason ?? undefined}>withdrawn</span>
                      : <span className={`chip ${e.runs_now ? "text-ok" : "text-warn"}`}>{e.runs_now ? "on what runs now" : "stale"}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <div className="px-3 py-2"><span className="chip text-ink-muted" data-testid="ai-evaluations-none">no evaluation on file</span></div>}
      {ran && (
        <div className="overflow-x-auto border-t border-border-soft" data-testid="ai-eval-run-cases">
          <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
            <span className="mr-auto text-xs text-ink">Cases Astra ran · {day(ran.evaluated_on)}</span>
            <span className="chip font-mono text-ink-muted">{ran.model}</span>
            <span className="chip tabular-nums text-ink-muted">{units(ran.run.calls_made)} model calls · {usd(ran.run.cost_usd)}</span>
            <span className="chip tabular-nums text-ink-muted">pass mark {ran.run.pass_mark == null ? "none set" : `${Math.round(ran.run.pass_mark * 100)}%`}</span>
            <span className="chip text-ink-muted">invented data</span>
            <span className="chip text-ink-muted">read by code</span>
          </div>
          <table className="w-full text-xs">
            <thead><tr className={head}><th className={th}>Case</th><th className={th}>Family</th><th className={th}>Outcome</th><th className={th}>Read as</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {(ran.run.cases ?? []).map((c: any) => (
                <tr key={c.key} data-testid="ai-eval-case-row">
                  <td className={`${td} max-w-[18rem] text-ink`}><span className="line-clamp-2" title={c.asked}>{c.asked}</span></td>
                  <td className={`${td} text-ink-muted`}>{detail.families.find((f: any) => f.key === c.family)?.label ?? c.family}</td>
                  <td className={td}><span className={`chip ${(OUTCOME[c.outcome] ?? ["", "text-ink-muted"])[1]}`}>{(OUTCOME[c.outcome] ?? [c.outcome])[0]}</span></td>
                  <td className={`${td} min-w-[10rem] max-w-[20rem] text-ink-muted`}>{c.why}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <AiBar use={u} bars={detail.bars} />
      <AiChanges rows={detail.changes} />
      {detail.recent_calls.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-xs" data-testid="ai-recent-calls">
            <thead><tr className={head}><th className={th}>Call</th><th className={th}>Task</th><th className={th}>Model</th><th className={th}>Instructions</th><th className={th}>Tools</th><th className={`${th} text-right`}>Tokens in · out</th><th className={`${th} text-right`}>Cache read · written</th><th className={`${th} text-right`}>Whole answer</th><th className={`${th} text-right`}>First token</th><th className={`${th} text-right`}>Masked</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {detail.recent_calls.map((c: any) => (
                <tr key={c.id} data-testid="ai-call-row">
                  <td className={`${td} tabular-nums text-ink-muted`}>{day(c.at)}</td>
                  <td className={`${td} text-ink-muted`}>{c.task}</td>
                  <td className={`${td} font-mono text-ink-muted`}>
                    {c.model}{c.is_fallback && <span className="chip ml-1 text-warn">no model answered</span>}
                    {c.cut_off && <span className="chip ml-1 text-warn" data-testid="ai-call-cut-off">cut off</span>}
                    {c.unpriced && <span className="chip ml-1 text-warn" data-testid="ai-call-unpriced">no price</span>}
                    {c.for_an_evaluation && <span className="chip ml-1 text-ink-muted">evaluation case</span>}
                  </td>
                  <td className={`${td} font-mono text-ink-muted`}>{fp(c.prompt_fp)}</td>
                  <td className={`${td} font-mono text-ink-muted`}>{fp(c.tools_fp)}</td>
                  <td className={`${td} text-right tabular-nums text-ink-muted`}>{units(c.input_tokens)} · {units(c.output_tokens)}</td>
                  <td className={`${td} whitespace-nowrap text-right tabular-nums text-ink-muted`} data-testid="ai-call-cache">{c.cache_read_tokens == null && c.cache_write_tokens == null ? "not recorded" : `${units(c.cache_read_tokens ?? 0)} · ${units(c.cache_write_tokens ?? 0)}`}</td>
                  <td className={`${td} whitespace-nowrap text-right tabular-nums text-ink-muted`} data-testid="ai-call-latency">{c.latency_ms === null || c.latency_ms === undefined ? (c.is_fallback ? "—" : "not recorded") : ms(c.latency_ms)}</td>
                  <td className={`${td} whitespace-nowrap text-right tabular-nums text-ink-muted`} data-testid="ai-call-first-token">{ms(c.first_token_ms)}</td>
                  <td className={`${td} text-right tabular-nums text-ink-muted`}>{c.masked ?? 0}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** What a read shows beside the answer: the measures, what is awaiting acceptance, then one use or the uses that call a model. */
export function AiRegisterCard({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="ai-register-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">AI register</span>
        {result.prices && <span className="chip tabular-nums text-ink-muted" data-testid="ai-register-prices" title={result.prices.source}>list prices read {day(result.prices.as_of)}</span>}
        <span className="chip tabular-nums text-ink-muted">as of {day(result.as_of)}</span>
      </div>
      <div className="border-b border-border-soft px-3 py-2"><AiMeasures measures={result.measures} /></div>
      <AiAwaiting rows={result.awaiting_acceptance} />
      {result.detail ? <AiUseDetail detail={result.detail} runs={result.evaluation_runs} /> : (
        <details data-testid="ai-register-uses">
          <summary className="flex cursor-pointer items-center gap-1.5 border-t border-border-soft px-3 py-1.5 text-xs text-ink">
            <span className="mr-auto">Uses that call a model</span>
            <span className="chip tabular-nums text-ink-muted">{result.uses.filter((u: any) => u.calls_model).length}</span>
          </summary>
          <AiUses uses={result.uses} onlyModel />
        </details>
      )}
    </div>
  );
}
