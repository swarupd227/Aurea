import { firmLocale } from "@/lib/format";

const STATUS_COLOR: Record<string, string> = {
  announced: "text-ink-muted", election_open: "text-warn", election_closed: "text-warn",
  pending: "text-ink-muted", elected: "text-ink-soft", claim_raised: "text-warn",
  posted: "text-ok", verified: "text-ok",
};

interface EntitlementRow {
  entitlement_id: string;
  client: string | null;
  account_name: string | null;
  shares_entitled: number;
  status: string;
  election_choice: string | null;
  posted_on: string | null;
  postable: boolean;
  post_block: string | null;
}

interface ActionRow {
  id: string;
  symbol: string | null;
  action_type: string;
  status: string;
  is_voluntary: boolean;
  record_date?: string | null;
  ex_date?: string | null;
  payable_date?: string | null;
  deadline_date?: string | null;
  deadline_time?: string | null;
  deadline_passed?: boolean | null;
  entitlement_count: number;
  entitlements_posted: number;
  entitlements?: EntitlementRow[];
  entitlements_not_shown?: number;
}

interface ActionsPayload {
  actions: ActionRow[];
}

const words = (s: string) => s.replace(/_/g, " ");
const chip = "chip bg-border-soft text-ink-soft tabular-nums";

export function CorporateActionsCard({ result }: { result: ActionsPayload }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="corporate-actions-card">
      <div className="flex items-center justify-between border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Corporate actions</div>
        <div className="font-mono text-xs tabular-nums text-ink-muted">{result.actions.length} action(s)</div>
      </div>
      <div className="divide-y divide-border-soft">
        {result.actions.map((a) => (
          <div key={a.id} className="px-3 py-2">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="text-ink">{a.symbol || "—"}</span>
              <span className="flex-1 text-xs text-ink-muted">
                {words(a.action_type)}
                {a.is_voluntary ? " · voluntary" : ""}
              </span>
              <span className={`text-xs ${STATUS_COLOR[a.status] || "text-ink-muted"}`}>{words(a.status)}</span>
              <span className="whitespace-nowrap font-mono text-xs tabular-nums text-ink-muted">
                {a.entitlements_posted} / {a.entitlement_count} posted
              </span>
            </div>
            <div className="mt-1 flex flex-wrap gap-1.5 text-xs">
              {a.record_date && <span className={chip}>Record {a.record_date}</span>}
              {a.ex_date && <span className={chip}>Ex {a.ex_date}</span>}
              {a.payable_date && <span className={chip}>Payable {a.payable_date}</span>}
              {a.deadline_date && (
                <span className={`${chip} ${a.deadline_passed ? "text-warn" : ""}`}>
                  Elect by {a.deadline_date} {a.deadline_time}{a.deadline_passed ? " · passed" : ""}
                </span>
              )}
            </div>
            {!!a.entitlements?.length && (
              <div className="mt-1.5 overflow-x-auto">
                <table className="w-full text-xs">
                  <tbody className="divide-y divide-border-soft">
                    {a.entitlements.map((e) => (
                      <tr key={e.entitlement_id}>
                        <td className="py-1 pr-2">
                          <div className="text-ink">{e.client || "—"}</div>
                          <div className="text-ink-muted">{e.account_name}</div>
                        </td>
                        <td className="whitespace-nowrap px-2 py-1 text-right font-mono tabular-nums text-ink-soft">
                          {e.shares_entitled.toLocaleString(firmLocale())} share(s)
                        </td>
                        <td className={`px-2 py-1 ${STATUS_COLOR[e.status] || "text-ink-muted"}`}>
                          {words(e.status)}
                          {e.election_choice ? ` · ${e.election_choice}` : ""}
                        </td>
                        <td className="py-1 pl-2 text-right">
                          {e.posted_on
                            ? <span className="font-mono tabular-nums text-ink-muted">{e.posted_on}</span>
                            : e.postable
                              ? <span className="chip text-ok">can post</span>
                              : e.post_block && <span className="chip text-warn">{e.post_block}</span>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {!!a.entitlements_not_shown && (
              <div className="mt-1 text-xs tabular-nums text-ink-muted">+{a.entitlements_not_shown} more</div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
