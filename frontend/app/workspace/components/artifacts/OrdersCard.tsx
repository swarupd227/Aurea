import { money as firmMoney } from "@/lib/format";
import { AlertTriangle, Check, X } from "lucide-react";
import { SaleFrictions } from "@/components/SaleFrictions";

interface Fill {
  order_id: string;
  symbol: string;
  side: string;
  quantity: number;
  price: number;
  fees: number;
  cash_delta: number;
}

interface Failed {
  order_id?: string;
  symbol: string;
  reason: string;
}

interface OrdersResult {
  mandate_id: string;
  orders_settled: number;
  orders_failed: number;
  venue: string;
  fills: Fill[];
  failed: Failed[];
  // Filled at the venue and refused by the book: neither settled nor executed (B-463).
  breaks?: Failed[];
  // Sent to the product that owns the book (B-165): waiting until its confirmation syncs back.
  orders_waiting?: number;
  sent_to?: string;
  // India: exit load, STT and short-term lots as worked before the set was placed (B-434).
  frictions?: any;
}

function money(n: number) {
  return firmMoney(n, undefined, 2);
}

export function OrdersCard({ result }: { result: OrdersResult }) {
  const breaks = result.breaks ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface">
      <div className="flex items-center justify-between border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Orders — {result.sent_to || `${result.venue} venue`}</div>
        <div className="font-mono text-xs tabular-nums text-ink-muted">
          {result.orders_waiting ? <span className="text-warn" data-testid="orders-waiting">{result.orders_waiting} waiting · </span> : null}{result.orders_settled} settled{result.orders_failed ? `, ${result.orders_failed} failed` : ""}
          {breaks.length > 0 && <span className="text-crit"> · {breaks.length} settlement break{breaks.length === 1 ? "" : "s"}</span>}
        </div>
      </div>
      {(result.fills.length > 0 || result.failed.length > 0 || breaks.length > 0) && (
        <table className="w-full text-sm">
          <tbody className="divide-y divide-border-soft">
            {result.fills.map((f) => (
              <tr key={f.order_id}>
                <td className="px-3 py-1.5">
                  <Check className="h-3.5 w-3.5 text-ok" />
                </td>
                <td className="px-3 py-1.5 text-ink">
                  {f.side} {f.quantity} {f.symbol}
                </td>
                <td className="px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-muted whitespace-nowrap">
                  @ {money(f.price)}
                </td>
                <td className="px-3 py-1.5 text-right font-mono tabular-nums text-ink whitespace-nowrap">
                  {money(f.cash_delta)}
                </td>
              </tr>
            ))}
            {breaks.map((b, i) => (
              <tr key={b.order_id || `break-${i}`} data-testid="orders-break">
                <td className="px-3 py-1.5">
                  <AlertTriangle className="h-3.5 w-3.5 text-crit" />
                </td>
                <td className="px-3 py-1.5 text-ink" colSpan={3}>
                  {b.symbol} <span className="chip text-crit" title={b.reason}>filled, not booked</span>
                </td>
              </tr>
            ))}
            {result.failed.map((f, i) => (
              <tr key={f.order_id || i}>
                <td className="px-3 py-1.5">
                  <X className="h-3.5 w-3.5 text-crit" />
                </td>
                <td className="px-3 py-1.5 text-ink" colSpan={3}>
                  {f.symbol} — <span className="text-ink-muted">{f.reason}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {result.frictions && <div className="border-t border-border-soft px-3 py-2"><SaleFrictions found={result.frictions} compact /></div>}
    </div>
  );
}
