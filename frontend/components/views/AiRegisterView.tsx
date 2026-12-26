"use client";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { AiAwaiting, AiChanges, AiMeasures, AiUses } from "@/app/workspace/components/artifacts/AiRegisterCard";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { ViewHeader } from "./ViewHeader";

/** The AI register: every AI use the code holds, beside what the firm recorded about it. Read only: a tier, an
 * evaluation and an acceptance are recorded through the conversation, behind a Confirm card. */
export function AiRegisterView() {
  const { data, loading, error, refetch } = useApi<any>("/api/admin/ai-governance/register", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the AI register" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={4} /></div>;
  const box = "overflow-hidden rounded-lg border border-border bg-surface";
  return (
    <div className="view-container" data-testid="ai-register-view">
      <ViewHeader title="AI register" meta={<>
        {data.prices && <span className="chip tabular-nums text-ink-muted" data-testid="ai-register-prices" title={data.prices.source}>list prices read {reviewDay(String(data.prices.as_of).slice(0, 10))}</span>}
        <span className="chip tabular-nums text-ink-muted">as of {reviewDay(String(data.as_of).slice(0, 10))}</span>
      </>} />
      <div className="flex flex-col gap-3">
        <div className={`${box} px-3 py-2`}><AiMeasures measures={data.measures} /></div>
        {data.awaiting_acceptance.length > 0 && <div className={box}><AiAwaiting rows={data.awaiting_acceptance} /></div>}
        <div className={box}><AiUses uses={data.uses} /></div>
        {data.changes?.length > 0 && <div className={box}><AiChanges rows={data.changes} /></div>}
      </div>
    </div>
  );
}
