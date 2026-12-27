import type { ReactNode } from "react";
import { money, titleCase, who } from "@/lib/format";
import { day } from "./NzLicenceCard";

// New Zealand's registers (B-735 to B-737, B-795, B-796, B-800, B-802): complaints, the compliance calendar, incidents,
// the outsourcing record, access and correction requests and the AI register's anchors. Figures, tables and chips only:
// the agent's message carries the sentences. Each is what a person recorded, read against a clock with its source; none
// says the firm is compliant. The same rows fill the Licences & FMA page.

const WORDS = "chip max-w-full whitespace-normal text-left";
const SHOWN = 6;
const cls = (s: string | null | undefined) => titleCase((s ?? "").replace(/_/g, " "));
const Day = ({ v }: { v: string | null | undefined }) => <span className="font-mono tabular-nums">{v ? day(v) : "—"}</span>;

function Shell({ title, testid, chips, children }: { title: string; testid: string; chips?: ReactNode; children: ReactNode }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid={testid}>
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">{title}</span>
        {chips}
      </div>
      {children}
    </div>
  );
}

/** Where a figure comes from: read on the page, an excerpt whose page was not opened, or guidance that is not law. */
export function SourceChip({ f }: { f: { read_on_page?: boolean; excerpt?: boolean; guidance?: boolean } }) {
  if (f.guidance) return <span className="chip text-warn">Guidance, not law</span>;
  if (f.excerpt) return <span className="chip text-warn">FMA excerpt, page not opened</span>;
  return <span className="chip text-ink-muted">{f.read_on_page ? "Read on the page" : "Source as cited"}</span>;
}

export function Notes({ notes }: { notes?: string[] }) {
  if (!notes?.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
      {notes.map((n) => <span key={n} className={`${WORDS} text-ink-muted`}>{n}</span>)}
    </div>
  );
}

function More({ total, shown }: { total: number; shown: number }) {
  return total > shown ? <div className="px-3 pb-2"><span className="chip text-ink-muted">+{total - shown} more</span></div> : null;
}

// ── Complaints ────────────────────────────────────────────────────────────────────────────────────────────────────────

const COMPLAINT_TONE: Record<string, [string, string]> = {
  past_period: ["May go to the scheme", "text-crit"],
  at_risk: ["Near the scheme date", "text-warn"],
  open: ["Open", "text-ink"],
  resolved: ["Final decision given", "text-ok"],
  withdrawn: ["Withdrawn", "text-ink-muted"],
};
const NOTICE_TONE: Record<string, [string, string]> = {
  due: ["Notice due", "text-warn"],
  overdue: ["Notice not on record", "text-crit"],
  given: ["Notice given", "text-ok"],
  given_late: ["Notice given late", "text-warn"],
  resolved_sooner: ["Resolved sooner", "text-ink-muted"],
};

export function SchemeChips({ scheme }: { scheme: any }) {
  if (!scheme) return null;
  return scheme.state === "on_file" ? (
    <>
      <span className={`${WORDS} text-ink`} data-testid="nz-scheme">{scheme.name}</span>
      {scheme.member_number && <span className="chip text-ink-muted">Member <span className="font-mono tabular-nums">{scheme.member_number}</span></span>}
      {scheme.period_days ? <span className="chip text-ink-muted">Own period <span className="font-mono tabular-nums">{scheme.period_days}</span> days</span> : null}
    </>
  ) : <span className="chip text-warn" data-testid="nz-scheme">Dispute resolution scheme not on file</span>;
}

export function ComplaintChips({ view }: { view: any }) {
  const c = view.counts ?? {};
  return (
    <>
      {c.past_period > 0 && <span className="chip text-crit">{c.past_period} may go to the scheme</span>}
      {c.notice_overdue > 0 && <span className="chip text-crit">{c.notice_overdue} notice not on record</span>}
      {c.at_risk > 0 && <span className="chip text-warn">{c.at_risk} near the scheme date</span>}
      <span className="chip text-ink-muted">{c.open ?? 0} open · {c.resolved ?? 0} decided</span>
    </>
  );
}

