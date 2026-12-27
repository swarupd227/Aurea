import type { ReactNode } from "react";
import { pct, titleCase, who } from "@/lib/format";
import { LicenceChips } from "./LicenceCard";
import { reviewDay } from "./ReviewsCard";

// Dates the firm reads in its own format; a stored instant is cut to its day first.
export const day = (v: string | null | undefined) => reviewDay(v ? String(v).slice(0, 10) : null);
// Chips that carry a firm's own words wrap whole and are never cut.
const WORDS = "chip max-w-full whitespace-normal text-left";

const SHOWN = 6;
const cls = (s: string | null | undefined) => titleCase((s ?? "").replace(/_/g, " "));

const ITEM_TONE: Record<string, [string, string]> = {
  on_file: ["On file", "text-ok"],
  not_on_file: ["Not on file", "text-warn"],
  not_met: ["Does not count", "text-crit"],
};

const BREAK_TONE: Record<string, [string, string]> = {
  open: ["Inside its working days", "text-warn"],
  report_due: ["Past its working days", "text-crit"],
  reported: ["Reported", "text-ink-muted"],
  cleared: ["Cleared in time", "text-ok"],
};

const QUARTER_TONE: Record<string, [string, string]> = {
  due: ["Report due", "text-warn"],
  overdue: ["Report overdue", "text-crit"],
  filed: ["Report on record", "text-ok"],
  not_asked: ["Not asked", "text-ink-muted"],
};

const REGISTER_TONE: Record<string, [string, string]> = {
  current: ["Current", "text-ok"],
  expired: ["Nomination expired", "text-crit"],
  not_yet: ["Not yet in effect", "text-warn"],
  not_on_register: ["Nothing recorded", "text-warn"],
};

/** The licences on file with what each track lets an agent do, and what is recorded about them. */
export function NzLicenceRows({ view }: { view: any }) {
  const licences: any[] = view.licences ?? [];
  return (
    <div className="divide-y divide-border-soft" data-testid="nz-licence-rows">
      {licences.length === 0 && (
        <div className="px-3 py-2"><span className="chip text-warn">No licence on file</span></div>
      )}
      {licences.map((l) => (
        <div key={l.key} className="space-y-1 px-3 py-2" data-testid="nz-licence-row">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-auto text-sm text-ink">{l.name}</span>
            <LicenceChips l={l} />
            <span className="chip text-ink-muted">{titleCase(String(l.max_tier).replace(/_/g, " "))} ceiling</span>
          </div>
          <div className="text-[11px] text-ink-faint">{l.citation}</div>
        </div>
      ))}
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
        {view.fap_class != null
          ? <span className="chip text-ink" title={view.class_source}>FAP class {view.fap_class} · FMA excerpt</span>
          : (view.held ?? []).includes("nz_fap") && <span className="chip text-warn">FAP class not on file</span>}
        {view.fsp_number && <span className="chip text-ink-muted">FSP <span className="font-mono tabular-nums">{view.fsp_number}</span></span>}
        {view.document && <span className={`${WORDS} text-ink-muted`}>{view.document}</span>}
        {view.recorded_by && <span className="chip text-ink-muted">{who(view.recorded_by)} · <span className="font-mono tabular-nums">{day(view.recorded_on)}</span></span>}
        {(view.flags ?? []).map((f: any) => f.key === "class_and_register" && (
          <span key={f.key} className={`${WORDS} text-warn`}>Class {f.class} with {f.nominated_representatives} nominated representative(s) on the register</span>
        ))}
      </div>
      {(view.notes ?? []).length > 0 && (
        <div className="flex flex-wrap gap-1.5 px-3 py-2">
          {view.notes.map((n: string) => <span key={n} className={`${WORDS} text-ink-muted`}>{n}</span>)}
        </div>
      )}
    </div>
  );
}

