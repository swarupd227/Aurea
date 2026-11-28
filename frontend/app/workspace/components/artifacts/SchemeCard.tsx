"use client";

import { money } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

// India (B-426): mutual fund schemes and what their documents state. Figures and chips only: each fact's document is its
// row's title, and a fact nobody recorded reads "not recorded", never a figure.

const Chip = ({ children, tone = "text-ink-muted", title }: { children: React.ReactNode; tone?: string; title?: string }) => (
  <span className={`chip ${tone}`} title={title}>{children}</span>
);

function Identity({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <div className="min-w-0">
      <div className="tile-label">{label}</div>
      <div className={`truncate font-mono text-xs ${value ? "text-ink" : "text-ink-muted"}`} title={value ?? undefined}>{value ?? "not on file"}</div>
    </div>
  );
}

function SchemeList({ result }: { result: any }) {
  const rows: any[] = result.schemes ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="scheme-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Mutual fund schemes</div>
        <div className="flex flex-wrap gap-1.5">
          <Chip>{rows.length} schemes</Chip>
          <Chip>{result.with_facts ?? 0} with facts</Chip>
          {result.suspended > 0 && <Chip tone="text-crit">{result.suspended} suspended</Chip>}
        </div>
      </div>
      <div className="divide-y divide-border-soft">
        {rows.map((s) => (
          <div key={s.symbol} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="scheme-row" title={s.name}>
            <span className="mr-auto font-mono text-xs text-ink">{s.symbol}</span>
            <Chip>{s.plan ?? "plan not on file"}</Chip>
            <Chip>{s.tax_class_label ?? "tax class not on file"}</Chip>
            {s.kind && <Chip>{s.kind}</Chip>}
            <Chip tone={s.recorded ? "text-ink-muted" : "text-warn"}>{s.recorded} of {s.of} facts</Chip>
            {s.suspended && <span className="chip text-crit" data-testid="scheme-suspended">inflows suspended</span>}
          </div>
        ))}
      </div>
    </div>
  );
}

export function SchemeCard({ result }: { result: any }) {
  if (Array.isArray(result.schemes)) return <SchemeList result={result} />;
  const facts: any[] = result.facts ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="scheme-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-ink">{result.name}</div>
          <div className="font-mono text-xs text-ink-muted">{result.symbol}</div>
        </div>
        <div className="flex flex-wrap gap-1.5">
          <Chip>{result.plan ? `${result.plan} plan` : "plan not on file"}</Chip>
          <Chip title={result.tax_class_document ?? undefined}>{result.tax_class_label ?? "tax class not on file"}</Chip>
          <Chip tone={result.recorded ? "text-ink-muted" : "text-warn"}>{result.recorded} of {result.of} facts</Chip>
          {result.suspended && <span className="chip text-crit" data-testid="scheme-suspended">inflows suspended</span>}
        </div>
      </div>
      <div className="grid grid-cols-2 gap-2 border-b border-border-soft px-3 py-2 sm:grid-cols-3">
        <Identity label="AMFI code" value={result.amfi_code} />
        <Identity label="ISIN" value={result.isin} />
        <Identity label="Fund house" value={result.amc} />
        <Identity label="AMFI category" value={result.category} />
        <Identity label="Asset class" value={String(result.asset_class ?? "").replace("_", " ")} />
        <div className="min-w-0" data-testid="scheme-nav">
          <div className="tile-label">NAV</div>
          <div className={`font-mono text-xs tabular-nums ${result.nav ? "text-ink" : "text-ink-muted"}`} title={result.nav?.source}>
            {result.nav ? `${money(result.nav.close, "INR", 4)} · ${reviewDay(result.nav.on)}` : "no real NAV on file"}
          </div>
        </div>
      </div>
      <div className="divide-y divide-border-soft">
        {facts.map((f) => (
          <div key={f.key} className="flex flex-wrap items-center gap-1.5 px-3 py-1.5" data-testid="scheme-fact" title={f.document ?? undefined}>
            <span className="mr-auto text-xs text-ink-muted">{f.label}</span>
            {f.value == null ? (
              <Chip tone="text-warn">not recorded</Chip>
            ) : (
              <>
                <span className={`min-w-0 break-words text-right font-mono text-xs tabular-nums ${f.key === "inflow_status" && result.suspended ? "text-crit" : "text-ink"}`}>{f.value}</span>
                <Chip title={f.document}>{reviewDay(f.as_of)}</Chip>
              </>
            )}
          </div>
        ))}
      </div>
      <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
        <Chip title={(result.history ?? []).map((h: any) => `${h.as_of}: ${h.document}`).join("\n") || undefined}>{(result.history ?? []).length} records</Chip>
        {(result.other_plans ?? []).map((p: any) => (
          <Chip key={p.symbol} tone={p.suspended ? "text-crit" : "text-ink-muted"} title="The other plan keeps its own record">
            {p.symbol}{p.suspended ? " suspended" : ""}
          </Chip>
        ))}
        {(result.not_modelled ?? []).length > 0 && <Chip title={result.not_modelled.join("\n")}>{result.not_modelled.length} not modelled</Chip>}
      </div>
    </div>
  );
}
