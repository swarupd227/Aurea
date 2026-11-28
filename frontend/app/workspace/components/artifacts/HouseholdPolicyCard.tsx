"use client";

import { Fragment } from "react";
import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

// A household's allocation policy against actual (`read_household_policy`, B-430): the targets by class and what is held,
// a portfolio per goal and the liquidity base, each assigned account against its ceiling and IPS, each member's capacity
// beside the equity they said they prefer, and what is in no portfolio. Figures and chips only. For staff: no client
// reads it.

interface Row {
  key: string; label: string; target: number | null; amount: number; share: number | null; may_be_share: number | null;
  gap: number | null; gap_amount: number | null; status: "within" | "outside" | "not_assessed" | null;
}

export interface HouseholdPolicy {
  view: "household_policy";
  household_id: string;
  household: string;
  currency: string | null;
  current: { version: number; accepted_on: string; document: string; reason: string | null; recorded_by: string; targets: Record<string, number>; equity_counted: number; drift_band: number | null } | null;
  financial_total: number;
  classes: Row[];
  international: Row | null;
  aggregate: { value: number; targets: Record<string, number>; equity_counted: number } | null;
  portfolios: any[];
  accounts: any[];
  people: any[];
  unassigned: { key: string | null; label: string; owner: string; value: number }[];
  unassigned_total: number;
  missing: { key: string; label: string; portfolio: string }[];
  goals: { id: string; name: string; has_portfolio: boolean }[];
  assignable: any[];
  history: { version: number; accepted_on: string; document: string; reason: string | null; recorded_by: string }[];
  synthetic: boolean;
  changes: string;
  not_modelled: string[];
}

const CLASS: Record<string, string> = {
  equity: "Equity", international_equity: "International", debt: "Debt", gold: "Gold", reit_invit: "REIT and InvIT", cash: "Cash", alternatives: "Alternatives",
};
const STATUS: Record<string, { label: string; tone: string }> = {
  within: { label: "within", tone: "text-ok" }, outside: { label: "outside", tone: "text-warn" },
  not_assessed: { label: "not assessed", tone: "text-ink-muted" }, not_checked: { label: "not checked", tone: "text-ink-muted" },
};
const SHOWN = 8;

