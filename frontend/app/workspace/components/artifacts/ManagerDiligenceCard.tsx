import { CounselChip } from "./GovernanceCard";
import { reviewDay } from "./ReviewsCard";

// India (B-447): PMS and AIF manager diligence from documents. Each product's terms against the caps on file, a fund's
// memorandum terms, the returns as stated and whether they are verified, and the dispersion across client accounts.
// Fields, figures and chips only; every figure shows the document it came from.

const CHECK: Record<string, string> = { pass: "text-ok", fail: "text-crit", not_assessed: "text-warn", no_cap: "text-ink-muted" };
const RETURN: Record<string, string> = { verified: "text-ok", unverified: "text-warn", not_regulator_format: "text-warn" };
const MOST = 6;

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip ${tone}`} title={title} data-testid={testid}>{children}</span>
);

function Head({ children }: { children: string[] }) {
  return (
    <thead>
      <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
        {children.map((h) => <th key={h} className="px-3 py-1.5 font-medium">{h}</th>)}
      </tr>
    </thead>
  );
}

const said = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${v}%`);

function Returns({ p }: { p: any }) {
  const r = p.returns;
  if (!r) return <div className="flex flex-wrap gap-1.5 px-3 py-1.5" data-testid="diligence-returns"><Chip tone="text-warn">returns not on file</Chip></div>;
  return (
    <div data-testid="diligence-returns">
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-1.5">
        <Chip tone={RETURN[r.state]} testid="diligence-return-state"
          title={r.verification ? `${r.verification.by}, ${r.verification.checked_on}: ${r.verification.checked_against}` : undefined}>{r.state_label}</Chip>
        {!r.client_may_be_told && <Chip tone="text-warn">not for a client</Chip>}
        <Chip>{r.basis_label}</Chip>
        <Chip>{r.fee_basis_label}</Chip>
        <Chip>to {reviewDay(r.period_end)}</Chip>
        <Chip title={r.document}>document {reviewDay(r.document_date)}</Chip>
        {r.verification && <Chip title={r.verification.document}>checked: {r.verification.checked_against}</Chip>}
        {p.returns_history?.length > 0 && <Chip>{p.returns_history.length} earlier</Chip>}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <Head>{["Period", "Return", r.benchmark ?? "Benchmark"]}</Head>
          <tbody className="divide-y divide-border-soft">
            {r.periods.map((x: any) => (
              <tr key={x.period}>
                <td className="px-3 py-1.5 text-ink-muted">{x.label}</td>
                <td className="px-3 py-1.5 font-mono tabular-nums text-ink">{said(x.return_pct)}</td>
                <td className="px-3 py-1.5 font-mono tabular-nums text-ink-muted">{said(x.benchmark_pct)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Dispersion({ d }: { d: any }) {
  if (d.state !== "provided") {
    return (
      <div className="flex flex-wrap gap-1.5 px-3 py-1.5" data-testid="diligence-dispersion">
        <Chip tone="text-warn">dispersion not provided</Chip>
        {d.asked_on && <Chip>asked {reviewDay(d.asked_on)}</Chip>}
      </div>
    );
  }
  return (
    <div data-testid="diligence-dispersion">
      <div className="flex flex-wrap gap-1.5 px-3 py-1.5">
        <Chip>dispersion to {reviewDay(d.period_end)}</Chip>
        <Chip title={d.document}>manager's figures, {reviewDay(d.document_date)}</Chip>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <Head>{["Period", "Accounts", "Lowest", "Median", "Highest", "Spread"]}</Head>
          <tbody className="divide-y divide-border-soft">
            {d.rows.map((x: any) => (
              <tr key={x.period}>
                <td className="px-3 py-1.5 text-ink-muted">{x.label}</td>
                <td className="px-3 py-1.5 font-mono tabular-nums text-ink-muted">{x.accounts ?? "—"}</td>
                <td className="px-3 py-1.5 font-mono tabular-nums text-ink">{said(x.lowest_pct)}</td>
                <td className="px-3 py-1.5 font-mono tabular-nums text-ink">{said(x.median_pct)}</td>
                <td className="px-3 py-1.5 font-mono tabular-nums text-ink">{said(x.highest_pct)}</td>
                <td className="px-3 py-1.5 font-mono tabular-nums text-ink">{x.spread_pct} pts</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function DiligenceProduct({ p }: { p: any }) {
  const groups = (p.groups ?? []).filter((g: any) => p.kind === "aif" || g.terms.length > 0);
  return (
    <div className="border-t border-border-soft py-2" data-testid="diligence-product">
      <div className="flex flex-wrap items-center gap-1.5 px-3 pb-1.5">
        <span className="mr-1 text-sm text-ink">{p.manager} · {p.product}</span>
        <Chip>{p.kind_label}</Chip>
        {p.category_label && <Chip>{p.category_label}</Chip>}
        {p.symbol && <Chip>{p.symbol}</Chip>}
        {p.demonstration && <Chip tone="text-warn">demonstration</Chip>}
        {p.flags.length > 0 && <Chip tone="text-crit">{p.flags.length} flagged</Chip>}
        {!p.terms_on_file && <Chip tone="text-warn">terms not on file</Chip>}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <Head>{["Check", "Reads", "Figure", "Source"]}</Head>
          <tbody className="divide-y divide-border-soft">
            {p.checks.map((c: any) => (
              <tr key={c.key} data-testid="diligence-check">
                <td className="px-3 py-1.5 align-top text-ink">{c.label}</td>
                <td className="px-3 py-1.5 align-top"><Chip tone={CHECK[c.state]}>{c.state_label}</Chip></td>
                <td className="px-3 py-1.5 align-top text-ink-muted">{c.detail}</td>
                <td className="px-3 py-1.5 align-top">{c.document ? <Chip title={c.document}>{reviewDay(c.as_of)}</Chip> : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {groups.length > 0 && (
        <div className="overflow-x-auto border-t border-border-soft">
          <table className="w-full text-xs" data-testid="diligence-terms">
            <Head>{["Term", "As stated", "Source"]}</Head>
            <tbody className="divide-y divide-border-soft">
              {groups.flatMap((g: any) => g.terms.length === 0
                ? [<tr key={g.group}><td className="px-3 py-1.5 text-ink-muted">{g.label}</td><td className="px-3 py-1.5" colSpan={2}><Chip tone="text-warn">not on file</Chip></td></tr>]
                : g.terms.map((t: any) => (
                  <tr key={t.term}>
                    <td className="px-3 py-1.5 align-top text-ink-muted">{t.label}</td>
                    <td className="px-3 py-1.5 align-top text-ink">{t.said}</td>
                    <td className="px-3 py-1.5 align-top"><Chip title={t.document}>{reviewDay(t.as_of)}</Chip></td>
                  </tr>
                )))}
            </tbody>
          </table>
        </div>
      )}
      <div className="border-t border-border-soft"><Returns p={p} /></div>
      <div className="border-t border-border-soft"><Dispersion d={p.dispersion} /></div>
    </div>
  );
}

export function ManagerDiligenceCard({ result, all }: { result: any; all?: boolean }) {
  if (!result?.applies) return null;
  const products: any[] = result.products ?? [];
  const shown = all ? products : products.slice(0, MOST);
  const c = result.counts;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="diligence-card">
      <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
        <span className="mr-auto text-sm font-medium text-ink">Manager diligence</span>
        {c && <Chip>{c.products} on file</Chip>}
        {c && c.flagged > 0 && <Chip tone="text-crit">{c.flagged} flagged</Chip>}
        {c && c.unverified > 0 && <Chip tone="text-warn">{c.unverified} unverified</Chip>}
        <Chip title={result.not_for_client}>staff only</Chip>
        <Chip title={result.note}>not on file ≠ not reviewed</Chip>
      </div>
      {products.length === 0 && <div className="border-t border-border-soft px-3 py-2"><Chip tone="text-warn">no document on file</Chip></div>}
      {shown.map((p) => <DiligenceProduct key={`${p.kind}-${p.manager}-${p.product}`} p={p} />)}
      {products.length > shown.length && <div className="px-3 py-2"><Chip>+{products.length - shown.length} more</Chip></div>}
      {result.law?.length > 0 && (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
          {result.law.map((f: any) => (
            <span key={f.key} className="inline-flex max-w-full items-center gap-1" data-testid="diligence-law">
              <span className="chip min-w-0 text-ink-muted" title={`${f.label}. ${f.source}`}>
                <span className="min-w-0 max-w-[26rem] truncate">{f.label}</span>
                <span className="shrink-0 tabular-nums">· {f.as_of}</span>
              </span>
              <CounselChip counsel={f.counsel} />
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
