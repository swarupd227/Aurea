"""Limit breaks on a New Zealand DIMS mandate, and the two reports the law hangs on them (B-729).

A DIMS licensee that finds a mandate outside its investment authority's limits has two clocks. A break not corrected
within 5 working days of the licensee becoming aware of it is reported to the FMA as soon as practicable after those
days (FMC Act 2013 s 438; FMC Regulations 2014 reg 230). And within 10 working days after each quarter the licensee
reports to the FMA whether any limit break occurred (reg 231). Both figures are `law_figures`.

This reports and never trades, and it files nothing: a person files with the FMA, and compliance records that they did,
with the filing's reference. What it keeps is a log of each break from the day it was first seen, which is the day the
firm became aware: the monitor writes that day once and never moves it, updates what it last saw, and marks the day the
book came back inside. Recording a new version of the authority does not restart a break's clock.

Named, not hidden:
  - Working days are counted as weekdays. Public holidays are not modelled and the Act's own definition of working day
    was not read (B-785), so a date here can fall earlier than the law's.
  - Quarters are taken as calendar quarters. Which quarters reg 231 means was not read.
  - Section 438 speaks of a material breach. Whether a break is material is a person's judgement: every break is
    listed, and none is called material or immaterial here.
  - Nothing is asked for a quarter that ended before the firm's first investment authority was recorded here.
None of this says the firm complies.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import dims_gate, firm_time, investment_authority, law_figures
from app.aurea_core.valuation import latest_prices
from app.core.db import utcnow
from app.models.enums import UserRole
from app.models.graph import Mandate
from app.models.identity import AuditEvent
from app.models.nz_dims import DimsLimitBreak, DimsLimitReport, InvestmentAuthority
from app.models.tenant import Firm

BREAK_DAYS, REPORT_DAYS = "nz_dims_limit_break_days", "nz_dims_limit_report_days"
RECORDERS = frozenset({UserRole.COMPLIANCE})
REFUSED_ROLE = "Compliance records that a limit break report was filed with the FMA, from the filing."
HOLIDAYS = "Working days counted as weekdays; public holidays not modelled"
QUARTERS = "Calendar quarters assumed; the regulation's quarter not read"
MATERIALITY = "Materiality not assessed: a person's judgement"
NOT_FILED_HERE = "Nothing is filed with the FMA from here"
NOTES = [HOLIDAYS, QUARTERS, MATERIALITY, NOT_FILED_HERE]
OPEN, REPORT_DUE, REPORTED, CLEARED = "open", "report_due", "reported", "cleared"


class LimitError(ValueError):
    """Why a report cannot be recorded."""


def add_working_days(start: date, n: int) -> date:
    """`n` weekdays after `start`. Holidays are not modelled (B-785)."""
    d = start
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def working_days_between(start: date, end: date) -> int:
    """Weekdays after `start` up to and including `end`; negative when `end` is before `start`."""
    if end < start:
        return -working_days_between(end, start)
    d, n = start, 0
    while d < end:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def quarter_before(today: date) -> tuple[date, date]:
    """The calendar quarter that most recently ended before `today`: (first day, last day)."""
    first_of_this = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    end = first_of_this - timedelta(days=1)
    return date(end.year, end.month - 2, 1), end


def _days(key: str, today: date) -> int:
    return int(law_figures.value(key, today))


def _state(row: DimsLimitBreak, correct_by: date, today: date) -> str:
    if row.reported_on:
        return REPORTED
    late = (row.cleared_on or today) > correct_by
    if late:
        return REPORT_DUE          # not corrected inside its days: reportable whether or not it has since cleared
    return CLEARED if row.cleared_on else OPEN


def _view(row: DimsLimitBreak, mandate: Mandate | None, today: date) -> dict:
    correct_by = add_working_days(row.first_seen_on, _days(BREAK_DAYS, today))
    detail = row.detail or {}
    return {"id": str(row.id), "mandate_id": str(row.mandate_id), "mandate": mandate.name if mandate else None, "term": row.term,
            "kind": detail.get("kind"), "asset_class": detail.get("asset_class"), "weight": float(row.weight),
            "low": detail.get("low"), "high": detail.get("high"), "first_seen_on": row.first_seen_on.isoformat(),
            "last_seen_on": row.last_seen_on.isoformat(), "cleared_on": row.cleared_on.isoformat() if row.cleared_on else None,
            "correct_by": correct_by.isoformat(),
            "working_days_left": working_days_between(today, correct_by) if not row.cleared_on and today <= correct_by else None,
            "state": _state(row, correct_by, today), "price_source": row.price_source,
            "reported_on": row.reported_on.isoformat() if row.reported_on else None, "report_reference": row.report_reference,
            "reported_by": row.reported_by}


async def _mandates(session: AsyncSession, firm: Firm) -> list[Mandate]:
    """The firm's active mandates on the DIMS track."""
    rows = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.is_active.is_(True))
                                  .order_by(Mandate.name, Mandate.id))).scalars().all()
    return [m for m in rows if investment_authority.applies(firm, m)]


