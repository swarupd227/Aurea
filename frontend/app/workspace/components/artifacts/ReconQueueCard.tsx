import { firmLocale } from "@/lib/format";
import { BREAK_STATUS_TEXT, CAUSE_TEXT, KIND_TEXT, figure, signed } from "./ReconciliationCard";

export interface QueueBreak {
  id: string;
  account: string | null;
  household: string | null;
  kind: string;
  symbol: string | null;
  book: number;
  custodian_value: number;
  difference: number;
  status: string;
  cause: string;
  age_days: number;
  band?: string | null;
  aged: boolean | null;
  documented: boolean;
  basis: string | null;
  note: string | null;
  why_not?: string | null;
  needs_status?: boolean;
  owner: string | null;
  expected_by: string | null;
  expected_overdue?: boolean;
}

export interface Match {
  compared: number;
  matched: number;
  rate: number | null;
}

export interface CertificateHeader extends Match {
  reference: string;
  source_key: string;
  source_label: string;
  period_start: string;
  period_end: string;
  coverage: "full" | "partial";
  gaps: number;
  issued_on: string;
  issued_by: string;
  replaced_by: string | null;
}

export interface QueueSource extends Match {
  key: string;
  label: string;
  latest_statement: string | null;
  units: number;
  units_compared: number;
  not_covered: { account: string; household: string | null; reference: string | null; state: string; as_of: string | null }[];
  standing_breaks: number;
  certificate: CertificateHeader | null;
}

export interface BreakQueue {
  as_of: string;
  bands: { upper_days: number[] | null; aged_after_days: number | null } | null;
  counts: { standing: number; aged: number | null; documented: number; needs_status: number; unowned: number };
  by_band: { label: string; count: number }[];
  queue: QueueBreak[];
  owners: { id: string; name: string; email: string; breaks: number }[];
  sources: QueueSource[];
  match: Match;
  accounts_without_statement: number;
  reviews: { days_since: number | null; due: boolean; recent: { held_on: string; by: string; note: string; reviewed: number; needs_status: number }[] };
  certificates: CertificateHeader[];
}

const WHY_NOT: Record<string, string> = {
  no_note: "no status note",
  reopened: "reopened",
  figures_changed: "difference changed",
  expected_day_passed: "expected day passed",
};
const BASIS: Record<string, string> = {
  note: "noted", explained: "explained", escalated: "escalated", dismissed: "set aside", resolved: "fixed", expected_in_feed: "expected in file",
};
const STATE: Record<string, string> = {
  no_statement: "no statement", none_in_period: "none in period", stale: "out of date", not_compared: "not compared",
};

export function matchText(m: Match) {
  if (m.rate === null) return "not assessed";
  return `${(m.rate * 100).toLocaleString(firmLocale(), { maximumFractionDigits: 1, minimumFractionDigits: 1 })}% · ${m.matched}/${m.compared}`;
}

function Figure({ label, value, tone = "text-ink" }: { label: string; value: string | number; tone?: string }) {
  return (
    <div>
      <div className="text-[10px] uppercase tracking-wide text-ink-muted">{label}</div>
      <div className={`font-mono text-base tabular-nums ${tone}`}>{value}</div>
    </div>
  );
}

