import { firmLocale, money, titleCase } from "@/lib/format";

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
  elected_quantity?: number | null;
  evidence?: string | null;
  tax_deducted?: number | null;
  cash_amount?: number | null;
  claim?: string | null;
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
  terms?: { label: string; value: string }[];
  document?: string | null;
  basis?: string | null;
  rule?: { label: string; source: string; as_of: string } | null;
  entitlement_count: number;
  entitlements_posted: number;
  entitlements?: EntitlementRow[];
  entitlements_not_shown?: number;
}

interface Miss {
  symbol: string;
  event: string;
  client: string | null;
  account: string;
  deadline: string;
  missed: string[];
}

export interface Timeliness {
  elections: { due: number; surfaced: number; elected: number; misses: Miss[]; events_without_deadline: number };
  verification: {
    posted: number; verified: number;
    claims: { symbol: string; client: string | null; account: string; claim: string | null }[];
  };
}

interface ActionsPayload {
  actions: ActionRow[];
  timeliness?: Timeliness;
}

const words = (s: string) => s.replace(/_/g, " ");
const chip = "chip bg-border-soft text-ink-soft tabular-nums";
const of = (n: number, d: number) => (d ? `${n} of ${d}` : "not assessed");

/** Elections put to an adviser and recorded by their deadline, and postings verified; each miss by name. */
export function CorporateActionTimeliness({ value }: { value: Timeliness }) {
  const { elections: e, verification: v } = value;
  if (!e.due && !v.posted && !e.events_without_deadline) return null;
  return (
    <div className="border-t border-border-soft px-3 py-2 text-xs" data-testid="ca-timeliness">
      <div className="flex flex-wrap gap-1.5">
        <span className={chip}>Task before deadline: {of(e.surfaced, e.due)}</span>
        <span className={chip}>Elected by deadline: {of(e.elected, e.due)}</span>
        <span className={chip}>Verified: {of(v.verified, v.posted)}</span>
        {!!v.claims.length && <span className="chip text-warn tabular-nums">{v.claims.length} claim(s) open</span>}
        {!!e.events_without_deadline && <span className={chip}>{e.events_without_deadline} with no deadline</span>}
      </div>
      {(!!e.misses.length || !!v.claims.length) && (
        <div className="mt-1.5 divide-y divide-border-soft">
          {e.misses.map((m, i) => (
            <div key={`m${i}`} className="flex flex-wrap items-center gap-1.5 py-1" data-testid="ca-miss">
              <span className="mr-auto text-ink">{m.client || m.account}</span>
              <span className={chip}>{m.symbol} {m.event} {m.deadline}</span>
              {m.missed.map((x) => <span key={x} className="chip text-crit">{x}</span>)}
            </div>
          ))}
          {v.claims.map((c, i) => (
            <div key={`c${i}`} className="flex flex-wrap items-center gap-1.5 py-1" data-testid="ca-claim">
              <span className="mr-auto text-ink">{c.client || c.account}</span>
              <span className={chip}>{c.symbol}</span>
              <span className="chip text-warn" title={c.claim ?? undefined}>Claim raised</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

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
              {a.record_date && <span className={chip} title={a.basis ?? undefined}>Record {a.record_date}</span>}
              {a.ex_date && <span className={chip}>Ex {a.ex_date}</span>}
              {a.payable_date && <span className={chip}>Payable {a.payable_date}</span>}
              {a.deadline_date && (
                <span className={`${chip} ${a.deadline_passed ? "text-warn" : ""}`}>
                  Elect by {a.deadline_date} {a.deadline_time}{a.deadline_passed ? " · passed" : ""}
                </span>
              )}
              {a.terms?.map((t) => <span key={t.label} className={chip} title={a.document ?? undefined}>{t.label} {t.value}</span>)}
              {a.rule && <span className="chip text-warn" title={`${a.rule.label}. ${a.rule.source} (${a.rule.as_of})`}>Cost rule unreviewed</span>}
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
                          <span title={e.claim ?? undefined}>{words(e.status)}</span>
                          {e.election_choice && (
                            <span className="text-ink-soft" title={e.evidence ?? undefined}>
                              {" · "}{titleCase(e.election_choice)}
                              {e.elected_quantity ? ` ${e.elected_quantity.toLocaleString(firmLocale())}` : ""}
                            </span>
                          )}
                          {e.cash_amount != null && <div className="font-mono tabular-nums text-ink-muted">{money(e.cash_amount, undefined, 2)}</div>}
                          {e.tax_deducted != null && <div className="font-mono tabular-nums text-ink-muted">Tax {money(e.tax_deducted, undefined, 2)}</div>}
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
      {result.timeliness && <CorporateActionTimeliness value={result.timeliness} />}
    </div>
  );
}
