import { money, units as fmtUnits } from "@/lib/format";

/** The fund a running systematic transfer draws from (B-458): what the rebalancer held back, and what a sale the IPS or
 *  an exclusion requires leaves the transfers still to come. Chips only: the rest is a chip's title. */

const inr = (v: number) => money(v, "INR", 2);
const drawn = (transfers: any[]) => transfers.map((t) => `${inr(t.amount)} into ${t.into} · next ${t.next}`).join(" · ");

export function TransferHold({ hold }: { hold: any }) {
  if (!hold) return null;
  return (
    <div className="flex flex-wrap gap-1" data-testid="transfer-hold">
      {(hold.held ?? []).map((h: any) => (
        <span key={h.holding_id} className="chip text-warn tabular-nums" title={drawn(h.transfers)} data-testid="transfer-held">
          {h.symbol} held for STP · {inr(h.value)}
        </span>
      ))}
      {(hold.sold ?? []).flatMap((s: any) => s.transfers.map((t: any) => (
        <span key={`${s.account_id}-${s.instrument_id}-${t.stp_id}`} className={`chip tabular-nums ${t.misses === false ? "" : "text-warn"}`}
          title={`${s.account ?? ""} · ${fmtUnits(s.units_left)} ${s.symbol} units left`} data-testid="transfer-sold">
          {s.symbol} sold · STP into {t.into} {t.next} {t.misses == null ? "not assessed" : t.misses ? "will miss" : `units left cover ${s.covers ?? 0} month(s)`}
        </span>
      )))}
    </div>
  );
}
