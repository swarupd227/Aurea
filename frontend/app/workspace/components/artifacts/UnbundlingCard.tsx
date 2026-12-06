import { money, num } from "@/lib/format";

/** B-539: a unit-linked or endowment policy against a term policy plus a fund, in rupees, on figures the adviser stated. The policy's
 * side is its statement; the term premium, the cover it quotes and the fund return are "stated by the adviser, not a forecast".
 * A fact missing reads "not assessed". Figures, tables and chips only; it recommends nothing. The adviser's file only. */

const inr = (v: number | null | undefined) => money(v, "INR");
const pct = (v: number | null | undefined, digits = 2) => (v === null || v === undefined ? "—" : `${num(v * 100, digits)}%`);
const words = (keys: string[] | undefined) => (keys ?? []).join(" · ").replace(/_/g, " ");

function Row({ label, a, b, testid }: { label: string; a: string; b: string; testid?: string }) {
  return (
    <tr data-testid={testid}>
      <td className="py-1 pr-3 text-ink-muted">{label}</td>
      <td className="px-2 py-1 text-right font-mono tabular-nums text-ink">{a}</td>
      <td className="px-2 py-1 text-right font-mono tabular-nums text-ink">{b}</td>
    </tr>
  );
}

function Charges({ c }: { c: any }) {
  if (!c) return <span className="chip text-ink-muted" data-testid="unbundling-charges">no charge lines stated</span>;
  if (c.status === "not_recorded") return <span className="chip text-warn" data-testid="unbundling-charges">charge lines not recorded</span>;
  return (
    <div className="flex flex-wrap gap-1.5" data-testid="unbundling-charges">
      {c.lines.map((l: any, i: number) => (
        <span key={`${l.kind}${i}`} className={`chip tabular-nums ${l.yearly === null ? "text-warn" : "text-ink-muted"}`}
          title={l.on ? `${l.stated}% of ${l.on.replace(/_/g, " ")}` : "stated as a yearly amount"}>
          {l.label} {l.yearly === null ? `needs ${l.on.replace(/_/g, " ")}` : `${inr(l.yearly)} a year`}
        </span>
      ))}
      {c.yearly !== null && <span className="chip tabular-nums text-ink">{inr(c.yearly)} a year{c.share_of_premium != null ? ` · ${num(c.share_of_premium, 1)}% of premium` : ""}</span>}
      {c.missing?.length > 0 && <span className="chip text-warn">{words(c.missing)} not recorded</span>}
    </div>
  );
}

/** The comparison for one policy, live or as kept. */
export function UnbundlingTable({ view }: { view: any }) {
  const p = view.policy;
  const a = view.alternative;
  if (!p) return null;
  return (
    <div className="space-y-2" data-testid="unbundling-table">
      <div className="flex flex-wrap gap-1.5">
        <span className="chip text-ink">{p.person} · {p.product_label} · {p.provider}</span>
        <span className="chip text-ink-muted">statement {p.statement_date}</span>
        <span className="chip text-ink-muted" title={view.note}>estimates · not a recommendation</span>
        <span className="chip text-warn" data-testid="unbundling-not-forecast" title="The term premium, the cover it quotes and the fund return are the adviser's own figures">stated by the adviser · not a forecast</span>
      </div>
      <Charges c={p.charges} />
      {a.state !== "assessed" ? (
        <div className="flex flex-wrap gap-1.5" data-testid="unbundling-missing">
          <span className="chip text-warn" title={a.short}>term plus fund not assessed</span>
          {a.missing?.length > 0 && <span className="chip text-warn">{words(a.missing)} not stated</span>}
        </div>
      ) : (
        <>
          <div className="flex flex-wrap gap-1.5" data-testid="unbundling-stated">
            <span className="chip tabular-nums text-ink">term premium {inr(a.stated.term_premium)} a year · {a.stated.label}</span>
            <span className="chip tabular-nums text-ink">fund return {num(a.stated.fund_return_percent, 2)}% a year · {a.stated.label}</span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-ink-muted">
                  <th className="py-1 pr-3 text-left font-normal" />
                  <th className="px-2 py-1 text-right font-normal">The policy</th>
                  <th className="px-2 py-1 text-right font-normal">Term plus fund</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-soft">
                <Row label="Paid each year" a={inr(a.yearly.policy_premium)} b={`${inr(a.yearly.term_premium)} + ${inr(a.yearly.to_the_fund)}`} />
                <Row label="Cover" a={a.cover ? inr(a.cover.policy) : "not on file"} b={inr(a.stated.term_cover)} />
                <Row label={`At maturity, ${a.policy_benefit.on}`} a={`${inr(a.policy_benefit.amount)} · ${a.policy_benefit.basis}`}
                  b={inr(a.fund_value_at_maturity)} testid="unbundling-maturity" />
                <Row label="Return a year" a={pct(a.policy_return)} b={pct(a.stated_return)} />
              </tbody>
            </table>
          </div>
          <div className="flex flex-wrap gap-1.5" data-testid="unbundling-gap">
            <span className="chip tabular-nums text-ink">{inr(Math.abs(a.gap))} · {a.gap_reading}</span>
            <span className="chip tabular-nums text-ink-muted" title="the fund return at which the two paths end level">
              level at {a.level_return == null ? "no return found" : pct(a.level_return)}
            </span>
            {a.cover && a.cover.reading !== "level" && <span className="chip text-warn">{a.cover.reading}</span>}
          </div>
        </>
      )}
      {view.proceeds && <Proceeds link={view.proceeds} />}
      <div className="flex flex-wrap gap-1.5">
        <span className="chip text-ink-muted" title={(view.not_modelled ?? []).join(" · ")}>not modelled: {(view.not_modelled ?? []).length} items</span>
      </div>
    </div>
  );
}