async def observe(session: AsyncSession, firm: Firm) -> dict:
    """Read every DIMS mandate against its authority and bring the log up to date: a break first seen today is added
    with today as the day the firm became aware, one still standing has what was last seen, and one gone is marked
    cleared today. Writes only the log. Returns how many were added, still stand and cleared."""
    if not dims_gate.holds_dims(firm):
        return {"added": 0, "standing": 0, "cleared": 0}
    today = firm_time.today(firm)
    prices = await latest_prices(session, firm.id)
    added = standing = cleared = 0
    for mandate in await _mandates(session, firm):
        read = await investment_authority.book_findings(session, firm, mandate, prices)
        open_rows = {r.term: r for r in (await session.execute(select(DimsLimitBreak).where(
            DimsLimitBreak.mandate_id == mandate.id, DimsLimitBreak.cleared_on.is_(None))
            .order_by(DimsLimitBreak.first_seen_on, DimsLimitBreak.id))).scalars().all()}
        if read["authority"] is None or not read["assessed"]:
            continue        # nothing to read against, or an empty book: what is open stays as it was last seen
        found = {f["term"]: f for f in read["findings"]}
        for term, f in found.items():
            detail = {k: f.get(k) for k in ("kind", "asset_class", "low", "high")}
            row = open_rows.get(term)
            if row is None:
                session.add(DimsLimitBreak(created_at=utcnow(), firm_id=firm.id, mandate_id=mandate.id, authority_id=read["authority"].id,
                                           term=term, first_seen_on=today, last_seen_on=today, weight=round(f["weight"], 4),
                                           detail=detail, price_source=read["price_source"]))
                added += 1
            else:
                row.last_seen_on, row.weight, row.detail = today, round(f["weight"], 4), detail
                row.authority_id, row.price_source = read["authority"].id, read["price_source"]
                standing += 1
        for term, row in open_rows.items():
            if term not in found:
                row.cleared_on = today
                cleared += 1
    await session.flush()
    return {"added": added, "standing": standing, "cleared": cleared}


async def _started_on(session: AsyncSession, firm: Firm) -> date | None:
    """The firm's day its first investment authority was recorded here: nothing is asked from before it."""
    first = (await session.execute(select(func.min(InvestmentAuthority.created_at)).where(
        InvestmentAuthority.firm_id == firm.id))).scalar()
    return firm_time.today(firm, first) if first else None


