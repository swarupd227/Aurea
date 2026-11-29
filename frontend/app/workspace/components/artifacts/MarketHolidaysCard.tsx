import { reviewDay } from "./ReviewsCard";

// Exchange, settlement and fund holidays as a person recorded them from the circulars (B-468): figures, tables and chips only.

const SHOWN = 8;

export interface HolidayDay {
  day: string;
  name: string | null;
  circular: string;
  weekday: string;
  weekend: boolean;
  past: boolean;
}

export interface HolidayYear {
  year: number;
  count: number;
  weekday_count: number;
  days: HolidayDay[];
  version: number;
  document: string;
  circular_on: string;
  recorded_by: string;
  recorded_on: string;
  reason: string | null;
}

export interface HolidayCalendar {
  calendar: string;
  label: string;
  moves: string;
  years: HolidayYear[];
  coverage: { year: number; recorded: boolean }[];
}

/** Every date on file that a record moves. */
function Moves({ rows }: { rows: any[] }) {
  if (rows.length === 0) return <div className="border-t border-border-soft px-3 py-1.5"><span className="chip text-ink-muted" data-testid="holiday-moves-none">no date on file moves</span></div>;
  return (
    <div className="overflow-x-auto border-t border-border-soft" data-testid="holiday-moves">
      <table className="w-full text-xs">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wide text-ink-muted">
            <th className="px-3 py-1.5 font-medium">Moved</th>
            <th className="px-3 py-1.5 font-medium">Record</th>
            <th className="px-3 py-1.5 text-right font-medium">Was · now</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {rows.map((m, i) => (
            <tr key={i}>
              <td className="px-3 py-1 text-ink-muted">{m.what}</td>
              <td className="px-3 py-1 text-ink">{m.subject}</td>
              <td className="px-3 py-1 text-right font-mono tabular-nums text-ink-muted">{m.from ?? "—"} · <span className="text-ink">{m.to ?? "—"}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The lists on file, calendar by calendar. `all` shows every day; the conversation's card shows the first few of each list. */
export function MarketHolidaysBody({ calendars, all = false }: { calendars: HolidayCalendar[]; all?: boolean }) {
  return (
    <div className="divide-y divide-border-soft">
      {calendars.map((c) => (
        <div key={c.calendar} className="px-3 py-2" data-testid="holiday-calendar">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-auto text-sm text-ink" title={c.moves}>{c.label}</span>
            {c.coverage.map((cover) => (
              <span key={cover.year} className={`chip tabular-nums ${cover.recorded ? "text-ok" : "text-warn"}`} data-testid="holiday-coverage">
                {cover.year} {cover.recorded ? "recorded" : "not recorded: weekdays"}
              </span>
            ))}
          </div>
          {c.years.map((y) => (
            <div key={y.year} className="mt-2" data-testid="holiday-year">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="chip tabular-nums text-ink">{y.year}</span>
                <span className="chip tabular-nums text-ink-muted" title={`${y.weekday_count} on a weekday`}>{y.count} day{y.count === 1 ? "" : "s"}</span>
                <span className="chip max-w-full truncate text-ink-muted" title={`${y.document}. Recorded by ${y.recorded_by} on ${y.recorded_on}${y.reason ? `: ${y.reason}` : ""}`}>
                  {y.document} · {reviewDay(y.circular_on)}
                </span>
                {y.version > 1 && <span className="chip tabular-nums text-ink-muted" title={y.reason ?? undefined}>version {y.version}</span>}
              </div>
              {y.days.length > 0 && (
                <div className="mt-1 overflow-x-auto">
                  <table className="w-full text-xs">
                    <tbody className="divide-y divide-border-soft">
                      {(all ? y.days : y.days.slice(0, SHOWN)).map((d) => (
                        <tr key={d.day} title={d.circular} data-testid="holiday-day">
                          <td className={`py-1 pr-3 font-mono tabular-nums ${d.past ? "text-ink-muted" : "text-ink"}`}>{d.day}</td>
                          <td className="py-1 pr-3 text-ink-muted">{d.weekday}</td>
                          <td className="py-1 pr-3 text-ink">{d.name ?? "—"}</td>
                          <td className="py-1 text-right">{d.weekend && <span className="chip text-ink-muted">weekend</span>}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {!all && y.days.length > SHOWN && <div className="py-1 text-xs text-ink-muted">+{y.days.length - SHOWN} more</div>}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

export function MarketHolidaysCard({ result }: { result: any }) {
  const recorded = result.recorded;
  const calendars: HolidayCalendar[] = (result.calendars ?? []).filter((c: HolidayCalendar) => !recorded || c.calendar === recorded.calendar);
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="market-holidays-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Market holidays</div>
        <div className="flex flex-wrap gap-1.5">
          {recorded && <span className="chip tabular-nums text-ok" data-testid="holiday-recorded">recorded {recorded.year} · {recorded.count} day{recorded.count === 1 ? "" : "s"}</span>}
          {!result.applies && <span className="chip text-ink-muted">Indian firms only</span>}
          {result.applies && <span className="chip text-ink-muted" title={result.note}>from circulars a person recorded</span>}
        </div>
      </div>
      <MarketHolidaysBody calendars={calendars} />
      {recorded && <Moves rows={result.effects ?? []} />}
    </div>
  );
}