function Proceeds({ link }: { link: any }) {
  return (
    <div className="flex flex-wrap gap-1.5" data-testid="unbundling-proceeds">
      {link.state === "linked" ? (
        <>
          <span className="chip tabular-nums text-ink">proceeds {inr(link.proceeds)}</span>
          <span className="chip tabular-nums text-ink-muted">{link.sip.fund} · {inr(link.sip.amount)} a month · covers {link.instalments_covered}</span>
          <span className={`chip ${link.goal_linked ? "text-ink-muted" : "text-warn"}`} title={link.next ?? link.says}>
            {link.goal_linked ? `towards ${link.sip.goal}` : "SIP saves towards no goal"}
          </span>
        </>
      ) : <span className="chip text-warn">proceeds not assessed · {words(link.missing)}</span>}
    </div>
  );
}

export function UnbundlingCard({ result }: { result: any }) {
  if (!result?.applies) return null;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="unbundling-card">
      <div className="flex items-center justify-between border-b border-border-soft px-3 py-2 text-sm font-medium text-ink">
        <span>Unbundling comparison · {result.household}</span>
        {result.kept && <span className="chip text-ok">kept as version {result.kept.version}</span>}
      </div>
      <div className="space-y-2 px-3 py-2">
        {result.policy ? <UnbundlingTable view={result} /> : (
          <div className="flex flex-wrap gap-1.5" data-testid="unbundling-candidates">
            {(result.candidates ?? []).length === 0 && <span className="chip text-ink-muted">no unit-linked or endowment statement on file</span>}
            {(result.candidates ?? []).map((c: any) => (
              <span key={c.policy_id} className="chip tabular-nums text-ink-muted">{c.person} · {c.product_label} · {c.provider} · surrender {inr(c.surrender_value)}</span>
            ))}
          </div>
        )}
        {(result.recorded ?? []).length > 0 && <KeptList rows={result.recorded} />}
      </div>
    </div>
  );
}

export function KeptList({ rows }: { rows: any[] }) {
  return (
    <div className="overflow-x-auto" data-testid="unbundling-kept">
      <table className="w-full text-xs">
        <tbody className="divide-y divide-border-soft">
          {rows.map((r) => {
            const a = r.comparison?.alternative;
            return (
              <tr key={r.id} title={r.document}>
                <td className="py-1 pr-3 text-ink-muted">v{r.version} · {r.recorded_on}</td>
                <td className="px-2 py-1 text-ink">{r.comparison?.policy?.person} · {r.comparison?.policy?.provider}</td>
                <td className="px-2 py-1 text-right font-mono tabular-nums text-ink-muted">{inr(r.term_premium)} a year · {num(r.fund_return_percent, 2)}%</td>
                <td className="px-2 py-1 text-right font-mono tabular-nums text-ink">{a ? `${inr(Math.abs(a.gap))} · ${a.gap_reading}` : "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
