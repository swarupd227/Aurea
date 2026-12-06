"use client";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { KeptList } from "@/app/workspace/components/artifacts/UnbundlingCard";

/** B-539: the unbundling comparisons kept in the adviser's file, on the Protection page. Read only: laying one out and keeping one is
 * the conversation's tool behind its Confirm card. Shown for an Indian firm with one kept. */
export function UnbundlingSection({ household = null }: { household?: string | null }) {
  const { data, loading, error, refetch } = useApi<any>("/api/unbundling");
  if (error) return <Card className="mb-4"><ErrorState what="unbundling comparisons" message={error} onRetry={refetch} /></Card>;
  if (loading || !data) return <div className="mb-4"><SkeletonList count={1} /></div>;
  if (!data.applies) return null;
  const rows: any[] = (data.recorded ?? []).filter((r: any) => !household || r.household_id === household);
  if (!rows.length) return null;
  return (
    <section data-testid="unbundling-section">
      <h2 className="mb-2 text-sm font-medium text-ink">Policy against term plus fund, kept comparisons</h2>
      <Card className="mb-4 overflow-hidden p-0"><div className="px-3 py-2"><KeptList rows={rows} /></div></Card>
    </section>
  );
}
