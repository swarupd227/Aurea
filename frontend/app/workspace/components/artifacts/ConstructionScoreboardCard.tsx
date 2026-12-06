/** India's construction scoreboard (B-448): each measure with its numerator, denominator and names. Figures, tables and
 * chips only; a measure with nothing to count reads "not assessed" and carries what is missing. */

const th = "px-3 py-1.5 font-medium";
const NONE = "not assessed";
const SHOWN = 8;

const quiet = (cell: string) => (cell === NONE || cell === "Not recorded" ? "text-warn" : cell === "not yet observed" ? "text-ink-muted" : "text-ink");

/** The numerator over the denominator, each named, and the rate. Nothing where the measure is not assessed. */
export function ConstructionFigures({ m }: { m: any }) {
  if (!m.assessed) return <span className="chip text-warn" data-testid="construction-not-assessed">{NONE}</span>;
  return (
    <span className="flex flex-wrap items-center gap-1.5" data-testid="construction-figures">
      <span className="chip tabular-nums" title={`${m.numerator.label} of ${m.denominator.label}`}>
        <span data-testid="construction-numerator">{m.numerator.said}</span>
        <span className="text-ink-muted"> / </span>
        <span data-testid="construction-denominator">{m.denominator.said}</span>
      </span>
      {m.rate_pct != null && <span className="chip tabular-nums text-ink">{m.rate_pct}%</span>}
    </span>
  );
}

function Names({ m, limit }: { m: any; limit?: number }) {
  if (!m.rows?.length) return null;
  const rows: string[][] = m.rows.slice(0, limit ?? m.rows.length);
  const more = m.rows.length - rows.length + (m.rows_more ?? 0);
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid="construction-names">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            {m.columns.map((c: string) => <th key={c} className={th}>{c}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((r, n) => (
            <tr key={n} data-testid="construction-row">
              {r.map((cell, i) => <td key={i} className={`px-3 py-1.5 align-top tabular-nums ${quiet(cell)}`}>{cell}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      {more > 0 && <div className="px-3 py-1.5"><span className="chip tabular-nums text-ink-muted">+{more} more</span></div>}
    </div>
  );
}

function Chips({ m }: { m: any }) {
  if (!m.chips?.length && !m.missing?.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
      {(m.chips ?? []).map((c: string) => <span key={c} className="chip text-ink-muted">{c}</span>)}
      {(m.missing ?? []).map((c: string) => <span key={c} className="chip text-warn" data-testid="construction-missing">Missing: {c}</span>)}
    </div>
  );
}

/** One measure in full. */
export function ConstructionMetric({ m, link }: { m: any; link?: React.ReactNode }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" id={`construction-${m.key.replace(/_/g, "-")}`} data-testid={`construction-metric-${m.key.replace(/_/g, "-")}`}>
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">{m.label}</span>
        <ConstructionFigures m={m} />
        {link}
      </div>
      <div className="flex flex-wrap items-baseline gap-x-3 px-3 py-1.5 text-[11px] text-ink-muted">
        <span>{m.definition}</span>
        {m.assessed && <span className="tabular-nums">{m.numerator.label} / {m.denominator.label}</span>}
      </div>
      <Names m={m} />
      <Chips m={m} />
    </div>
  );
}

export function ConstructionHead({ result }: { result: any }) {
  return (
    <>
      <span className="chip text-ink-muted">as of {result.as_of}</span>
      <span className="chip tabular-nums text-ink-muted" data-testid="construction-scope">
        {result.scope === "yours" ? "your households" : "households"} {result.households}
      </span>
      <span className="chip tabular-nums text-ink-muted">{result.assessed} assessed</span>
      {result.left_out?.length > 0 && (
        <span className="chip text-ink-muted" title={result.left_out.join(", ")} data-testid="construction-left-out">
          {result.left_out.length} not read by your role
        </span>
      )}
    </>
  );
}

/** What a read, or a recorded exception, shows beside the answer: each measure, its names opened on demand. */
export function ConstructionScoreboardCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2" data-testid="construction-card"><span className="chip text-ink-muted">Kept for an Indian firm</span></div>;
  }
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="construction-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Construction scoreboard</span>
        {result.recorded && <span className="chip text-ok" data-testid="construction-recorded">recorded · {result.recorded.symbol}</span>}
        <ConstructionHead result={result} />
      </div>
      <div className="divide-y divide-border-soft">
        {result.metrics.map((m: any) => (
          <details key={m.key} data-testid={`construction-line-${m.key.replace(/_/g, "-")}`} open={!!result.recorded}>
            <summary className="flex cursor-pointer flex-wrap items-center gap-1.5 px-3 py-1.5">
              <span className="mr-auto text-xs text-ink" title={m.definition}>{m.label}</span>
              <ConstructionFigures m={m} />
            </summary>
            <Names m={m} limit={SHOWN} />
            <Chips m={m} />
          </details>
        ))}
      </div>
    </div>
  );
}
