import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";
import { AdviceHoldChips } from "./AdvicePracticeCard";

/** B-440: India's program-selection file. The ladder as a table: each program's ticket-size gate today, who places it,
 * where it stands on the version in force and what was recorded about it. Nothing here recommends a program. */

export const PROGRAM_STATUS: Record<string, { label: string; tone: string }> = {
  chosen: { label: "Chosen", tone: "text-ok" },
  shortlisted: { label: "Shortlisted", tone: "text-info" },
  deferred: { label: "Deferred", tone: "text-warn" },
  declined: { label: "Declined", tone: "text-ink-muted" },
};
const GATE: Record<string, { label: string; tone: string }> = {
  open: { label: "Opens", tone: "text-ink" },
  below: { label: "Below minimum", tone: "text-ink-muted" },
  needs_fact: { label: "Needs a fact", tone: "text-warn" },
};
const PLACED: Record<string, string> = { firm: "firm may place", elsewhere: "placed outside the firm", no_licence: "no licence on file" };

export function ProgramStatusChip({ status }: { status: string | null | undefined }) {
  const s = status ? PROGRAM_STATUS[status] : null;
  return <span className={`chip ${s?.tone ?? "text-ink-muted"}`} data-testid="program-status">{s?.label ?? "Not on file"}</span>;
}

export function CrossedChip({ c }: { c: any }) {
  return (
    <span className="chip text-warn" data-testid="program-crossed" title={c.said}>
      {c.label}: {GATE[c.was]?.label.toLowerCase()} → {GATE[c.now]?.label.toLowerCase()}
    </span>
  );
}