async def quarter(session: AsyncSession, firm: Firm, today: date | None = None) -> dict:
    """The quarterly report's clock: the last quarter to end, when its report is due, and whether one is on record."""
    today = today or firm_time.today(firm)
    start, end = quarter_before(today)
    due = add_working_days(end, _days(REPORT_DAYS, today))
    started = await _started_on(session, firm)
    base = {"quarter_start": start.isoformat(), "quarter_end": end.isoformat(), "due_on": due.isoformat(),
            "source": law_figures.get(REPORT_DAYS, today).source}
    if started is None or started > end:
        return {**base, "state": "not_asked", "breaks": 0, "filed": None}
    breaks = (await session.execute(select(func.count()).select_from(DimsLimitBreak).where(
        DimsLimitBreak.firm_id == firm.id, DimsLimitBreak.first_seen_on <= end,
        (DimsLimitBreak.cleared_on.is_(None)) | (DimsLimitBreak.cleared_on >= start)))).scalar() or 0
    filed = (await session.execute(select(DimsLimitReport).where(
        DimsLimitReport.firm_id == firm.id, DimsLimitReport.quarter_end == end)
        .order_by(DimsLimitReport.filed_on.desc(), DimsLimitReport.id).limit(1))).scalars().first()
    state = "filed" if filed else ("due" if today <= due else "overdue")
    return {**base, "state": state, "breaks": int(breaks),
            "working_days_left": working_days_between(today, due) if state == "due" else None,
            "filed": {"filed_on": filed.filed_on.isoformat(), "reference": filed.reference, "breaks_reported": filed.breaks_reported,
                      "recorded_by": filed.recorded_by} if filed else None}


async def overview(session: AsyncSession, firm: Firm, *, mandate_id: uuid.UUID | None = None) -> dict:
    """The log and both clocks. Reads only: a break the monitor has not logged yet is listed as found and not logged."""
    today = firm_time.today(firm)
    if not dims_gate.holds_dims(firm):
        return {"applies": False, "as_of": today.isoformat(), "breaks": [], "unlogged": [], "quarter": None, "notes": NOTES}
    mandates = {m.id: m for m in await _mandates(session, firm)}
    if mandate_id is not None:
        mandates = {k: m for k, m in mandates.items() if k == mandate_id}
    query = select(DimsLimitBreak).where(DimsLimitBreak.firm_id == firm.id)
    if mandate_id is not None:
        query = query.where(DimsLimitBreak.mandate_id == mandate_id)
    rows = (await session.execute(query.order_by(DimsLimitBreak.first_seen_on.desc(), DimsLimitBreak.id))).scalars().all()
    names = {m.id: m for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()}
    breaks = [_view(r, names.get(r.mandate_id), today) for r in rows]
    logged = {(r.mandate_id, r.term) for r in rows if r.cleared_on is None}
    prices = await latest_prices(session, firm.id)
    unlogged = []
    for m in mandates.values():
        read = await investment_authority.book_findings(session, firm, m, prices)
        unlogged += [{"mandate_id": str(m.id), "mandate": m.name, **f} for f in read["findings"] if (m.id, f["term"]) not in logged]
    counts = {s: sum(1 for b in breaks if b["state"] == s) for s in (OPEN, REPORT_DUE, REPORTED, CLEARED)}
    return {"applies": True, "as_of": today.isoformat(), "breaks": breaks, "unlogged": unlogged, "counts": counts,
            "break_days": _days(BREAK_DAYS, today), "report_days": _days(REPORT_DAYS, today),
            "break_source": law_figures.get(BREAK_DAYS, today).source,
            "quarter": await quarter(session, firm, today), "notes": NOTES}


# ── A person's record that a report was filed ────────────────────────────────────────────────────────────────────────

def _day(value, what: str, today: date) -> date:
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value or "").strip())
    except ValueError:
        raise LimitError(f"Give {what}, as YYYY-MM-DD.")
    if day > today:
        raise LimitError(f"{what[0].upper() + what[1:]} cannot be in the future.")
    return day


