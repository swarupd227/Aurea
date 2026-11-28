// A governed model's drift per scheme (B-432): each scheme's weight now, its target, the difference and where the
// proposal's orders leave it. Figures and chips only; the reason behind a chip is on it.
export interface SchemeRow {
  asset_class: string;
  symbol: string | null;
  name: string | null;
  off_model: boolean;
  target: number;
  held: number;
  drift: number;
  after: number;
  includes: { symbol: string; weight: number }[];
  substitute: string | null;
  bought: "line" | "substitute" | null;
  why: string | null;
  why_text: string | null;
}

const WHY: Record<string, string> = {
  ips: "IPS restricted", excluded: "excluded", shelf: "shelf bars it", window: "trade window", no_price: "no price",
  ips_limit: "IPS position limit", sleeve: "IPS sleeve limit", no_plan: "no plan on file", private: "subscribed outside",
  no_scheme: "no scheme in model",
};

const pct = (v: number) => `${(v * 100).toFixed(1)}%`;
const label = (c: string) => c.charAt(0).toUpperCase() + c.slice(1).replace(/_/g, " ");

export function SchemeDrift({ rows }: { rows: SchemeRow[] }) {
  return (
    <div className="overflow-x-auto" data-testid="scheme-drift">
      <table className="w-full text-xs">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="py-1 pr-2 font-medium">Scheme</th>
            <th className="py-1 pr-2 text-right font-medium">Now</th>
            <th className="py-1 pr-2 text-right font-medium">Target</th>
            <th className="py-1 pr-2 text-right font-medium">Drift</th>
            <th className="py-1 text-right font-medium">After</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft font-mono tabular-nums">
          {rows.map((r) => (
            <tr key={`${r.asset_class}-${r.symbol ?? "none"}-${r.off_model}`} data-testid="scheme-drift-row">
              <td className="py-1 pr-2 font-sans">
                <div className="flex flex-wrap items-center gap-1">
                  <span className="text-ink" title={r.name ?? undefined}>{r.symbol ?? label(r.asset_class)}</span>
                  <span className="text-ink-muted">{r.symbol ? label(r.asset_class) : ""}</span>
                  {r.off_model && <span className="chip text-ink-muted">off model</span>}
                  {r.why && (
                    <span className="chip text-warn" title={r.why_text ?? undefined} data-testid="scheme-drift-why">
                      {WHY[r.why] ?? r.why}
                    </span>
                  )}
                  {r.bought === "substitute" && <span className="chip" data-testid="scheme-drift-substitute">{r.substitute} bought instead</span>}
                  {r.includes.map((i) => <span key={i.symbol} className="chip text-ink-muted">holds {i.symbol} {pct(i.weight)}</span>)}
                </div>
              </td>
              <td className="py-1 pr-2 text-right text-ink-muted">{pct(r.held)}</td>
              <td className="py-1 pr-2 text-right text-ink-muted">{pct(r.target)}</td>
              <td className="py-1 pr-2 text-right text-ink-soft">{r.drift > 0 ? "+" : ""}{pct(r.drift)}</td>
              <td className="py-1 text-right text-ink">{pct(r.after)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
