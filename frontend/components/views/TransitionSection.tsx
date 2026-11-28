"use client";

import { useState } from "react";
import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { withRef } from "@/lib/refs";
import {
  TransitionBasis, TransitionExhibit, TransitionFirst, TransitionLeftOut, TransitionSchedule, TransitionTotals,
} from "@/app/workspace/components/artifacts/TransitionCard";
import { reviewDay } from "@/app/workspace/components/artifacts/ReviewsCard";
import { useViewNav } from "./ViewNav";

/** One household's transition glidepath on the Consolidation page (B-436): the adopted plan, and the draft as of today.
 * Adopting is Astra's tool behind its Confirm card; nothing here orders, approves or moves anything. */
export function TransitionSection({ household, name }: { household: string; name: string }) {
  const nav = useViewNav();
  const { data, loading, error, refetch } = useApi<any>(`/api/transition/households/${household}`, [household]);
  const [chosen, setChosen] = useState<"adopted" | "draft" | null>(null);
  if (error) return <Card className="mb-4"><ErrorState what="the transition plan" message={error} onRetry={refetch} /></Card>;
  if (loading || !data) return <SkeletonList count={2} />;
  if (!data.applies || !data.draft?.applies) return null;
  const adopted = data.adopted;
  const view = chosen ?? (adopted ? "adopted" : "draft");
  const plan = view === "adopted" && adopted ? adopted.plan : data.draft;
  const say = (sentence: string) => nav.say?.(withRef(sentence, "household", household));
  return (
    <section data-testid="transition-section">
      <Card className="mb-4 overflow-hidden p-0">
        <div className="space-y-1.5 border-b border-border-soft px-3 py-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-sm font-medium text-ink">Transition plan</div>
            <div className="flex flex-wrap items-center gap-1.5">
              {adopted && (
                <button type="button" className={`chip ${view === "adopted" ? "text-ok" : "text-ink-muted"}`} aria-pressed={view === "adopted"}
                  data-testid="transition-show-adopted" onClick={() => setChosen("adopted")}>adopted v{adopted.version} · {reviewDay(adopted.adopted_on)}</button>
              )}
              <button type="button" className={`chip ${view === "draft" ? "text-info" : "text-ink-muted"}`} aria-pressed={view === "draft"}
                data-testid="transition-show-draft" onClick={() => setChosen("draft")}>draft · {reviewDay(data.draft.as_of)}</button>
              {nav.say && (
                <button type="button" className="btn-outline text-xs" data-testid="transition-draft"
                  onClick={() => say(`Draft the transition plan for ${name}.`)}>Draft</button>
              )}
              {nav.say && data.can_adopt && view === "draft" && (data.draft.sales.length > 0 || data.draft.first.length > 0) && (
                <button type="button" className="btn-outline text-xs" data-testid="transition-adopt"
                  onClick={() => say(`Adopt the transition plan for ${name} as drafted today (draft code ${data.draft.fingerprint}). Ask me for the document and the reason.`)}>Adopt</button>
              )}
            </div>
          </div>
          <TransitionTotals plan={plan} />
          {view === "adopted" && adopted && (
            <div className="flex flex-wrap gap-1.5">
              <span className="chip text-ink-muted" title={adopted.reason}>{adopted.document}</span>
              <span className="chip text-ink-muted">{adopted.adopted_by}</span>
              {data.moved_since.map((m: any) => <span key={`${m.holding}-${m.what}`} className="chip text-warn" title={m.taxpayer}>{m.holding}: {m.what}</span>)}
            </div>
          )}
        </div>
        <div className="divide-y divide-border-soft">
          <TransitionFirst plan={plan} />
          <TransitionSchedule plan={plan} />
          <TransitionLeftOut plan={plan} />
          <TransitionExhibit plan={plan} />
          <TransitionBasis plan={plan} />
        </div>
      </Card>
    </section>
  );
}
