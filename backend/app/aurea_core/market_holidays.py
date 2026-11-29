"""Exchange, settlement and fund holidays, recorded from the circular (B-468, India L200-4).

A person in operations or compliance records a calendar's list for one year from the circular that states it: the days, the
circular and its date. Nothing is assumed, fetched or seeded: with no list recorded for a calendar and year, its business days
are weekdays, and every figure worked from them says so. A list is added and never edited. A later circular is recorded as the
whole list again, or as the days it adds or takes off, with the reason; the latest version stands.

Three calendars, kept apart because their circulars are:

  exchange   the exchange's trading holidays: no share settlement day, and the working days a SEBI filing's due day is counted in
             (assumed: the circular that says "working days" does not name a calendar)
  clearing   the clearing corporation's settlement holidays: no share settlement day, though the exchange may trade
  fund       the mutual funds' non-business days: the NAV day, a fund order's settlement day, and the day a SIP or STP runs

`Calendar` is the one reading of "is this a business day" for those. It is pure: the callers (`blotter.settlement_date`,
`mf_orders.nav_date_for`, `sip.try_day`, `compliance_calendar`) are handed one. A market other than India's reads weekdays, as
before. Recording writes the list and the ledger and nothing else: what it moves is worked out on read, and what is already on
record (a missed instalment, a filing, a fill) stays as recorded. The India change-freeze windows (`incidents`) are a different
thing and read none of this.
"""
from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.market_holiday import MarketHoliday
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = frozenset({UserRole.COMPLIANCE, UserRole.OPERATIONS})
CALENDARS = {
    "exchange": ("Exchange trading holidays", "exchange holiday", "Share settlement day; SEBI working-day due days (assumed)"),
    "clearing": ("Settlement holidays", "settlement holiday", "Share settlement day"),
    "fund": ("Mutual fund non-business days", "fund holiday", "NAV day; fund order settlement day; SIP and STP run days"),
}
MAX_DAYS = 60              # far above any year's list; a longer one is a wrong file
YEARS_AHEAD = 2
EFFECT_DAYS = 60           # how far back filled orders are read for a settlement day that moves
NOT_RECORDED = "With no list recorded for a calendar and year, its business days are weekdays."
NOTE = ("Recorded by a person from each circular and not checked against the exchange, the clearing corporation or a fund house. "
        + NOT_RECORDED)
_LINE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})(?:\s*[,;:|\t–—-]\s*|\s+|$)(.*)$")


class HolidayError(ValueError):
    """This cannot be recorded, with the reason."""


def applies(firm: Firm | None) -> bool:
    market = markets.for_firm(firm) if firm else None
    return market is not None and market.code == "IN"


def _joined(words: list[str], last: str = "and") -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} {last} {words[-1]}"


