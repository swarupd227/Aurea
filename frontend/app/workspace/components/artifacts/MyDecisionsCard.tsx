import { money, titleCase, units } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";
import { CardHead, CardShell, Chip } from "./CanvasCardParts";

// "Show me" for the client (aurea_core/client_basis.py, B-591): each decided change to their portfolio as fixed fields
// (dates, what became of it, the orders, weights before and target, the model version) and, once compliance has
// switched it on, which roles opened their file and when. No reasoning, no names.

const pct = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);

export function MyDecisionsCard({ result }: { result: any }) {
  const rows: any[] = result.decisions ?? [];
  return (
    <CardShell testid="my-decisions-card">
      <CardHead title="Decided changes">
        <Chip>{rows.length} on file</Chip>
      </CardHead>
      {rows.length ? (
        <div className="divide-y divide-border-soft" data-testid="my-decisions-list">
          {rows.map((d) => (
            <div key={d.id} className="space-y-2 px-3 py-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-sm text-ink">{d.mandate}</span>
                <Chip tone={d.outcome === "reversed" ? "text-warn" : "text-ink-soft"}>{d.outcome}</Chip>
                {d.proposed_on && <Chip>proposed {reviewDay(d.proposed_on)}</Chip>}
                {d.decided_on && <Chip>decided {reviewDay(d.decided_on)}</Chip>}
                {d.model && <Chip>model {d.model.name}{d.model.version != null ? ` v${d.model.version}` : ""}</Chip>}
              </div>
              {(d.orders ?? []).length > 0 && (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="text-left text-xs text-ink-muted">
                        <th className="py-1 pr-3 font-normal">Order</th>
                        <th className="py-1 pr-3 font-normal">Holding</th>
                        <th className="py-1 pr-3 text-right font-normal">Units</th>
                        <th className="py-1 text-right font-normal">About what it is worth</th>
                      </tr>
                    </thead>
                    <tbody>
                      {d.orders.map((o: any, i: number) => (
                        <tr key={i}>
                          <td className="py-1 pr-3 text-ink-soft">{o.side === "buy" ? "Buy" : "Sell"}</td>
                          <td className="py-1 pr-3 text-ink">{o.name || o.symbol}</td>
                          <td className="whitespace-nowrap py-1 pr-3 text-right font-mono text-xs tabular-nums">{o.quantity != null ? units(o.quantity) : "—"}</td>
                          <td className="whitespace-nowrap py-1 text-right font-mono text-xs tabular-nums">{o.est_value != null ? money(o.est_value, d.currency) : <span className="text-ink-muted">not estimated</span>}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {(d.weights ?? []).length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {d.weights.map((w: any) => (
                    <Chip key={w.asset_class}>{titleCase(String(w.asset_class).replace(/_/g, " "))} · {pct(w.before)} before → {pct(w.target)} aimed for</Chip>
                  ))}
                </div>
              )}
              <div className="flex flex-wrap gap-1.5">
                <span className="text-xs text-ink-muted">It was worked out from</span>
                {(d.rested_on ?? []).length === 0 && <Chip>not stated</Chip>}
                {(d.rested_on ?? []).map((r: string) => <Chip key={r}>{r}</Chip>)}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="px-3 py-2"><Chip>none on file</Chip></div>
      )}
    </CardShell>
  );
}

export function MyFileAccessCard({ result }: { result: any }) {
  const rows: any[] = result.entries ?? [];
  return (
    <CardShell testid="my-file-access-card">
      <CardHead title="Who opened your file">
        {result.on ? <Chip>last {result.shown_days} days</Chip> : <Chip>not switched on</Chip>}
        {result.on && result.since && <Chip>recorded since {reviewDay(result.since)}</Chip>}
      </CardHead>
      {result.on && (rows.length ? (
        <table className="w-full text-sm" data-testid="my-file-access-table">
          <thead>
            <tr className="text-left text-xs text-ink-muted">
              <th className="px-3 py-1.5 font-normal">Day</th><th className="px-3 py-1.5 font-normal">Who</th><th className="px-3 py-1.5 font-normal">Where</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {rows.map((e, i) => (
              <tr key={i}>
                <td className="whitespace-nowrap px-3 py-1.5 font-mono text-xs tabular-nums text-ink-muted">{reviewDay(e.on)}</td>
                <td className="px-3 py-1.5 text-ink">{e.role}</td>
                <td className="px-3 py-1.5">
                  <div className="flex flex-wrap gap-1">{(e.where ?? []).map((w: string) => <Chip key={w}>{w}</Chip>)}</div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div className="px-3 py-2"><Chip>no one recorded</Chip></div>
      ))}
    </CardShell>
  );
}
