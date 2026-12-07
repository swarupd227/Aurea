"use client";

import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { CapacityChips } from "@/app/workspace/components/artifacts/AdvicePracticeCard";
import { ActionRow, EngagementRow, FindingCounts, FindingRow } from "@/app/workspace/components/artifacts/AuditFindingsCard";
import { useViewNav } from "./ViewNav";
import { ViewHeader } from "./ViewHeader";

const SOURCE_TEXT: Record<string, string> = { advice_audit: "advice sample", fee_review: "fee recalculation", regulator_action: "regulator", segregation: "segregation check" };

/** Audits and inspections, their findings with owner and due day, and what a regulator sent. In the pane each button is a
 * sentence handed to the conversation, so every write goes through its tool and Confirm card. */
export function AuditFindingsView() {
  const nav = useViewNav();
  const { data, loading, error, refetch } = useApi<any>("/api/audit-findings", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the audit and findings register" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={3} /></div>;
  if (!data.applies) return <div className="view-container"><ViewHeader title="Audits and findings" /><Empty>No Indian licence on file.</Empty></div>;
  const say = nav.say;
  const record = data.can_record ? say : null;
  return (
    <div className="view-container" data-testid="audit-findings">
      <ViewHeader title="Audits and findings" meta={<FindingCounts c={data.counts} />} />
      {record && (
        <div className="mb-3 flex flex-wrap gap-1.5">
          <button className="btn-outline text-xs" data-testid="audit-record" onClick={() => record("Record an audit or inspection.")}>Record an audit</button>
          <button className="btn-outline text-xs" data-testid="finding-record" onClick={() => record("Record an audit finding.")}>Record a finding</button>
          <button className="btn-outline text-xs" data-testid="action-record" onClick={() => record("Record a regulator's action.")}>Record a regulator action</button>
        </div>
      )}
      {data.client_line && <Card className="mb-4"><CapacityChips c={data.client_line} /></Card>}

      <div className="tile-label mb-2">Findings</div>
      {data.findings.length === 0 ? <Empty>None on file: not the same as none.</Empty> : (
        <Card className="mb-4 overflow-hidden p-0">
          <div className="divide-y divide-border-soft" data-testid="findings-rows">
            {data.findings.map((f: any) => (
              <FindingRow key={f.id} f={f} actions={say && f.state !== "closed" ? (
                <>
                  <button className="btn-outline text-xs" data-testid="finding-remediate" aria-label={`Record remediation of ${f.reference}`} onClick={() => say(`Record the remediation of ${f.reference}.`)}>Record remediation</button>
                  {f.can_close && <button className="btn-outline text-xs" data-testid="finding-close" aria-label={`Close ${f.reference}`} onClick={() => say(`Close finding ${f.reference}.`)}>Close</button>}
                </>
              ) : null} />
            ))}
          </div>
        </Card>
      )}

      {data.not_carried.length > 0 && (
        <>
          <div className="tile-label mb-2">Found elsewhere, not carried in</div>
          <Card className="mb-4 overflow-hidden p-0">
            <div className="divide-y divide-border-soft" data-testid="findings-not-carried">
              {data.not_carried.map((s: any) => (
                <div key={`${s.source_kind}-${s.source_id}`} className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="not-carried-row">
                  <span className="mr-auto text-sm text-ink" title={s.words}>{s.title}</span>
                  <span className="chip text-ink-muted" title={s.document}>{SOURCE_TEXT[s.source_kind] ?? s.source_kind}</span>
                  <span className="chip tabular-nums text-ink-muted">{s.found_on}</span>
                  {record && (
                    <button className="btn-outline text-xs" data-testid="finding-carry"
                      onClick={() => record(`Carry the ${SOURCE_TEXT[s.source_kind] ?? s.source_kind} finding "${s.title}" onto the findings register (source ${s.source_kind}, id ${s.source_id}).`)}>
                      Carry in
                    </button>
                  )}
                </div>
              ))}
            </div>
          </Card>
        </>
      )}

      <div className="tile-label mb-2">Audits and inspections</div>
      {data.audits.length === 0 ? <Empty>None recorded.</Empty> : (
        <Card className="mb-4 overflow-hidden p-0">
          <div className="divide-y divide-border-soft">{data.audits.map((a: any) => <EngagementRow key={a.id} a={a} />)}</div>
        </Card>
      )}

      <div className="tile-label mb-2">Regulator actions</div>
      {data.actions.length === 0 ? <Empty>None recorded.</Empty> : (
        <Card className="overflow-hidden p-0">
          <div className="divide-y divide-border-soft">{data.actions.map((a: any) => <ActionRow key={a.id} a={a} />)}</div>
        </Card>
      )}
    </div>
  );
}
