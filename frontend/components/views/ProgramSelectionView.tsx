"use client";

import type { ReactNode } from "react";
import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { withRef } from "@/lib/refs";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { PROGRAM_STATUS, ProgramFileChips, ProgramHouseholds, ProgramLadder } from "@/app/workspace/components/artifacts/ProgramSelectionCard";
import { ProgramCostTable } from "@/app/workspace/components/artifacts/ProgramCostsCard";
import { ViewLink, useViewNav } from "./ViewNav";
import { AllClients, ViewHeader } from "./ViewHeader";

const ROUTE = "/studio/advice-file?tab=programs";

/** The program-selection file, a tab of the advice file (India). Recording goes through the conversation: in the pane
 * the button hands it a sentence, so the write runs its tool behind a Confirm card. A client never sees it. */
export function ProgramSelectionView({ household = null, tabs }: { household?: string | null; tabs?: ReactNode }) {
  const nav = useViewNav();
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/program-selection?household=${household}` : "/api/program-selection", [household]);
  if (error) return <div className="view-container"><Card><ErrorState what="the program-selection file" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data || (data.household_id ?? null) !== household) return <div className="view-container"><SkeletonList count={3} /></div>;
  const canAsk = !!nav.say && !!data.can_record;

  if (!household) {
    return (
      <div className="view-container">
        <ViewHeader title="Program selection" />
        {tabs}
        {!data.applies ? <Empty>Not kept for this market.</Empty> : (
          <Card className="mb-4">
            <div className="mb-2 flex flex-wrap gap-1.5" data-testid="program-summary">
              <span className="chip text-ink">{data.counts.on_file} of {data.counts.households} on file</span>
              <span className={`chip ${data.counts.refresh_due ? "text-warn" : "text-ink-muted"}`}>{data.counts.refresh_due} to refresh</span>
              <span className="chip text-ink-muted">added, never edited</span>
              <span className="chip text-ink-muted">staff only</span>
            </div>
            <ProgramHouseholds view={data} link={(r) => (
              <ViewLink href={`${ROUTE}&household=${r.household_id}`} className="text-ink hover:underline">{r.household}</ViewLink>
            )} />
          </Card>
        )}
      </div>
    );
  }

  return (
    <div className="view-container">
      <ViewHeader title={`Program selection · ${data.household}`} actions={<>
        {canAsk && data.applies && (
          <button className="btn-outline text-xs" data-testid="program-record"
            onClick={() => nav.say?.(withRef(`${data.current ? "Refresh" : "Record"} the program selection for ${data.household}.`, "household", data.household_id))}>
            {data.current ? "Refresh selection" : "Record selection"}
          </button>
        )}
        <AllClients href={ROUTE} />
      </>} />
      {tabs}
      {!data.applies ? <Empty>Not kept for this market.</Empty> : (
        <>
          <Card className="mb-4">
            <div className="mb-3"><ProgramFileChips view={data} /></div>
            <ProgramLadder view={data} />
          </Card>
          <Costs household={household} kept={data.current?.cost_comparison} version={data.current?.version} />
          {data.history.length > 1 && (
            <Card className="mb-4">
              <div className="space-y-1.5" data-testid="program-history">
                {data.history.map((v: any) => (
                  <div key={v.id} className="flex flex-wrap gap-1.5">
                    <span className="chip text-ink">version {v.version} · {reviewDay(v.decided_on)}</span>
                    {(data.programs ?? []).filter((p: any) => v.standing[p.program] === "chosen" || v.standing[p.program] === "shortlisted").map((p: any) => (
                      <span key={p.program} className="chip text-ink-muted">{p.label}: {PROGRAM_STATUS[v.standing[p.program]].label.toLowerCase()}</span>
                    ))}
                    <span className="chip text-ink-muted">{v.recorded_by}</span>
                  </div>
                ))}
              </div>
            </Card>
          )}
        </>
      )}
    </div>
  );
}

/** The yearly cost by program (B-441), inside the selection file: as it reads today, and as the version in force kept it. */
function Costs({ household, kept, version }: { household: string; kept?: any; version?: number }) {
  const nav = useViewNav();
  const { data, loading, error, refetch } = useApi<any>(`/api/program-selection/costs?household=${household}`, [household]);
  return (
    <>
      <Card className="mb-4">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <div className="text-sm font-medium text-ink">Yearly cost by program</div>
          {!!nav.say && data?.household_id === household && (
            <div className="flex flex-wrap gap-1.5">
              <button className="btn-outline text-xs" data-testid="program-compare-costs"
                onClick={() => nav.say?.(withRef(`Compare the yearly cost of each program for ${data.household}.`, "household", household))}>
                Compare costs
              </button>
              {data.can_record && (
                <button className="btn-outline text-xs" data-testid="program-record-quote"
                  onClick={() => nav.say?.(withRef(`Record a program cost document for ${data.household}.`, "household", household))}>
                  Record cost document
                </button>
              )}
            </div>
          )}
        </div>
        {error ? <ErrorState what="the program costs" message={error} onRetry={refetch} />
          : loading || !data || data.household_id !== household ? <SkeletonList count={2} />
          : data.applies ? <ProgramCostTable view={data} /> : <Empty>Not kept for this market.</Empty>}
      </Card>
      {kept?.applies && (
        <Card className="mb-4">
          <details data-testid="program-costs-kept">
            <summary className="cursor-pointer text-sm font-medium text-ink">Kept with version {version} · {reviewDay(kept.as_of)}</summary>
            <div className="mt-2"><ProgramCostTable view={kept} /></div>
          </details>
        </Card>
      )}
    </>
  );
}
