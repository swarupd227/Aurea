import { RestrictionCostChips } from "./RestrictionCostCard";
import { reviewDay } from "./ReviewsCard";

export type IpsStatus = "breach" | "excepted" | "within" | "not_assessed" | "no_ips";

export interface IpsFinding {
  term: string;
  kind: "allocation" | "position" | "restricted" | "cash" | "profile" | "sleeve" | "credit";
  label?: string;
  of?: "portfolio" | "equity" | "debt";
  side?: "over" | "under";
  certain?: boolean;
  asset_class?: string;
  symbol?: string;
  weight?: number;
  low?: number;
  high?: number;
  limit?: number;
  screen?: string;
  until?: string;
  reason?: string;
  accepted_by?: string;
}

/** A class's own band, sleeve limits and a credit floor: terms a version holds only where its document states them. */
export interface IpsConstruction {
  bands?: Record<string, { min: number; max: number }>;
  sleeve_limits?: Record<string, { min: number | null; max: number | null; of: "portfolio" | "equity" }>;
  credit_floor?: { rating: string; min_share: number } | null;
  /** Screens a purchase must be recorded compliant with, and what is bought where another may not be (B-442). */
  required_screens?: { screen: string; label?: string; provider: string | null }[];
  substitutions?: { for_symbol: string; buy_symbol: string }[];
}

/** One sleeve limit or the credit floor against the book: the range its share lies in on what is on file. */
export interface IpsLimit {
  term: string;
  label: string;
  of: "portfolio" | "equity" | "debt";
  min: number | null;
  max: number | null;
  low: number | null;
  high: number | null;
  status: "within" | "breach" | "not_assessed";
  unrecorded: string[];
}

export interface IpsTerms extends IpsConstruction {
  id: string;
  version: number;
  accepted_on: string;
  targets: Record<string, number>;
  drift_band: number;
  max_position: number | null;
  min_cash: number | null;
  restricted: string[];
  document: string;
  source: string;
}

export interface IpsMandate {
  mandate_id: string;
  mandate: string;
  model: string | null;
  household_id: string | null;
  household: string | null;
  status: IpsStatus;
  measured_against: "ips" | "model" | null;
  ips: IpsTerms | null;
  weights: Record<string, number>;
  targets: Record<string, number>;
  drift_band: number | null;
  price_source: string;
  findings: IpsFinding[];
  excepted: IpsFinding[];
  limits?: IpsLimit[];
  unassessed?: IpsLimit[];
  model_drift: { max_drift: number; band: number; outside: boolean } | null;
}

const STATUS: Record<IpsStatus, [string, string]> = {
  breach: ["breach", "text-crit"],
  excepted: ["exception", "text-warn"],
  within: ["within", "text-ok"],
  not_assessed: ["not assessed", "text-ink-muted"],
  no_ips: ["no IPS on file", "text-warn"],
};

export function IpsStatusChip({ status }: { status: IpsStatus }) {
  const [text, tone] = STATUS[status] ?? [status, "text-ink-muted"];
  return <span className={`chip ${tone}`} data-testid={`ips-status-${status}`}>{text}</span>;
}

