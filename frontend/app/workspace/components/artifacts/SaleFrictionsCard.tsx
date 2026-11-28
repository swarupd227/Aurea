import { SaleFrictions } from "@/components/SaleFrictions";

/** What read_sale_frictions and set_load_hold show beside the answer (B-434): figures, tables and chips only. */
export function SaleFrictionsCard({ result }: { result: any }) {
  const hold = result.hold;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="sale-frictions-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{result.mandate_name ?? "Proposal"}, trading frictions</div>
        <div className="flex flex-wrap gap-1.5">
          {result.recorded && <span className="chip text-ok">recorded</span>}
          {result.source === "holdings" && result.applies && <span className="chip text-ink-muted">selling every holding</span>}
          {result.mandate_id && (hold
            ? <span className={`chip ${hold.on ? "text-warn" : "text-ink-muted"}`} title={`${hold.reason} · ${hold.by} · ${hold.set_on}`} data-testid="load-hold-setting">
                {hold.on ? "holds loaded units" : "loaded units not held"}
              </span>
            : <span className="chip text-ink-muted" data-testid="load-hold-setting">no loaded-units setting</span>)}
        </div>
      </div>
      <div className="px-3 py-2">
        {result.applies ? <SaleFrictions found={result} /> : <span className="chip text-ink-muted">Nothing to work out</span>}
      </div>
    </div>
  );
}