async def prepare_report(session: AsyncSession, firm: Firm, role, *, break_id=None, quarter_end=None, filed_on=None,
                         reference: str | None = None, note: str | None = None) -> dict:
    """Every check `record_report` makes, with nothing written. One of a break or a quarter."""
    if not dims_gate.holds_dims(firm):
        raise LimitError("A limit break report is recorded for a New Zealand firm that holds a DIMS licence.")
    if role not in RECORDERS:
        raise LimitError(REFUSED_ROLE)
    if (break_id in (None, "")) == (quarter_end in (None, "")):
        raise LimitError("Name the limit break that was reported, or the quarter the report covers: one of them.")
    today = firm_time.today(firm)
    day = _day(filed_on, "the day the report was filed", today)
    ref = " ".join((reference or "").split())
    if len(ref) < 3:
        raise LimitError("Give the filing's reference, as the FMA's acknowledgement shows it.")
    if len(ref) > 200:
        raise LimitError("Give the reference in 200 characters or fewer.")
    said = " ".join((note or "").split()) or None
    if break_id not in (None, ""):
        try:
            bid = break_id if isinstance(break_id, uuid.UUID) else uuid.UUID(str(break_id))
        except ValueError:
            raise LimitError("Give the limit break, from read_limit_breaks.")
        row = await session.get(DimsLimitBreak, bid)
        if row is None or row.firm_id != firm.id:
            raise LimitError("Limit break not found.")
        if row.reported_on:
            raise LimitError(f"This break is already recorded as reported on {row.reported_on.isoformat()} ({row.report_reference}).")
        if day < row.first_seen_on:
            raise LimitError("A break cannot have been reported before it was first seen.")
        mandate = await session.get(Mandate, row.mandate_id)
        return {"kind": "break", "break": row, "mandate": mandate, "filed_on": day, "reference": ref, "note": said,
                "view": _view(row, mandate, today)}
    end = _day(quarter_end, "the quarter's last day", today)
    if (end + timedelta(days=1)).day != 1 or end.month not in (3, 6, 9, 12):
        raise LimitError("The quarter's last day is 31 March, 30 June, 30 September or 31 December.")
    if day <= end:
        raise LimitError("A quarter's report is filed after the quarter ends.")
    already = (await session.execute(select(DimsLimitReport).where(
        DimsLimitReport.firm_id == firm.id, DimsLimitReport.quarter_end == end, DimsLimitReport.reference == ref))).scalars().first()
    if already is not None:
        raise LimitError("Nothing changes: this filing is already on record.")
    start = date(end.year, end.month - 2, 1)
    breaks = (await session.execute(select(func.count()).select_from(DimsLimitBreak).where(
        DimsLimitBreak.firm_id == firm.id, DimsLimitBreak.first_seen_on <= end,
        (DimsLimitBreak.cleared_on.is_(None)) | (DimsLimitBreak.cleared_on >= start)))).scalar() or 0
    return {"kind": "quarter", "quarter_end": end, "filed_on": day, "reference": ref, "note": said, "breaks": int(breaks),
            "due_on": add_working_days(end, _days(REPORT_DAYS, today))}


async def record_report(session: AsyncSession, firm: Firm, role, *, by: str, actor=None, **terms) -> dict:
    p = await prepare_report(session, firm, role, **terms)
    if p["kind"] == "break":
        row = (await session.execute(select(DimsLimitBreak).where(DimsLimitBreak.id == p["break"].id).with_for_update())).scalar_one()
        if row.reported_on:
            raise LimitError("This break is already recorded as reported.")
        row.reported_on, row.report_reference, row.reported_by = p["filed_on"], p["reference"], by
        subject, detail = p["mandate"].name if p["mandate"] else "Limit break", {"break_id": str(row.id), "term": row.term}
    else:
        session.add(DimsLimitReport(created_at=utcnow(), firm_id=firm.id, quarter_end=p["quarter_end"], filed_on=p["filed_on"],
                                    reference=p["reference"], breaks_reported=p["breaks"], note=p["note"], recorded_by=by))
        subject, detail = f"Quarter to {p['quarter_end'].isoformat()}", {"quarter_end": p["quarter_end"].isoformat(), "breaks": p["breaks"]}
    session.add(AuditEvent(firm_id=firm.id, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None) or by,
                           event_type="dims_limit_report.recorded", subject=subject[:200],
                           detail={**detail, "filed_on": p["filed_on"].isoformat(), "reference": p["reference"], "note": p["note"]}))
    await session.flush()
    return {"recorded": p["kind"], "filed_on": p["filed_on"].isoformat(), "reference": p["reference"],
            **(await overview(session, firm))}