export const share = (v: number | null | undefined, dp = 1) => (v == null ? "—" : `${(v * 100).toFixed(dp)}%`);
/** A term as it was recorded: nothing of what the document states is rounded away. */
const exact = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v * 10000) / 100}%`);

export function findingText(f: IpsFinding): string {
  if (f.kind === "allocation") return `${(f.asset_class ?? "").replace(/_/g, " ")} ${share(f.weight)} · ${exact(f.low)}-${exact(f.high)}`;
  if (f.kind === "position") return `${f.symbol} ${share(f.weight)} · limit ${share(f.limit, 0)}`;
  if (f.kind === "restricted") return `${f.symbol} ${share(f.weight)} · ${f.screen ? `non-compliant ${f.screen}` : "restricted"}`;
  if (f.kind === "cash") return `cash ${share(f.weight)} · floor ${share(f.limit, 0)}`;
  if (f.kind === "sleeve" || f.kind === "credit") {
    const least = f.certain ? "" : f.side === "over" ? "≥" : "≤";
    return `${f.label} ${least}${share(f.weight)}${f.of === "equity" ? " of equity" : ""} · ${f.side === "over" ? "max" : "min"} ${exact(f.limit)}`;
  }
  return "risk profile changed";
}

const SLEEVE_TEXT: Record<string, string> = {
  gold: "gold", large: "large cap", mid: "mid cap", small: "small cap", mid_and_small: "mid and small cap", international: "international equity",
};
const RATING_TEXT: Record<string, string> = { sovereign: "sovereign", aaa: "AAA", aa: "AA", a: "A" };
const bound = (low: number | null, high: number | null) =>
  low != null && high != null ? `${exact(low)}-${exact(high)}` : high != null ? `max ${exact(high)}` : `min ${exact(low)}`;

/** The construction terms of a version, one chip each. */
export function constructionTerms(t: IpsConstruction): string[] {
  return [
    ...Object.entries(t.bands ?? {}).map(([c, b]) => `${c.replace(/_/g, " ")} band ${bound(b.min, b.max)}`),
    ...Object.entries(t.sleeve_limits ?? {}).map(([s, l]) => `${SLEEVE_TEXT[s] ?? s} ${bound(l.min, l.max)}${l.of === "equity" ? " of equity" : ""}`),
    ...(t.credit_floor ? [`debt ${RATING_TEXT[t.credit_floor.rating] ?? t.credit_floor.rating} or better min ${exact(t.credit_floor.min_share)}`] : []),
    ...overlayTerms(t),
  ];
}

/** The screens a version requires and the substitutes it names, one chip each (B-442). */
export function overlayTerms(t: IpsConstruction): string[] {
  return [
    ...(t.required_screens ?? []).map((r) => `only ${r.label ?? r.screen} compliant${r.provider ? ` · ${r.provider}` : ""}`),
    ...(t.substitutions ?? []).map((s) => `${s.buy_symbol} for ${s.for_symbol}`),
  ];
}

const LIMIT_STATE: Record<IpsLimit["status"], [string, string]> = {
  within: ["within", "text-ok"], breach: ["outside", "text-crit"], not_assessed: ["not assessed", "text-ink-muted"],
};
const onFile = (l: IpsLimit) =>
  l.low == null ? "none held" : l.low === l.high ? share(l.low) : `${share(l.low)}-${share(l.high)}`;

function Limits({ limits }: { limits: IpsLimit[] }) {
  return (
    <table className="w-full border-t border-border-soft text-sm" data-testid="ips-limits">
      <thead>
        <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
          <th className="px-3 py-1.5 font-medium">Term</th>
          <th className="px-3 py-1.5 font-medium">Limit</th>
          <th className="px-3 py-1.5 font-medium">On file</th>
          <th className="px-3 py-1.5 text-right font-medium">State</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-border-soft">
        {limits.map((l) => (
          <tr key={l.term} data-testid="ips-limit">
            <td className="px-3 py-1.5 text-ink">
              {l.label}
              {l.unrecorded.length > 0 && <div className="font-mono text-[11px] text-ink-muted" title="not fully recorded">not recorded: {l.unrecorded.join(", ")}</div>}
            </td>
            <td className="px-3 py-1.5 font-mono text-xs text-ink-muted">{bound(l.min, l.max)}{l.of === "portfolio" ? "" : ` of ${l.of}`}</td>
            <td className="px-3 py-1.5 font-mono text-xs tabular-nums text-ink">{onFile(l)}</td>
            <td className="px-3 py-1.5 text-right"><span className={`chip ${LIMIT_STATE[l.status][1]}`}>{LIMIT_STATE[l.status][0]}</span></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function IpsFindings({ row }: { row: Pick<IpsMandate, "findings" | "excepted" | "unassessed"> }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {row.findings.map((f) => <span key={f.term} className="chip text-crit" data-testid="ips-finding">{findingText(f)}</span>)}
      {row.excepted.map((f) => (
        <span key={f.term} className="chip text-warn" title={`${f.reason ?? ""} · ${f.accepted_by ?? ""}`} data-testid="ips-excepted">
          {findingText(f)} · to {reviewDay(f.until)}
        </span>
      ))}
      {row.unassessed?.map((l) => (
        <span key={l.term} className="chip text-ink-muted" title={l.unrecorded.join(", ")} data-testid="ips-unassessed">{l.label} not assessed</span>
      ))}
    </div>
  );
}

export function measuredText(m: Pick<IpsMandate, "ips" | "model">): string {
  return m.ips ? `IPS v${m.ips.version}` : m.model ? `${m.model} model` : "—";
}

function Rows({ rows }: { rows: IpsMandate[] }) {
  return (
    <table className="w-full text-sm">
      <thead>
        <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
          <th className="px-3 py-1.5 font-medium">Mandate</th>
          <th className="px-3 py-1.5 font-medium">Measured against</th>
          <th className="px-3 py-1.5 font-medium">Outside</th>
          <th className="px-3 py-1.5 text-right font-medium">Status</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-border-soft">
        {rows.map((m) => (
          <tr key={m.mandate_id}>
            <td className="px-3 py-1.5">
              <div className="text-ink">{m.mandate}</div>
              <div className="text-xs text-ink-muted">{m.household ?? "—"}</div>
            </td>
            <td className="px-3 py-1.5 font-mono text-xs text-ink-muted">{measuredText(m)}</td>
            <td className="px-3 py-1.5">
              <IpsFindings row={m} />
              {m.model_drift?.outside && <span className="chip text-warn">model drift {share(m.model_drift.max_drift)}</span>}
            </td>
            <td className="px-3 py-1.5 text-right"><IpsStatusChip status={m.status} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const SHOWN = 8;

export function IpsCard({ result }: { result: any }) {
  if (Array.isArray(result?.mandates)) {
    const s = result.summary;
    const rows: IpsMandate[] = result.mandates;
    const shown = rows.slice(0, SHOWN);
    return (
      <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="ips-card">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
          <div className="text-sm font-medium text-ink">IPS monitoring{result.household ? ` · ${result.household}` : ""}</div>
          <div className="flex flex-wrap gap-1.5">
            <span className="chip text-crit">{s.breach} breach</span>
            <span className="chip text-warn">{s.excepted} exception</span>
            <span className="chip text-ok">{s.within} within</span>
            <span className="chip text-ink-muted">{s.no_ips} no IPS on file</span>
          </div>
        </div>
        <Rows rows={shown} />
        {rows.length > shown.length && (
          <div className="border-t border-border-soft px-3 py-2"><span className="chip text-ink-muted">+{rows.length - shown.length} more</span></div>
        )}
      </div>
    );
  }
  const m = result as IpsMandate;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="ips-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">IPS · {m.mandate}</div>
        <div className="flex flex-wrap gap-1.5">
          <span className="chip text-ink-muted">{measuredText(m)}</span>
          <IpsStatusChip status={m.status} />
        </div>
      </div>
      <Rows rows={[m]} />
      {m.limits && m.limits.length > 0 && <Limits limits={m.limits} />}
      {result.restriction_cost && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="ips-tracking">
          <RestrictionCostChips cost={result.restriction_cost} />
        </div>
      )}
      {m.ips && (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
          {Object.entries(m.ips.targets).map(([c, w]) => <span key={c} className="chip text-ink-muted">{c.replace(/_/g, " ")} {share(w, 0)}</span>)}
          <span className="chip text-ink-muted">band ±{share(m.ips.drift_band)}</span>
          {m.ips.max_position != null && <span className="chip text-ink-muted">largest holding {share(m.ips.max_position, 0)}</span>}
          {m.ips.min_cash != null && <span className="chip text-ink-muted">cash floor {share(m.ips.min_cash, 0)}</span>}
          {m.ips.restricted.map((r) => <span key={r} className="chip text-ink-muted">restricted {r}</span>)}
          {constructionTerms(m.ips).map((t) => <span key={t} className="chip text-ink-muted" data-testid="ips-construction-term">{t}</span>)}
          <span className="chip text-ink-muted" title={m.ips.document}>accepted {reviewDay(m.ips.accepted_on)}</span>
        </div>
      )}
    </div>
  );
}
