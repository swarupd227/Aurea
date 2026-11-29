"use client";

import { useEffect, useState } from "react";
import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { ModelCard } from "@/app/workspace/components/artifacts/ModelCard";
import { ModelCampaignCard } from "@/app/workspace/components/artifacts/ModelCampaignCard";
import { ViewLink } from "./ViewNav";
import { ViewHeader } from "./ViewHeader";

/** One model: its versions, reviews and monitoring figures (B-431). */
function ModelFocus({ id }: { id: string }) {
  const { data, loading, error, refetch } = useApi<any>(`/api/model-governance/${encodeURIComponent(id)}`, [id]);
  if (error) return <Card className="mb-4"><ErrorState what="the model" message={error} onRetry={refetch} /></Card>;
  if (loading || !data) return <div className="mb-4"><SkeletonList count={2} /></div>;
  return <div className="mb-4" data-testid="model-focus"><ModelCard result={data} /></div>;
}

/** One campaign: each client and where they stand (B-437). */
function CampaignFocus({ id }: { id: string }) {
  const { data, loading, error, refetch } = useApi<any>(`/api/model-campaigns/${encodeURIComponent(id)}`, [id]);
  if (error) return <Card className="mb-4"><ErrorState what="the campaign" message={error} onRetry={refetch} /></Card>;
  if (loading || !data) return <div className="mb-4"><SkeletonList count={2} /></div>;
  return <div className="mb-4" data-testid="model-campaign-focus"><ModelCampaignCard result={data} /></div>;
}

/** What a campaign for one model would do today, before it is opened (B-480). Reading it writes nothing. */
function ImpactFocus({ model, minimum }: { model: string; minimum: string | null }) {
  const path = `/api/model-campaigns/impact?model=${encodeURIComponent(model)}${minimum ? `&minimum_trade=${encodeURIComponent(minimum)}` : ""}`;
  const { data, loading, error, refetch } = useApi<any>(path, [path]);
  if (error) return <Card className="mb-4"><ErrorState what="the preview" message={error} onRetry={refetch} /></Card>;
  if (loading || !data) return <div className="mb-4"><SkeletonList count={2} /></div>;
  return <div className="mb-4" data-testid="campaign-impact-focus"><ModelCampaignCard result={data} /></div>;
}

/** The model-change campaigns. One is opened and closed in the conversation, behind its Confirm card. */
function Campaigns({ campaign, preview, minimum }: { campaign: string | null; preview: string | null; minimum: string | null }) {
  const { data, loading, error, refetch } = useApi<any>("/api/model-campaigns");
  const [selected, setSelected] = useState<string | null>(campaign);
  useEffect(() => setSelected(campaign), [campaign]);
  const [previewed, setPreviewed] = useState<string | null>(preview);
  useEffect(() => setPreviewed(preview), [preview]);
  return (
    <>
      {previewed && <ImpactFocus model={previewed} minimum={previewed === preview ? minimum : null} />}
      {selected && <CampaignFocus id={selected} />}
      {error ? (
        <Card><ErrorState what="the campaigns" message={error} onRetry={refetch} /></Card>
      ) : loading || !data ? (
        <SkeletonList count={3} />
      ) : (
        <ModelCampaignCard result={data} onSelect={setSelected} onPreview={setPreviewed} />
      )}
    </>
  );
}

/** The models as products, with coverage. */
function Products({ model }: { model: string | null }) {
  const { data, loading, error, refetch } = useApi<any>("/api/model-governance");
  const [selected, setSelected] = useState<string | null>(model);
  useEffect(() => setSelected(model), [model]);
  return (
    <>
      {selected && <ModelFocus id={selected} />}
      {error ? (
        <Card><ErrorState what="the models" message={error} onRetry={refetch} /></Card>
      ) : loading || !data ? (
        <SkeletonList count={3} />
      ) : (
        <ModelCard result={data} onSelect={setSelected} />
      )}
    </>
  );
}

/** The firm's model portfolios as products, and the campaigns that put a new version to their followers. A version, a
 * decision, a review, a retirement and a campaign's opening and close are made in the conversation, behind its
 * Confirm card. */
export function ModelsView({ model = null, tab = null, campaign = null, preview = null, minimum = null }: { model?: string | null; tab?: string | null; campaign?: string | null; preview?: string | null; minimum?: string | null }) {
  const campaigns = tab === "campaigns";
  const tabClass = (on: boolean) => `whitespace-nowrap rounded-md px-2.5 py-1 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${
    on ? "bg-border-soft font-medium text-ink" : "text-ink-muted hover:bg-border-soft hover:text-ink"}`;
  return (
    <div className="view-container" data-testid="models-view">
      <ViewHeader title="Models" />
      <div className="mb-4 flex flex-wrap gap-1" data-testid="models-tabs">
        <ViewLink href="/studio/models" className={tabClass(!campaigns)} aria-current={campaigns ? undefined : "page"} data-testid="models-tab-models">Models</ViewLink>
        <ViewLink href="/studio/models?tab=campaigns" className={tabClass(campaigns)} aria-current={campaigns ? "page" : undefined} data-testid="models-tab-campaigns">Campaigns</ViewLink>
      </div>
      {campaigns ? <Campaigns campaign={campaign} preview={preview} minimum={minimum} /> : <Products model={model} />}
    </div>
  );
}
