/** A product's file (B-551): the five lenses with what the memo recorded and the readings under each, the tier, the target
 * market, the shelf decision and the alternatives not taken. Figures and chips only: what a document says is on a chip's title
 * and in the agent's message. Nothing recorded reads not assessed. The file holds nothing back. */

import { who } from "@/lib/format";

interface Reading {
  key: string;
  label: string;
  state: "recorded" | "not assessed";
  value: string | null;
  source: string | null;
  as_of: string | null;
}

interface Lens {
  lens: string;
  label: string;
  state: "recorded" | "not assessed";
  summary: string | null;
  document: string | null;
  recorded_on: string | null;
  recorded_by: string | null;
  versions: number;
  readings: Reading[];
  readings_recorded: number;
}

interface Alternative {
  source: string;
  household: string | null;
  option: string | null;
  program: string | null;
  status: string;
  why: string | null;
  decided_on: string;
}

export function ProductFileCard({ result }: { result: any }) {
  const lenses: Lens[] = result.lenses || [];
  const alts: Alternative[] = result.alternatives?.lines || [];
  const tier = result.tier || {};
  const shelf = result.shelf || {};
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="product-file-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2" data-testid="product-file-header">
        <div className="text-sm font-medium text-ink">{result.symbol} · product file</div>
        <div className="flex flex-wrap gap-1.5">
          <span className="chip text-ink-muted" data-testid="product-file-shelf">{String(shelf.status || "not reviewed").replace(/_/g, " ")}</span>
          <span className={`chip ${tier.tier == null ? "text-warn" : tier.needs_signoff && !tier.signed ? "text-warn" : "text-ink-muted"}`}
            title={tier.signed_by ? `Signed off by ${who(tier.signed_by)} on ${tier.signed_on}` : undefined} data-testid="product-file-tier">
            {tier.label}{tier.needs_signoff ? (tier.signed ? " · signed off" : " · awaits sign-off") : ""}
          </span>
          <span className={`chip ${result.offerable ? "text-ok" : "text-warn"}`} title={result.why_not ?? undefined} data-testid="product-file-offerable">
            {result.offerable ? "offerable" : "not offerable"}
          </span>
          {!result.offerable && result.why_not && <span className="chip max-w-[24rem] truncate text-warn" title={result.why_not} data-testid="product-file-why-not">{result.why_not}</span>}
          <span className="chip tabular-nums text-ink-muted" data-testid="product-file-memo">memo {result.memo?.recorded}/{result.memo?.total}</span>
        </div>
      </div>
      <div className="divide-y divide-border-soft">
        {lenses.map((l) => (
          <div key={l.lens} className="px-3 py-1.5" data-testid={`product-file-lens-${l.lens}`}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs text-ink">{l.label}</span>
              {l.state === "recorded" ? (
                <span className="chip text-ok" title={l.summary ?? undefined}>
                  recorded · {l.document ?? "no document"} · {l.recorded_on}{l.versions > 1 ? ` · v${l.versions}` : ""}
                  {l.recorded_by ? ` · ${who(l.recorded_by)}` : ""}
                </span>
              ) : (
                <span className="chip text-warn" data-testid={`product-file-lens-${l.lens}-not-assessed`}>not assessed</span>
              )}
            </div>
            <div className="mt-1 flex flex-wrap gap-1.5">
              {l.readings.map((r) =>
                r.state === "recorded" ? (
                  <span key={r.key} className="chip text-ink-muted" title={[r.source, r.as_of].filter(Boolean).join(" · ") || undefined}
                    data-testid={`product-file-reading-${r.key}`}>{r.label}: <span className="text-ink">{r.value}</span></span>
                ) : (
                  <span key={r.key} className="chip text-warn" data-testid={`product-file-reading-${r.key}`}>{r.label}: not assessed</span>
                ),
              )}
            </div>
          </div>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-1.5" data-testid="product-file-other-parts">
        <span className="text-xs text-ink">Other memo parts</span>
        {(result.other_parts || []).map((p: any) => (
          <span key={p.part} className={`chip ${p.state === "recorded" ? "text-ok" : "text-warn"}`} title={p.summary ?? undefined}
            data-testid={`product-file-part-${p.part}`}>{p.label}: {p.state === "recorded" ? (p.counterparty ?? "recorded") : "not assessed"}</span>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-1.5" data-testid="product-file-alternatives">
        <span className="text-xs text-ink">Alternatives not taken</span>
        {alts.length === 0 && <span className="chip text-ink-muted" title={result.alternatives?.note}>none recorded</span>}
        {alts.map((a, i) => (
          <span key={i} className="chip text-ink-muted" title={a.why ?? undefined} data-testid="product-file-alternative">
            {a.household ?? "household"} · {a.program ?? a.source} · {String(a.status).replace(/_/g, " ")} · {a.decided_on}
          </span>
        ))}
      </div>
    </div>
  );
}
