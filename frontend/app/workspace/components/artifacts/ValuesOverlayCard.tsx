import { share } from "./IpsCard";
import { RestrictionCostChips } from "./RestrictionCostCard";
import { CardHead, CardShell, Chip } from "./CanvasCardParts";
import { reviewDay } from "./ReviewsCard";

// Values overlays (B-442): screens as recorded from named documents, by provider, against what a mandate holds, its
// substitutes and the sector tilt a restriction causes. Figures and chips only. Nothing recorded reads "not screened",
// never compliant and never excluded; each result's document is its chip's title.

interface Provider { provider: string; result: string; result_label: string; as_of: string; document: string }
interface Screen { screen: string; label: string; status: string; status_label: string; required_provider: string | null; disagreement: boolean; providers: Provider[] }

const TONE: Record<string, string> = {
  compliant: "text-ok", non_compliant: "text-crit", restricted: "text-crit", disputed: "text-warn", not_screened: "text-warn",
  not_covered: "text-ink-muted", no_screen_required: "text-ink-muted",
};
const STATE: Record<string, string> = {
  compliant: "compliant", restricted: "restricted", disputed: "providers disagree", not_screened: "not screened",
  non_compliant: "non-compliant", no_screen_required: "no screen required",
};

function Screens({ screens }: { screens: Screen[] }) {
  if (screens.length === 0) return <Chip tone="text-warn">no screen on file</Chip>;
  return (
    <div className="flex flex-col gap-1">
      {screens.map((s) => (
        <div key={s.screen} className="flex flex-wrap items-center gap-1" data-testid="overlay-screen">
          <span className="font-mono text-[11px] text-ink-muted">{s.label}{s.required_provider ? ` · ${s.required_provider}` : ""}</span>
          <Chip tone={TONE[s.status]}>{s.status_label.toLowerCase()}</Chip>
          {s.providers.map((p) => (
            <span key={p.provider} title={p.document} data-testid="overlay-provider">
              <Chip tone={TONE[p.result]}>{p.provider} · {p.result_label.toLowerCase()} · {reviewDay(p.as_of)}</Chip>
            </span>
          ))}
        </div>
      ))}
    </div>
  );
}