@dataclass(frozen=True)
class Calendar:
    """Business days: weekdays less the recorded days of the calendars it reads. With no `keys` holidays are not modelled."""

    keys: tuple[str, ...] = ()
    days: Mapping[date, str] = field(default_factory=dict)             # recorded closed day -> its name
    years: Mapping[str, frozenset[int]] = field(default_factory=dict)  # calendar -> the years a list is recorded for

    def holiday(self, day: date) -> str | None:
        return self.days.get(day)

    def is_open(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self.days

    def next_open(self, day: date, *, inclusive: bool) -> date:
        d = day if inclusive else day + timedelta(days=1)
        while not self.is_open(d):
            d += timedelta(days=1)
        return d

    def add_open(self, day: date, n: int) -> date:
        """The `n`th business day after `day`."""
        for _ in range(n):
            day = self.next_open(day, inclusive=False)
        return day

    def passed_over(self, first: date, last: date) -> list[dict]:
        """The recorded holidays on weekdays from `first` to `last`, both included: the days that moved something."""
        return [{"day": d.isoformat(), "name": self.days[d]} for d in sorted(self.days) if first <= d <= last and d.weekday() < 5]

    def _span(self, on: tuple[date, ...]) -> list[int]:
        return list(range(min(on).year, max(on).year + 1))

    def complete(self, *on: date) -> bool:
        return bool(self.keys) and all(y in self.years.get(k, ()) for k in self.keys for y in self._span(on))

    def said(self, *on: date) -> str:
        """What the business days around these dates rest on."""
        if not self.keys:
            return "weekdays only, holidays not modelled"
        span = self._span(on)
        have = [k for k in self.keys if any(y in self.years.get(k, ()) for y in span)]
        gaps = [(k, [str(y) for y in span if y not in self.years.get(k, ())]) for k in self.keys]
        gaps = [(k, ys) for k, ys in gaps if ys]
        if not have:
            names = _joined([CALENDARS[k][1] for k in self.keys], "or")
            return f"weekdays only: no {names} list is recorded for {_joined([str(y) for y in span])}"
        out = f"weekdays less the recorded {_joined([CALENDARS[k][1] + 's' for k in have])}"
        return out + "".join(f"; no {CALENDARS[k][1]} list is recorded for {_joined(ys)}" for k, ys in gaps)

    def chip(self, *on: date) -> str:
        if not self.keys:
            return "holidays not modelled"
        if self.complete(*on):
            return "recorded holidays applied"
        span = self._span(on)
        part = any(y in self.years.get(k, ()) for k in self.keys for y in span)
        return "holiday lists part recorded" if part else "no holiday list recorded: weekdays"


WEEKDAYS = Calendar()


@dataclass(frozen=True)
class Calendars:
    exchange: Calendar = WEEKDAYS      # SEBI working days
    settlement: Calendar = WEEKDAYS    # a share's settlement day: exchange and clearing together
    fund: Calendar = WEEKDAYS          # NAV day, fund settlement day, SIP and STP run days


def _calendar(keys: tuple[str, ...], lists: dict[tuple[str, int], list]) -> Calendar:
    days: dict[date, str] = {}
    years: dict[str, set[int]] = {k: set() for k in keys}
    for (key, year), entries in sorted(lists.items()):
        if key not in keys or not entries:      # a list with every day withdrawn is no list
            continue
        years[key].add(year)
        for e in entries:
            d = date.fromisoformat(e["day"])
            days.setdefault(d, e.get("name") or CALENDARS[key][1].capitalize())
    return Calendar(keys=keys, days=days, years={k: frozenset(v) for k, v in years.items()})


def build(lists: dict[tuple[str, int], list]) -> Calendars:
    """The calendars from the standing lists, keyed by (calendar, year). Pure."""
    return Calendars(exchange=_calendar(("exchange",), lists), settlement=_calendar(("exchange", "clearing"), lists),
                     fund=_calendar(("fund",), lists))


async def _latest(session: AsyncSession, firm_id: uuid.UUID) -> dict[tuple[str, int], MarketHoliday]:
    out: dict[tuple[str, int], MarketHoliday] = {}
    for row in (await session.execute(select(MarketHoliday).where(MarketHoliday.firm_id == firm_id)
                                      .order_by(MarketHoliday.version))).scalars().all():
        out[(row.calendar, row.year)] = row
    return out


async def standing(session: AsyncSession, firm: Firm | None) -> Calendars:
    """The firm's calendars as recorded. A firm outside India reads weekdays and the table is not touched."""
    if not applies(firm):
        return Calendars()
    return build({k: r.days or [] for k, r in (await _latest(session, firm.id)).items()})


# -- Recording ---------------------------------------------------------------------------------------------------------

def _day(value, label: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "").strip())
    except ValueError:
        raise HolidayError(f"Give the {label} as YYYY-MM-DD.")


def _entries(value, year: int) -> list[tuple[date, str | None]]:
    """The days as given, one a line: the date, then the name as the circular states it. All are read or none."""
    if value in (None, ""):
        return []
    if isinstance(value, (list, tuple)):
        lines = [f"{v.get('day') or v.get('date') or ''}, {v.get('name') or ''}" if isinstance(v, dict) else str(v) for v in value]
    else:
        lines = re.split(r"[\n;]+", str(value))
    out: dict[date, str | None] = {}
    for line in lines:
        if not line.strip():
            continue
        found = _LINE.match(line)
        try:
            day = date.fromisoformat(found.group(1)) if found else None
        except ValueError:
            day = None
        if day is None:
            raise HolidayError(f"{line.strip()[:60]!r} is not a day. Give each as YYYY-MM-DD, then its name as the circular states it, "
                               "one a line. Nothing was read.")
        if day.year != year:
            raise HolidayError(f"{day.isoformat()} is not in {year}: a list covers one year.")
        if day in out:
            raise HolidayError(f"{day.isoformat()} is given twice.")
        name = " ".join(found.group(2).split()).strip(" ,.-") or None
        if name and len(name) > 80:
            raise HolidayError(f"The name for {day.isoformat()} is over 80 characters.")
        out[day] = name
    return sorted(out.items())