function BreakRows({ rows }: { rows: QueueBreak[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" data-testid="recon-queue-breaks">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="px-3 py-1.5 font-medium">Break</th>
            <th className="px-3 py-1.5 text-right font-medium">Gap</th>
            <th className="px-3 py-1.5 font-medium">Age</th>
            <th className="px-3 py-1.5 font-medium">Owner</th>
            <th className="px-3 py-1.5 font-medium">Status</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((b) => (
            <tr key={b.id} data-testid="recon-queue-row">
              <td className="px-3 py-1.5">
                <div className="text-ink">{b.symbol ?? "Cash"} <span className="text-xs text-ink-muted">{KIND_TEXT[b.kind]}</span></div>
                <div className="text-xs text-ink-muted">{b.household ? `${b.household} · ` : ""}{b.account}</div>
              </td>
              <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted" title={`book ${figure(b as any).book} · statement ${figure(b as any).custodian}`}>
                {signed(b.difference, b.kind === "cash" ? 2 : 4, b.kind === "cash" ? 2 : 0)}
              </td>
              <td className="px-3 py-1.5 whitespace-nowrap">
                <span className={`font-mono text-xs tabular-nums ${b.aged ? "text-warn" : "text-ink-muted"}`}>{b.age_days}d</span>
                {b.band && <span className="chip ml-1 text-ink-muted">{b.band}</span>}
                {b.aged && <span className="chip ml-1 text-warn">aged</span>}
              </td>
              <td className="px-3 py-1.5 text-xs text-ink-muted">{b.owner ?? "no owner"}</td>
              <td className="px-3 py-1.5">
                <span className="chip text-ink-muted">{BREAK_STATUS_TEXT[b.status] ?? b.status}</span>
                <span className="chip ml-1 text-ink-muted">{CAUSE_TEXT[b.cause] ?? b.cause}</span>
                {b.documented
                  ? <span className="chip ml-1 text-ink" title={b.note ?? undefined}>{BASIS[b.basis ?? ""] ?? "documented"}</span>
                  : <span className={`chip ml-1 ${b.aged === false ? "text-ink-muted" : "text-crit"}`}>{WHY_NOT[b.why_not ?? ""] ?? "undocumented"}</span>}
                {b.expected_by && <span className={`chip ml-1 tabular-nums ${b.expected_overdue ? "text-crit" : "text-ink-muted"}`}>by {b.expected_by}</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function QueueBody({ data, limit, onCertificate }: { data: BreakQueue; limit?: number; onCertificate?: (reference: string) => void }) {
  const c = data.counts;
  const rows = limit ? data.queue.slice(0, limit) : data.queue;
  const last = data.reviews.recent[0];
  return (
    <>
      <div className="flex flex-wrap gap-x-6 gap-y-2 px-3 py-3">
        <Figure label="Standing" value={c.standing} />
        <Figure label="Aged" value={c.aged === null ? "no line" : c.aged} tone={c.aged ? "text-warn" : "text-ink-muted"} />
        <Figure label="Need a status" value={c.needs_status} tone={c.needs_status ? "text-crit" : "text-ink-muted"} />
        <Figure label="No owner" value={c.unowned} tone={c.unowned ? "text-warn" : "text-ink-muted"} />
        <Figure label="Match rate" value={matchText(data.match)} />
      </div>
      <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
        {data.bands?.aged_after_days != null && <span className="chip tabular-nums text-ink-muted">aged after {data.bands.aged_after_days}d</span>}
        {data.by_band.map((b) => <span key={b.label} className="chip tabular-nums text-ink-muted">{b.label} · {b.count}</span>)}
        {!data.bands && <span className="chip text-ink-muted">no age bands recorded</span>}
        <span className={`chip tabular-nums ${data.reviews.due ? "text-warn" : "text-ink-muted"}`} title={last ? `${last.by} · ${last.note}` : undefined}>
          {last ? `reviewed ${last.held_on}` : "no review on record"}
        </span>
        {data.accounts_without_statement > 0 && <span className="chip tabular-nums text-ink-muted">{data.accounts_without_statement} account(s) with no statement</span>}
        <span className="chip text-ink-muted">blocks no bill or report</span>
      </div>
      {data.sources.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-sm" data-testid="recon-queue-sources">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
                <th className="px-3 py-1.5 font-medium">Source</th>
                <th className="px-3 py-1.5 text-right font-medium">Match rate</th>
                <th className="px-3 py-1.5 font-medium">Statements</th>
                <th className="px-3 py-1.5 font-medium">Certificate</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {data.sources.map((s) => (
                <tr key={s.key}>
                  <td className="px-3 py-1.5">
                    <div className="text-ink">{s.label}</div>
                    <div className="text-xs tabular-nums text-ink-muted">{s.standing_breaks} break(s){s.latest_statement ? ` · latest ${s.latest_statement}` : ""}</div>
                  </td>
                  <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink-muted whitespace-nowrap">{matchText(s)}</td>
                  <td className="px-3 py-1.5">
                    <span className="chip tabular-nums text-ink-muted">{s.units_compared} of {s.units} current</span>
                    {s.not_covered.slice(0, 4).map((u, i) => (
                      <span key={i} className="chip ml-1 text-warn" title={u.as_of ? `last dated ${u.as_of}` : undefined}>
                        {u.reference ?? u.account} {STATE[u.state] ?? u.state}
                      </span>
                    ))}
                    {s.not_covered.length > 4 && <span className="chip ml-1 text-warn">+{s.not_covered.length - 4}</span>}
                  </td>
                  <td className="px-3 py-1.5">
                    {s.certificate ? (
                      <CertificateChip c={s.certificate} onOpen={onCertificate} />
                    ) : <span className="chip text-ink-muted">none</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="border-t border-border-soft">
        {rows.length === 0 ? <div className="px-3 py-3 font-mono text-xs text-ink-muted">no standing breaks</div> : <BreakRows rows={rows} />}
        {rows.length < data.counts.standing && (
          <div className="border-t border-border-soft px-3 py-2"><span className="chip tabular-nums text-ink-muted">+{data.counts.standing - rows.length} more</span></div>
        )}
      </div>
    </>
  );
}

function CertificateChip({ c, onOpen }: { c: CertificateHeader; onOpen?: (reference: string) => void }) {
  const text = `${c.reference} · to ${c.period_end} · ${c.coverage}`;
  const tone = c.coverage === "full" ? "text-ink" : "text-warn";
  return onOpen
    ? <button className={`chip tabular-nums ${tone} hover:underline`} data-testid="recon-certificate-open" onClick={() => onOpen(c.reference)}>{text}</button>
    : <span className={`chip tabular-nums ${tone}`}>{text}</span>;
}

export function CertificateBody({ result }: { result: any }) {
  const c = result.certificate;
  if (!c) return <div className="px-3 py-3 font-mono text-xs text-ink-muted">no certificate issued</div>;
  const content = c.content;
  const counted = content.statements.filter((s: any) => s.state === "covered").length;
  return (
    <div data-testid="recon-certificate">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="chip font-mono text-ink">{c.reference}</span>
        <span className="chip text-ink">{c.source_label}</span>
        <span className="chip tabular-nums text-ink-muted">{c.period_start} to {c.period_end}</span>
        <span className={`chip ${c.coverage === "full" ? "text-ok" : "text-warn"}`} data-testid="recon-certificate-coverage">{c.coverage}</span>
        <span className="chip text-ink-muted">{c.issued_by} · {c.issued_on}</span>
        {c.replaced_by && <span className="chip text-warn">replaced by {c.replaced_by}</span>}
        {result.since?.standing_not_on_it > 0 && <span className="chip tabular-nums text-warn">{result.since.standing_not_on_it} break(s) since, not on it</span>}
        <span className="chip text-ink-muted">blocks no bill or report</span>
      </div>
      <div className="flex flex-wrap gap-x-6 gap-y-2 px-3 py-3">
        <Figure label="Match rate" value={matchText(content.match)} />
        <Figure label="Statements counted" value={`${counted} / ${content.statements.length}`} />
        <Figure label="Breaks at issue" value={content.break_counts.standing} />
        <Figure label="With a status" value={content.break_counts.documented} />
        <Figure label="Aged after" value={content.aged_after_days === null ? "no line" : `${content.aged_after_days}d`} />
      </div>
      {c.certifier_note && <div className="border-t border-border-soft px-3 py-2"><span className="chip text-ink-muted">{c.certifier_note}</span></div>}
      {content.gaps.length > 0 && (
        <table className="w-full border-t border-border-soft text-sm" data-testid="recon-certificate-gaps">
          <thead>
            <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
              <th className="px-3 py-1.5 font-medium">Not covered</th>
              <th className="px-3 py-1.5 font-medium">Why</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {content.gaps.map((g: any, i: number) => (
              <tr key={i}>
                <td className="px-3 py-1.5 text-ink">{g.household ? `${g.household} · ` : ""}{g.account}{g.reference ? <span className="ml-1 font-mono text-xs text-ink-muted">{g.reference}</span> : null}</td>
                <td className="px-3 py-1.5 text-xs text-warn">{g.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {content.outside.length > 0 && (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
          <span className="chip text-ink-muted">outside the book</span>
          {content.outside.map((r: string) => <span key={r} className="chip font-mono text-ink-muted">{r}</span>)}
        </div>
      )}
      {content.breaks.length > 0 && <div className="border-t border-border-soft"><BreakRows rows={content.breaks} /></div>}
    </div>
  );
}

const SHOWN = 10;

export function ReconQueueCard({ result }: { result: any }) {
  const frame = "overflow-hidden rounded-lg border border-border bg-surface";
  if (Array.isArray(result.queue)) {
    return (
      <div className={frame} data-testid="recon-queue-card">
        <div className="border-b border-border-soft px-3 py-2 text-sm font-medium text-ink">Break queue · {result.as_of}</div>
        <QueueBody data={result as BreakQueue} limit={SHOWN} />
      </div>
    );
  }
  if (result.followed_up) {
    return (
      <div className={frame} data-testid="recon-follow-up-card">
        <div className="flex flex-wrap gap-1.5 border-b border-border-soft px-3 py-2">
          {result.owner && <span className="chip text-ink">{result.owner}</span>}
          {result.recorded_note && <span className="chip text-ink-muted">{result.recorded_note}</span>}
          {result.expected_by && <span className="chip tabular-nums text-ink-muted">by {result.expected_by}</span>}
        </div>
        <BreakRows rows={result.followed_up} />
      </div>
    );
  }
  if (result.review) {
    const r = result.review;
    return (
      <div className={`${frame} flex flex-wrap items-center gap-1.5 px-3 py-2`} data-testid="recon-review-card">
        <span className="chip tabular-nums text-ink">reviewed {r.held_on}</span>
        <span className="chip tabular-nums text-ink-muted">{r.reviewed} of {r.standing} break(s)</span>
        <span className={`chip tabular-nums ${r.needs_status ? "text-crit" : "text-ink-muted"}`}>{r.needs_status} need a status</span>
        <span className={`chip tabular-nums ${r.unowned ? "text-warn" : "text-ink-muted"}`}>{r.unowned} no owner</span>
        <span className="chip text-ink-muted">{r.by}</span>
        <span className="chip text-ink-muted">{r.note}</span>
      </div>
    );
  }
  if (result.bands_recorded) {
    const b = result.bands_recorded;
    return (
      <div className={`${frame} flex flex-wrap items-center gap-1.5 px-3 py-2`} data-testid="recon-bands-card">
        <span className="chip tabular-nums text-ink">{b.upper_days ? `bands to ${b.upper_days.join(", ")} days` : "no band limits"}</span>
        <span className="chip tabular-nums text-ink">{b.aged_after_days === null ? "no aged line" : `aged after ${b.aged_after_days}d`}</span>
        <span className="chip text-ink-muted">{b.recorded.by} · {b.recorded.on}</span>
      </div>
    );
  }
  return (
    <div className={frame} data-testid="recon-certificate-card">
      <CertificateBody result={result} />
    </div>
  );
}
