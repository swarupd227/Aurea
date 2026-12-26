/** The security and access log (B-604): failed sign-ins and lockouts, who opened which household, list reads (B-635),
 * refusals as entitlement events, and what is not recorded. Figures, tables and chips only. */

const th = "px-3 py-1.5 font-medium";
const td = "px-3 py-1.5 align-top";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const title = "border-b border-border-soft px-3 py-1.5 text-xs font-medium text-ink";

function Empty({ label }: { label: string }) {
  return <div className="px-3 py-2"><span className="chip text-ink-muted">{label}</span></div>;
}

function Person({ row }: { row: any }) {
  return (
    <>
      <span className="text-ink">{row.name ?? "No longer on file"}</span>
      {row.role && <span className="chip ml-1 text-ink-muted">{String(row.role).replace(/_/g, " ")}</span>}
    </>
  );
}

/** The counts, the firm's lockout line and the two things the log never claims. */
export function AccessCounts({ result }: { result: any }) {
  const s = result.signins, r = result.reads, x = result.refusals;
  return (
    <>
      <span className={`chip tabular-nums ${s.failed ? "text-warn" : "text-ink-muted"}`} data-testid="access-count-failed">{s.failed} failed sign-ins</span>
      <span className={`chip tabular-nums ${s.locked_out ? "text-crit" : "text-ink-muted"}`} data-testid="access-count-locked">{s.locked_out} lockouts</span>
      <span className="chip tabular-nums text-ink-muted" data-testid="access-count-reads">{r.total} household reads</span>
      {result.lists?.shown && <span className="chip tabular-nums text-ink-muted" data-testid="access-count-lists">{result.lists.total} list reads</span>}
      <span className={`chip tabular-nums ${x.total ? "text-warn" : "text-ink-muted"}`} data-testid="access-count-refusals">{x.total} refusals</span>
      <span className={`chip tabular-nums ${result.lockout.state === "set" ? "text-ink-muted" : "text-warn"}`} data-testid="access-lockout">lockout line · {String(result.lockout.label).toLowerCase()}</span>
      {result.retention?.state === "stated" ? (
        <>
          <span className="chip max-w-full whitespace-normal text-left text-ink-muted" data-testid="access-retention">firm's stated period · {result.retention.period}</span>
          <span className="chip max-w-full whitespace-normal text-left text-ink-muted" data-testid="access-retention-source">source · {result.retention.source}</span>
        </>
      ) : <span className="chip text-warn" data-testid="access-retention">kept for · not assessed</span>}
      <span className="chip text-ink-muted" data-testid="access-retention-removes-nothing">removes nothing</span>
      <span className="chip text-warn" data-testid="access-not-complete">log not complete</span>
    </>
  );
}

