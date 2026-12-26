import { Wrench, DatabaseZap, Cpu, Scissors } from "lucide-react";
import { sourceLabel } from "@/lib/sourceLabel";
import type { Artifact, ModelStamp } from "../types";

/** The model calls behind a reply, as their record says: the model, and the fingerprint of its instructions. */
function modelSummary(model: ModelStamp | null | undefined): { text: string; title: string; live: boolean } | null {
  if (!model || model.calls === 0) return null;
  const live = model.models.length > 0;
  const prompt = model.prompt_fps[0]?.slice(0, 8);
  const tools = model.tools_fps[0]?.slice(0, 8);
  return {
    live,
    text: [live ? model.models.join(", ") : "no model answered", prompt && `prompt ${prompt}`].filter(Boolean).join(" · "),
    title: [`${model.calls} model call(s)`, model.fallback_calls ? `${model.fallback_calls} without a model` : null,
      prompt && `instructions ${model.prompt_fps.join(", ")}`, tools && `tool catalogue ${model.tools_fps.join(", ")}`]
      .filter(Boolean).join("\n"),
  };
}

function pricingSummary(artifacts: Artifact[]): { text: string; allReal: boolean } | null {
  for (const a of artifacts) {
    const pricing = a.result?.pricing;
    if (pricing && (pricing.real || pricing.synthetic)) {
      const total = pricing.real + pricing.synthetic;
      if (pricing.synthetic === 0) return { text: `${total} holding(s), real market prices`, allReal: true };
      if (pricing.real === 0) return { text: `${total} holding(s), none priced from the market`, allReal: false };
      return { text: `${pricing.real} priced from the market, ${pricing.synthetic} not`, allReal: false };
    }
  }
  return null;
}

/**
 * What this answer is actually based on — genuine signals this system tracks,
 * not a fixed three-category template. Tools always shown when any ran; pricing
 * provenance only appears when an artifact actually carries it (a portfolio or
 * order result), per the platform's rule that a synthetic-priced valuation says
 * so rather than passing as real.
 */
export function ProofStrip({ tools, artifacts, model }: { tools: string[]; artifacts: Artifact[]; model?: ModelStamp | null }) {
  const made = modelSummary(model);
  if (tools.length === 0 && !made) return null;
  const pricing = pricingSummary(artifacts);

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border-soft pt-2 font-mono text-[11px]">
      {tools.length > 0 && (
        <span
          className="inline-flex items-center gap-1.5 text-ink-muted"
          title="What this answer read"
        >
          <Wrench className="h-3 w-3 shrink-0 text-ok" aria-hidden />
          {tools.map(sourceLabel).join(" · ")}
        </span>
      )}
      {made && (
        <span className={`inline-flex items-center gap-1.5 ${made.live ? "text-ink-muted" : "text-warn"}`} title={made.title} data-testid="proof-model">
          <Cpu className="h-3 w-3 shrink-0" aria-hidden />
          {made.text}
        </span>
      )}
      {(model?.cut_off_calls ?? 0) > 0 && (
        <span className="inline-flex items-center gap-1.5 text-warn" title="The model's answer ran into its length limit, so this reply is unfinished." data-testid="proof-cut-off">
          <Scissors className="h-3 w-3 shrink-0" aria-hidden />
          cut off at the length limit
        </span>
      )}
      {pricing && (
        <span
          className={`inline-flex items-center gap-1.5 ${pricing.allReal ? "text-ink-muted" : "text-warn"}`}
          title={
            pricing.allReal
              ? "Every holding priced from the real market feed."
              : "At least one holding has no market price, so its value is not a live quote."
          }
        >
          <DatabaseZap className="h-3 w-3 shrink-0" aria-hidden />
          {pricing.text}
        </span>
      )}
    </div>
  );
}