const pct = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);
const points = (v: number | null) => (v == null ? "—" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}`);
const targetsText = (t: Record<string, number>) => Object.keys(CLASS).filter((c) => t[c]).map((c) => `${CLASS[c]} ${+(t[c] * 100).toFixed(1)}%`).join(" · ");
const th = "px-3 py-1.5 font-medium";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";
const figure = "px-3 py-1.5 text-right font-mono tabular-nums";

function StatusChip({ status }: { status: string | null }) {
  if (!status) return null;
  const s = STATUS[status] ?? STATUS.not_assessed;
  return <span className={`chip ${s.tone}`}>{s.label}</span>;
}

function ClassRows({ rows, international, ccy, targeted, testid }: { rows: Row[]; international: Row | null; ccy?: string; targeted: boolean; testid: string }) {
  const line = (r: Row, sub = false) => (
    <tr data-testid="household-policy-row">
      <td className={`px-3 py-1.5 ${sub ? "pl-6 text-ink-muted" : r.key === "unclassified" ? "text-warn" : "text-ink"}`}>{r.label}</td>
      {targeted && <td className={`${figure} text-ink-muted`}>{pct(r.target)}</td>}
      <td className={`${figure} text-ink`}>
        {pct(r.share)}
        {r.may_be_share != null && <span className="ml-1 text-ink-muted">up to {pct(r.may_be_share)}</span>}
      </td>
      <td className={`${figure} text-ink-muted`}>{money(r.amount, ccy)}</td>
      {targeted && <td className={`${figure} text-ink-muted`}>{points(r.gap)}</td>}
      {targeted && <td className={`${figure} text-ink-muted`}>{r.gap_amount == null ? "—" : money(r.gap_amount, ccy)}</td>}
      {targeted && <td className="px-3 py-1.5"><StatusChip status={r.status} /></td>}
    </tr>
  );
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid={testid}>
        <thead>
          <tr className={head}>
            <th className={th}>Class</th>
            {targeted && <th className={`${th} text-right`}>Target</th>}
            <th className={`${th} text-right`}>Actual</th>
            <th className={`${th} text-right`}>Held</th>
            {targeted && <th className={`${th} text-right`}>Gap, points</th>}
            {targeted && <th className={`${th} text-right`}>To target</th>}
            {targeted && <th className={th}>Band</th>}
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((r) => (
            <Fragment key={r.key}>
              {line(r)}
              {r.key === "equity" && international && line(international, true)}
            </Fragment>
          ))}
          {international && !rows.some((r) => r.key === "equity") && line(international, true)}
        </tbody>
      </table>
    </div>
  );
}

export function HouseholdPolicyChips({ policy }: { policy: HouseholdPolicy }) {
  const ccy = policy.currency ?? undefined;
  const now = policy.current;
  return (
    <div className="flex flex-wrap gap-1.5">
      {now ? (
        <>
          <span className="chip tabular-nums text-ink" title={now.document}>v{now.version} · accepted {reviewDay(now.accepted_on)}</span>
          <span className="chip tabular-nums text-ink-muted">equity with international {pct(now.equity_counted)}</span>
          <span className="chip tabular-nums text-ink-muted">{now.drift_band != null ? `band ±${+(now.drift_band * 100).toFixed(1)}` : "no band stated"}</span>
        </>
      ) : <span className="chip text-warn">no policy on file</span>}
      <span className="chip tabular-nums text-ink-muted">financial {money(policy.financial_total, ccy)}</span>
      <span className="chip text-ink-muted">{policy.changes}</span>
      <span className="chip text-ink-muted">assigning is not transferring</span>
      {policy.synthetic && <span className="chip text-warn">synthetic price</span>}
      <span className="chip text-ink-muted" title={policy.not_modelled.join("\n")}>{policy.not_modelled.length} not modelled</span>
    </div>
  );
}

function Portfolio({ p, ccy, banded }: { p: any; ccy?: string; banded: boolean }) {
  const l = p.likelihood;
  const second = p.on_policy_targets;
  return (
    <div className="border-t border-border-soft" data-testid="household-policy-portfolio">
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
        <span className="mr-1 text-sm font-medium text-ink">{p.name}</span>
        {p.tier && <span className="chip text-ink-muted">{p.tier}</span>}
        {p.due && <span className="chip tabular-nums text-ink-muted">due {reviewDay(p.due)}</span>}
        <span className="chip tabular-nums text-ink-muted">assigned {money(p.value, ccy)}</span>
        {p.amount != null && <span className="chip tabular-nums text-ink-muted">{p.amount_basis === "policy" ? "stated" : "emergency fund target"} {money(p.amount, ccy)}</span>}
        {p.amount != null && p.value < p.amount && <span className="chip tabular-nums text-warn">short {money(p.amount - p.value, ccy)}</span>}
        {l && <span className={`chip tabular-nums ${l.on_track ? "text-ok" : "text-warn"}`} data-testid="household-policy-likelihood">likelihood {Math.round(l.success_probability * 100)}% · current holdings</span>}
        {second && <span className="chip tabular-nums text-ink-muted" data-testid="household-policy-on-targets">on policy targets {Math.round(second.success_probability * 100)}%</span>}
        {p.no_second_figure && <span className="chip text-ink-muted" title={p.no_second_figure}>no figure on policy targets · no share recorded</span>}
        {p.equity_too_near && <span className="chip text-crit">equity within 3 years</span>}
        {p.goal_missing && <span className="chip text-crit">goal no longer on file</span>}
      </div>
      {second && (
        <div className="flex flex-wrap items-center gap-1.5 px-3 pb-2" data-testid="household-policy-assumes">
          <span className="tile-label">On policy targets assumes</span>
          {second.assumes.map((a: string) => <span key={a} className="chip text-ink-muted">{a}</span>)}
          <span className="chip text-ink-muted">staff only · not the goal&rsquo;s likelihood</span>
        </div>
      )}
      <div className="flex flex-wrap gap-1.5 px-3 pb-2">
        <span className="chip tabular-nums text-ink">{targetsText(p.targets)}</span>
        {(p.glide ?? []).map((s: any) => <span key={s.from} className="chip tabular-nums text-ink-muted">from {reviewDay(s.from)}: {targetsText(s.targets)}</span>)}
      </div>
      {p.value > 0 && <ClassRows rows={p.rows} international={p.international} ccy={ccy} targeted={banded} testid="household-policy-portfolio-classes" />}
      {p.assigned.length > 0 && (
        <div className="divide-y divide-border-soft px-3 pb-1">
          {p.assigned.map((a: any) => (
            <div key={a.key} className="flex flex-wrap items-center gap-1.5 py-1 text-xs">
              <span className="mr-auto min-w-0 break-words text-ink">{a.label}{a.owner && <span className="ml-1.5 text-ink-muted">{a.owner}</span>}</span>
              {a.share < 1 && <span className="chip tabular-nums text-ink-muted">{+(a.share * 100).toFixed(1)}%</span>}
              {a.missing ? <span className="chip text-crit">no longer on file</span> : <span className="font-mono tabular-nums text-ink-muted">{money(a.value, ccy)}</span>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/** Actual against policy, the portfolios, the checks and who holds what: the card's body and the plan page's tab. */
export function HouseholdPolicyBody({ policy }: { policy: HouseholdPolicy }) {
  const ccy = policy.currency ?? undefined;
  const now = policy.current;
  const open = policy.unassigned.slice(0, SHOWN);
  const waiting = policy.goals.filter((g) => !g.has_portfolio);
  return (
    <>
      <ClassRows rows={policy.classes} international={policy.international} ccy={ccy} targeted={!!now} testid="household-policy-classes" />
      {policy.portfolios.map((p) => <Portfolio key={p.id} p={p} ccy={ccy} banded={!!now} />)}
      {policy.aggregate && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="household-policy-aggregate">
          <span className="tile-label">Portfolios together</span>
          <span className="chip tabular-nums text-ink">{targetsText(policy.aggregate.targets)}</span>
          <span className="chip tabular-nums text-ink-muted">equity with international {pct(policy.aggregate.equity_counted)}</span>
        </div>
      )}
      {policy.accounts.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-xs" data-testid="household-policy-accounts">
            <thead><tr className={head}><th className={th}>Account or holding</th><th className={`${th} text-right`}>Policy equity</th><th className={`${th} text-right`}>Ceiling</th><th className={th}>IPS</th><th className={th}>Status</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {policy.accounts.map((a) => (
                <tr key={a.key}>
                  <td className="px-3 py-1.5 text-ink">{a.label}<span className="ml-1.5 text-ink-muted">{a.owner}</span></td>
                  <td className={`${figure} ${a.over_ceiling ? "text-crit" : "text-ink"}`}>{pct(a.equity)}</td>
                  <td className={`${figure} text-ink-muted`}>{a.ceiling != null ? `${pct(a.ceiling)} ${a.capacity}` : "not on file"}</td>
                  <td className="px-3 py-1.5 text-ink-muted">{a.kind !== "account" ? "—" : a.ips_version ? `v${a.ips_version}` : "none on file"}</td>
                  <td className="px-3 py-1.5">
                    <div className="flex flex-wrap gap-1">
                      <StatusChip status={a.status} />
                      {a.ips_breaches.map((b: string) => <span key={b} className="chip text-warn">{b}</span>)}
                      {a.not_read.length > 0 && <span className="chip text-ink-muted" title={a.not_read.join("\n")}>{a.not_read.length} term(s) not read</span>}
                      {a.outside_from && <span className="chip tabular-nums text-warn">outside from {reviewDay(a.outside_from)}</span>}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {policy.people.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-xs" data-testid="household-policy-people">
            <thead><tr className={head}><th className={th}>Owner</th><th className={th}>Capacity</th><th className={`${th} text-right`}>Ceiling</th><th className={`${th} text-right`}>Prefers equity</th><th className={`${th} text-right`}>Assigned</th><th className={`${th} text-right`}>Policy equity</th><th className={`${th} text-right`}>Policy debt</th></tr></thead>
            <tbody className="divide-y divide-border-soft">
              {policy.people.map((p) => (
                <tr key={p.person}>
                  <td className="px-3 py-1.5 text-ink">{p.person}</td>
                  <td className="px-3 py-1.5 text-ink-muted">{p.capacity ?? "not on file"}</td>
                  <td className={`${figure} text-ink-muted`}>{pct(p.ceiling)}</td>
                  <td className={`${figure} text-ink-muted`}>{pct(p.preferred_equity)}</td>
                  <td className={`${figure} text-ink`}>{money(p.assigned, ccy)}</td>
                  <td className={`${figure} text-ink`}>{pct(p.equity)}</td>
                  <td className={`${figure} text-ink`}>{pct(p.debt)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {now && open.length > 0 && (
        <div className="border-t border-border-soft px-3 py-2" data-testid="household-policy-unassigned">
          <div className="mb-1 flex flex-wrap items-center gap-1.5">
            <span className="tile-label">In no portfolio</span>
            <span className="chip tabular-nums text-ink-muted">{money(policy.unassigned_total, ccy)}</span>
          </div>
          <div className="divide-y divide-border-soft">
            {open.map((u, i) => (
              <div key={`${u.key}:${i}`} className="flex flex-wrap items-center gap-1.5 py-1 text-xs">
                <span className="mr-auto min-w-0 break-words text-ink">{u.label}<span className="ml-1.5 text-ink-muted">{u.owner}</span></span>
                <span className="font-mono tabular-nums text-ink-muted">{money(u.value, ccy)}</span>
              </div>
            ))}
          </div>
          {policy.unassigned.length > open.length && <span className="chip text-ink-muted">+{policy.unassigned.length - open.length} more</span>}
        </div>
      )}
      {now && (waiting.length > 0 || policy.missing.length > 0) && (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
          {waiting.map((g) => <span key={g.id} className="chip text-ink-muted">{g.name}: no portfolio</span>)}
          {policy.missing.map((m) => <span key={m.key} className="chip text-warn">{m.portfolio}: {m.label} no longer on file</span>)}
        </div>
      )}
    </>
  );
}

export function HouseholdPolicyCard({ result }: { result: HouseholdPolicy }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="household-policy-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Allocation policy · {result.household}</div>
        <HouseholdPolicyChips policy={result} />
      </div>
      <HouseholdPolicyBody policy={result} />
    </div>
  );
}