export function AccessSignins({ signins }: { signins: any }) {
  return (
    <div data-testid="access-signins">
      <div className={`${title} flex flex-wrap items-center gap-1.5`}>
        <span className="mr-auto">Sign-ins</span>
        {signins.locked_now.map((p: any) => (
          <span key={p.user_id} className="chip text-crit" data-testid="access-locked-now">{p.name} locked until {p.until_said}</span>
        ))}
      </div>
      {signins.rows.length === 0 ? <Empty label="None recorded in the window" /> : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead><tr className={head}><th className={th}>When</th><th className={th}>Account</th><th className={th}>Event</th><th className={th}>Reason</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {signins.rows.map((r: any, i: number) => (
                <tr key={i} data-testid="access-signin-row">
                  <td className={`${td} whitespace-nowrap tabular-nums text-ink-muted`}>{r.at_said}</td>
                  <td className={td}><Person row={r} /></td>
                  <td className={td}><span className={`chip ${r.event === "auth.locked_out" ? "text-crit" : "text-warn"}`}>{r.event_label}</span></td>
                  <td className={`${td} text-ink-muted`}>{r.reason_label ?? r.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function AccessReads({ reads }: { reads: any }) {
  return (
    <div data-testid="access-reads">
      <div className={`${title} flex flex-wrap items-center gap-1.5`}>
        <span className="mr-auto">Who opened which household</span>
        {reads.household && <span className="chip text-ink-soft">{reads.household.name}</span>}
        <span className="chip tabular-nums text-ink-muted">{reads.people} people</span>
        <span className="chip tabular-nums text-ink-muted">{reads.households} households</span>
        <span className="chip tabular-nums text-ink-muted">one row per person and household in {reads.same_read_minutes} min</span>
      </div>
      {reads.rows.length === 0 ? <Empty label="None recorded in the window" /> : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead><tr className={head}><th className={th}>When</th><th className={th}>Who</th><th className={th}>Household</th><th className={th}>Through</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {reads.rows.map((r: any, i: number) => (
                <tr key={i} data-testid="access-read-row">
                  <td className={`${td} whitespace-nowrap tabular-nums text-ink-muted`}>{r.at_said}</td>
                  <td className={td}><Person row={r} /></td>
                  <td className={`${td} text-ink`}>{r.household ?? "No longer on file"}</td>
                  <td className={td}>
                    <span className="chip mr-1 text-ink-muted">{r.surface_label}</span>
                    <span className="break-all font-mono text-[11px] text-ink-muted">{r.what}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** List reads (B-635): the client list, a search, the cockpit. A person and a route or tool; no household is on a row. */
export function AccessLists({ lists }: { lists: any }) {
  return (
    <div data-testid="access-lists">
      <div className={`${title} flex flex-wrap items-center gap-1.5`}>
        <span className="mr-auto">List reads</span>
        <span className="chip tabular-nums text-ink-muted">{lists.people} people</span>
        <span className="chip tabular-nums text-ink-muted">one row per person and list in {lists.same_read_minutes} min</span>
        <span className="chip text-warn" data-testid="access-lists-no-household">no household on a row</span>
      </div>
      {!lists.shown ? <Empty label="Left out for one household" /> : lists.rows.length === 0 ? <Empty label="None recorded in the window" /> : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead><tr className={head}><th className={th}>When</th><th className={th}>Who</th><th className={th}>List</th><th className={th}>Through</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {lists.rows.map((r: any, i: number) => (
                <tr key={i} data-testid="access-list-row">
                  <td className={`${td} whitespace-nowrap tabular-nums text-ink-muted`}>{r.at_said}</td>
                  <td className={td}><Person row={r} /></td>
                  <td className={`${td} text-ink`}>{r.list}</td>
                  <td className={td}>
                    <span className="chip mr-1 text-ink-muted">{r.surface_label}</span>
                    <span className="break-all font-mono text-[11px] text-ink-muted">{r.what}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function AccessRefusals({ refusals }: { refusals: any }) {
  return (
    <div data-testid="access-refusals">
      <div className={`${title} flex flex-wrap items-center gap-1.5`}>
        <span className="mr-auto">Refusals</span>
        {refusals.by_kind.map((k: any) => (
          <span key={k.kind} className={`chip tabular-nums ${k.kind === "firm_scope_refused" ? "text-crit" : "text-ink-muted"}`}>{k.count} {k.label}</span>
        ))}
      </div>
      {refusals.rows.length === 0 ? <Empty label="None recorded in the window" /> : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead><tr className={head}><th className={th}>When</th><th className={th}>Who</th><th className={th}>Kind</th><th className={th}>Route or tool</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {refusals.rows.map((r: any, i: number) => (
                <tr key={i} data-testid="access-refusal-row">
                  <td className={`${td} whitespace-nowrap tabular-nums text-ink-muted`}>{r.at_said}</td>
                  <td className={td}><Person row={r} /></td>
                  <td className={td}><span className={`chip ${r.kind === "firm_scope_refused" ? "text-crit" : "text-warn"}`}>{r.kind_label}</span></td>
                  <td className={`${td} break-all font-mono text-[11px] text-ink-muted`}>{r.subject}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** What is not recorded, as rows of chips: the thing, then what stands in its place split at its first colon or semicolon. */
export function AccessNotLogged({ rows }: { rows: any[] }) {
  return (
    <div data-testid="access-not-logged">
      <div className={title}>Not recorded</div>
      <ul className="divide-y divide-border-soft">
        {rows.map((n: any) => {
          const [first, ...rest] = String(n.instead ?? "").split(/\s*[:;]\s*/);
          return (
            <li key={n.what} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="access-not-logged-row">
              <span className="chip text-warn">{n.what}</span>
              {first && <span className="chip text-ink-muted">{first}</span>}
              {rest.length > 0 && <span className="min-w-0 text-xs text-ink-muted">{rest.join(" · ")}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** What a read shows beside the answer: the counts, then each table opened on demand. */
export function AccessLogCard({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="access-log-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Security and access log</span>
        <span className="chip tabular-nums text-ink-muted">last {result.window_days} days</span>
        <AccessCounts result={result} />
      </div>
      <div className="divide-y divide-border-soft">
        <details open={result.signins.rows.length > 0 && result.signins.rows.length <= 8}>
          <summary className="cursor-pointer px-3 py-1.5 text-xs text-ink">Sign-ins <span className="tabular-nums text-ink-muted">{result.signins.rows.length}</span></summary>
          <AccessSignins signins={result.signins} />
        </details>
        <details open={!!result.reads.household}>
          <summary className="cursor-pointer px-3 py-1.5 text-xs text-ink">Household reads <span className="tabular-nums text-ink-muted">{result.reads.total}</span></summary>
          <AccessReads reads={result.reads} />
        </details>
        {result.lists && (
          <details>
            <summary className="cursor-pointer px-3 py-1.5 text-xs text-ink">List reads <span className="tabular-nums text-ink-muted">{result.lists.total}</span></summary>
            <AccessLists lists={result.lists} />
          </details>
        )}
        <details>
          <summary className="cursor-pointer px-3 py-1.5 text-xs text-ink">Refusals <span className="tabular-nums text-ink-muted">{result.refusals.total}</span></summary>
          <AccessRefusals refusals={result.refusals} />
        </details>
        <details>
          <summary className="cursor-pointer px-3 py-1.5 text-xs text-ink">Not recorded <span className="tabular-nums text-ink-muted">{result.not_logged.length}</span></summary>
          <AccessNotLogged rows={result.not_logged} />
        </details>
      </div>
    </div>
  );
}