/** The ladder for one household. */
export function ProgramLadder({ view }: { view: any }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid="program-ladder">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="py-1.5 pr-3 font-medium">Program</th>
            <th className="py-1.5 pr-3 font-medium">Gate today</th>
            <th className="py-1.5 font-medium">On file</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {(view.programs ?? []).map((p: any) => (
            <tr key={p.program} data-testid={`program-row-${p.program}`}>
              <td className="py-1.5 pr-3 align-top">
                <div className="text-ink">{p.label}</div>
                <span className="chip mt-1 text-ink-muted" title={p.execution?.said}>{PLACED[p.execution?.state] ?? p.execution?.state}</span>
              </td>
              <td className="py-1.5 pr-3 align-top">
                {p.gate ? (
                  <div className="flex flex-col items-start gap-1">
                    <span className={`chip ${GATE[p.gate.state]?.tone ?? "text-ink-muted"}`} title={p.gate.said}>{GATE[p.gate.state]?.label}</span>
                    <span className="font-mono tabular-nums text-ink-muted">min {money(p.gate.minimum)}</span>
                    {p.crossed && <span className="chip text-warn">was {GATE[p.gate_recorded]?.label.toLowerCase()}</span>}
                  </div>
                ) : <span className="chip text-ink-muted">no ticket minimum</span>}
              </td>
              <td className="py-1.5 align-top">
                {(p.options ?? []).length === 0 ? <ProgramStatusChip status={null} /> : p.options.map((o: any) => (
                  <div key={o.id} className="mb-1.5 last:mb-0" data-testid="program-option">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <ProgramStatusChip status={o.status} />
                      {o.product && <span className="chip text-ink">{o.product}</span>}
                      {o.quote_reference && <span className="chip text-ink-muted" title={o.quote_reference}>quote on file</span>}
                    </div>
                    <div className="mt-0.5 text-ink">{o.reason}</div>
                    {o.derivative_statement && (
                      <div className="mt-0.5 flex flex-wrap items-start gap-1.5" data-testid="program-derivative">
                        <span className="chip text-warn">derivatives</span><span className="text-ink-muted">{o.derivative_statement}</span>
                      </div>
                    )}
                    {p.program === "sif" && (
                      <div className="mt-0.5 flex flex-wrap items-center gap-1.5" data-testid="program-sif-suitability">
                        {[["shorting_understood", "shorting understood"], ["interval_liquidity_understood", "interval liquidity understood"]].map(([k, label]) => (
                          <span key={k} className={`chip ${o[k] === true ? "text-ok" : o[k] === false ? "text-crit" : "text-warn"}`} data-testid={`program-sif-${k}`}>
                            {label}: {o[k] === true ? "yes" : o[k] === false ? "no" : "not recorded"}
                          </span>
                        ))}
                        {o.sif_terms?.state === "on_file" ? (
                          <span className="chip text-ink-muted" data-testid="program-sif-terms">{o.sif_terms.manager}: terms on file</span>
                        ) : <span className="chip text-warn" data-testid="program-sif-terms">{o.sif_terms?.state === "ambiguous" ? "SIF terms: more than one match" : "SIF terms not on file"}</span>}
                        {o.sif_terms?.state === "on_file" && (o.sif_terms.groups ?? []).map((g: any) => (
                          <span key={g.group} className="flex flex-wrap items-center gap-1" data-testid={`program-sif-group-${g.group}`}>
                            <span className="tile-label">{g.label}</span>
                            {g.state === "on_file"
                              ? g.terms.map((t: any) => <span key={t.term} className="chip tabular-nums text-ink-muted" title={t.document}>{t.label}: {t.said}</span>)
                              : <span className="chip text-warn">not on file</span>}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ProgramFileChips({ view }: { view: any }) {
  const now = view.current;
  return (
    <div className="flex flex-wrap gap-1.5" data-testid="program-basis">
      {now ? <span className="chip text-ink">version {now.version} · {reviewDay(now.decided_on)}</span> : <span className="chip text-ink-muted">none on file</span>}
      {now && <span className="chip text-ink-muted" title={now.document}>document</span>}
      <span className="chip text-ink-muted">
        {view.assets?.amount === null || view.assets?.amount === undefined ? "no asset figure on file" : `recorded assets ${money(view.assets.amount)}`}
      </span>
      {(view.refresh ?? []).map((c: any) => <CrossedChip key={c.program} c={c} />)}
      <AdviceHoldChips gate={view.pre_advice} />
      <span className="chip text-ink-muted" title={view.note}>opens ≠ recommended</span>
      <span className="chip text-ink-muted" title={view.placing_note}>readings not reviewed</span>
    </div>
  );
}

/** Every household's version in force. `link` makes each name open that client. */
export function ProgramHouseholds({ view, limit, link }: { view: any; limit?: number; link?: (row: any) => React.ReactNode }) {
  const rows: any[] = view.households ?? [];
  const label = (key: string) => (view.ladder ?? []).find((p: any) => p.program === key)?.label ?? key;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid="program-households">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="py-1.5 pr-3 font-medium">Client</th>
            <th className="py-1.5 pr-3 font-medium">Version</th>
            <th className="py-1.5 pr-3 font-medium">Chosen</th>
            <th className="py-1.5 font-medium">Refresh</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.slice(0, limit ?? rows.length).map((r) => (
            <tr key={r.household_id}>
              <td className="py-1.5 pr-3 text-ink">{link ? link(r) : r.household}</td>
              <td className="py-1.5 pr-3 font-mono tabular-nums text-ink-muted">{r.version ? `${r.version} · ${reviewDay(r.decided_on)}` : "not on file"}</td>
              <td className="py-1.5 pr-3 text-ink-muted">
                {Object.entries(r.standing ?? {}).filter(([, v]) => v === "chosen").map(([k]) => label(k)).join(", ") || "—"}
              </td>
              <td className="py-1.5">{(r.refresh ?? []).map((c: any) => <CrossedChip key={c.program} c={c} />)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {limit && rows.length > limit && <span className="chip mt-1.5 text-ink-muted">+{rows.length - limit} more</span>}
    </div>
  );
}

export function ProgramSelectionCard({ result }: { result: any }) {
  if (!result?.applies) return null;
  const one = Array.isArray(result.programs);
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="program-selection-card">
      <div className="border-b border-border-soft px-3 py-2 text-sm font-medium text-ink">Program selection{one ? ` · ${result.household}` : ""}</div>
      <div className="space-y-2 px-3 py-2">
        {one ? (
          <>
            <ProgramFileChips view={result} />
            <ProgramLadder view={result} />
            {result.current?.cost_comparison?.applies && (
              <div className="flex flex-wrap gap-1.5" data-testid="program-kept-costs">
                <span className="chip text-ink-muted">kept costs · {reviewDay(result.current.cost_comparison.as_of)}</span>
                {result.current.cost_comparison.stacks.map((s: any) => (
                  <span key={s.key} className={`chip ${s.total === null ? "text-ink-muted" : "text-ink"}`} title={s.provider ?? undefined}>
                    {s.title}: {s.total === null ? "not assessed" : money(s.total, result.current.cost_comparison.currency)}
                  </span>
                ))}
              </div>
            )}
          </>
        ) : (
          <>
            <div className="flex flex-wrap gap-1.5">
              <span className="chip text-ink">{result.counts?.on_file ?? 0} of {result.counts?.households ?? 0} on file</span>
              <span className={`chip ${result.counts?.refresh_due ? "text-warn" : "text-ink-muted"}`}>{result.counts?.refresh_due ?? 0} to refresh</span>
            </div>
            <ProgramHouseholds view={result} limit={8} />
          </>
        )}
      </div>
    </div>
  );
}
