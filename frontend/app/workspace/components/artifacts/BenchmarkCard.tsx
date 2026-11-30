/** What a benchmark is (B-503): price only or total return, its currency and the days of its closes, and why it is not
 * measured or carries no alpha. Used beside a household's performance, and as the card for the benchmarks in use. */

export interface BenchmarkPart {
  symbol: string;
  basis_label: string;
  document: string | null;
}

export interface BenchmarkComparison {
  label: string | null;
  return: number | null;
  basis: string | null;
  basis_label: string | null;
  currency: string | null;
  start_on: string | null;
  end_on: string | null;
  parts: BenchmarkPart[];
  reasons: string[];
  synthetic_symbols: string[];
  alpha_withheld?: string[];
  accounts_covered?: number;
  accounts_in_return?: number;
  uncovered_accounts?: { account: string; why: string }[];
}

export function BenchmarkChips({ benchmark: b }: { benchmark: BenchmarkComparison }) {
  const chips: { text: string; warn?: boolean; title?: string }[] = [];
  if (b.label) {
    if (b.basis_label) {
      const documents = b.parts.map((p) => (p.document ? `${p.symbol}: ${p.document}` : null)).filter(Boolean);
      chips.push({ text: `Benchmark ${b.basis_label}`, warn: b.basis !== "total_return", title: documents.join(" · ") || undefined });
    }
    if (b.currency) chips.push({ text: b.currency });
    if (b.start_on && b.end_on) chips.push({ text: `Closes ${b.start_on} → ${b.end_on}` });
    if (b.return === null) b.reasons.forEach((r) => chips.push({ text: `Not measured: ${r}`, warn: true }));
    if (b.synthetic_symbols.length) chips.push({ text: `Synthetic benchmark price: ${b.synthetic_symbols.join(", ")}`, warn: true });
    // The basis and a synthetic close are chips of their own already.
    (b.alpha_withheld ?? [])
      .filter((w) => !/price only|basis not recorded|synthetic benchmark/.test(w))
      .forEach((w) => chips.push({ text: `No alpha: ${w}`, warn: true }));
    if (b.alpha_withheld?.length) chips.push({ text: "Alpha not shown", warn: true });
  } else if (b.accounts_in_return) {
    chips.push({ text: "No benchmark recorded", warn: true });
  }
  (b.uncovered_accounts ?? []).forEach((u) => chips.push({ text: `Not in benchmark: ${u.account} (${u.why})`, warn: true }));
  if (!chips.length) return null;
  return (
    <div className="flex flex-wrap gap-1.5" data-testid="benchmark-basis">
      {chips.map((c) => (
        <span key={c.text} title={c.title} className={`chip ${c.warn ? "text-warn" : "text-ink-muted"}`}>{c.text}</span>
      ))}
    </div>
  );
}

interface BenchmarkRow {
  symbol: string;
  name: string | null;
  on_file: boolean;
  currency: string | null;
  closes: number;
  first: string | null;
  last: string | null;
  sources: string[];
  synthetic: boolean;
  used_by: string[];
  basis: string;
  basis_label: string;
  basis_from: string | null;
  document: string | null;
  recorded_by: string | null;
  recorded_on: string | null;
}

export function BenchmarkCard({ result }: { result: { benchmarks: BenchmarkRow[] } }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="benchmark-card">
      <div className="flex items-center justify-between border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Benchmarks</div>
        <div className="font-mono text-xs tabular-nums text-ink-muted">{result.benchmarks.length}</div>
      </div>
      {result.benchmarks.length === 0 ? (
        <div className="px-3 py-3 font-mono text-xs text-ink-muted">No model names a benchmark</div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
                <th className="px-3 py-1.5 font-medium">Series</th>
                <th className="px-3 py-1.5 font-medium">Basis</th>
                <th className="px-3 py-1.5 font-medium">Closes</th>
                <th className="px-3 py-1.5 font-medium">Models</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {result.benchmarks.map((b) => (
                <tr key={b.symbol} className="align-top">
                  <td className="px-3 py-1.5">
                    <div className="font-mono text-ink">{b.symbol}{b.currency ? ` · ${b.currency}` : ""}</div>
                    <div className="text-xs text-ink-muted">{b.on_file ? b.name : "Not on file"}</div>
                  </td>
                  <td className="px-3 py-1.5">
                    <span className={`chip ${b.basis === "total_return" ? "text-ink" : "text-warn"}`}>{b.basis_label}</span>
                    <div className="mt-0.5 text-[11px] text-ink-muted">
                      {b.basis_from === "recorded" ? `${b.document} · ${b.recorded_by} · ${b.recorded_on}`
                        : b.basis_from === "feed" ? "Price feed closes" : "Nothing recorded"}
                    </div>
                  </td>
                  <td className="px-3 py-1.5 font-mono text-xs tabular-nums text-ink-soft">
                    {b.closes ? `${b.first} → ${b.last}` : "None held"}
                    {b.synthetic && <span className="chip ml-1 text-warn">Synthetic</span>}
                  </td>
                  <td className="px-3 py-1.5 text-xs text-ink-soft">{b.used_by.join(", ") || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