export function ComplaintRows({ view, limit }: { view: any; limit?: number }) {
  const all: any[] = view.complaints ?? [];
  const rows = limit ? all.slice(0, limit) : all;
  const k = view.clocks ?? {};
  return (
    <>
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
        <SchemeChips scheme={view.scheme} />
        {k.notice_days != null && <span className="chip text-ink-muted">Notice <span className="font-mono tabular-nums">{k.notice_days}</span> working days</span>}
        {k.scheme_months != null && <span className="chip text-ink-muted">Scheme after <span className="font-mono tabular-nums">{k.scheme_months}</span> months</span>}
        {k.deadline_months != null && <span className="chip text-ink-muted">Deadline notice <span className="font-mono tabular-nums">{k.deadline_months}</span> months</span>}
        {k.long_stop_years != null && <span className="chip text-ink-muted">Long stop <span className="font-mono tabular-nums">{k.long_stop_years}</span> years · not worked</span>}
        {(view.caps ?? []).map((c: any) => (
          <span key={c.key} className="chip text-ink-muted" title={c.label}>Cap <span className="font-mono tabular-nums">{money(c.amount, c.currency)}</span></span>
        ))}
      </div>
      {rows.length === 0 ? (
        <div className="px-3 py-2"><span className="chip text-ink-muted">{view.readers_only ? "Read by compliance" : "None on the register"}</span></div>
      ) : (
        <table className="w-full text-[11px]" data-testid="nz-complaint-rows">
          <thead>
            <tr className="text-left text-ink-faint">
              <th className="px-3 py-1 font-normal">Complaint</th>
              <th className="py-1 pr-2 font-normal">Received</th>
              <th className="py-1 pr-2 font-normal">Notice by</th>
              <th className="py-1 pr-2 font-normal">Scheme from</th>
              <th className="px-3 py-1 font-normal">Stands</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((c) => {
              const [label, tone] = COMPLAINT_TONE[c.status] ?? [c.status, "text-ink-muted"];
              const [nLabel, nTone] = NOTICE_TONE[c.notice_state] ?? [c.notice_state, "text-ink-muted"];
              return (
                <tr key={c.id} className="border-t border-border-soft align-top" data-testid="nz-complaint-row">
                  <td className="px-3 py-1">
                    <div className="text-ink"><span className="font-mono tabular-nums">{c.reference}</span> · {c.complainant}</div>
                    <div className="text-ink-faint">{c.category_label}{c.household ? ` · ${c.household}` : ""}</div>
                  </td>
                  <td className="py-1 pr-2 text-ink-muted"><Day v={c.received_on} /></td>
                  <td className="py-1 pr-2 text-ink-muted"><Day v={c.notice_due_on} /></td>
                  <td className="py-1 pr-2 text-ink-muted"><Day v={c.scheme_from} /></td>
                  <td className="px-3 py-1">
                    <div className="flex flex-wrap gap-1">
                      <span className={`chip ${tone}`}>{label}</span>
                      <span className={`chip ${nTone}`}>{nLabel}</span>
                      {c.about_advice && <span className="chip text-ink-muted">About advice</span>}
                      {c.outcome && <span className="chip text-ink-muted">{cls(c.outcome)}</span>}
                      {c.deadline_state === "no_deadline_notice" && <span className="chip text-warn">No deadline notice</span>}
                      {c.scheme_deadline && <span className="chip text-ink-muted">Scheme until <Day v={c.scheme_deadline} /></span>}
                      {c.at_scheme && <span className="chip text-warn">At the scheme{c.scheme_reference ? ` · ${c.scheme_reference}` : ""}</span>}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {limit ? <More total={all.length} shown={rows.length} /> : null}
    </>
  );
}

/** read_complaints, record_complaint, record_complaint_step for a firm in New Zealand. */
export function NzComplaintsCard({ result }: { result: any }) {
  if (!result.applies) return null;
  if (result.readers_only) {
    return (
      <Shell title="Complaints" testid="nz-complaints-card" chips={<span className="chip text-ink-muted">Read by compliance</span>}>
        <div className="flex flex-wrap gap-1.5 px-3 py-2">
          {result.recorded && <span className={`${WORDS} text-ok`}>{result.recorded}</span>}
          <span className="chip text-ink-muted">Nothing sent</span>
        </div>
      </Shell>
    );
  }
  return (
    <Shell title="Complaints" testid="nz-complaints-card" chips={<ComplaintChips view={result} />}>
      <ComplaintRows view={result} limit={SHOWN} />
      <Notes notes={result.notes} />
    </Shell>
  );
}

// ── The compliance calendar ───────────────────────────────────────────────────────────────────────────────────────────

const CAL_TONE: Record<string, [string, string]> = {
  overdue: ["Overdue", "text-crit"],
  due_soon: ["Due soon", "text-warn"],
  upcoming: ["Upcoming", "text-ink-muted"],
  filed: ["On record as filed", "text-ok"],
};

export function CalendarChips({ view }: { view: any }) {
  const c = view.counts ?? {};
  return (
    <>
      {c.overdue > 0 && <span className="chip text-crit">{c.overdue} overdue</span>}
      {c.due_soon > 0 && <span className="chip text-warn">{c.due_soon} due soon</span>}
      <span className="chip text-ink-muted">{c.upcoming ?? 0} upcoming · {c.filed ?? 0} filed</span>
      {c.undated > 0 && <span className="chip text-warn">{c.undated} with no date</span>}
      {view.licences_on_file === false && <span className="chip text-warn">No licence on file</span>}
    </>
  );
}

export function CalendarRows({ view, limit }: { view: any; limit?: number }) {
  const all: any[] = view.items ?? [];
  const rows = limit ? all.slice(0, limit) : all;
  const undated: any[] = view.undated ?? [];
  return (
    <>
      {rows.length > 0 && (
        <table className="w-full text-[11px]" data-testid="nz-calendar-rows">
          <thead>
            <tr className="text-left text-ink-faint">
              <th className="px-3 py-1 font-normal">Obligation</th>
              <th className="py-1 pr-2 font-normal">Period</th>
              <th className="py-1 pr-2 font-normal">Due</th>
              <th className="px-3 py-1 font-normal">Stands</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((i) => {
              const [label, tone] = CAL_TONE[i.state] ?? [i.state, "text-ink-muted"];
              return (
                <tr key={`${i.obligation}-${i.period}`} className="border-t border-border-soft align-top" data-testid="nz-calendar-row">
                  <td className="px-3 py-1 text-ink" title={i.citation}>{i.label}</td>
                  <td className="py-1 pr-2 text-ink-muted">{i.period}</td>
                  <td className="py-1 pr-2 text-ink-muted"><Day v={i.due_on} /></td>
                  <td className="px-3 py-1">
                    <div className="flex flex-wrap gap-1">
                      <span className={`chip ${tone}`}>{label}</span>
                      {i.assumed && <span className="chip text-warn" title={i.due_basis}>Day assumed</span>}
                      {i.excerpt && <span className="chip text-warn">FMA excerpt</span>}
                      {i.filed_on && <span className="chip text-ink-muted"><Day v={i.filed_on} /> · {who(i.recorded_by)}</span>}
                      {i.reference && <span className={`${WORDS} text-ink-muted`}>{i.reference}</span>}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {limit ? <More total={all.length} shown={rows.length} /> : null}
      {undated.length > 0 && (
        <table className="w-full border-t border-border-soft text-[11px]" data-testid="nz-calendar-undated">
          <thead>
            <tr className="text-left text-ink-faint">
              <th className="px-3 py-1 font-normal">Owed, no date here</th>
              <th className="px-3 py-1 font-normal">Why</th>
            </tr>
          </thead>
          <tbody>
            {undated.map((u) => (
              <tr key={u.obligation} className="border-t border-border-soft">
                <td className="px-3 py-1 text-ink" title={u.citation}>{u.label}</td>
                <td className="px-3 py-1"><span className={`${WORDS} text-warn`}>{u.why}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}

/** The register's fees and levies as figures with their sources; no total is worked. */
export function LevyRows({ levies }: { levies: any }) {
  const lines: any[] = levies?.lines ?? [];
  if (!lines.length && !levies?.dims_bands) return null;
  return (
    <table className="w-full text-[11px]" data-testid="nz-levy-rows">
      <thead>
        <tr className="text-left text-ink-faint">
          <th className="px-3 py-1 font-normal">Fee or levy</th>
          <th className="py-1 pr-2 text-right font-normal">Amount, plus GST</th>
          <th className="py-1 pr-2 text-right font-normal">On the register</th>
          <th className="px-3 py-1 text-right font-normal">Source</th>
        </tr>
      </thead>
      <tbody>
        {lines.map((l) => (
          <tr key={l.key} className="border-t border-border-soft">
            <td className="px-3 py-1 text-ink-muted" title={l.source}>{l.label}</td>
            <td className="py-1 pr-2 text-right font-mono tabular-nums text-ink">{money(l.amount, l.currency, l.amount % 1 ? 2 : 0)}</td>
            <td className="py-1 pr-2 text-right font-mono tabular-nums text-ink-muted">{l.on_register ?? ""}</td>
            <td className="px-3 py-1 text-right"><SourceChip f={l} /></td>
          </tr>
        ))}
        {levies.dims_bands && (
          <tr className="border-t border-border-soft">
            <td className="px-3 py-1 text-ink-muted" title={levies.dims_bands.source}>{levies.dims_bands.label}</td>
            <td className="py-1 pr-2 text-right font-mono tabular-nums text-ink">
              {money(levies.dims_bands.amounts[0], "NZD")}–{money(levies.dims_bands.amounts[levies.dims_bands.amounts.length - 1], "NZD")}
            </td>
            <td className="py-1 pr-2 text-right"><span className="chip text-warn">Band not assessed</span></td>
            <td className="px-3 py-1 text-right"><SourceChip f={levies.dims_bands} /></td>
          </tr>
        )}
        <tr className="border-t border-border-soft">
          <td className="px-3 py-1 text-ink-muted">Total</td>
          <td className="py-1 pr-2 text-right"><span className="chip text-ink-muted">Not worked</span></td>
          <td /><td />
        </tr>
      </tbody>
    </table>
  );
}

/** read_compliance_calendar, record_compliance_filing for a firm in New Zealand. */
export function NzCalendarCard({ result }: { result: any }) {
  if (!result.applies) return null;
  const conf = result.registration?.confirmation;
  return (
    <Shell title="Compliance calendar" testid="nz-calendar-card" chips={<CalendarChips view={result} />}>
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
        <span className={`chip ${conf?.state === "on_file" ? "text-ink" : "text-warn"}`} data-testid="nz-filing-month">
          FSPR filing month · {conf?.state === "on_file" ? conf.month_name : "not on file"}
        </span>
        {(result.licences ?? []).map((l: string) => <span key={l} className="chip text-ink-muted">{l}</span>)}
        <span className="chip text-ink-muted">Since <Day v={result.since} /></span>
      </div>
      <CalendarRows view={result} limit={SHOWN} />
      <Notes notes={result.notes} />
    </Shell>
  );
}

// ── Incidents ─────────────────────────────────────────────────────────────────────────────────────────────────────────

const CLOCK_TONE: Record<string, string> = {
  no_clock: "text-ink-muted", not_assessed: "text-warn", running: "text-warn", past_due: "text-crit", in_time: "text-ok",
  late: "text-crit", asap_open: "text-warn", reported: "text-ok",
};

function ClockChips({ c }: { c: any }) {
  return (
    <>
      <span className={`chip ${CLOCK_TONE[c.state] ?? "text-ink-muted"}`} data-testid="nz-incident-clock">
        {c.party_label} · {c.label}
        {c.due_on ? <> · by <Day v={c.due_on} /></> : null}
        {c.kind === "asap" && c.applies && c.days_since != null ? <> · day <span className="font-mono tabular-nums">{c.days_since}</span></> : null}
      </span>
      {c.applies && c.kind === "asap" && <span className="chip text-ink-muted">As soon as practicable · no day count in the Act</span>}
      {c.excerpt && c.applies && <span className="chip text-warn">FMA excerpt</span>}
      {c.guidance && (
        <span className="chip text-ink-muted" data-testid="nz-privacy-guidance">
          Guidance, not law · <span className="font-mono tabular-nums">{c.guidance.hours}</span> h · {c.guidance.label}
        </span>
      )}
    </>
  );
}

export function IncidentChips({ view }: { view: any }) {
  const c = view.counts ?? {};
  return (
    <>
      {c.past_due > 0 && <span className="chip text-crit">{c.past_due} past working days</span>}
      {c.asap_open > 0 && <span className="chip text-warn">{c.asap_open} to report</span>}
      {c.not_assessed > 0 && <span className="chip text-warn">{c.not_assessed} not assessed</span>}
      {c.running > 0 && <span className="chip text-warn">{c.running} inside working days</span>}
      <span className="chip text-ink-muted">{c.open ?? 0} open · {c.closed ?? 0} closed</span>
    </>
  );
}

export function IncidentRows({ view, limit }: { view: any; limit?: number }) {
  const all: any[] = view.incidents ?? [];
  const rows = limit ? all.slice(0, limit) : all;
  if (!all.length) return <div className="px-3 py-2"><span className="chip text-ink-muted">None on the register</span></div>;
  return (
    <>
      <div className="divide-y divide-border-soft" data-testid="nz-incident-rows">
        {rows.map((i) => (
          <div key={i.id} className="space-y-1 px-3 py-2" data-testid="nz-incident-row">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="mr-auto text-sm text-ink"><span className="font-mono tabular-nums">{i.reference}</span> · {i.category_label}</span>
              <span className={`chip ${i.status === "closed" ? "text-ink-muted" : "text-ink"}`}>{i.status_label}</span>
              <span className="chip text-ink-muted">{cls(i.noticed_means)} <Day v={i.noticed_on} /></span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {(i.clocks ?? []).map((c: any) => <ClockChips key={c.key} c={c} />)}
              {(i.assessments ?? []).map((a: any) => <span key={a.family} className="chip text-ink-muted">{a.label}</span>)}
              {(i.reports ?? []).length > 0 && <span className="chip text-ink-muted">{i.reports.length} report(s) on record</span>}
            </div>
          </div>
        ))}
      </div>
      {limit ? <More total={all.length} shown={rows.length} /> : null}
    </>
  );
}

/** read_incidents, record_incident, record_incident_step for a firm in New Zealand. */
export function NzIncidentsCard({ result }: { result: any }) {
  if (!result.applies) return null;
  return (
    <Shell title="Incidents and breaches" testid="nz-incidents-card" chips={<IncidentChips view={result} />}>
      <IncidentRows view={result} limit={SHOWN} />
      <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
        <span className="chip text-ink-muted">Nothing filed or sent</span>
        <span className="chip text-ink-muted">72 hours is guidance, not law</span>
        <span className="chip text-ink-muted">Working days counted as weekdays</span>
      </div>
    </Shell>
  );
}

// ── Outsourcing ───────────────────────────────────────────────────────────────────────────────────────────────────────

export function OutsourcingChips({ view }: { view: any }) {
  const c = view.counts ?? {};
  const p = view.platform ?? {};
  return (
    <>
      <span className={`chip ${p.state === "on_file" ? "text-ok" : "text-warn"}`} data-testid="nz-outsourcing-platform">
        {p.name} · {p.state === "on_file" ? "on file" : p.state === "ended" ? "ended" : "not on file"}
      </span>
      <span className="chip text-ink-muted">{c.on_file ?? 0} on file</span>
      {c.review_overdue > 0 && <span className="chip text-warn">{c.review_overdue} review day passed</span>}
    </>
  );
}

export function OutsourcingRows({ view }: { view: any }) {
  const rows: any[] = [view.platform?.record, ...(view.arrangements ?? [])].filter(Boolean);
  return (
    <>
      {!view.platform?.record && (
        <div className="flex flex-wrap gap-1.5 px-3 py-2">
          <span className={`${WORDS} text-ink-muted`}>{view.platform?.name} · {view.platform?.role}</span>
          <span className="chip text-warn">Agreement not on file</span>
        </div>
      )}
      {rows.length > 0 && (
        <table className="w-full text-[11px]" data-testid="nz-outsourcing-rows">
          <thead>
            <tr className="text-left text-ink-faint">
              <th className="px-3 py-1 font-normal">Provider</th>
              <th className="py-1 pr-2 font-normal">Agreed</th>
              <th className="py-1 pr-2 font-normal">Review</th>
              <th className="px-3 py-1 font-normal">As the agreement states</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((a) => (
              <tr key={a.id} className="border-t border-border-soft align-top" data-testid="nz-outsourcing-row">
                <td className="px-3 py-1 text-ink">{a.provider}{a.is_platform ? " · this platform" : ""}</td>
                <td className="py-1 pr-2 text-ink-muted"><Day v={a.agreed_on} /></td>
                <td className="py-1 pr-2 text-ink-muted">{a.next_review_on ? <Day v={a.next_review_on} /> : "No day stated"}</td>
                <td className="px-3 py-1">
                  <div className="flex flex-wrap gap-1">
                    <span className={`chip ${a.state === "ended" ? "text-ink-muted" : "text-ok"}`}>{a.state === "ended" ? "Ended" : "On file"} · v{a.version}</span>
                    <span className="chip text-ink-muted">{a.holds_client_information ? "Holds client information" : "Holds no client information"}</span>
                    {a.review_overdue && <span className="chip text-warn">Review day passed</span>}
                    <span className={`${WORDS} text-ink-muted`}>{a.services}</span>
                    <span className={`${WORDS} text-ink-muted`}>{a.document}</span>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}

/** read_outsourcing, record_outsourcing. */
export function NzOutsourcingCard({ result }: { result: any }) {
  if (!result.applies) return null;
  return (
    <Shell title="Outsourcing" testid="nz-outsourcing-card" chips={<OutsourcingChips view={result} />}>
      <OutsourcingRows view={result} />
      <Notes notes={result.notes} />
    </Shell>
  );
}

// ── Access and correction requests ────────────────────────────────────────────────────────────────────────────────────

const REQUEST_TONE: Record<string, string> = {
  running: "text-warn", overdue: "text-crit", decided_in_time: "text-ok", decided_late: "text-crit", withdrawn: "text-ink-muted",
};

export function RequestChips({ view }: { view: any }) {
  const c = view.counts ?? {};
  return (
    <>
      {c.overdue > 0 && <span className="chip text-crit">{c.overdue} past working days</span>}
      {c.running > 0 && <span className="chip text-warn">{c.running} inside working days</span>}
      {c.identity_not_confirmed > 0 && <span className="chip text-warn">{c.identity_not_confirmed} identity not confirmed</span>}
      <span className="chip text-ink-muted">{c.open ?? 0} open · {c.closed ?? 0} closed</span>
    </>
  );
}

export function RequestRows({ view, limit }: { view: any; limit?: number }) {
  const all: any[] = view.requests ?? [];
  const rows = limit ? all.slice(0, limit) : all;
  if (!all.length) return <div className="px-3 py-2"><span className="chip text-ink-muted">None on the register</span></div>;
  return (
    <>
      <table className="w-full text-[11px]" data-testid="nz-request-rows">
        <thead>
          <tr className="text-left text-ink-faint">
            <th className="px-3 py-1 font-normal">Request</th>
            <th className="py-1 pr-2 font-normal">Received</th>
            <th className="py-1 pr-2 font-normal">Decision by</th>
            <th className="px-3 py-1 font-normal">Stands</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} className="border-t border-border-soft align-top" data-testid="nz-request-row">
              <td className="px-3 py-1">
                <div className="text-ink"><span className="font-mono tabular-nums">{r.reference}</span> · {r.kind_label}</div>
                <div className="text-ink-faint">{r.made_by}{r.client ? ` · ${r.client}` : ""}</div>
              </td>
              <td className="py-1 pr-2 text-ink-muted"><Day v={r.received_on} /></td>
              <td className="py-1 pr-2 text-ink-muted"><Day v={r.clock.due_on} /></td>
              <td className="px-3 py-1">
                <div className="flex flex-wrap gap-1">
                  <span className="chip text-ink">{r.state_label}</span>
                  <span className={`chip ${REQUEST_TONE[r.clock.state] ?? "text-ink-muted"}`}>
                    {r.clock.label}
                    {r.clock.working_days_left != null ? <> · <span className="font-mono tabular-nums">{r.clock.working_days_left}</span> left</> : null}
                    {r.clock.working_days_over != null ? <> · <span className="font-mono tabular-nums">{r.clock.working_days_over}</span> over</> : null}
                  </span>
                  {r.clock.extended && <span className="chip text-ink-muted">Extended from <Day v={r.clock.original_due_on} /></span>}
                  {r.clock.extension && !r.clock.extension.told_in_time && <span className="chip text-warn">Extension told late · moves nothing</span>}
                  {r.open && !r.identity_checked && <span className="chip text-warn">Identity not confirmed</span>}
                  {r.refusal_ground_label && <span className={`${WORDS} text-ink-muted`}>{r.refusal_ground_label}</span>}
                  {r.statement_offered === true && <span className="chip text-ink-muted">Statement of correction offered</span>}
                  {r.statement_offered === false && <span className="chip text-warn">Statement of correction not on record</span>}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {limit ? <More total={all.length} shown={rows.length} /> : null}
    </>
  );
}

/** read_data_requests, record_data_request for a firm in New Zealand. */
export function NzRequestsCard({ result }: { result: any }) {
  if (!result.applies) return null;
  return (
    <Shell title="Access and correction requests" testid="nz-requests-card" chips={<RequestChips view={result} />}>
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        <span className="chip text-ink-muted">Decision in <span className="font-mono tabular-nums">{result.clock?.days}</span> Privacy Act working days</span>
        <span className="chip text-warn">Public holidays not modelled</span>
      </div>
      <RequestRows view={result} limit={SHOWN} />
      <Notes notes={result.notes} />
    </Shell>
  );
}

// ── Registration details ──────────────────────────────────────────────────────────────────────────────────────────────

/** record_nz_registration: the scheme and the FSPR filing month on file. */
export function NzRegistrationCard({ result }: { result: any }) {
  if (!result.applies) return null;
  const conf = result.confirmation ?? {};
  return (
    <Shell title="Registration details" testid="nz-registration-card">
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
        <SchemeChips scheme={result.scheme} />
        <span className={`chip ${conf.state === "on_file" ? "text-ink" : "text-warn"}`}>FSPR filing month · {conf.state === "on_file" ? conf.month_name : "not on file"}</span>
        {conf.registered_on && <span className="chip text-ink-muted">Registered <Day v={conf.registered_on} /></span>}
        {result.scheme?.recorded_by && <span className="chip text-ink-muted">{who(result.scheme.recorded_by)} · <Day v={result.scheme.recorded_on} /></span>}
      </div>
      <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
        {[result.scheme?.document, conf.document].filter(Boolean).map((d: string) => <span key={d} className={`${WORDS} text-ink-muted`}>{d}</span>)}
        <span className="chip text-ink-muted">As recorded · nothing filed</span>
      </div>
    </Shell>
  );
}

// ── The AI register's anchors ─────────────────────────────────────────────────────────────────────────────────────────

/** The Privacy Commissioner's 2023 expectations beside the register's own counts. Guidance, not law; no anchor is "met". */
export function NzAnchorsCard({ anchors }: { anchors: any }) {
  const rows: any[] = anchors?.anchors ?? [];
  if (!rows.length) return null;
  return (
    <Shell title="Privacy Commissioner's AI guidance · anchors" testid="nz-ai-anchors-card"
      chips={<><span className="chip text-warn">Guidance, not law</span><span className="chip text-ink-muted">{anchors.kept} with a count · {anchors.not_kept} not kept here</span></>}>
      <table className="w-full text-[11px]">
        <thead>
          <tr className="text-left text-ink-faint">
            <th className="px-3 py-1 font-normal">Expectation</th>
            <th className="py-1 pr-2 font-normal">The register holds</th>
            <th className="px-3 py-1 text-right font-normal">Count</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((a) => (
            <tr key={a.key} className="border-t border-border-soft" data-testid="nz-ai-anchor-row">
              <td className="px-3 py-1 text-ink">{a.label}</td>
              <td className="py-1 pr-2">
                {a.register_holds === "not_kept_here" ? <span className="chip text-warn">Not kept here</span> : <span className="text-ink-muted">{a.register_holds}</span>}
              </td>
              <td className="px-3 py-1 text-right font-mono tabular-nums text-ink-muted">{a.count != null ? `${a.count} / ${a.of}` : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
        <span className="chip text-ink-muted">A count is not a finding that it is met</span>
        <span className={`${WORDS} text-ink-muted`} title={anchors.source}>September 2023 · {anchors.read_on_page ? "read on the page" : "source as cited"}</span>
      </div>
    </Shell>
  );
}

// ── Which card a tool's result gets ───────────────────────────────────────────────────────────────────────────────────

/** The tools New Zealand runs on its own clocks. The keys are the registers' own, shared with India: the result says which
 * market read it (`market: "NZ"`), and any other result is left to the tool's usual card. */
export const NZ_REGISTER_TOOLS = new Set([
  "read_complaints", "record_complaint", "record_complaint_step", "read_compliance_calendar", "record_compliance_filing",
  "read_incidents", "record_incident", "record_incident_step", "read_data_requests", "record_data_request",
  "read_outsourcing", "record_outsourcing", "record_nz_registration",
]);

export function nzRegisterCard(toolKey: string, result: any): ReactNode | null {
  if (!result || result.market !== "NZ" || !NZ_REGISTER_TOOLS.has(toolKey)) return null;
  switch (toolKey) {
    case "read_complaints":
    case "record_complaint":
    case "record_complaint_step":
      return Array.isArray(result.complaints) ? <NzComplaintsCard result={result} /> : null;
    case "read_compliance_calendar":
    case "record_compliance_filing":
      return Array.isArray(result.items) ? <NzCalendarCard result={result} /> : null;
    case "read_incidents":
    case "record_incident":
    case "record_incident_step":
      return Array.isArray(result.incidents) ? <NzIncidentsCard result={result} /> : null;
    case "read_data_requests":
    case "record_data_request":
      return Array.isArray(result.requests) && result.clock ? <NzRequestsCard result={result} /> : null;
    case "read_outsourcing":
    case "record_outsourcing":
      return result.platform ? <NzOutsourcingCard result={result} /> : null;
    case "record_nz_registration":
      return result.scheme ? <NzRegistrationCard result={result} /> : null;
    default:
      return null;
  }
}
