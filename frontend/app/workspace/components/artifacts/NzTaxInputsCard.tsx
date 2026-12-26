/** What is on file for one person's New Zealand tax report, as a person recorded it from a document
 * (aurea_core/nz_tax_inputs.py, B-714): the prescribed investor rate, the KiwiSaver and employer rates, and each
 * property with its title registration date. Figures and chips; a figure not on file says so. */
import { money, who } from "@/lib/format";
import { reviewDay } from "./ReviewsCard";

const pct = (v: number | null | undefined) => (v == null ? "not on file" : `${v}%`);

export function NzTaxInputsCard({ result }: { result: any }) {
  const properties: any[] = Array.isArray(result.properties) ? result.properties : [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="nz-tax-inputs-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">NZ tax inputs · {result.person}</div>
        <span className="chip text-ink-muted">from the document</span>
        {result.document && <span className="chip max-w-full whitespace-normal text-left text-ink-muted" data-testid="nz-tax-document">{result.document}</span>}
        {result.recorded_by && <span className="chip text-ink-muted" title={result.document}>{who(result.recorded_by)} · {reviewDay(result.recorded_on)}</span>}
      </div>
      <div className="flex flex-wrap gap-1.5 px-3 py-2">
        <span className={`chip tabular-nums ${result.pir_pct == null ? "text-warn" : "text-ink"}`}>PIR {pct(result.pir_pct)}</span>
        <span className={`chip tabular-nums ${result.kiwisaver_rate_pct == null ? "text-ink-muted" : "text-ink"}`}>KiwiSaver {pct(result.kiwisaver_rate_pct)}</span>
        {result.kiwisaver_temporary_reduction && <span className="chip text-ink-muted">temporary reduction</span>}
        <span className={`chip tabular-nums ${result.employer_rate_pct == null ? "text-ink-muted" : "text-ink"}`}>employer {pct(result.employer_rate_pct)}</span>
      </div>
      {properties.length > 0 && (
        <table className="w-full border-t border-border-soft text-sm">
          <tbody className="divide-y divide-border-soft">
            {properties.map((p) => (
              <tr key={p.address} data-testid="nz-tax-property">
                <td className="min-w-[8rem] px-3 py-1.5 text-ink">{p.address}</td>
                <td className="px-3 py-1.5">
                  <div className="flex flex-wrap justify-end gap-1">
                    {p.title_registered_on
                      ? <span className="chip tabular-nums text-ink-muted">title registered {reviewDay(p.title_registered_on)}</span>
                      : <span className="chip text-warn">title date not on file</span>}
                    {p.main_home != null && <span className="chip text-ink-muted">{p.main_home ? "main home" : "not the main home"}</span>}
                  </div>
                </td>
                <td className="whitespace-nowrap px-3 py-1.5 text-right font-mono text-xs tabular-nums text-ink-muted">
                  {p.value == null ? "" : money(p.value, "NZD")}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