function Limits({ authority }: { authority: any }) {
  const limits = Object.entries(authority.limits ?? {}) as [string, any][];
  return (
    <div className="flex flex-wrap gap-1.5">
      <span className="chip text-ink">Authority v{authority.version} · <span className="font-mono tabular-nums">{day(authority.granted_on)}</span></span>
      {(authority.investment_types ?? []).map((t: string) => <span key={t} className="chip text-ink-muted">{cls(t)}</span>)}
      {limits.map(([c, l]) => (
        <span key={c} className="chip text-ink-muted">
          {cls(c)} <span className="font-mono tabular-nums">{l.min != null ? pct(l.min) : "0%"}–{l.max != null ? pct(l.max) : "100%"}</span>
        </span>
      ))}
      {authority.states_no_limits && <span className="chip text-warn">Document states no limits</span>}
      {authority.changeable_without_consent && <span className="chip text-warn">Changeable without written consent</span>}
    </div>
  );
}

/** One DIMS mandate: its five documents, and the authority's terms with the book against them. */
export function DimsMandate({ m }: { m: any }) {
  const findings: any[] = m.findings ?? [];
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="dims-file-row">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto text-sm text-ink">{m.household ? `${m.household} · ` : ""}{m.mandate}</span>
        {m.applies === false
          ? <span className="chip text-ink-muted">Not on the DIMS track</span>
          : <span className={`chip ${m.open ? "text-ok" : "text-warn"}`} data-testid="dims-file-state">{m.open ? "Open" : "Not open"}</span>}
      </div>
      {(m.items ?? []).length > 0 && (
        <table className="w-full text-[11px]">
          <thead>
            <tr className="text-left text-ink-faint">
              <th className="py-1 pr-2 font-normal">Document</th>
              <th className="py-1 pr-2 font-normal">State</th>
              <th className="py-1 pr-2 font-normal">Dated</th>
              <th className="py-1 font-normal">Recorded from</th>
            </tr>
          </thead>
          <tbody>
            {m.items.map((i: any) => {
              const [label, tone] = ITEM_TONE[i.state] ?? [i.state, "text-ink-muted"];
              return (
                <tr key={i.key} className="border-t border-border-soft" data-testid="dims-file-item">
                  <td className="py-1 pr-2 text-ink">{i.label}</td>
                  <td className="py-1 pr-2"><span className={`chip ${tone}`}>{label}</span>{i.late && <span className="chip ml-1 text-warn">Dated after the authority</span>}</td>
                  <td className="py-1 pr-2 font-mono tabular-nums text-ink-muted">{i.dated ? day(i.dated) : ""}</td>
                  <td className="py-1">
                    <div className="flex flex-wrap gap-1">
                      {[i.detail, i.document].filter(Boolean).map((t: string) => <span key={t} className={`${WORDS} text-ink-muted`}>{t}</span>)}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {m.authority && <Limits authority={m.authority} />}
      {m.authority && (
        <div className="flex flex-wrap gap-1.5">
          {m.assessed === false && <span className="chip text-ink-muted">Book not assessed</span>}
          {m.assessed && findings.length === 0 && <span className="chip text-ok">Inside the authority</span>}
          {findings.map((f) => (
            <span key={f.term} className="chip text-crit" data-testid="dims-file-finding">
              {cls(f.asset_class)} <span className="font-mono tabular-nums">{pct(f.weight)}</span>
              {f.kind === "type" ? " · type not allowed" : f.high != null && f.weight > f.high ? ` · over ${pct(f.high)}` : ` · under ${pct(f.low)}`}
            </span>
          ))}
          {m.price_source === "synthetic" && <span className="chip text-warn">Synthetic price</span>}
        </div>
      )}
    </div>
  );
}

export function DimsRows({ mandates }: { mandates: any[] }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="dims-file-rows">
      {mandates.map((m) => <DimsMandate key={m.mandate_id} m={m} />)}
    </div>
  );
}

export function LimitChips({ view }: { view: any }) {
  const c = view.counts ?? {};
  const q = view.quarter;
  const [label, tone] = q ? (QUARTER_TONE[q.state] ?? [q.state, "text-ink-muted"]) : ["", ""];
  return (
    <>
      {c.report_due > 0 && <span className="chip text-crit">{c.report_due} past working days</span>}
      {c.open > 0 && <span className="chip text-warn">{c.open} open</span>}
      {(view.unlogged ?? []).length > 0 && <span className="chip text-warn">{view.unlogged.length} not yet logged</span>}
      {!c.report_due && !c.open && !(view.unlogged ?? []).length && <span className="chip text-ink-muted">None open</span>}
      {q && (
        <span className={`chip ${tone}`} data-testid="limit-quarter">
          {label} · quarter to <span className="font-mono tabular-nums">{day(q.quarter_end)}</span>
          {q.state === "due" || q.state === "overdue" ? <> · by <span className="font-mono tabular-nums">{day(q.due_on)}</span></> : null}
        </span>
      )}
    </>
  );
}

export function LimitRows({ view, limit }: { view: any; limit?: number }) {
  const all: any[] = view.breaks ?? [];
  const order = ["report_due", "open", "reported", "cleared"];
  const sorted = [...all].sort((a, b) => order.indexOf(a.state) - order.indexOf(b.state));
  const rows = limit ? sorted.slice(0, limit) : sorted;
  return (
    <div data-testid="limit-break-rows">
      {rows.length > 0 && (
        <table className="w-full text-[11px]">
          <thead>
            <tr className="text-left text-ink-faint">
              <th className="px-3 py-1 font-normal">Mandate</th>
              <th className="py-1 font-normal">Limit</th>
              <th className="py-1 text-right font-normal">Now</th>
              <th className="py-1 pl-3 font-normal">First seen</th>
              <th className="py-1 font-normal">Correct by</th>
              <th className="px-3 py-1 font-normal">State</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((b) => {
              const [label, tone] = BREAK_TONE[b.state] ?? [b.state, "text-ink-muted"];
              return (
                <tr key={b.id} className="border-t border-border-soft" data-testid="limit-break-row">
                  <td className="px-3 py-1 text-ink">{b.mandate}</td>
                  <td className="py-1 text-ink-muted">{cls(b.asset_class)}{b.kind === "type" ? " · type" : ""}</td>
                  <td className="py-1 text-right font-mono tabular-nums text-ink">{pct(b.weight)}</td>
                  <td className="py-1 pl-3 font-mono tabular-nums text-ink-muted">{day(b.first_seen_on)}</td>
                  <td className="py-1 font-mono tabular-nums text-ink-muted">{day(b.correct_by)}</td>
                  <td className="px-3 py-1">
                    <span className={`chip ${tone}`}>{label}</span>
                    {b.report_reference && <span className="chip ml-1 text-ink-muted">{b.report_reference}</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {all.length > rows.length && <div className="px-3 py-1"><span className="chip text-ink-muted">+{all.length - rows.length} more</span></div>}
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        {(view.notes ?? []).map((n: string) => <span key={n} className={`${WORDS} text-ink-muted`}>{n}</span>)}
      </div>
    </div>
  );
}

export function RegisterChips({ counts }: { counts: any }) {
  return (
    <>
      <span className="chip text-ink-muted">{counts.financial_advisers} financial adviser(s)</span>
      <span className="chip text-ink-muted">{counts.nominated_representatives} nominated representative(s)</span>
      {counts.not_on_register > 0 && <span className="chip text-warn">{counts.not_on_register} with nothing recorded</span>}
      {counts.expired > 0 && <span className="chip text-crit">{counts.expired} expired</span>}
    </>
  );
}

export function RegisterRows({ people }: { people: any[] }) {
  return (
    <div className="divide-y divide-border-soft" data-testid="adviser-register-rows">
      {people.map((p) => {
        const [label, tone] = REGISTER_TONE[p.state] ?? [p.state, "text-ink-muted"];
        return (
          <div key={p.user_id} className="space-y-1 px-3 py-2" data-testid="adviser-register-row">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="mr-auto text-sm text-ink">{p.name}{p.title ? ` · ${p.title}` : ""}</span>
              {p.kind_label && <span className="chip text-ink">{p.kind_label}</span>}
              <span className={`chip ${tone}`}>{label}</span>
              {p.fsp_number && <span className="chip text-ink-muted">FSP <span className="font-mono tabular-nums">{p.fsp_number}</span></span>}
            </div>
            {p.kind === "nominated_representative" && (
              <div className="flex flex-wrap gap-1.5">
                {(p.scope_classes ?? []).map((c: string) => <span key={c} className="chip text-ink-muted">{cls(c)}</span>)}
                {(p.scope_classes ?? []).length === 0 && <span className="chip text-warn">No scope on record</span>}
                {p.effective_on && <span className="chip text-ink-muted">From <span className="font-mono tabular-nums">{day(p.effective_on)}</span></span>}
                {(p.expired_on || p.expires_on) && <span className="chip text-ink-muted">{p.expired_on ? "Expired" : "Expires"} <span className="font-mono tabular-nums">{day(p.expired_on ?? p.expires_on)}</span></span>}
              </div>
            )}
            {p.document && (
              <div className="flex flex-wrap gap-1.5">
                {[p.scope, p.interposed, p.document, who(p.recorded_by)].filter(Boolean).map((t: string) => <span key={t} className={`${WORDS} text-ink-muted`}>{t}</span>)}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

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

/** read_nz_licence, record_nz_licences: the licences on file and the counts behind them. */
export function NzLicenceCard({ result }: { result: any }) {
  if (!result.applies) return null;
  const dims: any[] = result.dims ?? [];
  const closed = dims.filter((d) => !d.open).length;
  return (
    <Shell title="Licences · New Zealand" testid="nz-licence-card" chips={<>
      {dims.length > 0 && <span className={`chip ${closed ? "text-warn" : "text-ok"}`}>{dims.length - closed} of {dims.length} DIMS mandates open</span>}
      {(result.awaiting_consent ?? []).length > 0 && <span className="chip text-warn">{result.awaiting_consent.length} waiting for a client</span>}
      {result.limits?.applies && <LimitChips view={result.limits} />}
    </>}>
      <NzLicenceRows view={result} />
    </Shell>
  );
}

/** read_dims_file, record_dims_custodian, record_investment_authority. */
export function DimsFileCard({ result }: { result: any }) {
  const mandates: any[] = result.mandates ?? [];
  if (!result.applies || mandates.length === 0) return null;
  const rows = mandates.slice(0, SHOWN);
  const closed = mandates.filter((d) => d.applies !== false && !d.open).length;
  return (
    <Shell title="DIMS file" testid="dims-file-card" chips={<>
      <span className="chip text-ink-muted">{mandates.length} mandate{mandates.length === 1 ? "" : "s"}</span>
      {closed > 0 && <span className="chip text-warn">{closed} not open</span>}
    </>}>
      <DimsRows mandates={rows} />
      {mandates.length > rows.length && <div className="px-3 pb-2"><span className="chip text-ink-muted">+{mandates.length - rows.length} more</span></div>}
    </Shell>
  );
}

/** read_limit_breaks, record_limit_report. */
export function LimitBreaksCard({ result }: { result: any }) {
  if (!result.applies) return null;
  return (
    <Shell title="Limit breaks" testid="limit-breaks-card" chips={<LimitChips view={result} />}>
      <LimitRows view={result} limit={SHOWN} />
    </Shell>
  );
}

/** read_adviser_register, record_adviser_registration. */
export function AdviserRegisterCard({ result }: { result: any }) {
  if (!result.applies) return null;
  const people: any[] = result.people ?? [];
  return (
    <Shell title="Adviser register" testid="adviser-register-card" chips={<RegisterChips counts={result.counts} />}>
      <RegisterRows people={people.slice(0, SHOWN + 2)} />
      {people.length > SHOWN + 2 && <div className="px-3 pb-2"><span className="chip text-ink-muted">+{people.length - SHOWN - 2} more</span></div>}
    </Shell>
  );
}