function Sectors({ sectors }: { sectors: any }) {
  const rows: any[] = sectors.rows ?? [];
  const points = (v: number | null) => (v == null ? "—" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}`);
  const rest: [string, any][] = [["Unclassified", sectors.unclassified], ["Not filled", sectors.not_filled]];
  return (
    <div className="border-t border-border-soft" data-testid="overlay-sectors">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5">
        <span className="tile-label">Equity by sector</span>
        {sectors.status !== "assessed" && <span title={sectors.reason ?? undefined}><Chip tone="text-warn" testid="overlay-tilt-not-assessed">tilt not assessed</Chip></span>}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
              <th className="px-3 py-1 font-medium">Sector</th>
              <th className="px-3 py-1 text-right font-medium">Model</th>
              <th className="px-3 py-1 text-right font-medium">Restricted</th>
              <th className="px-3 py-1 text-right font-medium">Tilt, points</th>
              <th className="px-3 py-1 text-right font-medium">Held</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft font-mono text-xs tabular-nums">
            {rows.map((r) => (
              <tr key={r.sector} data-testid="overlay-sector">
                <td className="px-3 py-1 font-sans text-ink">{r.sector}</td>
                <td className="px-3 py-1 text-right text-ink">{share(r.model)}</td>
                <td className="px-3 py-1 text-right text-ink">{share(r.restricted)}</td>
                <td className={`px-3 py-1 text-right ${r.tilt ? "text-warn" : "text-ink-muted"}`}>{points(r.tilt)}</td>
                <td className="px-3 py-1 text-right text-ink-muted">{share(r.held)}</td>
              </tr>
            ))}
            {rest.map(([label, v]) => (
              <tr key={label} data-testid="overlay-sector-rest">
                <td className="px-3 py-1 font-sans text-ink-muted">{label}</td>
                <td className="px-3 py-1 text-right text-ink-muted">{share(v?.model)}</td>
                <td className="px-3 py-1 text-right text-ink-muted">{share(v?.restricted)}</td>
                <td className="px-3 py-1 text-right text-ink-muted">—</td>
                <td className="px-3 py-1 text-right text-ink-muted">{share(v?.held)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function NotModelled({ list }: { list?: string[] }) {
  if (!list?.length) return null;
  return <span title={list.join("\n")}><Chip>{list.length} not modelled</Chip></span>;
}

function MandateOverlay({ m }: { m: any }) {
  const required: any[] = m.required_screens ?? [];
  return (
    <CardShell testid="overlay-card">
      <CardHead title={`Overlay · ${m.mandate}`}>
        <Chip tone={m.ips_version ? "text-ink-muted" : "text-warn"}>{m.ips_version ? `IPS v${m.ips_version}` : "no IPS on file"}</Chip>
        {required.map((r) => <Chip key={r.screen} testid="overlay-required">only {r.label}{r.provider ? ` · ${r.provider}` : ""}</Chip>)}
        {m.synthetic && <Chip tone="text-warn">synthetic price</Chip>}
      </CardHead>
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        {(m.restricted ?? []).map((x: string) => <Chip key={`r-${x}`}>restricted {x}</Chip>)}
        {(m.exclusions ?? []).filter((x: string) => !(m.restricted ?? []).includes(x)).map((x: string) => <Chip key={`e-${x}`}>excluded {x}</Chip>)}
        {(m.substitutions ?? []).map((s: any) => (
          <span key={s.for_symbol} title={s.why ?? undefined} data-testid="overlay-substitute">
            <Chip tone={!s.buyable ? "text-warn" : s.applies ? "text-ink" : "text-ink-muted"}>
              {s.buy_symbol} for {s.for_symbol}{!s.buyable ? " · not buyable" : s.applies ? " · in use" : ""}
            </Chip>
          </span>
        ))}
        {(m.tilts ?? []).map((t: any) => (
          <Chip key={t.term} testid="overlay-tilt">
            {t.label} {t.low == null ? "none held" : t.low === t.high ? share(t.low) : `${share(t.low)}-${share(t.high)}`} · {String(t.status).replace("_", " ")}
          </Chip>
        ))}
        {required.length > 0 && <Chip tone="text-ok">{m.counts.compliant} compliant</Chip>}
        {m.counts.restricted > 0 && <Chip tone="text-crit">{m.counts.restricted} restricted</Chip>}
        {m.counts.not_screened > 0 && <Chip tone="text-warn">{m.counts.not_screened} not screened</Chip>}
        {m.counts.disputed > 0 && <Chip tone="text-warn">{m.counts.disputed} disputed</Chip>}
        <NotModelled list={m.not_modelled} />
      </div>
      <div className="divide-y divide-border-soft border-t border-border-soft">
        {(m.holdings ?? []).map((h: any) => (
          <div key={h.symbol} className="px-3 py-1.5" data-testid="overlay-holding" title={h.why ?? undefined}>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="mr-auto font-mono text-xs text-ink">{h.symbol}</span>
              <span className="font-mono text-xs tabular-nums text-ink-muted">{share(h.weight)}</span>
              <Chip tone={TONE[h.state]}>{STATE[h.state] ?? h.state}</Chip>
            </div>
            {h.screens?.length > 0 && <div className="mt-1"><Screens screens={h.screens} /></div>}
          </div>
        ))}
        {(m.holdings ?? []).length === 0 && <div className="px-3 py-1.5"><Chip>no holdings</Chip></div>}
      </div>
      {(m.mix?.lines ?? []).length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="overlay-mix">
          <span className="tile-label mr-1">Model lines ruled out</span>
          {m.mix.lines.map((l: any, i: number) => (
            <span key={`${l.in_place_of}-${i}`} title={l.why ?? undefined}>
              <Chip tone={l.symbol ? "text-ink" : "text-warn"}>{l.in_place_of} {share(l.weight)} → {l.symbol ?? "not filled"}</Chip>
            </span>
          ))}
        </div>
      )}
      {m.restriction_cost && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="overlay-tracking">
          <RestrictionCostChips cost={m.restriction_cost} />
        </div>
      )}
      {m.sectors && <Sectors sectors={m.sectors} />}
    </CardShell>
  );
}

function ProductOverlay({ p }: { p: any }) {
  const split = p.sector_split;
  return (
    <CardShell testid="overlay-card">
      <CardHead title={`Screens · ${p.symbol}`}>
        <Chip>{String(p.asset_class).replace("_", " ")}</Chip>
        {(p.flags ?? []).map((f: string) => (
          <Chip key={f} tone="text-warn">{f.replace("_", " ")} flag{(p.flags_from_screens ?? []).includes(f) ? "" : " · no screen record"}</Chip>
        ))}
        {(p.requiring ?? []).map((r: any) => <Chip key={r.screen}>{r.mandates_holding} holding mandates require {r.label}</Chip>)}
      </CardHead>
      <div className="px-3 py-2"><Screens screens={p.screens ?? []} /></div>
      <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="overlay-split">
        <span className="tile-label mr-1">Sectors</span>
        {split ? (
          <>
            {split.sectors.map((s: any) => <Chip key={s.sector}>{s.sector} {share(s.share)}</Chip>)}
            <Chip tone={split.unclassified > 0 ? "text-warn" : "text-ink-muted"}>unclassified {share(split.unclassified)}</Chip>
            <span title={split.document}><Chip>{reviewDay(split.as_of)}</Chip></span>
          </>
        ) : <Chip tone="text-warn">not recorded</Chip>}
        <NotModelled list={p.not_modelled} />
      </div>
    </CardShell>
  );
}

function FirmOverlay({ f }: { f: any }) {
  return (
    <CardShell testid="overlay-card">
      <CardHead title="Screens on file">
        <Chip>{f.instruments.length} instruments</Chip>
        {f.disagreements > 0 && <Chip tone="text-warn">{f.disagreements} disagreements</Chip>}
        <NotModelled list={f.not_modelled} />
      </CardHead>
      <div className="divide-y divide-border-soft">
        {f.instruments.map((i: any) => (
          <div key={i.symbol} className="px-3 py-1.5" data-testid="overlay-instrument" title={i.name}>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="mr-auto font-mono text-xs text-ink">{i.symbol}</span>
              <Chip>{i.sector_split ? "sectors recorded" : "no sector split"}</Chip>
            </div>
            <div className="mt-1"><Screens screens={i.screens} /></div>
          </div>
        ))}
        {f.instruments.length === 0 && <div className="px-3 py-2"><Chip tone="text-warn">nothing recorded</Chip></div>}
      </div>
      {(f.mandates ?? []).length > 0 && (
        <div className="flex flex-wrap gap-1.5 border-t border-border-soft px-3 py-2">
          {f.mandates.map((m: any) => (
            <Chip key={m.mandate_id} testid="overlay-mandate">{m.mandate} · {m.required_screens.map((r: any) => r.label).join(", ")}</Chip>
          ))}
        </div>
      )}
    </CardShell>
  );
}

export function ValuesOverlayCard({ result }: { result: any }) {
  if (result.view === "mandate") return <MandateOverlay m={result} />;
  if (result.view === "product") return <ProductOverlay p={result} />;
  if (result.view === "firm") return <FirmOverlay f={result} />;
  return (
    <div className="flex flex-col gap-2" data-testid="overlay-household">
      {(result.mandates ?? []).map((m: any) => <MandateOverlay key={m.mandate_id} m={m} />)}
      {(result.mandates ?? []).length === 0 && <CardShell testid="overlay-card"><CardHead title={`Overlay · ${result.household}`}><Chip>no active mandate</Chip></CardHead></CardShell>}
    </div>
  );
}
