// A quarterly client pack (backend `aurea_core/quarterly_pack.py`): its quarter, and each section's status, day and
// source. Figures and chips only; the figures themselves are the report's sections.

export interface Pack {
  quarter: { label: string; from: string; to: string };
  blocks: [string, number][];
  sections: { key: string; title: string; status: "assessed" | "part" | "not_assessed"; as_of: string; source: string }[];
}

const STATUS = {
  assessed: { label: "Assessed", tone: "text-ok" },
  part: { label: "Partly assessed", tone: "text-warn" },
  not_assessed: { label: "Not assessed", tone: "text-warn" },
};

export function PackSections({ pack }: { pack?: Pack | null }) {
  if (!pack) return null;
  return (
    <div data-testid="pack-sections">
      <div className="mb-1.5 flex flex-wrap gap-1.5">
        <span className="chip font-mono text-ink-muted">{pack.quarter.label} · {pack.quarter.from} to {pack.quarter.to}</span>
        <span className={`chip ${pack.blocks.length ? "text-ink-muted" : "text-warn"}`}>
          {pack.blocks.length ? `${pack.blocks.length} disclosure block(s)` : "No disclosure blocks"}
        </span>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <tbody className="divide-y divide-border-soft">
            {pack.sections.map((s) => (
              <tr key={s.key}>
                <td className="py-1.5 pr-3 text-ink">{s.title}</td>
                <td className={`py-1.5 pr-3 text-xs ${STATUS[s.status].tone}`}>{STATUS[s.status].label}</td>
                <td className="py-1.5 pr-3 font-mono text-xs text-ink-muted">{s.as_of}</td>
                <td className="py-1.5 text-xs text-ink-muted">{s.source}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
