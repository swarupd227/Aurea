"use client";

import { useEffect, useState } from "react";
import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { ModelCard } from "@/app/workspace/components/artifacts/ModelCard";
import { ViewHeader } from "./ViewHeader";

/** One model: its versions, reviews and monitoring figures (B-431). */
function ModelFocus({ id }: { id: string }) {
  const { data, loading, error, refetch } = useApi<any>(`/api/model-governance/${encodeURIComponent(id)}`, [id]);
  if (error) return <Card className="mb-4"><ErrorState what="the model" message={error} onRetry={refetch} /></Card>;
  if (loading || !data) return <div className="mb-4"><SkeletonList count={2} /></div>;
  return <div className="mb-4" data-testid="model-focus"><ModelCard result={data} /></div>;
}

/** The firm's model portfolios as products, and the share of managed assets inside approved versions. A version, a
 * decision, a review and a retirement are made in the conversation, behind its Confirm card. */
export function ModelsView({ model }: { model?: string | null }) {
  const { data, loading, error, refetch } = useApi<any>("/api/model-governance");
  const [selected, setSelected] = useState<string | null>(model ?? null);
  useEffect(() => setSelected(model ?? null), [model]);

  return (
    <div className="view-container" data-testid="models-view">
      <ViewHeader title="Models" />
      {selected && <ModelFocus id={selected} />}
      {error ? (
        <Card><ErrorState what="the models" message={error} onRetry={refetch} /></Card>
      ) : loading || !data ? (
        <SkeletonList count={3} />
      ) : (
        <ModelCard result={data} onSelect={setSelected} />
      )}
    </div>
  );
}
