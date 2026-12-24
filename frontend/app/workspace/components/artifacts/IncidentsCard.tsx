import { reviewDay } from "./ReviewsCard";

const CLOCK_TONE: Record<string, string> = {
  in_time: "text-ok", running: "text-warn", past_due: "text-crit", late: "text-crit", not_classified: "text-warn", no_clock: "text-ink-muted",
};
const DRILL_TONE: Record<string, string> = { current_version: "text-ok", earlier_version: "text-warn", not_recorded: "text-warn" };
const RESULT_TONE: Record<string, string> = { passed: "text-ok", gaps: "text-warn", failed: "text-crit" };
const REVIEW_TONE: Record<string, string> = { current: "text-ok", due_soon: "text-warn", overdue: "text-crit", not_recorded: "text-ink-muted" };
const FREEZE_TONE: Record<string, string> = { in_force: "text-warn", upcoming: "text-ink", ended: "text-ink-muted", withdrawn: "text-ink-muted" };
const TIMING_TONE: Record<string, string> = { inside: "text-ok", over: "text-crit", not_timed: "text-warn", not_rehearsed: "text-ink-muted" };
const TOLD_TONE: Record<string, string> = {
  told_in_time: "text-ok", told_late: "text-crit", told: "text-ink-muted", not_recorded: "text-warn", not_a_report: "text-ink-muted",
};
const SHOWN = 6;

const span = (m: number) => {
  const d = Math.floor(m / 1440), h = Math.floor((m % 1440) / 60), r = m % 60;
  return d ? `${d}d ${h}h` : h ? `${h}h ${r}m` : `${r}m`;
};

/** The reporting figure with its standing: assumed, and what counsel said. Beside every clock. */
export function ClockBasis({ result }: { result: any }) {
  const f = result.law?.[0];
  return (
    <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2" data-testid="incidents-law">
      {f && <span className="chip tabular-nums text-warn" title={f.source}>CERT-In: {f.value}h from noticing, assumed</span>}
      {f?.counsel && <span className="chip text-ink-muted">counsel: {f.counsel.label.toLowerCase()}</span>}
      {f && <span className="chip tabular-nums text-ink-muted">as of {reviewDay(f.as_of)}</span>}
      {result.no_clock_read?.map((x: any) => (
        <span key={x.key} className="chip text-ink-muted" title={x.said} data-testid="incident-noclock">{x.label}: no clock read</span>
      ))}
    </div>
  );
}

