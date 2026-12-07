"use client";

const RESULT_TONE: Record<string, string> = { passed: "text-ok", gaps: "text-warn", failed: "text-crit" };
const SHOWN = 8;

/** The training figures, the FIU-IND registration and where the test and the last rehearsal stand. */
export function SupervisionChips({ s }: { s: any }) {
  const c = s.counts;
  const t = s.test;
  const last = s.rehearsals?.[0];
  return (
    <div className="flex flex-wrap gap-1.5" data-testid="pmla-chips">
      <span className={`chip tabular-nums ${!c.people || c.aml_not_recorded ? "text-warn" : "text-ok"}`}>
        {c.people ? `AML training ${c.aml_recorded} of ${c.people}` : "AML training not assessed"}
      </span>
      {c.aml_overdue > 0 && <span className="chip tabular-nums text-crit">{c.aml_overdue} past due day</span>}
      {t && (
        <span className={`chip tabular-nums ${t.last ? "text-ink-muted" : "text-warn"}`} title={t.last?.document}>
          {t.last ? `AML test ${t.last.reference} · ${t.findings_open} of ${t.findings} findings open` : "no AML test on file"}
        </span>
      )}
      {t && (
        <span className={`chip tabular-nums ${t.plan?.overdue ? "text-crit" : t.plan ? "text-ink-muted" : "text-warn"}`} title={t.plan?.document}>
          {t.plan ? (t.plan.met_by ? `planned test opened: ${t.plan.met_by}` : `next test by ${t.plan.planned_on}`) : "next test day not recorded"}
        </span>
      )}
      {s.full && (
        <span className={`chip tabular-nums ${last ? RESULT_TONE[last.result] : "text-warn"}`}>
          {last ? `rehearsed ${last.held_on} · ${last.result_label.toLowerCase()}` : "no escalation rehearsal on file"}
        </span>
      )}
      {s.registration && (
        <span className={`chip ${s.registration.fiu_ind_registration ? "text-ink-muted" : "text-warn"}`} title={s.registration.fiu_ind_registration_document ?? undefined}>
          FIU-IND {s.registration.fiu_ind_registration ?? "registration not recorded"}
        </span>
      )}
    </div>
  );
}

function Trained({ t }: { t: any }) {
  if (!t) return <span className="chip text-warn">not recorded</span>;
  return (
    <span className={`chip tabular-nums ${t.overdue ? "text-crit" : "text-ink-muted"}`} title={`${t.covered} · ${t.delivered_by} · ${t.document}`}>
      {t.held_on}{t.next_due_on ? ` · due ${t.next_due_on}` : ""}
    </span>
  );
}

export function TrainingTable({ people }: { people: any[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid="pmla-training">
        <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
          <th className="px-3 py-1.5 font-medium">Person</th><th className="px-3 py-1.5 font-medium">Role</th>
          <th className="px-3 py-1.5 font-medium">AML training</th><th className="px-3 py-1.5 font-medium">Compliance training</th>
        </tr></thead>
        <tbody className="divide-y divide-border-soft">
          {people.map((p) => (
            <tr key={`${p.person}-${p.role}`}>
              <td className="px-3 py-1.5 text-ink">{p.person}</td>
              <td className="px-3 py-1.5 text-ink-muted">{p.role.replace(/_/g, " ")}</td>
              <td className="px-3 py-1.5"><Trained t={p.aml} /></td>
              <td className="px-3 py-1.5"><Trained t={p.compliance} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function RehearsalRow({ r }: { r: any }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="rehearsal-row">
      <span className="mr-auto text-sm text-ink" title={r.document}>{r.scenario}</span>
      <span className="chip tabular-nums text-ink-muted">{r.held_on}</span>
      <span className={`chip ${RESULT_TONE[r.result]}`} title={r.findings ?? undefined}>{r.result_label}</span>
      <span className={`chip ${r.officer_took_part ? "text-ink-muted" : "text-warn"}`} title={r.principal_officer}>
        Principal Officer {r.officer_took_part ? "took part" : "absent"}
      </span>
      <span className={`chip ${r.clock_rehearsed ? "text-ink-muted" : "text-warn"}`}>clock {r.clock_rehearsed ? "rehearsed" : "not rehearsed"}</span>
      <span className="chip text-ink-muted" title={r.participants.join(", ")}>{r.participants.length} took part</span>
      {r.next_planned_on && <span className="chip tabular-nums text-ink-muted">next {r.next_planned_on}</span>}
    </div>
  );
}

export function PmlaSupervisionCard({ result }: { result: any }) {
  if (!result.applies) return null;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="pmla-supervision-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{result.full ? "AML supervision" : "Your training"}</div>
        <SupervisionChips s={result} />
      </div>
      <TrainingTable people={result.people.slice(0, SHOWN)} />
      {result.people.length > SHOWN && <div className="px-3 py-2"><span className="chip tabular-nums text-ink-muted">+{result.people.length - SHOWN} more</span></div>}
      {result.rehearsals.slice(0, 2).map((r: any) => <RehearsalRow key={r.id} r={r} />)}
    </div>
  );
}
