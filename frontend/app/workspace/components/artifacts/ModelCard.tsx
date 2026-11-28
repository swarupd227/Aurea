"use client";

import { money, pct } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

// B-431: model portfolios as versioned, committee-approved products. Figures, tables and chips only: a person's case,
// reason or document is the title of its chip. "none on file" is said where there is none.

const Chip = ({ children, tone = "text-ink-muted", title, testid }: { children: React.ReactNode; tone?: string; title?: string; testid?: string }) => (
  <span className={`chip ${tone}`} title={title} data-testid={testid}>{children}</span>
);

const STATE_TONE: Record<string, string> = { governed: "text-ok", retiring: "text-warn", retired: "text-ink-muted", ungoverned: "text-warn" };
const STATUS_TONE: Record<string, string> = { approved: "text-ok", pending: "text-warn", rejected: "text-crit", superseded: "text-ink-muted" };
const SHELF_TONE: Record<string, string> = { approved: "text-ok", watch: "text-warn", closed: "text-crit", not_reviewed: "text-ink-muted" };

const words = (s: string | null | undefined) => String(s ?? "").replace(/_/g, " ");

function Tile({ label, value, tone = "text-ink", title }: { label: string; value: React.ReactNode; tone?: string; title?: string }) {
  return (
    <div className="min-w-0" title={title}>
      <div className="tile-label">{label}</div>
      <div className={`truncate font-mono text-xs tabular-nums ${tone}`}>{value}</div>
    </div>
  );
}

function vintageOf(version: number | null | undefined, vintage: string | null | undefined) {
  if (version == null) return "none on file";
  return vintage ? `${vintage} · v${version}` : `v${version} · no vintage name`;
}

