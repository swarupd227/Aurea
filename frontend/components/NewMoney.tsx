// New money first (B-435): what free cash and the registered SIP flow close of a mandate's drift before any trim sale,
// the months to inside the bands at flat prices, and the suggested SIP redirection. Figures, tables and chips only; the
// reason behind a chip is on it. Nothing here changes a SIP.
import { money } from "@/lib/format";

const pct = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);
const label = (c: string) => c.charAt(0).toUpperCase() + c.slice(1).replace(/_/g, " ");

const months = (k: number | null, searched: number) => (k == null ? `over ${searched} mo` : k === 0 ? "now" : `${k} mo`);

const OUTCOME: Record<string, { text: string; tone: string }> = {
  inside_band: { text: "inside bands", tone: "text-ok" },
  free_cash: { text: "closed by free cash", tone: "text-ok" },
  as_registered: { text: "no trim sale · SIPs as registered", tone: "text-ok" },
  redirected: { text: "no trim sale · SIP redirection suggested", tone: "text-warn" },
};

function Chips({ found }: { found: any }) {
  const outcome = OUTCOME[found.basis] ?? { text: "sales as before", tone: "text-ink-muted" };
  const held = found.window;
  return (
    <div className="flex flex-wrap items-center gap-1">
      <span className={`chip ${outcome.tone}`} title={found.why_sales ?? undefined} data-testid="new-money-outcome">{outcome.text}</span>
      <span className="chip tabular-nums">free cash {money(found.free_cash_used)} of {money(found.free_cash)}</span>
      <span className="chip tabular-nums" title={found.basis_note}>SIP {money(found.monthly)} a month</span>
      <span className="chip tabular-nums" data-testid="new-money-registered">as registered {months(found.months.as_registered, found.months.searched)}</span>
      <span className="chip tabular-nums" data-testid="new-money-redirected">redirected {months(found.months.redirected, found.months.searched)}</span>
      {held ? (
        <span className={`chip tabular-nums ${held.left > 0 ? "" : "text-warn"}`} data-testid="new-money-window"
              title={`${found.record?.reason} · ${found.record?.by} · ${found.record?.set_on}`}>
          waits {held.months} mo · {held.left} left since {held.since}
        </span>
      ) : (
        <span className="chip text-ink-muted" data-testid="new-money-window" title={found.record?.reason}>
          {found.record ? "does not wait" : "no months recorded"}
        </span>
      )}
      <span className="chip text-ink-muted" title={found.basis_note}>flat prices</span>
    </div>
  );
}

export function NewMoney({ found, compact = false }: { found: any; compact?: boolean }) {
  if (!found?.months) return null;
  const inBand = found.basis === "inside_band";
  return (
    <div className="space-y-2" data-testid="new-money">
      <Chips found={found} />
      {!compact && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
                <th className="py-1 pr-2 font-medium">Class</th>
                <th className="py-1 pr-2 text-right font-medium">Now</th>
                <th className="py-1 pr-2 text-right font-medium">Target</th>
                <th className="py-1 pr-2 text-right font-medium">{inBand ? "Today" : "Free cash"}</th>
                <th className="py-1 pr-2 text-right font-medium">SIPs {found.at_month} mo</th>
                <th className="py-1 text-right font-medium">Redirected {found.at_month} mo</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft font-mono tabular-nums">
              {found.classes.map((c: any) => (
                <tr key={c.asset_class} data-testid="new-money-class">
                  <td className="py-1 pr-2 font-sans text-ink">{label(c.asset_class)}</td>
                  <td className="py-1 pr-2 text-right text-ink-muted">{pct(c.now)}</td>
                  <td className="py-1 pr-2 text-right text-ink-muted" title={c.low != null ? `${pct(c.low)} to ${pct(c.high)}` : undefined}>{pct(c.target)}</td>
                  <td className="py-1 pr-2 text-right text-ink">{pct(c.after_new_money)}</td>
                  <td className="py-1 pr-2 text-right text-ink">{pct(c.as_registered)}</td>
                  <td className="py-1 text-right text-ink">{pct(c.redirected)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {found.split?.length > 0 && (
        <div className="overflow-x-auto" data-testid="new-money-split">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
                <th className="py-1 pr-2 font-medium">SIP a month</th>
                <th className="py-1 pr-2 text-right font-medium">Now</th>
                <th className="py-1 pr-2 text-right font-medium">Suggested</th>
                <th className="py-1 font-medium">Scheme</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft font-mono tabular-nums">
              {found.split.map((r: any) => (
                <tr key={r.asset_class} data-testid="new-money-split-row">
                  <td className="py-1 pr-2 font-sans text-ink">{label(r.asset_class)}</td>
                  <td className="py-1 pr-2 text-right text-ink-muted">{money(r.now_monthly)}</td>
                  <td className="py-1 pr-2 text-right text-ink">{money(r.suggested_monthly)}</td>
                  <td className="py-1">
                    <div className="flex flex-wrap gap-1">
                      {(r.schemes ?? []).map((s: any) => (
                        <span key={s.symbol} className="chip" title={s.in_place_of ? `${s.name} · in place of ${s.in_place_of}` : s.name}>
                          {s.symbol} {money(s.monthly)}
                        </span>
                      ))}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {(found.sips?.length > 0 || found.left_out?.length > 0 || found.no_fund_for?.length > 0) && (
        <div className="flex flex-wrap gap-1">
          {!compact && found.sips.map((s: any) => (
            <span key={s.sip_id} className="chip tabular-nums" data-testid="new-money-sip"
                  title={[s.account, s.step_up, s.note].filter(Boolean).join(" · ")}>
              {s.symbol} {money(s.amount)}{s.note ? " *" : ""} · {money(s.within)} in {found.at_month} mo
            </span>
          ))}
          {(found.left_out ?? []).map((s: any) => (
            <span key={s.sip_id} className="chip text-warn tabular-nums" title={`${s.account} · ${s.why}`} data-testid="new-money-left-out">
              {s.symbol} {money(s.amount)} not counted
            </span>
          ))}
          {(found.no_fund_for ?? []).map((c: string) => (
            <span key={c} className="chip text-warn">no SIP fund for {label(c).toLowerCase()}</span>
          ))}
        </div>
      )}
    </div>
  );
}
