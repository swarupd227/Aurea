/** India's operations scoreboard (B-481): the ten operating measures, each figure with its numerator and denominator, and
 * the records behind them. Figures, tables and chips only; a figure with nothing to count reads "not assessed". */

const th = "px-3 py-1.5 font-medium";
const NONE = "not assessed";
const SHOWN = 8;

const tone = (cell: string) =>
  cell === "Miss" ? "text-crit" : cell === "Pass" ? "text-ok" : cell === "Open" ? "text-warn" : cell === NONE || cell === "In error" ? "text-ink-muted" : "text-ink";

const slug = (key: string) => key.replace(/_/g, "-");

/** One figure: its label, then the numerator over the denominator and the rate, or "not assessed". */
function Figure({ f }: { f: any }) {
  return (
    <span className="flex items-center gap-1" data-testid={`operations-figure-${slug(f.key)}`}>
      <span className="text-[11px] text-ink-muted">{f.label}</span>
      {f.assessed ? (
        <span className="chip tabular-nums" title={`${f.numerator.label} / ${f.denominator.label}`}>
          <span data-testid="operations-numerator">{f.numerator.value}</span>
          <span className="text-ink-muted"> / </span>
          <span data-testid="operations-denominator">{f.denominator.value}</span>
          <span className="ml-1.5 text-ink">{f.rate}{f.unit === "pct" ? "%" : f.unit === "per_hundred" ? " per 100" : " per 10,000"}</span>
        </span>
      ) : (
        <span className="chip text-ink-muted" title={f.missing} data-testid="operations-not-assessed">{NONE}</span>
      )}
    </span>
  );
}

export function OperationsFigures({ m }: { m: any }) {
  return (
    <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
      {m.figures.map((f: any) => <Figure key={f.key} f={f} />)}
    </span>
  );
}

function Records({ m, limit }: { m: any; limit: number }) {
  if (!m.rows?.length) return null;
  const rows: string[][] = m.rows.slice(0, limit);
  const more = m.rows.length - rows.length + (m.rows_more ?? 0);
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid="operations-records">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            {m.columns.map((c: string, i: number) => <th key={i} className={th}>{c}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((r, n) => (
            <tr key={n} data-testid="operations-record">
              {r.map((cell, i) => <td key={i} className={`px-3 py-1.5 align-top tabular-nums ${tone(cell)}`}>{cell}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      {more > 0 && <div className="px-3 py-1.5"><span className="chip tabular-nums text-ink-muted">+{more} more</span></div>}
    </div>
  );
}

function Chips({ m }: { m: any }) {
  return (
    <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
      <span className="chip text-ink-muted">{m.period}</span>
      {(m.chips ?? []).map((c: string) => <span key={c} className="chip text-ink-muted">{c}</span>)}
      {(m.missing ?? []).map((c: string) => <span key={c} className="chip text-warn" data-testid="operations-missing">Missing: {c}</span>)}
    </div>
  );
}

/** One measure in full, for the page. */
export function OperationsMetric({ m, link, limit = 100 }: { m: any; link?: React.ReactNode; limit?: number }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid={`operations-metric-${slug(m.key)}`}>
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink" title={m.definition}>{m.label}</span>
        {m.misses > 0 && <span className="chip tabular-nums text-crit">{m.misses} missed</span>}
        {link}
      </div>
      <div className="px-3 py-2"><OperationsFigures m={m} /></div>
      <Records m={m} limit={limit} />
      <Chips m={m} />
    </div>
  );
}

export function OperationsHead({ result }: { result: any }) {
  return (
    <>
      <span className="chip text-ink-muted">as of {result.as_of}</span>
      <span className="chip tabular-nums text-ink-muted" data-testid="operations-scope">
        {result.scope === "yours" ? `your households ${result.households}` : "firm"}
      </span>
      <span className="chip tabular-nums text-ink-muted">{result.assessed} of {result.metrics.length} assessed</span>
      <span className="chip text-ink-muted" data-testid="operations-no-target">no target recorded</span>
      {result.left_out?.length > 0 && (
        <span className="chip text-ink-muted" title={result.left_out.join(", ")} data-testid="operations-left-out">
          {result.left_out.length} not read by your role
        </span>
      )}
    </>
  );
}

/** What a read shows beside the answer: each measure's figures, its records opened on demand. */
export function OperationsScoreboardCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2" data-testid="operations-card"><span className="chip text-ink-muted">Kept for an Indian firm</span></div>;
  }
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="operations-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Operations scoreboard</span>
        <OperationsHead result={result} />
      </div>
      <div className="divide-y divide-border-soft">
        {result.metrics.map((m: any) => (
          <details key={m.key} data-testid={`operations-line-${slug(m.key)}`}>
            <summary className="flex cursor-pointer flex-wrap items-center gap-1.5 px-3 py-1.5">
              <span className="mr-auto text-xs text-ink" title={m.definition}>{m.label}</span>
              {m.misses > 0 && <span className="chip tabular-nums text-crit">{m.misses} missed</span>}
              <OperationsFigures m={m} />
            </summary>
            <Records m={m} limit={SHOWN} />
            <Chips m={m} />
          </details>
        ))}
      </div>
    </div>
  );
}
