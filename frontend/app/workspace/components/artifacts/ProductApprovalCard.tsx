/** A product's approval memo (B-536): nine parts, each recorded from a document or not assessed. Figures and chips only:
 * what a part says is on the chip's title and in the agent's message. The memo holds nothing back. */

import { who } from "@/lib/format";

interface Part {
  part: string;
  label: string;
  state: "recorded" | "not assessed";
  summary: string | null;
  document: string | null;
  counterparty: string | null;
  recorded_on: string | null;
  recorded_by: string | null;
  versions: number;
}

export function ProductApprovalCard({ result }: { result: any }) {
  const parts: Part[] = result.parts || [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="product-approval-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2" data-testid="product-approval-header">
        <div className="text-sm font-medium text-ink">{result.symbol} · approval memo</div>
        <div className="flex flex-wrap gap-1.5">
          <span className={`chip tabular-nums ${result.complete ? "text-ok" : "text-warn"}`} data-testid="product-approval-status">
            {result.status} · {result.recorded}/{result.total}
          </span>
          <span className="chip text-ink-muted" data-testid="product-approval-tier">{result.tier}</span>
          <span className={`chip ${result.conflict === "not assessed" ? "text-warn" : "text-ink-muted"}`} title="Read from the target market" data-testid="product-approval-conflict">conflict: {result.conflict}</span>
        </div>
      </div>
      <div className="divide-y divide-border-soft">
        {parts.map((p) => (
          <div key={p.part} className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5" data-testid={`product-approval-part-${p.part}`}>
            <span className="text-xs text-ink">{p.label}</span>
            <div className="flex flex-wrap gap-1.5">
              {p.state === "recorded" ? (
                <>
                  {p.counterparty && <span className="chip text-ink">{p.counterparty}</span>}
                  <span className="chip text-ok" title={p.summary ?? undefined}>recorded</span>
                  <span className="chip text-ink-muted" title={p.document ?? undefined}>{p.document ?? "no document"}</span>
                  <span className="chip text-ink-muted tabular-nums" title={p.recorded_by ? who(p.recorded_by) : undefined}>{p.recorded_on}{p.versions > 1 ? ` · v${p.versions}` : ""}</span>
                </>
              ) : (
                <span className="chip text-warn" data-testid="product-approval-not-assessed">not assessed</span>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
