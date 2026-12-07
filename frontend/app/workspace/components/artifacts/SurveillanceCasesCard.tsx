const words = (s?: string | null) => (s ? s.replace(/_/g, " ") : "not recorded");
const pct = (v: number | null | undefined) => (v == null ? "not assessed" : `${v}%`);

/** Surveillance cases: how many were substantiated, what has no outcome yet and what waits for a quality check. */
export function SurveillanceCasesCard({ result }: { result: any }) {
  const q = result.quality;
  const todo = result.cases.filter((c: any) => (c.sampled && !c.check) || (!c.outcome && c.status !== "open"));
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="surveillance-cases-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Surveillance cases</div>
        <div className="flex flex-wrap gap-1.5">
          {result.alerts && <span className={`chip ${result.alerts.substantiation_pct == null ? "text-warn" : ""}`}>alerts substantiated {pct(result.alerts.substantiation_pct)}</span>}
          {result.flags && <span className={`chip ${result.flags.substantiation_pct == null ? "text-warn" : ""}`}>flags substantiated {pct(result.flags.substantiation_pct)}</span>}
          <span className={`chip ${q.waiting ? "text-warn" : "text-ink-muted"}`}>{q.waiting} to check</span>
        </div>
      </div>
      {todo.length === 0 && (
        <div className="px-3 py-2"><span className="chip text-ink-muted">{result.cases.length ? "no check or outcome waiting" : "no cases"}</span></div>
      )}
      {todo.length > 0 && (
        <table className="w-full text-xs"><tbody className="divide-y divide-border-soft">
          {todo.slice(0, 6).map((c: any) => (
            <tr key={`${c.kind}:${c.ref}`}>
              <td className="px-3 py-1.5 text-ink">{c.household ?? c.label}</td>
              <td className="px-3 py-1.5 text-ink-muted">{c.household ? c.label : c.kind}</td>
              <td className={`px-3 py-1.5 ${!c.outcome && c.status !== "open" ? "text-warn" : "text-ink-muted"}`}>{!c.outcome && c.status !== "open" ? "outcome not recorded" : words(c.outcome)}</td>
              <td className="px-3 py-1.5">{c.sampled && !c.check ? <span className="chip text-warn">check due</span> : <span className="chip text-ink-muted">{c.status}</span>}</td>
            </tr>
          ))}
        </tbody></table>
      )}
      {todo.length > 6 && <div className="px-3 py-2"><span className="chip tabular-nums text-ink-muted">+{todo.length - 6} more</span></div>}
    </div>
  );
}

/** The scenario book: values in force, a change waiting, and a test of other values. */
export function ScenarioValuesCard({ result }: { result: any }) {
  const p = result.preview;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="scenario-values-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Scenario values</div>
        {result.waiting > 0 && <span className="chip text-warn">{result.waiting} waiting</span>}
      </div>
      {p && (
        <div className="flex flex-wrap gap-1.5 border-b border-border-soft px-3 py-2" data-testid="scenario-values-preview">
          <span className="chip text-ink">{p.label}</span>
          {Object.entries(p.changed).map(([k, v]: any) => <span key={k} className="chip font-mono">{words(k)} {v[0]} → {v[1]}</span>)}
          {p.raises_now != null && <span className="chip font-mono">raises {p.raises_now} → {p.would_raise}</span>}
          {p.dropped_open_count > 0 && <span className="chip text-warn">{p.dropped_open_count} open not raised</span>}
          <span className="chip text-ink-muted">test only</span>
        </div>
      )}
      <table className="w-full text-xs"><tbody className="divide-y divide-border-soft">
        {result.scenarios.map((s: any) => (
          <tr key={s.key}>
            <td className="px-3 py-1.5 text-ink">{s.label}</td>
            <td className="px-3 py-1.5"><div className="flex flex-wrap gap-1">{s.values.map((v: any) => <span key={v.key} className="chip font-mono text-[11px]">{words(v.key)} {v.value}</span>)}</div></td>
            <td className="px-3 py-1.5">{s.waiting ? <span className="chip text-warn">v{s.waiting.version} waiting</span> : <span className="chip text-ink-muted">{s.version ? `v${s.version}` : "default"}</span>}</td>
          </tr>
        ))}
      </tbody></table>
    </div>
  );
}
