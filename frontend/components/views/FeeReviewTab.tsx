"use client";
import { who } from "@/lib/format";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { FeeFileCard, type FeeFilePayload } from "@/app/workspace/components/artifacts/FeeFileCard";
import { FeeReviewTables, type FeeReviewPayload } from "@/app/workspace/components/artifacts/FeeReviewCard";
import { useApi } from "@/lib/hooks";

type Say = ((text: string) => void) | null | undefined;

/** The Billing page's yearly review: the latest fee recalculation and, when one is asked for, a bill's file (B-511). Running,
 * dispositioning and recording are the conversation's, behind its Confirm card. */
export function FeeReviewTab({ file, say }: { file: string | null; say?: Say }) {
  const { data, loading, error, refetch } = useApi<FeeReviewPayload>("/api/billing/fee-review");
  const { data: bill } = useApi<FeeFilePayload>(file ? `/api/billing/invoices/${file}/fee-file` : null, [file]);

  if (loading) return <SkeletonList count={4} />;
  if (error || !data) return <ErrorState what="the fee review" message={error ?? "No data"} onRetry={refetch} />;
  return (
    <div className="space-y-5" data-testid="billing-fee-review">
      {bill && <FeeFileCard result={bill} />}
      <Card>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="font-semibold text-ink">Fee recalculation · {data.year}</div>
          <div className="flex flex-wrap items-center gap-1.5">
            {data.review ? <span className="chip text-ink-muted">as of {data.review.as_of} · {who(data.review.run_by)}</span>
              : <span className="chip text-warn">{data.applies ? "not run" : "not built for this firm"}</span>}
            {say && data.applies && (
              <button className="btn-primary" data-testid="fee-review-run" onClick={() => say("Recalculate this financial year's fees.")}>
                Recalculate
              </button>
            )}
          </div>
        </div>
        {data.applies && <FeeReviewTables data={data} say={say} />}
      </Card>
    </div>
  );
}