def _truthy(value) -> bool:
    return str(value).strip().lower() in ("true", "yes", "1")


async def prepare(session: AsyncSession, firm: Firm, role, *, calendar=None, year=None, days=None, withdraw=None, change=False,
                  document=None, circular_on=None, reason=None) -> dict:
    """The version a record would add, checked, with what it would move. Writes nothing."""
    if not applies(firm):
        raise HolidayError("Holiday lists are recorded for an Indian firm. Elsewhere business days are weekdays.")
    if UserRole(role) not in RECORDERS:
        raise HolidayError("Operations or compliance records a holiday list, from the circular.")
    key = str(calendar or "").strip().lower()
    if key not in CALENDARS:
        raise HolidayError("Say which calendar the circular is: exchange (trading holidays), clearing (settlement holidays) or fund "
                           "(mutual fund non-business days).")
    today = firm_time.today(firm)
    try:
        yr = int(str(year).strip())
    except ValueError:
        raise HolidayError("Give the year the list covers.")
    if not 2000 <= yr <= today.year + YEARS_AHEAD:
        raise HolidayError(f"The year is between 2000 and {today.year + YEARS_AHEAD}.")
    where = " ".join(str(document or "").split())
    if not 5 <= len(where) <= 300:
        raise HolidayError("Name the circular and say where it is filed, in 5 to 300 characters.")
    if circular_on in (None, ""):
        raise HolidayError("Give the circular's date, as YYYY-MM-DD.")
    issued = _day(circular_on, "circular's date")
    if issued > today:
        raise HolidayError("A circular cannot be dated ahead.")
    amends = _truthy(change)
    latest = await _latest(session, firm.id)
    before = latest.get((key, yr))
    on_file = {date.fromisoformat(e["day"]): e for e in (before.days if before else [])}
    given = _entries(days, yr)
    removed = [d for d, _ in _entries(withdraw, yr)]
    label = CALENDARS[key][0]
    entry = lambda d, name: {"day": d.isoformat(), "name": name, "circular": where}  # noqa: E731
    if amends:
        if not on_file:
            raise HolidayError(f"No list is on file for {label.lower()} in {yr}, so there is nothing to change: record the year's list.")
        if not given and not removed:
            raise HolidayError("Give the days the circular adds, the days it takes off, or both.")
        both = sorted({d for d, _ in given} & set(removed))
        if both:
            raise HolidayError(f"{both[0].isoformat()} is both added and taken off.")
        for d, _ in given:
            if d in on_file:
                raise HolidayError(f"{d.isoformat()} is already on the list.")
        for d in removed:
            if d not in on_file:
                raise HolidayError(f"{d.isoformat()} is not on the list on file, so it cannot be taken off.")
        after = {d: e for d, e in on_file.items() if d not in removed}
        after.update({d: entry(d, name) for d, name in given})
    else:
        if removed:
            raise HolidayError("A year's list replaces what is on file. To take days off, record it as a change.")
        if not given:
            raise HolidayError("Give the days of the list, as the circular states them.")
        after = {d: entry(d, name) for d, name in given}
        if on_file and {(d, e.get("name")) for d, e in on_file.items()} == {(d, e["name"]) for d, e in after.items()}:
            raise HolidayError(f"That list is already recorded for {label.lower()} in {yr}.")
    if len(after) > MAX_DAYS:
        raise HolidayError(f"A year's list holds at most {MAX_DAYS} days: {len(after)} were given.")
    why = " ".join(str(reason or "").split())
    if before is not None and not 5 <= len(why) <= 300:
        raise HolidayError("A list is already on file for that calendar and year: say why this one replaces or changes it. The earlier "
                           "one stays on record.")
    if len(why) > 300:
        raise HolidayError("Keep the reason to 300 characters.")
    entries = [after[d] for d in sorted(after)]
    lists = {k: r.days or [] for k, r in latest.items()}
    moved = await effects(session, firm, build(lists), build({**lists, (key, yr): entries}))
    added = sorted(set(after) - set(on_file))
    taken = sorted(set(on_file) - set(after))
    return {"calendar": key, "label": label, "year": yr, "kind": "change" if amends else "list", "days": entries,
            "added": added, "withdrawn": taken, "document": where, "circular_on": issued, "reason": why or None,
            "before": before, "version": (before.version + 1) if before else 1, "effects": moved,
            "on_weekend": [d for d in added if d.weekday() >= 5], "passed": [d for d in (*added, *taken) if d < today]}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare(session, firm, role, **terms)
    row = MarketHoliday(created_at=utcnow(), firm_id=firm.id, calendar=p["calendar"], year=p["year"], version=p["version"],
                        kind=p["kind"], days=p["days"], added=[d.isoformat() for d in p["added"]],
                        withdrawn=[d.isoformat() for d in p["withdrawn"]], document=p["document"], circular_on=p["circular_on"],
                        reason=p["reason"], recorded_by=by[:200])
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="market_holidays_recorded", actor=by, content={
        "calendar": row.calendar, "year": row.year, "version": row.version, "kind": row.kind,
        "days": [e["day"] for e in row.days], "added": row.added, "withdrawn": row.withdrawn, "document": row.document,
        "circular_on": row.circular_on.isoformat(), "reason": row.reason})
    out = await overview(session, firm, role=role)
    out["recorded"] = {"calendar": row.calendar, "label": p["label"], "year": row.year, "version": row.version, "kind": row.kind,
                       "count": len(row.days), "added": row.added, "withdrawn": row.withdrawn, "document": row.document,
                       "circular_on": row.circular_on.isoformat()}
    out["effects"] = p["effects"]
    return out


