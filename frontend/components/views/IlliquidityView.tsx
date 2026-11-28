"use client";

import type { ReactNode } from "react";
import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { withRef } from "@/lib/refs";
import { IlliquidityHousehold, IlliquidityHouseholds } from "@/app/workspace/components/artifacts/IlliquidityCard";
import { ViewLink, useViewNav } from "./ViewNav";
import { AllClients, ViewHeader } from "./ViewHeader";

const ROUTE = "/studio/advice-file?tab=illiquid";

/** AIF commitments against the illiquidity budget, a tab of the advice file (India, B-447). Recording goes through the
 * conversation: in the pane a button hands it a sentence, so the write runs its tool behind a Confirm card. */
export function IlliquidityView({ household = null, tabs }: { household?: string | null; tabs?: ReactNode }) {
  const nav = useViewNav();
  const { data, loading, error, refetch } = useApi<any>(household ? `/api/illiquidity?household=${household}` : "/api/illiquidity", [household]);
  if (error) return <div className="view-container"><Card><ErrorState what="the AIF commitments" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data || (data.household_id ?? null) !== household) return <div className="view-container"><SkeletonList count={3} /></div>;

  if (!household) {
    return (
      <div className="view-container">
        <ViewHeader title="Illiquidity" />
        {tabs}
        {!data.applies ? <Empty>Not kept for this market.</Empty> : data.households.length === 0 ? <Empty>No AIF commitment or budget on file.</Empty> : (
          <Card className="mb-4 overflow-hidden p-0">
            <IlliquidityHouseholds view={data} link={(r) => (
              <ViewLink href={`${ROUTE}&household=${r.household_id}`} className="text-ink hover:underline">{r.household}</ViewLink>
            )} />
          </Card>
        )}
      </div>
    );
  }

  const ask = (words: string) => nav.say?.(withRef(`${words} for ${data.household}.`, "household", data.household_id));
  return (
    <div className="view-container">
      <ViewHeader title={`Illiquidity · ${data.household}`} actions={<>
        {!!nav.say && data.applies && data.can_record_budget && (
          <button className="btn-outline text-xs" data-testid="illiquidity-record-budget" onClick={() => ask("Record the illiquidity budget")}>Record budget</button>
        )}
        {!!nav.say && data.applies && data.can_record_statement && data.commitments?.length > 0 && (
          <button className="btn-outline text-xs" data-testid="illiquidity-record-statement" onClick={() => ask("Record a fund tax statement")}>Record tax statement</button>
        )}
        <AllClients href={ROUTE} />
      </>} />
      {tabs}
      {!data.applies ? <Empty>Not kept for this market.</Empty> : (
        <Card className="mb-4 overflow-hidden p-0"><IlliquidityHousehold view={data} /></Card>
      )}
    </div>
  );
}