function Coverage({ cover }: { cover: any }) {
  const residue: any[] = cover?.residue ?? [];
  return (
    <div className="border-t border-border-soft px-3 py-2" data-testid="model-coverage">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="tile-label mr-auto">Inside approved versions</span>
        <Chip tone={cover?.share == null ? "text-warn" : "text-ink"}>{cover?.share == null ? "not assessed" : pct(cover.share, 0)}</Chip>
        <Chip>{money(cover?.covered_value, cover?.currency)} of {money(cover?.total_value, cover?.currency)}</Chip>
        <Chip>{cover?.covered_mandates ?? 0} of {cover?.mandates ?? 0} mandates</Chip>
        {cover?.left_out_accounts > 0 && <Chip tone="text-warn">{cover.left_out_accounts} accounts in another currency left out</Chip>}
      </div>
      {residue.length > 0 && (
        <div className="mt-1.5 divide-y divide-border-soft">
          {residue.map((r) => (
            <div key={r.mandate_id} className="flex flex-wrap items-center gap-1.5 py-1" data-testid="model-residue" title={r.household ?? undefined}>
              <span className="mr-auto min-w-0 truncate text-xs text-ink">{r.mandate}</span>
              {r.model && <Chip>{r.model}</Chip>}
              <Chip tone="text-warn">{r.why}</Chip>
              <span className="font-mono text-xs tabular-nums text-ink">{money(r.value, cover?.currency)}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function ModelList({ result, onSelect }: { result: any; onSelect?: (id: string) => void }) {
  const rows: any[] = result.models ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="model-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Models</div>
        <div className="flex flex-wrap gap-1.5">
          <Chip>{rows.length} models</Chip>
          <Chip>{rows.filter((r) => r.state === "governed" || r.state === "retiring").length} governed</Chip>
          {rows.some((r) => r.pending) && <Chip tone="text-warn">{rows.filter((r) => r.pending).length} awaiting decision</Chip>}
          {rows.some((r) => r.review_overdue) && <Chip tone="text-crit">{rows.filter((r) => r.review_overdue).length} review overdue</Chip>}
        </div>
      </div>
      <div className="divide-y divide-border-soft">
        {rows.map((m) => {
          const body = (
            <>
              <span className="mr-auto min-w-0 truncate text-xs font-medium text-ink">{m.name}</span>
              <Chip tone={STATE_TONE[m.state]}>{m.state}</Chip>
              {m.label && <Chip tone="text-ink" title={m.approved_on ? `approved ${reviewDay(m.approved_on)}` : undefined}>{m.label}</Chip>}
              {m.demonstration && <Chip tone="text-warn">demonstration</Chip>}
              {m.label && <Chip>vintage {vintageOf(m.assumption_version, m.vintage)}</Chip>}
              {m.pending && <Chip tone="text-warn" title={`proposed by ${m.pending.proposed_by}`}>{m.pending.label} pending · {m.pending.change_label}</Chip>}
              <Chip>{m.followers} follow · {money(m.value, result.currency)}</Chip>
              {m.review_due && <Chip tone={m.review_overdue ? "text-crit" : "text-ink-muted"}>review {reviewDay(m.review_due)}</Chip>}
            </>
          );
          return onSelect ? (
            <button key={m.model_id} type="button" className="flex w-full flex-wrap items-center gap-1.5 px-3 py-2 text-left hover:bg-border-soft" data-testid="model-row" onClick={() => onSelect(m.model_id)}>
              {body}
            </button>
          ) : (
            <div key={m.model_id} className="flex flex-wrap items-center gap-1.5 px-3 py-2" data-testid="model-row">{body}</div>
          );
        })}
      </div>
      <Coverage cover={result.coverage} />
    </div>
  );
}

function Pending({ pending, currency }: { pending: any; currency: string }) {
  const f = pending.figures ?? {};
  const lines: any[] = f.lines ?? [];
  return (
    <div className="border-t border-border-soft px-3 py-2" data-testid="model-pending">
      <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
        <span className="tile-label mr-auto">Awaiting decision</span>
        <Chip tone="text-warn">{pending.label}</Chip>
        <Chip>{pending.change_label}</Chip>
        <Chip>{pending.proposed_by} · {reviewDay(pending.proposed_on)}</Chip>
        <Chip title={pending.pack}>pack: {pending.pack_document}</Chip>
        <Chip>vintage {vintageOf(pending.assumption_version, pending.vintage)}</Chip>
        {pending.demonstration && <Chip tone="text-warn">demonstration</Chip>}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-ink-muted"><th className="py-1 pr-3 font-normal">Line</th><th className="py-1 pr-3 text-right font-normal">Now</th><th className="py-1 pr-3 text-right font-normal">Proposed</th><th className="py-1 font-normal">Shelf</th></tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {lines.map((l) => (
              <tr key={`${l.asset_class}-${l.symbol}`} title={l.name ?? undefined}>
                <td className="py-1 pr-3"><span className="font-mono text-ink">{l.symbol ?? "cash"}</span> <span className="text-ink-muted">{words(l.asset_class)}</span>
                  {l.role && <> <Chip>{l.role}</Chip></>}{l.substitute && <> <Chip>sub {l.substitute}</Chip></>}{l.band != null && <> <Chip>band {pct(l.band)}</Chip></>}</td>
                <td className="py-1 pr-3 text-right font-mono tabular-nums text-ink-muted">{pct(l.from)}</td>
                <td className={`py-1 pr-3 text-right font-mono tabular-nums ${l.from !== l.to ? "text-warn" : "text-ink"}`}>{pct(l.to)}</td>
                <td className="py-1">{l.shelf && <Chip tone={SHELF_TONE[l.shelf]} title={l.barred ?? undefined}>{words(l.shelf)}</Chip>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-1.5 flex flex-wrap gap-1.5">
        <Chip>band {pct(pending.previous_drift_band)} → {pct(pending.drift_band)}</Chip>
        <Chip>{f.followers ?? 0} follow · {money(f.value, currency)}</Chip>
        {f.followers_under_ips > 0 && <Chip tone="text-warn">{f.followers_under_ips} under an IPS: class weights unchanged</Chip>}
        <Chip>equity {pct(f.equity)}{f.lowest_equity_ceiling != null ? ` / ceiling ${pct(f.lowest_equity_ceiling, 0)}` : ""}</Chip>
      </div>
    </div>
  );
}

function ModelDetail({ result }: { result: any }) {
  const now = result.in_force;
  const lines: any[] = result.lines ?? [];
  const watched = result.monitoring ?? {};
  const review = result.review;
  const vintage = result.vintage ?? {};
  const plan = result.retirement;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="model-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="min-w-0 truncate text-sm font-medium text-ink" title={result.description ?? undefined}>{result.name}</div>
        <div className="flex flex-wrap gap-1.5">
          <Chip tone={STATE_TONE[result.state]} testid="model-state">{result.state}</Chip>
          {now ? <Chip tone="text-ink" title={`minutes: ${now.minutes}`}>{now.label} · {reviewDay(now.decided_on)}</Chip> : <Chip tone="text-warn">no approved version</Chip>}
          {now?.demonstration && <Chip tone="text-warn">demonstration</Chip>}
          {result.retired_on && <Chip>retired {reviewDay(result.retired_on)}</Chip>}
        </div>
      </div>
      <div className="grid grid-cols-2 gap-2 border-b border-border-soft px-3 py-2 sm:grid-cols-3">
        <Tile label="Approved by" value={now?.decided_by ?? "—"} title={now ? `proposed by ${now.proposed_by}` : undefined} />
        <Tile label="Vintage" value={now ? vintageOf(vintage.built_on_version, vintage.built_on) : "—"} tone={vintage.moved_on ? "text-warn" : "text-ink"}
          title={vintage.moved_on ? `assumptions are now at v${vintage.latest_version}` : undefined} />
        <Tile label="Band" value={pct(result.drift_band)} />
        <Tile label="Followers" value={`${watched.followers ?? 0} · ${money(watched.value, result.currency)}`} />
        <Tile label="Outside band" value={`${watched.outside_band ?? 0}${watched.under_ips ? ` · ${watched.under_ips} on IPS` : ""}`} tone={watched.outside_band ? "text-warn" : "text-ink"} />
        <Tile label="Next review" value={review ? reviewDay(review.next_due) : "—"} tone={review?.overdue ? "text-crit" : "text-ink"} title={review?.last_on ? `last ${reviewDay(review.last_on)}` : undefined} />
      </div>
      <div className="overflow-x-auto px-3 py-2">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-ink-muted"><th className="py-1 pr-3 font-normal">Line</th><th className="py-1 pr-3 text-right font-normal">Target</th><th className="py-1 pr-3 text-right font-normal">Held</th><th className="py-1 font-normal">Shelf</th></tr>
          </thead>
          <tbody className="divide-y divide-border-soft">
            {lines.map((l, i) => (
              <tr key={`${l.asset_class}-${l.symbol ?? i}`} data-testid="model-line" title={l.name ?? undefined}>
                <td className="py-1 pr-3"><span className="font-mono text-ink">{l.symbol ?? "no scheme named"}</span> <span className="text-ink-muted">{words(l.asset_class)}</span>
                  {l.role && <> <Chip>{l.role}</Chip></>}{l.substitute_symbol && <> <Chip>sub {l.substitute_symbol}</Chip></>}{l.band != null && <> <Chip>band {pct(l.band)}</Chip></>}</td>
                <td className="py-1 pr-3 text-right font-mono tabular-nums text-ink">{pct(l.target_weight)}</td>
                <td className="py-1 pr-3 text-right font-mono tabular-nums text-ink-muted">{pct(l.held_weight)}</td>
                <td className="py-1">{l.shelf && <Chip tone={l.barred ? "text-crit" : SHELF_TONE[l.shelf]} title={l.barred ?? undefined}>{l.barred ? "no new money" : words(l.shelf)}</Chip>}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {watched.off_model_share != null && <Chip tone={watched.off_model_value ? "text-warn" : "text-ink-muted"}>outside the model {money(watched.off_model_value, result.currency)} · {pct(watched.off_model_share)}</Chip>}
          <Chip>IPS outranks the model</Chip>
          {(result.not_enforced ?? []).length > 0 && <Chip tone="text-warn" title={result.not_enforced.join("\n")}>line bands and substitutes not enforced</Chip>}
        </div>
      </div>
      {result.pending && <Pending pending={result.pending} currency={result.currency} />}
      {plan && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft px-3 py-2" data-testid="model-retirement">
          <span className="tile-label mr-auto">Retirement plan</span>
          <Chip title={plan.reason ?? undefined}>{plan.by} · {reviewDay(plan.on)}</Chip>
          <Chip title={plan.document}>minutes</Chip>
          <Chip tone="text-warn">{plan.move_by ? `move by ${reviewDay(plan.move_by)}` : "no move date"}</Chip>
          <Chip>{plan.successor ? `successor ${plan.successor}` : "no successor named"}</Chip>
          <Chip>{watched.followers ?? 0} still follow</Chip>
        </div>
      )}
      {(result.versions ?? []).length > 0 && (
        <div className="border-t border-border-soft px-3 py-2">
          <div className="tile-label mb-1">Versions</div>
          <div className="divide-y divide-border-soft">
            {result.versions.map((v: any) => (
              <div key={v.version_id} className="flex flex-wrap items-center gap-1.5 py-1" data-testid="model-version" title={v.pack}>
                <span className="mr-auto font-mono text-xs text-ink">{v.label}</span>
                <Chip tone={STATUS_TONE[v.status]}>{v.status}</Chip>
                <Chip>{v.change_label}</Chip>
                <Chip>vintage {vintageOf(v.assumption_version, v.vintage)}</Chip>
                <Chip title={v.pack_document}>proposed {v.proposed_by} · {reviewDay(v.proposed_on)}</Chip>
                {v.decided_by && <Chip title={[v.minutes, v.reason].filter(Boolean).join("\n") || undefined}>{v.status === "rejected" ? "rejected" : "approved"} {v.decided_by} · {reviewDay(v.decided_on)}</Chip>}
              </div>
            ))}
          </div>
        </div>
      )}
      {(result.reviews ?? []).length > 0 && (
        <div className="border-t border-border-soft px-3 py-2">
          <div className="tile-label mb-1">Quarterly reviews</div>
          <div className="divide-y divide-border-soft">
            {result.reviews.map((r: any, i: number) => (
              <div key={`${r.on}-${i}`} className="flex flex-wrap items-center gap-1.5 py-1" data-testid="model-review" title={r.note ?? undefined}>
                <span className="mr-auto font-mono text-xs text-ink">{reviewDay(r.on)}</span>
                <Chip tone={r.outcome === "change_needed" ? "text-warn" : "text-ok"}>{words(r.outcome)}</Chip>
                <Chip title={r.document}>{r.by}</Chip>
                <Chip>{r.figures?.outside_band ?? 0} of {r.figures?.followers ?? 0} outside band</Chip>
                {r.figures?.off_model_share != null && <Chip>{pct(r.figures.off_model_share)} outside the model</Chip>}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function ModelCard({ result, onSelect }: { result: any; onSelect?: (id: string) => void }) {
  return result.kind === "models" ? <ModelList result={result} onSelect={onSelect} /> : <ModelDetail result={result} />;
}
