"use client";

// India (B-544): category checks and the expense ratio slab. A scheme's recorded expense ratio against the cap for its assets (none is on
// file), a large and mid cap scheme's disclosure against its category minimum, and what holders pay against the lowest on the shelf.
// Figures and chips only: a reason or a source is a chip's title, and nothing is scored, ranked or advised.

const pct = (v: number | null | undefined, digits = 2) => (v == null ? "—" : `${v.toFixed(digits)}%`);
const share = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);

const CAP: Record<string, [string, string]> = {
  no_cap: ["no cap on file", "text-warn"], not_assessed: ["not assessed", "text-warn"], within: ["within cap", "text-ok"], above: ["above cap", "text-crit"],
};
const MIN: Record<string, [string, string]> = {
  within: ["within", "text-ok"], below: ["below", "text-crit"], not_stated: ["not stated", "text-warn"],
};

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip ${tone}`} title={title} data-testid={testid}>{children}</span>
);

const th = "px-3 py-1.5 font-medium";
const head = "text-left text-[10px] uppercase tracking-wide text-ink-muted";

function SchemeRows({ schemes }: { schemes: any[] }) {
  return (
    <div className="overflow-x-auto" data-testid="category-schemes">
      <table className="w-full text-xs">
        <thead>
          <tr className={head}>
            <th className={th}>Scheme</th><th className={th}>Plan</th><th className={`${th} text-right`}>Recorded ratio</th>
            <th className={th}>Against the cap</th><th className={th}>Category minimum</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {schemes.map((s) => {
            const [capLabel, capTone] = CAP[s.cap.state] ?? CAP.not_assessed;
            const m = s.minimum;
            return (
              <tr key={s.symbol} data-testid="category-scheme">
                <td className="px-3 py-1.5 align-top text-ink" title={s.name}>{s.symbol}</td>
                <td className="px-3 py-1.5 align-top text-ink-muted">{s.plan ?? "—"}</td>
                <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums text-ink"
                    title={s.ter ? `${s.ter.document}, as of ${s.ter.as_of}` : "no expense ratio is recorded for this plan"} data-testid="category-ter">
                  {s.ter ? pct(s.ter.ter_pct, 3) : <Chip tone="text-warn" testid="category-ter-missing">not assessed</Chip>}
                </td>
                <td className="px-3 py-1.5 align-top" data-testid="category-cap">
                  <Chip tone={capTone} title={s.cap.reason ?? undefined}>{capLabel}</Chip>
                  {s.cap.cap_pct != null && <span className="ml-1 font-mono tabular-nums text-ink-muted">{pct(s.cap.cap_pct)}</span>}
                </td>
                <td className="px-3 py-1.5 align-top" data-testid="category-minimum">
                  {!m.applies ? <Chip title={m.reason ?? undefined}>none on file</Chip> : (
                    <span className="flex flex-wrap gap-1">
                      {m.lines.map((x: any) => {
                        const [label, tone] = MIN[x.state] ?? MIN.not_stated;
                        return <Chip key={x.bucket} tone={tone} title={`${x.label}: at least ${share(x.minimum)}, disclosed ${share(x.share)}`}>{x.label} {label}</Chip>;
                      })}
                    </span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** What the weighted ratio does not count, by why. Never given a ratio or a price. */
function LeftOut({ left }: { left: any }) {
  return (
    <>
      {left.no_ratio > 0 && <Chip tone="text-warn" testid="category-left-ratio">{left.no_ratio} held with no ratio, left out</Chip>}
      {left.no_price > 0 && <Chip tone="text-warn" testid="category-left-price">{left.no_price} held with no real price, left out</Chip>}
      {left.no_plan > 0 && <Chip tone="text-warn" testid="category-left-plan">{left.no_plan} held with no plan, left out</Chip>}
    </>
  );
}

/** Why there is no figure, in chips: this role reads its own clients elsewhere, or what was held and left out, or nothing held. */
function WhyNot({ cost }: { cost: any }) {
  if (cost.own_clients_only) {
    return (
      <>
        <Chip title={cost.reason ?? undefined} testid="category-cost-role">firm figure not read by your role</Chip>
        <Chip testid="category-cost-own">your clients: Construction scoreboard</Chip>
      </>
    );
  }
  const left = cost.left_out;
  if (!left) return null;
  if (!left.no_ratio && !left.no_price && !left.no_plan) return <Chip title={cost.reason ?? undefined} testid="category-cost-none">no mutual fund held</Chip>;
  return <LeftOut left={left} />;
}

function CostPosition({ cost }: { cost: any }) {
  if (!cost) return null;
  if (!cost.assessed) {
    return (
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="category-cost">
        <span className="tile-label mr-auto">Client-weighted expense ratio</span>
        <Chip tone="text-warn" title={cost.reason ?? undefined}>not assessed</Chip>
        <WhyNot cost={cost} />
      </div>
    );
  }
  return (
    <div className="border-t border-border-soft" data-testid="category-cost">
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
        <span className="tile-label mr-auto">Client-weighted expense ratio</span>
        <span className="font-mono text-sm tabular-nums text-ink" data-testid="category-weighted">{pct(cost.weighted_ter_pct, 3)}</span>
        <LeftOut left={cost.left_out} />
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className={head}>
              <th className={th}>Category</th><th className={th}>Plan</th><th className={`${th} text-right`}>Held</th>
              <th className={`${th} text-right`}>Weighted</th><th className={th}>Lowest on the shelf</th><th className={`${th} text-right`}>Gap</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {cost.categories.map((c: any) => (
              <tr key={`${c.category}-${c.plan}`} data-testid="category-cost-row">
                <td className="px-3 py-1.5 align-top text-ink">{c.category}</td>
                <td className="px-3 py-1.5 align-top text-ink-muted">{c.plan}</td>
                <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums text-ink-muted">{Math.round(c.value).toLocaleString("en-IN")}</td>
                <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums text-ink">{pct(c.weighted_ter_pct, 3)}</td>
                <td className="px-3 py-1.5 align-top" title={c.reason ?? undefined}>
                  {c.lowest
                    ? <span className="font-mono tabular-nums text-ink-muted">{pct(c.lowest.ter_pct, 3)} · {c.lowest.symbol}</span>
                    : <Chip tone="text-warn">not assessed</Chip>}
                </td>
                <td className="px-3 py-1.5 text-right align-top font-mono tabular-nums text-ink-muted" data-testid="category-gap">
                  {c.gap_points == null ? "—" : `${c.gap_points > 0 ? "+" : ""}${c.gap_points.toFixed(3)} pts`}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function CategoryChecksCard({ result }: { result: any }) {
  if (result.applies === false) {
    return <div className="rounded-lg border border-border bg-surface px-3 py-2" data-testid="category-checks-card"><Chip>Kept for an Indian firm</Chip></div>;
  }
  const c = result.counts ?? {};
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="category-checks-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Category checks and expense ratios</span>
        <Chip>as of {result.today}</Chip>
        <Chip tone="text-warn" title={result.note} testid="category-assumed">Assumed, counsel has not reviewed</Chip>
        <Chip tone="text-warn" testid="category-no-cap" title={result.figures?.find((f: any) => f.key === "in_mf_expense_slab_rule")?.source}>No expense cap on file</Chip>
        <Chip title="Not applied: its status is unconfirmed" testid="category-b30">Beyond-30-cities allowance not applied</Chip>
        <Chip>{c.schemes} schemes</Chip>
        {c.no_ratio > 0 && <Chip tone="text-warn">{c.no_ratio} with no ratio</Chip>}
        {c.minimum_below > 0 && <Chip tone="text-crit">{c.minimum_below} below a minimum</Chip>}
      </div>
      {result.schemes?.length > 0 && <SchemeRows schemes={result.schemes} />}
      <CostPosition cost={result.cost_position} />
    </div>
  );
}
