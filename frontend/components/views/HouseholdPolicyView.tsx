"use client";

import type { ReactNode } from "react";
import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { withRef } from "@/lib/refs";
import { HouseholdPolicyBody, HouseholdPolicyChips, type HouseholdPolicy } from "@/app/workspace/components/artifacts/HouseholdPolicyCard";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { useViewNav } from "./ViewNav";
import { AllClients, ViewHeader } from "./ViewHeader";

/** One client's allocation policy against actual, a tab of their financial plan (B-430). Recording goes through the
 * conversation: in the pane the button hands it a sentence, so the write runs its tool behind a Confirm card. A client
 * never sees it. */
export function HouseholdPolicyView({ household, tabs }: { household: string; tabs?: ReactNode }) {
  const nav = useViewNav();
  const { data, loading, error, refetch } = useApi<HouseholdPolicy & { can_record: boolean }>(`/api/household-policy?household=${household}`, [household]);
  if (error) return <div className="view-container"><Card><ErrorState what="the allocation policy" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data || data.household_id !== household) return <div className="view-container"><SkeletonList count={3} /></div>;
  const canAsk = !!nav.say && !!data.can_record;

  return (
    <div className="view-container" data-testid="household-policy-view">
      <ViewHeader title={`Allocation policy · ${data.household}`} actions={<>
        {canAsk && (
          <button className="btn-outline text-xs" data-testid="household-policy-record"
            onClick={() => nav.say?.(withRef(`${data.current ? "Revise" : "Record"} the allocation policy for ${data.household}.`, "household", data.household_id))}>
            {data.current ? "Revise policy" : "Record policy"}
          </button>
        )}
        <AllClients href="/studio/plan" />
      </>} />
      {tabs}
      <Card className="mb-4 overflow-hidden p-0">
        <div className="border-b border-border-soft px-3 py-2"><HouseholdPolicyChips policy={data} /></div>
        <HouseholdPolicyBody policy={data} />
      </Card>
      {data.history.length > 0 && (
        <Card className="mb-4">
          <div className="space-y-1.5" data-testid="household-policy-history">
            {data.history.map((v) => (
              <div key={v.version} className="flex flex-wrap gap-1.5">
                <span className="chip tabular-nums text-ink">version {v.version} · accepted {reviewDay(v.accepted_on)}</span>
                <span className="chip text-ink-muted" title={v.reason ?? undefined}>{v.document}</span>
                <span className="chip text-ink-muted">{v.recorded_by}</span>
              </div>
            ))}
          </div>
        </Card>
      )}
    </div>
  );
}
