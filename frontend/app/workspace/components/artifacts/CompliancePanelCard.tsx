// The conflicts inventory and obligations grid (B-559): figures, tables and chips, shared by the
// read_compliance_program card and the Regulatory page, which adds its record buttons as `action`.
import type { ReactNode } from "react";
import { who } from "@/lib/format";

export interface ConflictRow {
  id: string;
  conflict_key: string;
  title: string;
  status: string;
  owner: string | null;
  fact: string | null;
  last_reviewed_at: string | null;
  review_document: string | null;
  days_overdue: number;
}

export interface ObligationRow {
  id: string;
  rule_key: string;
  obligation: string;
  designated_role: string;
  frequency: string;
  is_active: boolean;
  module: string | null;
  artefact: { on: string; said: string } | null;
  evidence: { on: string; document: string; by: string } | null;
  undocumented_stamp: string | null;
  state: "current" | "overdue" | "none" | "restricted";
  stale: boolean;
}

export interface ProgramSummary {
  conflicts: { state: string; active: number; retired: number; overdue_review: unknown[] };
  evidence_coverage: {
    state: string; coverage_pct: number | null; total_rules: number; inactive_rules: number;
    manual_attestation: number; nothing_on_file: number; stale_evidence: unknown[];
  };
}

const STATE: Record<ObligationRow["state"], [string, string]> = {
  current: ["On file", "bg-ok-bg text-ok"],
  overdue: ["Overdue", "bg-crit-bg text-crit"],
  none: ["Nothing on file", "bg-warn-bg text-warn"],
  restricted: ["Compliance only", "bg-border-soft text-ink-muted"],
};

function Chip({ tone, children }: { tone: string; children: ReactNode }) {
  return <span className={`inline-flex whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] ${tone}`}>{children}</span>;
}

export function coverageText(s: ProgramSummary) {
  const e = s.evidence_coverage;
  return e.coverage_pct === null ? "Not assessed" : `${e.coverage_pct}%`;
}

export function ConflictsTable({ rows, action }: { rows: ConflictRow[]; action?: (row: ConflictRow) => ReactNode }) {
  const live = rows.filter((c) => c.status === "active");
  if (!live.length) return <div className="px-3 py-2" data-testid="conflicts-empty"><Chip tone="bg-warn-bg text-warn">Conflicts not assessed</Chip></div>;
  return (
    <table className="w-full text-sm" data-testid="conflicts-table">
      <thead>
        <tr className="text-left text-[11px] text-ink-faint">
          <th className="px-3 py-1.5 font-normal">Conflict</th>
          <th className="px-3 py-1.5 font-normal">On file</th>
          <th className="px-3 py-1.5 font-normal">Last review</th>
          {action && <th />}
        </tr>
      </thead>
      <tbody className="divide-y divide-border-soft">
        {live.map((c) => (
          <tr key={c.conflict_key} className="align-top">
            <td className="px-3 py-1.5 text-ink">
              {c.title}
              {c.owner && <div className="text-[11px] text-ink-faint">{c.owner}</div>}
            </td>
            <td className="px-3 py-1.5 text-xs text-ink-muted">{c.fact ?? ""}</td>
            <td className="px-3 py-1.5 text-xs text-ink-muted">
              <span className="font-mono tabular-nums">{c.last_reviewed_at ? c.last_reviewed_at.slice(0, 10) : "Never"}</span>
              {c.days_overdue > 0 && <span className="ml-1.5"><Chip tone="bg-warn-bg text-warn">{c.days_overdue}d overdue</Chip></span>}
              {c.review_document && <div className="text-[11px] text-ink-faint">{c.review_document}</div>}
            </td>
            {action && <td className="px-3 py-1.5 text-right">{action(c)}</td>}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function ObligationsTable({ rows, action }: { rows: ObligationRow[]; action?: (row: ObligationRow) => ReactNode }) {
  const live = rows.filter((r) => r.is_active);
  if (!live.length) return <div className="px-3 py-2" data-testid="obligations-empty"><Chip tone="bg-warn-bg text-warn">Obligations not assessed</Chip></div>;
  return (
    <table className="w-full text-sm" data-testid="obligations-table">
      <thead>
        <tr className="text-left text-[11px] text-ink-faint">
          <th className="px-3 py-1.5 font-normal">Obligation</th>
          <th className="px-3 py-1.5 font-normal">Evidence from</th>
          <th className="px-3 py-1.5 font-normal">Latest</th>
          <th className="px-3 py-1.5 font-normal">State</th>
          {action && <th />}
        </tr>
      </thead>
      <tbody className="divide-y divide-border-soft">
        {live.map((r) => (
          <tr key={r.rule_key} className="align-top">
            <td className="px-3 py-1.5 text-ink">
              {r.obligation}
              <div className="text-[11px] text-ink-faint">{r.designated_role} · {r.frequency.replace(/_/g, " ")}</div>
            </td>
            <td className="px-3 py-1.5 text-xs text-ink-muted">{r.module ?? "A person"}</td>
            <td className="px-3 py-1.5 text-xs text-ink-muted">
              {r.artefact && <div><span className="font-mono tabular-nums">{r.artefact.on}</span> {r.artefact.said}</div>}
              {r.evidence && <div><span className="font-mono tabular-nums">{r.evidence.on}</span> {r.evidence.document} · {who(r.evidence.by)}</div>}
              {r.undocumented_stamp && <div className="text-warn"><span className="font-mono tabular-nums">{r.undocumented_stamp}</span> no document, not counted</div>}
            </td>
            <td className="px-3 py-1.5"><Chip tone={STATE[r.state][1]}>{STATE[r.state][0]}</Chip></td>
            {action && <td className="px-3 py-1.5 text-right">{action(r)}</td>}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function CompliancePanelCard({ result }: { result: { conflicts: ConflictRow[]; wsp_rules: ObligationRow[]; summary: ProgramSummary } }) {
  const { summary } = result;
  return (
    <div className="overflow-x-auto rounded-lg border border-border bg-surface" data-testid="compliance-program-card">
      <div className="flex items-center justify-between border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Compliance program</div>
        <div className="flex flex-wrap items-center gap-1.5 text-xs tabular-nums text-ink-muted">
          <span className={summary.evidence_coverage.coverage_pct === null ? "text-warn" : undefined}>Rows a module evidences {coverageText(summary)}</span>
          {summary.evidence_coverage.nothing_on_file > 0 && <Chip tone="bg-warn-bg text-warn">{summary.evidence_coverage.nothing_on_file} with nothing on file</Chip>}
        </div>
      </div>
      <ObligationsTable rows={result.wsp_rules} />
      <div className="border-t border-border-soft">
        <ConflictsTable rows={result.conflicts} />
      </div>
    </div>
  );
}
