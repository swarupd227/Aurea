"use client";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { AssetMixBody, AssetMixChips, type AssetMix } from "@/app/workspace/components/artifacts/AssetMixCard";

/** One household's asset mix on its net worth page (B-427). Read only: a class is recorded in the conversation, from a
 * document, behind its Confirm card. */
export function AssetMixSection({ householdId }: { householdId: string }) {
  const { data, loading, error, refetch } = useApi<AssetMix>(`/api/balance-sheet/households/${householdId}/asset-mix`, [householdId]);
  if (error) return <Card className="mb-4"><ErrorState what="the asset mix" message={error} onRetry={refetch} /></Card>;
  if (loading || !data) return <SkeletonList count={2} />;
  return (
    <Card className="mb-4 overflow-hidden p-0" data-testid="asset-mix-section">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="tile-label">Asset mix</div>
        <AssetMixChips mix={data} />
      </div>
      <AssetMixBody mix={data} />
    </Card>
  );
}
