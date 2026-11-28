import { CounselChip } from "./GovernanceCard";

// A switch between mutual fund schemes is a sale and a purchase for tax (B-438). Chips only: the rule, its source and its
// day are the chip's title, and counsel's state reads beside it.

const sourced = (rule: any) => `${rule.label}. ${rule.source} · as of ${rule.as_of}`;

/** The rule on a read that cites it (`figures` or `law`). Nothing where the result does not carry it. */
export function SwitchRuleChip({ rules }: { rules?: any[] }) {
  const rule = (rules ?? []).find((f: any) => f.key === "in_switch_rule");
  if (!rule) return null;
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5" data-testid="switch-rule">
      <span className="chip text-warn" title={sourced(rule)}>Switch = sale + purchase · rule as of {rule.as_of}</span>
      {rule.counsel ? <CounselChip counsel={rule.counsel} /> : <span className="chip text-warn">Not reviewed</span>}
    </span>
  );
}

/** The pairs a set of orders holds: a scheme sold and another of the same fund house bought. */
export function SwitchChips({ switches }: { switches?: { amc: string; sells: string[]; buys: string[] }[] }) {
  if (!switches?.length) return null;
  return (
    <div className="flex flex-wrap gap-1" data-testid="switch-orders">
      {switches.map((s) => (
        <span key={s.amc} className="chip text-warn" title="For tax a sale and a purchase, not an exchange (assumed rule, not reviewed)">
          {s.amc}: sell {s.sells.join(", ")} + buy {s.buys.join(", ")} = sale + purchase
        </span>
      ))}
    </div>
  );
}
