/** India's construction anchor map (B-450): each construction rule with its source, as-of day, where the product applies it
 * and counsel's review, beside the anchor points not yet read. Figures, tables and chips only. */
import { CounselChip } from "./GovernanceCard";

const th = "px-3 py-1.5 font-medium";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";

export function AnchorCounts({ counts }: { counts: any }) {
  return (
    <>
      <span className="chip tabular-nums text-ink-muted" data-testid="anchor-count-rules">{counts.rules} rules</span>
      <span className={`chip tabular-nums ${counts.confirmed ? "text-ok" : "text-ink-muted"}`} data-testid="anchor-count-confirmed">{counts.confirmed} confirmed</span>
      <span className="chip tabular-nums text-ink-muted" data-testid="anchor-count-not-reviewed">{counts.not_reviewed} not reviewed</span>
      <span className="chip tabular-nums text-warn" data-testid="anchor-count-unread">{counts.unread} not yet read</span>
    </>
  );
}

/** One anchor: its rules, then what has not been read. */
export function AnchorTables({ anchor }: { anchor: any }) {
  return (
    <div data-testid={`anchor-tables-${anchor.key.replace(/_/g, "-")}`}>
      <div className="overflow-x-auto">
        <table className="w-full text-xs" data-testid="anchor-rules">
          <thead>
            <tr className={head}>
              <th className={th}>Rule</th><th className={th}>Value</th><th className={th}>Source</th><th className={th}>As of</th>
              <th className={th}>Applied in</th><th className={th}>Counsel</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {anchor.rules.map((r: any) => (
              <tr key={r.key} data-testid="anchor-rule">
                <td className="px-3 py-1.5 align-top text-ink" title={r.label}>{r.topic}</td>
                <td className="whitespace-nowrap px-3 py-1.5 align-top tabular-nums text-ink">{r.said}</td>
                <td className="min-w-[14rem] px-3 py-1.5 align-top text-ink-muted" title={r.source}>
                  {r.assumed && <span className="chip mr-1 text-warn" data-testid="anchor-assumed">Assumed</span>}
                  <span className="line-clamp-2" data-testid="anchor-source">{r.source.replace(/^ASSUMED:\s*/, "")}</span>
                </td>
                <td className="whitespace-nowrap px-3 py-1.5 align-top tabular-nums text-ink-muted" data-testid="anchor-as-of">
                  {r.as_of}
                  {r.status !== "in_force" && <span className="chip ml-1 text-warn">{r.status}</span>}
                </td>
                <td className="px-3 py-1.5 align-top">
                  <span className="flex flex-wrap gap-1" data-testid="anchor-applied">
                    {r.applied_in.length
                      ? r.applied_in.map((a: string) => <span key={a} className="chip text-ink-muted">{a}</span>)
                      : <span className="chip text-warn">Not applied</span>}
                  </span>
                </td>
                <td className="px-3 py-1.5 align-top"><CounselChip counsel={r.counsel} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {anchor.unread.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-xs" data-testid="anchor-unread">
            <thead>
              <tr className={head}><th className={th}>Not yet read</th><th className={th}>Stands in</th></tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {anchor.unread.map((u: any) => (
                <tr key={u.topic} data-testid="anchor-unread-row">
                  <td className="px-3 py-1.5 align-top text-warn">{u.topic}</td>
                  <td className="px-3 py-1.5 align-top text-ink-muted">{u.instead}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** What a read shows beside the answer: each anchor, its tables opened on demand. */
export function AnchorMapCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2" data-testid="anchor-map-card"><span className="chip text-ink-muted">Kept for an Indian firm</span></div>;
  }
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="anchor-map-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Construction anchor map</span>
        <span className="chip text-ink-muted">as of {result.as_of}</span>
        <AnchorCounts counts={result.counts} />
      </div>
      <div className="divide-y divide-border-soft">
        {result.anchors.map((a: any) => (
          <details key={a.key} data-testid={`anchor-line-${a.key.replace(/_/g, "-")}`} open={result.anchors.length === 1}>
            <summary className="flex cursor-pointer flex-wrap items-center gap-1.5 px-3 py-1.5">
              <span className="mr-auto text-xs text-ink">{a.label}</span>
              <AnchorCounts counts={a.counts} />
            </summary>
            <AnchorTables anchor={a} />
          </details>
        ))}
      </div>
    </div>
  );
}
