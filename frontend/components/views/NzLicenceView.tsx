"use client";

import { Card, Empty, Spinner, StatTile } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import {
  DimsRows, LimitChips, LimitRows, NzLicenceRows, RegisterChips, RegisterRows, day,
} from "@/app/workspace/components/artifacts/NzLicenceCard";
import {
  CalendarChips, CalendarRows, ComplaintChips, ComplaintRows, IncidentChips, IncidentRows, LevyRows, Notes, OutsourcingChips,
  OutsourcingRows, RequestChips, RequestRows, SchemeChips,
} from "@/app/workspace/components/artifacts/NzRegistersCard";
import { ViewHeader } from "./ViewHeader";

/** New Zealand: the licences on file, each DIMS mandate's five documents and investment authority, the limit breaks
 * with their two clocks, and the adviser register. Reads only: every record is made in the conversation, behind its
 * Confirm card. It shows what is recorded and never that the firm complies. */
export function NzLicenceView() {
  const { data, loading } = useApi<any>("/api/licences/nz");
  // The registers beside the licences (B-735 to B-737, B-795): each section is there only for a role that reads it.
  const { data: reg } = useApi<any>("/api/licences/nz/registers");
  const dims: any[] = data?.dims ?? [];
  const waiting: any[] = data?.awaiting_consent ?? [];
  const closed = dims.filter((d) => !d.open).length;

  return (
    <div className="view-container" data-testid="nz-licence-view">
      <ViewHeader
        title="Licences & FMA"
        meta={data?.applies ? <span className="chip text-ink-muted">As recorded · <span className="font-mono tabular-nums">{day(data.as_of)}</span></span> : null}
      />
      {loading && <Spinner />}
      {!loading && !data?.applies && <Empty>Not a New Zealand firm</Empty>}

      {data?.applies && (
        <>
          <div className="mb-5 grid grid-cols-2 gap-3 cq-sm:grid-cols-4" data-testid="nz-licence-summary">
            <StatTile label="Licences on file" value={(data.licences ?? []).length} accent={(data.licences ?? []).length ? undefined : "warn"} />
            <StatTile label="DIMS mandates open" value={dims.length ? `${dims.length - closed} / ${dims.length}` : "—"} accent={closed ? "warn" : undefined} />
            <StatTile label="Waiting for a client" value={waiting.length} />
            <StatTile label="Breaks past working days" value={data.limits?.counts?.report_due ?? "—"} accent={data.limits?.counts?.report_due ? "crit" : undefined} />
          </div>

          <Card className="!p-0">
            <div className="px-3 py-2 text-sm font-semibold text-ink">Licences</div>
            <NzLicenceRows view={data} />
          </Card>

          {dims.length > 0 && (
            <Card className="mt-4 !p-0" data-testid="nz-licence-dims">
              <div className="px-3 py-2 text-sm font-semibold text-ink">DIMS mandates · {dims.length}</div>
              <DimsRows mandates={dims} />
            </Card>
          )}

          {waiting.length > 0 && (
            <Card className="mt-4 !p-0" data-testid="nz-licence-waiting">
              <div className="px-3 py-2 text-sm font-semibold text-ink">Waiting for a client's answer · {waiting.length}</div>
              <table className="w-full text-[11px]">
                <thead>
                  <tr className="text-left text-ink-faint">
                    <th className="px-3 py-1 font-normal">Client</th>
                    <th className="py-1 font-normal">Proposal</th>
                    <th className="px-3 py-1 text-right font-normal">Orders</th>
                  </tr>
                </thead>
                <tbody>
                  {waiting.map((w) => (
                    <tr key={w.recommendation_id} className="border-t border-border-soft">
                      <td className="px-3 py-1 text-ink">{w.subject}</td>
                      <td className="py-1 text-ink-muted">{w.title}</td>
                      <td className="px-3 py-1 text-right font-mono tabular-nums text-ink-muted">{(w.orders ?? []).length}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          )}

          {data.limits?.applies && (
            <Card className="mt-4 !p-0" data-testid="nz-licence-limits">
              <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
                <span className="mr-auto text-sm font-semibold text-ink">Limit breaks</span>
                <LimitChips view={data.limits} />
              </div>
              <LimitRows view={data.limits} />
            </Card>
          )}

          {data.register?.applies && (
            <Card className="mt-4 !p-0" data-testid="nz-licence-register">
              <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
                <span className="mr-auto text-sm font-semibold text-ink">Adviser register</span>
                <RegisterChips counts={data.register.counts} />
              </div>
              <RegisterRows people={data.register.people ?? []} />
            </Card>
          )}

          {reg?.applies && (
            <>
              <Card className="mt-4 !p-0" data-testid="nz-registration">
                <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
                  <span className="mr-auto text-sm font-semibold text-ink">Registration details</span>
                  <SchemeChips scheme={reg.registration?.scheme} />
                  <span className={`chip ${reg.registration?.confirmation?.state === "on_file" ? "text-ink" : "text-warn"}`}>
                    FSPR filing month · {reg.registration?.confirmation?.state === "on_file" ? reg.registration.confirmation.month_name : "not on file"}
                  </span>
                </div>
              </Card>

              {reg.calendar?.applies && (
                <Card className="mt-4 !p-0" data-testid="nz-calendar">
                  <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
                    <span className="mr-auto text-sm font-semibold text-ink">Compliance calendar</span>
                    <CalendarChips view={reg.calendar} />
                  </div>
                  <CalendarRows view={reg.calendar} />
                  <div className="border-t border-border-soft px-3 py-2 text-sm font-semibold text-ink">Fees and levies</div>
                  <LevyRows levies={reg.calendar.levies} />
                  <Notes notes={reg.calendar.notes} />
                </Card>
              )}

              {reg.complaints?.applies && (
                <Card className="mt-4 !p-0" data-testid="nz-complaints">
                  <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
                    <span className="mr-auto text-sm font-semibold text-ink">Complaints</span>
                    <ComplaintChips view={reg.complaints} />
                  </div>
                  <ComplaintRows view={reg.complaints} />
                  <Notes notes={reg.complaints.notes} />
                </Card>
              )}

              {reg.incidents?.applies && (
                <Card className="mt-4 !p-0" data-testid="nz-incidents">
                  <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
                    <span className="mr-auto text-sm font-semibold text-ink">Incidents and breaches</span>
                    <IncidentChips view={reg.incidents} />
                  </div>
                  <IncidentRows view={reg.incidents} />
                  <Notes notes={reg.incidents.notes} />
                </Card>
              )}

              {reg.outsourcing?.applies && (
                <Card className="mt-4 !p-0" data-testid="nz-outsourcing">
                  <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
                    <span className="mr-auto text-sm font-semibold text-ink">Outsourcing</span>
                    <OutsourcingChips view={reg.outsourcing} />
                  </div>
                  <OutsourcingRows view={reg.outsourcing} />
                  <Notes notes={reg.outsourcing.notes} />
                </Card>
              )}

              {reg.requests?.applies && (
                <Card className="mt-4 !p-0" data-testid="nz-requests">
                  <div className="flex flex-wrap items-center gap-1.5 px-3 py-2">
                    <span className="mr-auto text-sm font-semibold text-ink">Access and correction requests</span>
                    <RequestChips view={reg.requests} />
                  </div>
                  <RequestRows view={reg.requests} />
                  <Notes notes={reg.requests.notes} />
                </Card>
              )}
            </>
          )}

          <Card className="mt-4 !p-0" data-testid="nz-licence-sources">
            <div className="px-3 py-2 text-sm font-semibold text-ink">Sources</div>
            <table className="w-full text-[11px]">
              <thead>
                <tr className="text-left text-ink-faint">
                  <th className="px-3 py-1 font-normal">Source</th>
                  <th className="px-3 py-1 text-right font-normal">Read</th>
                </tr>
              </thead>
              <tbody>
                {(data.sources ?? []).map((s: any) => (
                  <tr key={s.key} className="border-t border-border-soft">
                    <td className="px-3 py-1 text-ink-muted">{s.source}</td>
                    <td className="px-3 py-1 text-right">
                      <span className={`chip ${s.read_on_page ? "text-ink-muted" : "text-warn"}`}>{s.read_on_page ? "Read on the page" : "Excerpt, page not opened"}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        </>
      )}
    </div>
  );
}
