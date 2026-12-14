"use client";

/** The ledger's head as a code to keep outside Astra, or what a code kept earlier shows now (aurea_core/ledger_seal.py,
 * B-597). Only a seal that holds looks good. */
import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { reviewDay } from "./ReviewsCard";

const STATE: Record<string, [string, string]> = {
  holds: ["Seal holds", "text-ok"],
  holds_but_chain_broken: ["Holds to the seal · chain breaks later", "text-warn"],
  changed_up_to_the_seal: ["Changed up to the seal", "text-crit"],
  differs: ["Differs from the seal", "text-crit"],
  missing: ["Sealed entry is missing", "text-crit"],
  not_a_seal: ["Not a seal", "text-warn"],
};

function CopySeal({ value }: { value: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setState("copied");
      setTimeout(() => setState("idle"), 2000);
    } catch {
      setState("failed");
    }
  }
  return (
    <>
      <button type="button" className="btn-outline text-xs" data-testid="ledger-seal-copy" onClick={copy}>
        {state === "copied" ? <><Check size={13} aria-hidden /> Copied</> : <><Copy size={13} aria-hidden /> Copy seal</>}
      </button>
      {state === "failed" && <span className="chip text-warn" role="alert">not copied: select the code</span>}
    </>
  );
}

export function LedgerSealCard({ result }: { result: any }) {
  const checked = typeof result.state === "string";
  const [label, tone] = checked ? STATE[result.state] ?? [result.state, "text-warn"] : ["", ""];
  const chain = result.chain;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="ledger-seal-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Ledger seal</span>
        {checked && <span className={`chip ${tone}`} data-testid="ledger-seal-state">{label}</span>}
        {chain && (
          <span className={`chip tabular-nums ${chain.valid ? "text-ink-muted" : "text-crit"}`}>
            {chain.valid ? "chain checks" : `chain breaks at ${chain.broken_at_seq}`}
          </span>
        )}
      </div>
      <div className="space-y-2 px-3 py-2">
        {checked ? (
          <div className="flex flex-wrap gap-1.5">
            {result.held_seq != null && <span className="chip tabular-nums text-ink-muted">held at entry {result.held_seq}</span>}
            {result.added_since != null && <span className="chip tabular-nums text-ink-muted">{result.added_since} added since</span>}
            {result.now && <span className="chip font-mono text-crit">now {result.now}</span>}
          </div>
        ) : result.empty ? (
          <span className="chip text-ink-muted">the ledger is empty · nothing to seal</span>
        ) : (
          <>
            <div className="break-all rounded-lg border border-border bg-paper px-3 py-2 font-mono text-xs text-ink" data-testid="ledger-seal-code">{result.seal}</div>
            <div className="flex flex-wrap items-center gap-1.5">
              <CopySeal value={result.seal} />
              <span className="chip tabular-nums text-ink-muted">entry {result.seq} · {reviewDay(result.day)}</span>
              <span className="chip text-warn" title={result.keep}>keep it outside Astra · not stored here</span>
            </div>
          </>
        )}
        {result.not_a_certificate && <span className="chip text-ink-muted" title={result.not_a_certificate}>shows change, not truth</span>}
      </div>
    </div>
  );
}
