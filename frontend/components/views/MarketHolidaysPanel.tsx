"use client";

import { useState } from "react";
import { CalendarPlus } from "lucide-react";
import { Card } from "@/components/ui";
import { useApi } from "@/lib/hooks";
import { MarketHolidaysBody } from "@/app/workspace/components/artifacts/MarketHolidaysCard";
import { useViewNav, ViewLink } from "./ViewNav";

const CALENDARS: [string, string][] = [["exchange", "Exchange trading holidays"], ["clearing", "Settlement holidays"], ["fund", "Mutual fund non-business days"]];
const EMPTY = { calendar: "exchange", year: "", document: "", circular_on: "", days: "", withdraw: "", change: false, reason: "" };

/** An Indian firm's holiday lists on the Prices view (B-468). Recording one is the conversation's tool behind its Confirm
 * card, so the form is offered beside the conversation only. */
export function MarketHolidaysPanel() {
  const nav = useViewNav();
  const { data } = useApi<any>("/api/prices/holidays");
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState(EMPTY);

  if (!data || !data.applies) return null;
  const canAsk = Boolean(nav.say) && data.can_record;
  const ready = /^\d{4}$/.test(form.year) && form.document.trim().length >= 5 && form.circular_on && (form.days.trim() || (form.change && form.withdraw.trim()));

  function ask() {
    nav.say?.(`Record the ${form.calendar} holiday ${form.change ? "change" : "list"} for ${form.year}, from the circular "${form.document.trim()}" dated ${form.circular_on}`
      + (form.change ? " (change true)" : "")
      + (form.reason.trim() ? `, reason: ${form.reason.trim()}` : "")
      + (form.days.trim() ? `. Days${form.change ? " added" : ""}:\n${form.days.trim()}` : ".")
      + (form.change && form.withdraw.trim() ? `\nDays taken off:\n${form.withdraw.trim()}` : ""));
    setForm(EMPTY);
    setOpen(false);
  }

  return (
    <div className="mt-4" data-testid="market-holidays">
      <h2 className="mb-2 text-sm font-medium text-ink">Market holidays</h2>
      <Card className="mb-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-1.5">
            {data.upcoming.length === 0 ? <span className="chip text-ink-muted">no recorded holiday ahead</span>
              : data.upcoming.slice(0, 3).map((u: any) => (
                <span key={u.day} className="chip tabular-nums text-ink-muted" title={u.calendars.join(", ")}>next {u.day} · {u.name}</span>
              ))}
          </div>
          {canAsk && !open && (
            <button className="btn-outline text-xs" data-testid="market-holidays-record" onClick={() => setOpen(true)}>
              <CalendarPlus size={13} className="mr-1.5 inline" /> Record from a circular
            </button>
          )}
          {!nav.say && data.can_record && (
            <ViewLink href="/workspace?view=/studio/prices" className="btn-outline text-xs">Record in the conversation</ViewLink>
          )}
        </div>
        {canAsk && open && (
          <div className="mt-4 grid gap-3 cq-md:grid-cols-2" data-testid="market-holidays-form">
            <label className="block">
              <div className="tile-label">Calendar</div>
              <select className="input w-full" value={form.calendar} aria-label="Calendar" onChange={(e) => setForm({ ...form, calendar: e.target.value })}>
                {CALENDARS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
              </select>
            </label>
            <label className="block">
              <div className="tile-label">Year</div>
              <input className="input w-full" inputMode="numeric" value={form.year} aria-label="Year" onChange={(e) => setForm({ ...form, year: e.target.value })} />
            </label>
            <label className="block">
              <div className="tile-label">Circular and where it is filed</div>
              <input className="input w-full" value={form.document} aria-label="Circular" onChange={(e) => setForm({ ...form, document: e.target.value })} />
            </label>
            <label className="block">
              <div className="tile-label">Circular dated</div>
              <input type="date" className="input w-full" value={form.circular_on} aria-label="Circular dated" onChange={(e) => setForm({ ...form, circular_on: e.target.value })} />
            </label>
            <label className="flex items-center gap-2 text-xs text-ink-muted cq-md:col-span-2">
              <input type="checkbox" checked={form.change} onChange={(e) => setForm({ ...form, change: e.target.checked })} />
              Only adds or takes off days of the list on file
            </label>
            <label className="block cq-md:col-span-2">
              <div className="tile-label">{form.change ? "Days added" : "Days"}, one a line: date, name</div>
              <textarea className="input h-32 w-full font-mono text-xs" value={form.days} aria-label="Holiday days" placeholder="YYYY-MM-DD, name"
                onChange={(e) => setForm({ ...form, days: e.target.value })} />
            </label>
            {form.change && (
              <label className="block cq-md:col-span-2">
                <div className="tile-label">Days taken off, one a line</div>
                <textarea className="input h-16 w-full font-mono text-xs" value={form.withdraw} aria-label="Days taken off" onChange={(e) => setForm({ ...form, withdraw: e.target.value })} />
              </label>
            )}
            <label className="block cq-md:col-span-2">
              <div className="tile-label">Reason, where a list is already on file</div>
              <input className="input w-full" value={form.reason} aria-label="Reason" onChange={(e) => setForm({ ...form, reason: e.target.value })} />
            </label>
            <div className="flex gap-2 cq-md:col-span-2">
              <button className="btn-primary text-xs" disabled={!ready} data-testid="market-holidays-ask" onClick={ask}>Ask Astra</button>
              <button className="btn-outline text-xs" onClick={() => setOpen(false)}>Cancel</button>
            </div>
          </div>
        )}
      </Card>
      <Card className="overflow-hidden p-0">
        <MarketHolidaysBody calendars={data.calendars} all />
      </Card>
    </div>
  );
}