export function IncidentFigures({ result }: { result: any }) {
  const k = result.clocks, r = result.readiness;
  const none = k.state === "not_assessed";
  const tiles: [string, string, string, string][] = [
    ["Reported in time", none ? "not assessed" : `${k.in_time} of ${k.applied}`, none ? "no cyber incident on file" : `${k.late} late`, "incidents-in-time"],
    ["Clock open", String(k.running + k.past_due), `${k.past_due} past the hours, no report recorded`, "incidents-open-clock"],
    ["Playbooks drilled", `${r.standing_drilled} of ${r.playbooks}`, `${r.on_file} on file, ${r.never_drilled} no drill recorded`, "incidents-drilled"],
    ["Clock rehearsed", r.clock_rehearsed_on ? reviewDay(r.clock_rehearsed_on) : "not recorded",
      r.clock_drills?.state === "assessed" ? `${r.clock_drills.inside} inside, ${r.clock_drills.over} over, ${r.clock_drills.not_timed} not timed`
        : "drill timing not assessed", "incidents-rehearsed"],
  ];
  return (
    <div className="grid grid-cols-2 gap-px bg-border-soft cq-md:grid-cols-4" data-testid="incidents-figures">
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

export function FreezeRows({ result }: { result: any }) {
  const rows: any[] = result.freezes;
  return (
    <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2" data-testid="incidents-freeze">
      {rows.length === 0 && <span className="chip text-ink-muted">no change freeze recorded</span>}
      {rows.map((f) => (
        <span key={f.reference} className={`chip tabular-nums ${FREEZE_TONE[f.state]}`} data-testid="freeze-window"
          title={`${f.reference} · ${f.reason} · ${f.document}${f.withdrawn_reason ? ` · withdrawn: ${f.withdrawn_reason}` : ""}`}>
          {f.label}: {reviewDay(f.starts_on)} to {reviewDay(f.ends_on)} · {f.state_label.toLowerCase()}
        </span>
      ))}
      {rows.length > 0 && <span className="chip text-ink-muted" data-testid="freeze-effect">shown only: blocks nothing</span>}
    </div>
  );
}

/** One incident: when it was noticed, where its clock stands, what was reported and done, and the playbook it is read against. */
export function IncidentRow({ i, steps = false }: { i: any; steps?: boolean }) {
  const c = i.clock;
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="incident-row" title={i.summary}>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto text-sm text-ink"><span className="font-mono text-xs">{i.reference}</span> · {i.category_label}</span>
        <span className={`chip ${CLOCK_TONE[c.state]}`} data-testid="incident-clock">
          {c.label}{c.state === "running" ? `: ${span(c.minutes_left)} left` : c.minutes_over != null ? `: ${span(c.minutes_over)} over` : ""}
        </span>
        <span className="chip text-ink-muted" data-testid="incident-status">{i.status_label}</span>
      </div>
      <div className="flex flex-wrap gap-1.5">
        <span className="chip tabular-nums text-ink">noticed {i.noticed_said}</span>
        {i.started_said && <span className="chip tabular-nums text-ink-muted">started {i.started_said}</span>}
        {c.applies && <span className="chip tabular-nums text-warn">report due {c.due_said} ({c.hours}h, assumed)</span>}
        {c.applies && c.reported_said && <span className="chip tabular-nums text-ink-muted">reported {c.reported_said}, after {span(c.minutes_to_report)}</span>}
        {i.classification && <span className="chip text-ink-muted" title={i.classification.note ?? undefined}>{i.classification.label}</span>}
        {i.was_classified_cyber && <span className="chip text-warn" data-testid="incident-reclassified">was classified cyber</span>}
        {i.restored_said && <span className="chip tabular-nums text-ok">restored {i.restored_said}{i.minutes_down != null ? ` · down ${span(i.minutes_down)}` : ""}</span>}
        {i.playbooks.map((p: any) => (
          <span key={p.kind} className={`chip ${p.version ? "text-ink-muted" : "text-warn"}`} data-testid="incident-playbook">
            {p.label} playbook: {p.version ? `v${p.version}` : "not recorded"}
          </span>
        ))}
        {i.reports.map((r: any) => (
          <span key={r.number} className="chip tabular-nums text-ink-muted" title={r.reference} data-testid="incident-report">
            to {r.party_label} {r.at_said}
          </span>
        ))}
        {(i.notifications ?? []).flatMap((n: any) => n.lines.length === 0
          ? [<span key={n.playbook} className="chip text-warn" data-testid="incident-tree-missing">{n.label} playbook: no notification tree recorded</span>]
          : n.lines.filter((l: any) => l.state !== "not_a_report").map((l: any) => (
            <span key={`${n.playbook}-${l.position}`} className={`chip tabular-nums ${TOLD_TONE[l.state]}`} data-testid="incident-notified"
              title={`${n.label} playbook v${n.version} · told by ${l.told_by} · the playbook's own time, not a legal clock`}>
              {l.position}. {l.party_label}: {l.state_label.toLowerCase()}{l.took_said ? ` (${l.took_said}${l.within_minutes != null ? ` of ${l.within_said}` : ""})` : l.within_minutes != null ? ` (${l.within_said})` : ""}
            </span>
          )))}
        {i.actions.map((a: any) => (
          <span key={a.number} className={`chip ${a.citation_state && a.citation_state !== "approved" ? "text-warn" : "text-ink-muted"}`}
            title={a.message_text ?? a.note ?? undefined} data-testid="incident-action">
            {a.label.toLowerCase()}{a.party_label ? ` to ${a.party_label}` : ""}{a.at_said ? ` ${a.at_said}` : ""}
            {a.citation_label ? ` · ${a.citation_label.toLowerCase()}` : ""}
          </span>
        ))}
      </div>
      {steps && i.steps.length > 0 && (
        <div className="overflow-x-auto"><table className="w-full text-xs" data-testid="incident-steps">
          <tbody className="divide-y divide-border-soft">
            {i.steps.map((s: any) => (
              <tr key={s.number} className={s.withdrawn ? "line-through" : ""} title={s.note ?? s.message_text ?? undefined}>
                <td className="py-1 pr-2 font-mono tabular-nums text-ink-muted">{s.number}</td>
                <td className="py-1 pr-2 text-ink">{s.label}</td>
                <td className="py-1 pr-2 text-ink-muted">
                  {s.party_label ?? (s.classification ? s.classification.replace(/_/g, " ") : s.withdraws ? `step ${s.withdraws}` : "")}
                </td>
                <td className="py-1 pr-2 tabular-nums text-ink-muted">{s.at_said}</td>
                <td className="py-1 pr-2 text-ink-muted">{s.reference}</td>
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

/** Each playbook's standing version, its review day and whether that version has been drilled. */
export function PlaybookRows({ result }: { result: any }) {
  return (
    <div className="overflow-x-auto border-t border-border-soft"><table className="w-full text-xs" data-testid="playbooks">
      <thead><tr className="text-left text-ink-muted">
        <th className="px-3 py-1.5 font-medium">Playbook</th><th className="py-1.5 pr-2 font-medium">Version</th>
        <th className="py-1.5 pr-2 font-medium">Review</th><th className="py-1.5 pr-2 font-medium">Drill</th>
        <th className="py-1.5 pr-3 font-medium">Notification tree</th>
      </tr></thead>
      <tbody className="divide-y divide-border-soft">
        {result.playbooks.map((p: any) => (
          <tr key={p.kind} data-testid="playbook-row">
            <td className="px-3 py-1.5 text-ink">{p.label}</td>
            <td className="py-1.5 pr-2 tabular-nums text-ink-muted" title={p.document ?? undefined}>{p.version ? `v${p.version}` : "not recorded"}</td>
            <td className="py-1.5 pr-2">
              <span className={`chip tabular-nums ${REVIEW_TONE[p.state]}`}>
                {p.next_review_on ? `${p.state === "overdue" ? "overdue since " : ""}${reviewDay(p.next_review_on)}${p.review_set_by_document ? "" : " assumed"}` : "not recorded"}
              </span>
            </td>
            <td className="py-1.5 pr-2">
              <div className="flex flex-wrap gap-1.5">
                <span className={`chip ${DRILL_TONE[p.tested]}`} data-testid="playbook-drill">{p.tested_label.toLowerCase()}</span>
                {p.last_drill && (
                  <span className={`chip tabular-nums ${RESULT_TONE[p.last_drill.result]}`} title={p.last_drill.findings ?? p.last_drill.scenario}>
                    {reviewDay(p.last_drill.held_on)} v{p.last_drill.version}: {p.last_drill.result_label.toLowerCase()}
                  </span>
                )}
                {p.clock_timing && (
                  <span className={`chip tabular-nums ${TIMING_TONE[p.clock_timing.state]}`} data-testid="drill-timing">
                    {p.clock_timing.said ? `report in ${p.clock_timing.said}: ` : ""}{p.clock_timing.label.toLowerCase()}
                    {p.clock_timing.hours != null ? ` (${p.clock_timing.hours}h, assumed)` : ""}
                  </span>
                )}
                {p.next_drill_on && <span className={`chip tabular-nums ${p.next_drill_overdue ? "text-crit" : "text-ink-muted"}`}>next {reviewDay(p.next_drill_on)}</span>}
              </div>
            </td>
            <td className="py-1.5 pr-3">
              <div className="flex flex-wrap gap-1.5" data-testid="playbook-tree" title={p.notification_tree?.document ?? undefined}>
                {(!p.notification_tree || p.notification_tree.state !== "standing_version") && (
                  <span className="chip text-warn" data-testid="playbook-tree-state">
                    {p.notification_tree?.state === "earlier_version" ? `only v${p.notification_tree.version}'s tree` : "not recorded"}
                  </span>
                )}
                {(p.notification_tree?.lines ?? []).map((l: any) => (
                  <span key={l.position} className="chip tabular-nums text-ink-muted" title={`told by ${l.told_by}`} data-testid="playbook-tree-line">
                    {l.position}. {l.party_label}{l.within_minutes != null ? ` · ${l.within_said}` : " · no time stated"}
                  </span>
                ))}
                {(p.notification_tree?.lines ?? []).length > 0 && <span className="chip text-ink-muted" data-testid="playbook-tree-basis">playbook's own times: not a legal clock</span>}
              </div>
            </td>
          </tr>
        ))}
      </tbody>
    </table></div>
  );
}

export function IncidentsCard({ result }: { result: any }) {
  const rows: any[] = result.incidents;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="incidents-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Incident register</div>
        <div className="flex flex-wrap gap-1.5">
          <span className="chip text-ink-muted">{result.counts.open} open</span>
          <span className="chip text-ink-muted">{result.counts.closed} closed</span>
          {result.clocks.not_classified > 0 && <span className="chip text-warn">{result.clocks.not_classified} not classified</span>}
        </div>
      </div>
      <IncidentFigures result={result} />
      <ClockBasis result={result} />
      {rows.length === 0 ? (
        <div className="border-t border-border-soft px-3 py-2"><span className="chip text-warn" data-testid="incidents-empty">none on the register: not the same as none happening</span></div>
      ) : (
        <div className="divide-y divide-border-soft border-t border-border-soft">
          {rows.slice(0, SHOWN).map((i) => <IncidentRow key={i.id} i={i} steps={result.one} />)}
          {rows.length > SHOWN && <div className="px-3 py-2"><span className="chip text-ink-muted">+{rows.length - SHOWN} more</span></div>}
        </div>
      )}
      {!result.one && <PlaybookRows result={result} />}
      <FreezeRows result={result} />
    </div>
  );
}
