/** Personal data (B-609): the firm's privacy notice versions as compliance recorded them, each household's notice given
 * and its purposes as they stand, and what a withdrawal stops here. Figures, tables and chips only. */

import { reviewDay } from "./ReviewsCard";
import { units } from "@/lib/format";

/** A date as the firm reads it; an instant keeps its day. */
const day = (v: any) => (v ? reviewDay(String(v).slice(0, 10)) : "—");
const WRAP = "max-w-full whitespace-normal text-left";

const th = "px-3 py-1.5 font-medium";
const td = "px-3 py-1.5 align-top";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const title = "border-b border-border-soft px-3 py-1.5 text-xs font-medium text-ink";

function Empty({ label }: { label: string }) {
  return <div className="px-3 py-2"><span className="chip text-ink-muted">{label}</span></div>;
}

/** The counts, said as "on file", and the two things this never claims. */
export function DataProtectionCounts({ result }: { result: any }) {
  const c = result.counts;
  return (
    <>
      <span className={`chip tabular-nums ${result.standing ? "text-ink-muted" : "text-warn"}`} data-testid="data-notice-standing">
        {result.standing ? `notice in effect · ${result.standing.version}` : "no notice version in effect"}
      </span>
      {c && <span className="chip tabular-nums text-ink-muted" data-testid="data-notice-on-file">{c.notice_on_file} of {c.households} notice on file</span>}
      {c && <span className="chip tabular-nums text-ink-muted" data-testid="data-consent-on-file">{c.consent_on_file} of {c.households} consent on file</span>}
      {c && <span className={`chip tabular-nums ${c.with_withdrawal ? "text-warn" : "text-ink-muted"}`} data-testid="data-withdrawn">{c.with_withdrawal} with a purpose withdrawn</span>}
      <span className="chip text-warn" data-testid="data-lawful-basis">lawful basis · not assessed</span>
      <span className="chip text-warn" data-testid="data-not-read">not read against the Act</span>
    </>
  );
}

export function DataNotices({ notices }: { notices: any[] }) {
  return (
    <div data-testid="data-notices">
      <div className={title}>Privacy notice versions</div>
      {notices.length === 0 ? <Empty label="None on file" /> : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead><tr className={head}><th className={th}>Version</th><th className={th}>In effect from</th><th className={th}>Purposes</th><th className={th}>Kinds of data</th><th className={th}>Document</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {notices.map((n: any) => (
                <tr key={n.id} data-testid="data-notice-row">
                  <td className={`${td} whitespace-nowrap text-ink`}>
                    {n.version}
                    {n.simulated && <span className="chip ml-1 text-warn">demonstration</span>}
                  </td>
                  <td className={`${td} whitespace-nowrap tabular-nums text-ink-muted`}>
                    {day(n.effective_on)}
                    {!n.in_effect && <span className="chip ml-1 text-ink-muted">not yet</span>}
                  </td>
                  <td className={td}><div className="flex flex-wrap gap-1">
                    {n.purposes.map((p: any) => (
                      <span key={p.label} className={`chip text-ink-soft ${WRAP}`}>{p.label}{p.processing_label ? ` · stops ${String(p.processing_label).toLowerCase()}` : ""}</span>
                    ))}
                  </div></td>
                  <td className={td}><div className="flex flex-wrap gap-1">
                    {n.data_categories.map((c: string) => <span key={c} className={`chip text-ink-muted ${WRAP}`}>{c}</span>)}
                  </div></td>
                  <td className={`${td} min-w-[8rem] text-ink-muted`}>{n.document ?? <span className="chip text-ink-muted">not named</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function DataPurposes({ result }: { result: any }) {
  const rows: any[] = result.households ?? [];
  return (
    <div data-testid="data-purposes">
      <div className={`${title} flex flex-wrap items-center gap-1.5`}>
        <span className="mr-auto">By household</span>
        {(result.stops ?? []).map((s: any) => <span key={s.processing} className="chip text-ink-muted">withdrawal stops · {String(s.label).toLowerCase()}</span>)}
        <span className={`chip text-warn ${WRAP}`} data-testid="data-not-stopped">not stopped · {String(result.not_stopped).toLowerCase()}</span>
      </div>
      {rows.length === 0 ? <Empty label="No households" /> : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead><tr className={head}><th className={th}>Household</th><th className={th}>Notice given</th><th className={th}>Purposes</th><th className={th}>Stopped</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {rows.map((h: any) => (
                <tr key={h.household_id} data-testid="data-purpose-row">
                  <td className={`${td} text-ink`}>{h.household}</td>
                  <td className={`${td} whitespace-nowrap`}>
                    {h.notice_given
                      ? <span className={`chip tabular-nums ${h.notice_current ? "text-ok" : "text-warn"}`}>{h.notice_given.version ?? "version not recorded"} · {day(h.notice_given.on)}</span>
                      : <span className="chip text-ink-muted">not on file</span>}
                  </td>
                  <td className={td}><div className="flex flex-wrap gap-1">
                    {h.purposes.length === 0 ? <span className="chip text-ink-muted">not on file</span> : h.purposes.map((p: any) => (
                      <span key={p.purpose} className={`chip ${p.state === "granted" ? "text-ok" : "text-warn"}`}>{p.purpose} · {p.state} {day(p.on)}</span>
                    ))}
                  </div></td>
                  <td className={td}><div className="flex flex-wrap gap-1">
                    {h.stopped.length === 0 ? <span className="chip text-ink-muted">none</span>
                      : h.stopped.map((k: string) => <span key={k} className="chip text-crit">{k} profiling</span>)}
                  </div></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** In the conversation: the counts, the versions, and the households when the answer is about one. */
export function DataProtectionCard({ result }: { result: any }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="data-protection-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Personal data</span>
        <DataProtectionCounts result={result} />
      </div>
      <DataNotices notices={result.notices ?? []} />
      {result.household_id && <DataPurposes result={result} />}
    </div>
  );
}
