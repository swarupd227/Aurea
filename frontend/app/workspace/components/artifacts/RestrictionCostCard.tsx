import { CardHead, CardShell, Chip, Tile } from "./CanvasCardParts";
import { reviewDay } from "./ReviewsCard";

// The measured historical tracking difference between a restricted mix and the unrestricted model (B-443), from past
// real prices at today's weights. Never a forecast. Figures, tables and chips only.

export interface RestrictionCost {
  mandate_id: string;
  mandate: string;
  status: "measured" | "same_mix" | "not_assessed";
  reason: string | null;
  missing: string[];
  window: { months: number; from_month: string; to_month: string; from_on: string; to_on: string; left_out: number } | null;
  model_return_annual?: number;
  restricted_return_annual?: number;
  difference_annual?: number;
  dispersion_annual?: number;
  months_behind?: number;
  months?: { month: string; model: number; restricted: number; difference: number }[];
  lines: { symbol: string; name: string; model_weight: number; restricted_weight: number; month_ends: number; first: string | null; last: string | null; fetched: number; from_file: number; missing: string | null }[];
  unfilled: { asset_class: string; weight: number; in_place_of: string | null; why: string | null }[];
  covered: { model: number; restricted: number } | null;
  history_stale: boolean;
  method: string[];
  not_modelled: string[];
}

const pct = (v: number | null | undefined, dp = 1) => (v == null ? "—" : `${(v * 100).toFixed(dp)}%`);
const points = (v: number | null | undefined) => (v == null ? "—" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(2)}`);

/** The figures as chips, on the overlay and IPS cards and at the head of this card. */
export function RestrictionCostChips({ cost }: { cost: RestrictionCost }) {
  if (cost.status === "not_assessed") {
    return (
      <span title={cost.reason ?? undefined}><Chip tone="text-warn" testid="restriction-cost-not-assessed">tracking difference not assessed</Chip></span>
    );
  }
  if (cost.status === "same_mix") {
    return <span title={cost.reason ?? undefined}><Chip testid="restriction-cost-same">same mix · difference 0.00 pts</Chip></span>;
  }
  const w = cost.window!;
  return (
    <>
      <span title={cost.method.join("\n")}>
        <Chip tone="text-ink" testid="restriction-cost-difference">tracking difference {points(cost.difference_annual)} pts a year</Chip>
      </span>
      <Chip testid="restriction-cost-dispersion">dispersion {pct(cost.dispersion_annual, 2)}</Chip>
      <span title={`${reviewDay(w.from_on)} to ${reviewDay(w.to_on)}`}>
        <Chip testid="restriction-cost-window">{w.months} months · {w.from_month} to {w.to_month}</Chip>
      </span>
      {cost.history_stale && <Chip tone="text-warn">history ends {w.to_month}</Chip>}
      <span title={cost.not_modelled.join("\n")}><Chip testid="restriction-cost-past">past prices · not a forecast</Chip></span>
    </>
  );
}

const SHOWN_MONTHS = 12;

function Mandate({ cost }: { cost: RestrictionCost }) {
  const w = cost.window;
  const months = (cost.months ?? []).slice(-SHOWN_MONTHS);
  return (
    <CardShell testid="restriction-cost-card">
      <CardHead title={`Restriction tracking · ${cost.mandate}`}>
        <RestrictionCostChips cost={cost} />
      </CardHead>
      {cost.status === "measured" && w && (
        <div className="grid grid-cols-3 divide-x divide-border-soft">
          <Tile label="Restricted, a year" value={pct(cost.restricted_return_annual, 2)} />
          <Tile label="Model, a year" value={pct(cost.model_return_annual, 2)} />
          <Tile label="Difference, points" value={points(cost.difference_annual)} sub={`${cost.months_behind} of ${w.months} months behind`} />
        </div>
      )}
      {(cost.covered || cost.unfilled.length > 0 || (w?.left_out ?? 0) > 0) && (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
          {cost.covered && <Chip tone={cost.covered.model < 0.9999 ? "text-warn" : "text-ink-muted"}>model with history {pct(cost.covered.model)}</Chip>}
          {cost.covered && <Chip tone={cost.covered.restricted < 0.9999 ? "text-warn" : "text-ink-muted"}>restricted with history {pct(cost.covered.restricted)}</Chip>}
          {cost.unfilled.map((u) => (
            <span key={`${u.asset_class}-${u.in_place_of}-${u.weight}`} title={u.why ?? undefined} data-testid="restriction-cost-unfilled">
              <Chip tone="text-warn">{u.in_place_of ? `${u.in_place_of} ${pct(u.weight)} → not filled` : `${u.asset_class.replace(/_/g, " ")} ${pct(u.weight)} · no instrument`}</Chip>
            </span>
          ))}
          {(w?.left_out ?? 0) > 0 && <Chip>{w!.left_out} earlier month-ends left out by a gap</Chip>}
        </div>
      )}
      {cost.lines.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
                <th className="px-3 py-1 font-medium">Line</th>
                <th className="px-3 py-1 text-right font-medium">Model</th>
                <th className="px-3 py-1 text-right font-medium">Restricted</th>
                <th className="px-3 py-1 text-right font-medium">Month-ends</th>
                <th className="px-3 py-1 text-right font-medium">Held</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft font-mono text-xs tabular-nums">
              {cost.lines.map((l) => (
                <tr key={l.symbol} data-testid="restriction-cost-line" title={l.missing ?? l.name}>
                  <td className="px-3 py-1 text-ink">
                    {l.symbol}
                    {l.from_file > 0 && <span className="ml-1.5"><Chip>from file</Chip></span>}
                    {l.missing && <span className="ml-1.5"><Chip tone="text-warn">history short</Chip></span>}
                  </td>
                  <td className="px-3 py-1 text-right text-ink">{pct(l.model_weight)}</td>
                  <td className="px-3 py-1 text-right text-ink">{pct(l.restricted_weight)}</td>
                  <td className={`px-3 py-1 text-right ${l.missing ? "text-warn" : "text-ink"}`}>{l.month_ends}</td>
                  <td className="px-3 py-1 text-right text-ink-muted">{l.first ? `${reviewDay(l.first)} – ${reviewDay(l.last!)}` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {months.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-sm" data-testid="restriction-cost-months">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
                <th className="px-3 py-1 font-medium">Month</th>
                <th className="px-3 py-1 text-right font-medium">Model</th>
                <th className="px-3 py-1 text-right font-medium">Restricted</th>
                <th className="px-3 py-1 text-right font-medium">Difference, points</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft font-mono text-xs tabular-nums">
              {months.map((m) => (
                <tr key={m.month}>
                  <td className="px-3 py-1 text-ink-muted">{m.month}</td>
                  <td className="px-3 py-1 text-right text-ink">{pct(m.model, 2)}</td>
                  <td className="px-3 py-1 text-right text-ink">{pct(m.restricted, 2)}</td>
                  <td className="px-3 py-1 text-right text-ink">{points(m.difference)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </CardShell>
  );
}

export function RestrictionCostCard({ result }: { result: any }) {
  const rows: RestrictionCost[] = result.mandates ?? [];
  return (
    <div className="flex flex-col gap-2" data-testid="restriction-cost">
      {rows.map((c) => <Mandate key={c.mandate_id} cost={c} />)}
      {rows.length === 0 && (
        <CardShell testid="restriction-cost-card"><CardHead title={`Restriction tracking · ${result.household}`}><Chip>no active mandate</Chip></CardHead></CardShell>
      )}
    </div>
  );
}
