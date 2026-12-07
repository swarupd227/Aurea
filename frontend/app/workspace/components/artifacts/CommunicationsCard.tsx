import { who } from "@/lib/format";
import { RetentionChip } from "./AdvicePracticeCard";
import { reviewDay } from "./ReviewsCard";

const DUE_TONE: Record<string, string> = { overdue: "text-crit", due_soon: "text-warn", current: "text-ok", no_cycle: "text-warn" };
const SHOWN = 6;

/** Records of advice given outside Astra, and who owes an attestation on the firm's stated cycle. */
export function CommsFigures({ result }: { result: any }) {
  const c = result.counts;
  const tiles: [string, string, string, string][] = [
    ["Advice outside Astra", String(c.records), `${c.on_advice_file} on the advice file`, "comms-records"],
  ];
  if (result.attestations_shown) {
    tiles.push(
      ["Attestations overdue", result.cycle ? String(c.overdue) : "not assessed", result.cycle ? `every ${result.cycle.months} months` : "no cycle recorded", "comms-overdue"],
      ["Never attested", String(c.never_attested), `${c.exceptions} say not all on record`, "comms-never"],
    );
  }
  return (
    <div className={`grid grid-cols-1 gap-px bg-border-soft ${tiles.length > 1 ? "cq-md:grid-cols-3" : ""}`} data-testid="comms-figures">
      {tiles.map(([label, value, detail, id]) => (
        <div key={label} className="bg-surface px-3 py-2" data-testid={id}>
          <div className="tile-label">{label}</div>
          <div className={`font-mono text-lg tabular-nums ${value === "not assessed" || (id === "comms-overdue" && c.overdue > 0) || (id === "comms-never" && c.never_attested > 0) ? "text-warn" : "text-ink"}`}>{value}</div>
          <div className="text-[11px] tabular-nums text-ink-muted">{detail}</div>
        </div>
      ))}
    </div>
  );
}

export function CommsRecordRow({ r }: { r: any }) {
  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="comms-record">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="mr-auto min-w-0 text-sm text-ink">
          <span className="font-mono text-xs">{r.reference}</span> · {r.household}{r.person ? ` · ${r.person}` : ""}
        </span>
        {r.set_aside && <span className="chip text-warn" title={r.set_aside.reason}>set aside</span>}
        <span className="chip text-ink">{r.channel_label}</span>
        <span className="chip tabular-nums text-ink-muted">{reviewDay(r.happened_on)}</span>
      </div>
      <div className={`break-words text-xs ${r.set_aside ? "text-ink-muted line-through" : "text-ink"}`}>{r.advised}</div>
      <div className="flex flex-wrap gap-1.5">
        <span className="chip text-ink-muted">{who(r.given_by)}</span>
        <span className="chip text-ink-muted" data-testid="comms-stored">{r.stored_form_label}: {r.stored_at}</span>
        <span className={`chip ${r.on_advice_file ? "text-ok" : "text-ink-muted"}`}>{r.on_advice_file ? "on advice file" : "not on advice file"}</span>
        {r.keep_until && <span className="chip tabular-nums text-ink-muted" data-testid="comms-keep">keep to {reviewDay(r.keep_until)}</span>}
      </div>
    </div>
  );
}

export function CommsPeople({ people }: { people: any[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid="comms-people">
        <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted"><th className="px-3 py-1.5 font-medium">Person</th><th className="px-3 py-1.5 font-medium">Advice outside Astra</th><th className="px-3 py-1.5 font-medium">Last attestation</th><th className="px-3 py-1.5 font-medium text-right">Next</th></tr></thead>
        <tbody className="divide-y divide-border-soft">
          {people.map((p) => (
            <tr key={p.user_id}>
              <td className="px-3 py-1.5 text-ink">{p.name}</td>
              <td className="px-3 py-1.5 font-mono tabular-nums text-ink-muted">{p.records} on record</td>
              <td className={`px-3 py-1.5 ${p.answer === "not_all" ? "text-warn" : "text-ink-muted"}`}>
                {p.answer_label}{p.attested_to ? ` · to ${reviewDay(p.attested_to)}` : ""}
                {p.gaps.length > 0 && <span className="ml-1.5 chip text-warn">{p.gaps.length} {p.gaps.length === 1 ? "gap" : "gaps"}</span>}
              </td>
              <td className={`px-3 py-1.5 text-right tabular-nums whitespace-nowrap ${DUE_TONE[p.state]}`}>
                {p.due_on ? `${p.state === "overdue" ? "overdue" : "due"} ${reviewDay(p.due_on)}` : "no due day"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function CommsAttestations({ rows }: { rows: any[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs" data-testid="comms-attestations">
        <thead><tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted"><th className="px-3 py-1.5 font-medium">Attestation</th><th className="px-3 py-1.5 font-medium">Person</th><th className="px-3 py-1.5 font-medium">Period</th><th className="px-3 py-1.5 font-medium">Answer</th><th className="px-3 py-1.5 font-medium text-right">Retention</th></tr></thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((a) => (
            <tr key={a.reference} className={a.set_aside ? "line-through" : ""} title={a.exceptions ?? a.set_aside?.reason ?? undefined}>
              <td className="px-3 py-1.5 font-mono text-ink-muted">{a.reference}</td>
              <td className="px-3 py-1.5 text-ink">{a.name}</td>
              <td className="px-3 py-1.5 tabular-nums text-ink-muted">{reviewDay(a.from)} – {reviewDay(a.to)}</td>
              <td className={`px-3 py-1.5 ${a.answer === "not_all" ? "text-warn" : "text-ink-muted"}`}>
                {a.answer_label}
                {a.added_since > 0 && <span className="ml-1.5 chip text-warn">{a.added_since} added since</span>}
              </td>
              <td className="px-3 py-1.5 text-right tabular-nums whitespace-nowrap text-ink-muted">{a.keep_until ? `keep to ${reviewDay(a.keep_until)}` : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function CommsChips({ result }: { result: any }) {
  return (
    <>
      <span className="chip text-ink-muted">call and chat capture not connected</span>
      <span className="chip text-ink-muted">not on record does not mean not said</span>
      <RetentionChip retention={result.retention} />
    </>
  );
}

export function CommunicationsCard({ result }: { result: any }) {
  const rows: any[] = result.records;
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="comms-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">{result.household ? `Communications · ${result.household}` : "Communications record"}</div>
        <div className="flex flex-wrap gap-1.5"><CommsChips result={result} /></div>
      </div>
      <CommsFigures result={result} />
      {result.people.length > 0 && <div className="border-t border-border-soft"><CommsPeople people={result.people} /></div>}
      {rows.length === 0 ? (
        <div className="border-t border-border-soft px-3 py-2"><span className="chip text-warn" data-testid="comms-empty">nothing on record</span></div>
      ) : (
        <div className="divide-y divide-border-soft border-t border-border-soft">
          {rows.slice(0, SHOWN).map((r) => <CommsRecordRow key={r.reference} r={r} />)}
          {result.total > SHOWN && <div className="px-3 py-2"><span className="chip text-ink-muted">+{result.total - SHOWN} more</span></div>}
        </div>
      )}
    </div>
  );
}
