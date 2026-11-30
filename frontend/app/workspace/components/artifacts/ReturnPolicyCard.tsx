/** The firm's return policy (B-507): when a household's or goal's return is not shown, who recorded it and why. */
import { money } from "@/lib/format";

interface Version {
  min_months: number | null;
  min_value: number | null;
  currency: string;
  reason: string;
  recorded_by: string;
  recorded_on: string | null;
}

export interface ReturnPolicyPayload {
  policy: Version | null;
  history: Version[];
}

const months = (v: Version) => (v.min_months ? `${v.min_months} mo` : "Not set");
const value = (v: Version) => (v.min_value ? money(v.min_value, v.currency) : "Not set");

export function ReturnPolicyCard({ result }: { result: ReturnPolicyPayload }) {
  const p = result.policy;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="return-policy-card">
      <div className="flex items-center justify-between border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Return policy</div>
        <span className={`chip ${p ? "text-ink-muted" : "text-warn"}`}>{p ? "Recorded" : "None recorded · nothing suppressed"}</span>
      </div>
      {result.history.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
                <th className="px-3 py-1.5 font-medium">Recorded</th>
                <th className="px-3 py-1.5 text-right font-medium">Shown from</th>
                <th className="px-3 py-1.5 text-right font-medium">Value from</th>
                <th className="px-3 py-1.5 font-medium">By</th>
                <th className="px-3 py-1.5 font-medium">Reason</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {result.history.map((v, i) => (
                <tr key={`${v.recorded_on}-${i}`} className={i === 0 ? "text-ink" : "text-ink-muted"}>
                  <td className="px-3 py-1.5 font-mono text-xs">{v.recorded_on ?? "—"}</td>
                  <td className="px-3 py-1.5 text-right font-mono tabular-nums">{months(v)}</td>
                  <td className="px-3 py-1.5 text-right font-mono tabular-nums">{value(v)}</td>
                  <td className="px-3 py-1.5">{v.recorded_by}</td>
                  <td className="px-3 py-1.5">{v.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
