"use client";

import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { RehearsalRow, SupervisionChips, TrainingTable } from "@/app/workspace/components/artifacts/PmlaSupervisionCard";
import { useViewNav } from "./ViewNav";
import { ViewHeader } from "./ViewHeader";

/** AML training, the independent AML test and escalation rehearsals. In the pane each button is a sentence handed to the
 * conversation, so every write goes through its tool and Confirm card. */
export function PmlaSupervisionView() {
  const nav = useViewNav();
  const { data, loading, error, refetch } = useApi<any>("/api/pmla-supervision", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the AML supervision records" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={3} /></div>;
  if (!data.applies) return <div className="view-container"><ViewHeader title="AML supervision" /><Empty>Kept for an Indian firm.</Empty></div>;
  const record = data.can_record ? nav.say : null;
  const test = data.test;
  return (
    <div className="view-container" data-testid="pmla-supervision">
      <ViewHeader title="AML supervision" />
      {record && (
        <div className="mb-3 flex flex-wrap gap-1.5">
          <button className="btn-outline text-xs" data-testid="training-record" onClick={() => record("Record AML training.")}>Record training</button>
          <button className="btn-outline text-xs" data-testid="aml-test-record" onClick={() => record("Record an independent AML test (an audit of kind aml_test).")}>Record an AML test</button>
          <button className="btn-outline text-xs" data-testid="aml-test-plan" onClick={() => record("Record the day our next independent AML test is to open by.")}>Set next test day</button>
          <button className="btn-outline text-xs" data-testid="rehearsal-record" onClick={() => record("Record an escalation rehearsal.")}>Record a rehearsal</button>
        </div>
      )}
      <Card className="mb-4"><SupervisionChips s={data} /></Card>

      <div className="tile-label mb-2">Training register</div>
      <Card className="mb-4 overflow-hidden p-0"><TrainingTable people={data.people} /></Card>

      <div className="tile-label mb-2">Independent AML test: open findings</div>
      {!test || test.open.length === 0 ? <Empty>{test?.last ? "No open finding." : "No test on file."}</Empty> : (
        <Card className="mb-4 overflow-hidden p-0">
          <div className="divide-y divide-border-soft" data-testid="aml-test-findings">
            {test.open.map((f: any) => (
              <div key={f.reference} className="flex flex-wrap items-center gap-1.5 px-3 py-2">
                <span className="mr-auto text-sm text-ink">{f.reference} · {f.title}</span>
                <span className="chip text-ink-muted">{f.owner}</span>
                <span className={`chip tabular-nums ${f.overdue ? "text-crit" : "text-ink-muted"}`}>due {f.due_on}</span>
                <span className="chip text-ink-muted">{f.state.replace(/_/g, " ")}</span>
              </div>
            ))}
          </div>
        </Card>
      )}

      <div className="tile-label mb-2">Escalation rehearsals</div>
      {data.rehearsals.length === 0 ? <Empty>None recorded.</Empty> : (
        <Card className="overflow-hidden p-0">
          <div className="divide-y divide-border-soft">{data.rehearsals.map((r: any) => <RehearsalRow key={r.id} r={r} />)}</div>
        </Card>
      )}
    </div>
  );
}
