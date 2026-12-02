/** The quarterly pack's setup (B-512): the sections a new draft carries and the disclosure blocks compliance recorded. */

export interface PackSetupPayload {
  template: { version: number };
  sections: { key: string; title: string; included: boolean }[];
  blocks: { key: string; title: string; version: number; words: string; recorded_by: string; recorded_on: string }[];
}

export function PackSetupCard({ result }: { result: PackSetupPayload }) {
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="pack-setup-card">
      <div className="flex items-center justify-between border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Quarterly pack</div>
        <span className="chip text-ink-muted">{result.template.version ? `Template v${result.template.version}` : "Standard template"}</span>
      </div>
      <div className="flex flex-wrap gap-1.5 border-b border-border-soft px-3 py-2">
        {result.sections.map((s) => (
          <span key={s.key} className={`chip ${s.included ? "text-ink" : "text-ink-muted line-through"}`}>{s.title}</span>
        ))}
      </div>
      {result.blocks.length === 0 ? (
        <div className="px-3 py-2"><span className="chip text-warn">No disclosure blocks recorded</span></div>
      ) : (
        <table className="w-full text-sm">
          <tbody className="divide-y divide-border-soft">
            {result.blocks.map((b) => (
              <tr key={b.key}>
                <td className="px-3 py-1.5 align-top text-ink">{b.title}</td>
                <td className="px-3 py-1.5 align-top font-mono text-xs text-ink-muted">v{b.version} · {b.recorded_on} · {b.recorded_by}</td>
                <td className="px-3 py-1.5 text-xs text-ink-soft">{b.words}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
