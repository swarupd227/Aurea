"use client";

import { Card, ErrorState, SkeletonList } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { AnnuityTable, RatioTable, type AnnuityQuote, type InsurerRatio } from "@/app/workspace/components/artifacts/InsuranceFactsCard";

/** B-538: the annuity quotes and claim-settlement ratios on file, on the Protection page. A unit-linked policy's charge lines
 * and the 2021 line sit on its own row above, and a health policy's restoration, bonus and port on its chips. Read only: a
 * change is the conversation's tool behind its Confirm card. Shown for an Indian firm with something recorded. */
export function InsuranceFactsSection({ household = null }: { household?: string | null }) {
  const { data, loading, error, refetch } = useApi<any>("/api/insurance-facts");
  if (error) return <Card className="mb-4"><ErrorState what="insurance facts" message={error} onRetry={refetch} /></Card>;
  if (loading || !data) return <div className="mb-4"><SkeletonList count={1} /></div>;
  if (!data.applies) return null;
  const homes: any[] = household ? data.households.filter((h: any) => h.household_id === household) : data.households;
  const annuities: AnnuityQuote[] = homes.flatMap((h) => h.annuities ?? []);
  const ratios: InsurerRatio[] = data.ratios ?? [];
  if (!annuities.length && !ratios.length) return null;
  return (
    <section data-testid="insurance-facts-section">
      <h2 className="mb-2 text-sm font-medium text-ink">Annuity quotes and insurers' claim-settlement ratios</h2>
      <Card className="mb-4 overflow-hidden p-0">
        {annuities.length > 0 && <AnnuityTable rows={annuities} />}
        {ratios.length > 0 && (
          <div className={annuities.length ? "border-t border-border-soft" : ""}><RatioTable rows={ratios} /></div>
        )}
      </Card>
    </section>
  );
}