# -- What a record moves -----------------------------------------------------------------------------------------------

async def effects(session: AsyncSession, firm: Firm, before: Calendars, after: Calendars) -> list[dict]:
    """Each date on file that reads differently under `after` than under `before`: settlement days of recent fills, NAV days the
    rule gives for recorded fund orders, the next run of each SIP and STP, and unfiled SEBI due days. Reads only."""
    from app.aurea_core import blotter, compliance_calendar, mf_figures, mf_orders, sip as sip_engine
    from app.models.compliance_calendar import ComplianceFiling
    from app.models.portfolio import Instrument
    from app.models.sip import Sip
    from app.models.stp import Stp
    from app.models.trading import Order

    today, market = firm_time.today(firm), markets.for_firm(firm)
    out: list[dict] = []

    def moved(what: str, subject: str, old, new) -> None:
        if old != new:
            out.append({"what": what, "subject": subject, "from": old.isoformat() if old else None,
                        "to": new.isoformat() if new else None})

    instruments = {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
    since = utcnow() - timedelta(days=EFFECT_DAYS)
    for o in (await session.execute(select(Order).where(Order.firm_id == firm.id, Order.created_at >= since)
                                    .order_by(Order.created_at, Order.id))).scalars().all():
        if not float(o.filled_quantity or 0):
            continue
        inst, day = instruments.get(o.instrument_id), firm_time.today(firm, o.created_at)
        old, new = (blotter.settlement_date(day, market, blotter.settlement_calendar(c, inst)) for c in (before, after))
        moved("Settlement day", f"{blotter.confirmation(o, day)} {str(o.side)} {inst.symbol if inst else '?'}", old, new)
    records = await mf_orders._latest(session, firm.id)
    if records:
        figures = await mf_figures.values(session, firm)
        orders = {o.id: o for o in (await session.execute(select(Order).where(
            Order.firm_id == firm.id, Order.id.in_(list(records))))).scalars().all()}
        for oid, rec in records.items():
            o = orders.get(oid)
            inst = instruments.get(o.instrument_id) if o else None
            old, new = (mf_orders.compare(rec, o, today, figures, c.fund)["expected"] for c in (before, after))
            moved("NAV day by the rule", f"{str(o.side) if o else 'order'} {inst.symbol if inst else '?'} of {rec.order_on.isoformat()}",
                  date.fromisoformat(old) if old else None, date.fromisoformat(new) if new else None)
    held = await sip_engine.pauses(session, firm.id)
    for what, model in (("SIP runs", Sip), ("STP runs", Stp)):
        for row in (await session.execute(select(model).where(model.firm_id == firm.id, model.ended_on.is_(None))
                                          .order_by(model.starts_on, model.created_at, model.id))).scalars().all():
            first = row.first_on if model is Stp else sip_engine.first_instalment(row, firm)
            pauses = held.get(row.id) if model is Sip else None
            runs = []
            for c in (before.fund, after.fund):
                on = sip_engine.upcoming(row, first, today, pauses, c)
                runs.append(None if on is None else sip_engine.try_day(on, c))
            inst = instruments.get(row.instrument_id if model is Sip else row.target_instrument_id)
            moved(what, f"Day {row.day_of_month} into {inst.symbol if inst else '?'}", *runs)
    if compliance_calendar.applies(firm):
        filed = {(f.obligation, f.period) for f in (await session.execute(
            select(ComplianceFiling).where(ComplianceFiling.firm_id == firm.id))).scalars().all()}
        for o in compliance_calendar.obligations_for(firm):
            if not o.working_days:
                continue
            old, new = (dict(compliance_calendar.periods_of(firm, o, c.exchange)) for c in (before, after))
            for period in sorted(set(old) & set(new)):
                if (o.key, period) not in filed:
                    moved("Filing due", f"{o.label}, {period}", old[period], new[period])
    return out


# -- Reading -----------------------------------------------------------------------------------------------------------

async def overview(session: AsyncSession, firm: Firm, *, role=None, calendar: str | None = None, year=None) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "calendars": []}
    wanted = str(calendar or "").strip().lower()
    if wanted and wanted not in CALENDARS:
        raise HolidayError("The calendar is exchange, clearing or fund.")
    try:
        only = int(str(year).strip()) if year not in (None, "") else None
    except ValueError:
        raise HolidayError("Give the year as a number.")
    latest = await _latest(session, firm.id)
    cals = build({k: r.days or [] for k, r in latest.items()})
    out = []
    for key, (label, _, moves) in CALENDARS.items():
        if wanted and key != wanted:
            continue
        years = []
        for (c, y), row in sorted(latest.items(), key=lambda i: (-i[0][1], i[0][0])):
            if c != key or (only is not None and y != only):
                continue
            listed = [{**e, "weekday": f"{date.fromisoformat(e['day']):%A}", "weekend": date.fromisoformat(e["day"]).weekday() >= 5,
                       "past": date.fromisoformat(e["day"]) < today} for e in row.days or []]
            years.append({"year": y, "count": len(listed), "weekday_count": sum(1 for e in listed if not e["weekend"]), "days": listed,
                          "version": row.version, "document": row.document, "circular_on": row.circular_on.isoformat(),
                          "recorded_by": row.recorded_by, "recorded_on": firm_time.today(firm, row.created_at).isoformat(),
                          "reason": row.reason})
        covered = sorted({only} if only is not None else {today.year, today.year + 1})
        out.append({"calendar": key, "label": label, "moves": moves, "years": years,
                    "coverage": [{"year": y, "recorded": bool((latest.get((key, y)) and latest[(key, y)].days))} for y in covered]})
    ahead = sorted((d for d in set(cals.settlement.days) | set(cals.fund.days) if d >= today and d.weekday() < 5))[:5]
    return {"applies": True, "as_of": today.isoformat(), "calendars": out,
            "upcoming": [{"day": d.isoformat(), "name": cals.settlement.holiday(d) or cals.fund.holiday(d),
                          "calendars": [k for k, c in (("exchange", cals.exchange), ("settlement", cals.settlement), ("fund", cals.fund))
                                        if c.holiday(d) and not (k == "settlement" and cals.exchange.holiday(d))]} for d in ahead],
            "can_record": role is not None and UserRole(role) in RECORDERS, "note": NOTE}


def said(result: dict) -> str:
    """The reading in a sentence or two, for the tool's message."""
    if not result["applies"]:
        return "Holiday lists are recorded for an Indian firm. Elsewhere business days are weekdays and holidays are not modelled."
    have, missing = [], []
    for c in result["calendars"]:
        for cover in c["coverage"]:
            row = next((y for y in c["years"] if y["year"] == cover["year"]), None)
            if cover["recorded"] and row:
                have.append(f"{c['label'].lower()} {cover['year']}: {row['count']} day(s) from {row['document']}")
            else:
                missing.append(f"{c['label'].lower()} {cover['year']}")
    parts = [f"Recorded: {'; '.join(have)}." if have else "No holiday list is recorded for the years read."]
    if missing:
        parts.append(f"Not recorded, so weekdays: {', '.join(missing)}.")
    return " ".join(parts)
