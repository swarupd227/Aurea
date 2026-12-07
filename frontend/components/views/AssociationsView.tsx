"use client";

import { Card, Empty, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { AssociationFigures, AssociationRow } from "@/app/workspace/components/artifacts/AssociationsCard";
import { ViewHeader } from "./ViewHeader";

/** The arrangements compliance recorded with referrers, content creators, product makers and platforms. */
export function AssociationsView() {
  const { data, loading, error, refetch } = useApi<any>("/api/associations", []);
  if (error) return <div className="view-container"><Card><ErrorState what="the association register" message={error} onRetry={refetch} /></Card></div>;
  if (loading || !data) return <div className="view-container"><SkeletonList count={3} /></div>;
  if (!data.applies) return <div className="view-container"><Empty>Kept for a firm holding an Indian licence.</Empty></div>;
  return (
    <div className="view-container">
      <ViewHeader title="Associations and referrals" meta={<>
        <span className="chip text-ink-muted">{data.associations.length} on the register</span>
        <span className="chip text-ink-muted">permitted forms not read by counsel</span>
      </>} />
      <Card className="mb-4 overflow-hidden p-0"><AssociationFigures result={data} /></Card>
      {data.associations.length === 0 ? <Empty>Nothing on file: not the same as no arrangement.</Empty> : (
        <Card className="overflow-hidden p-0">
          <div className="divide-y divide-border-soft" data-testid="association-rows">
            {data.associations.map((a: any) => <AssociationRow key={a.id} a={a} />)}
          </div>
        </Card>
      )}
    </div>
  );
}
