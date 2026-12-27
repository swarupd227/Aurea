import { titleCase, who } from "@/lib/format";
import { day } from "./NzLicenceCard";

// Chips that carry a person's own words wrap whole and are never cut.
const WORDS = "chip max-w-full whitespace-normal text-left";
const SHOWN = 6;

/** One onboarding account: the custodian's account as a person recorded it, or that none is on file (B-751). */
export function CustodianAccountRow({ a }: { a: any }) {
  const r = a.record;
  const state = a.state;
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="custodian-account-row">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto text-sm text-ink">{a.account}</span>
        {r
          ? <span className="chip text-ok" data-testid="custodian-account-state">On record</span>
          : a.opened_without_record
            ? <span className="chip text-warn" data-testid="custodian-account-state">Open, no record</span>
            : <span className="chip text-warn" data-testid="custodian-account-state">Not on file</span>}
        {state && <span className="chip text-ink-muted">{titleCase(String(state.state).replace(/_/g, " "))} · {state.step}/{state.steps}</span>}
        {state && <span className="chip text-ink-muted">{state.owner}</span>}
      </div>
      {r && (
        <table className="w-full text-[11px]">
          <thead>
            <tr className="text-left text-ink-faint">
              <th className="py-1 pr-2 font-normal">Custodian</th>
              <th className="py-1 pr-2 font-normal">Platform</th>
              <th className="py-1 pr-2 font-normal">Reference</th>
              <th className="py-1 font-normal">Opened</th>
            </tr>
          </thead>
          <tbody>
            <tr className="border-t border-border-soft align-top">
              <td className="py-1 pr-2 text-ink">{r.custodian}</td>
              <td className="py-1 pr-2 text-ink-muted">{r.platform ?? "Not on file"}</td>
              <td className="py-1 pr-2 font-mono tabular-nums text-ink">{r.account_reference}</td>
              <td className="py-1 font-mono tabular-nums text-ink-muted">{day(r.opened_on)}</td>
            </tr>
          </tbody>
        </table>
      )}
      <div className="flex flex-wrap gap-1.5">
        {a.mandate && <span className="chip text-ink-muted">{a.mandate}</span>}
        {a.track_name && <span className="chip text-ink-muted">{a.track_name}</span>}
        {r?.from_dims_record && <span className="chip text-ink-muted">Custodian from the DIMS record · s 445</span>}
        {a.dims?.applies && !a.dims.custodian && <span className="chip text-warn">No DIMS custodian on file</span>}
        {a.dims?.applies && a.dims.custodian && a.dims.counts === false && <span className="chip text-crit">DIMS custodian does not count</span>}
        {!r && a.reference_on_case && <span className="chip text-ink-muted">Reference on the case <span className="font-mono tabular-nums">{a.reference_on_case}</span></span>}
        {!a.activated && <span className="chip text-ink-muted">Not activated</span>}
        {r?.document && <span className={`${WORDS} text-ink-muted`}>{r.document}</span>}
        {r?.reason && <span className={`${WORDS} text-ink-muted`}>{r.reason}</span>}
        {r && <span className="chip text-ink-muted">{who(r.recorded_by)} · v{r.version}</span>}
      </div>
    </div>
  );
}

/** read_custodian_account, record_custodian_account. */
export function CustodianAccountCard({ result }: { result: any }) {
  const accounts: any[] = result.accounts ?? [];
  if (!result.applies || accounts.length === 0) return null;
  const rows = accounts.slice(0, SHOWN);
  const c = result.counts ?? {};
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="custodian-account-card">
      <div className="flex flex-wrap items-center gap-1.5 border-b border-border-soft px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Custodian accounts</span>
        <span className="chip text-ink-muted">{accounts.length} account{accounts.length === 1 ? "" : "s"}</span>
        {c.not_on_file > 0 && <span className="chip text-warn">{c.not_on_file} not on file</span>}
        {c.opened_without_record > 0 && <span className="chip text-warn">{c.opened_without_record} open, no record</span>}
      </div>
      <div className="divide-y divide-border-soft">
        {rows.map((a) => <CustodianAccountRow key={a.case_id} a={a} />)}
      </div>
      {accounts.length > rows.length && <div className="px-3 pb-2"><span className="chip text-ink-muted">+{accounts.length - rows.length} more</span></div>}
    </div>
  );
}
