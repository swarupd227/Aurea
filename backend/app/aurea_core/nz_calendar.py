"""What a New Zealand firm files and when, on the same compliance calendar (B-736).

Each line is an obligation with the `law_figures` row it rests on, so its source says whether it was read on the page or
seen only as an FMA excerpt. The due day is worked from the firm's calendar; where the source gives a cadence and no day,
the day used is named as assumed:

  FSPR annual confirmation     every year in the month chosen at registration (FSP Act s 28). The month is the firm's own
                               fact, recorded by the administrator (`nz_registration`); with none on file the line has no
                               date. The last day of that month is assumed, because the day in the month was not read. None
                               is shown for the calendar year of registration where that date is on file.
  FAP regulatory return        for 1 July to 30 June, due 30 September. An FMA excerpt, and marked so.
  yearly learning plans        Code standard 9 asks each adviser to plan and complete learning at least annually, and the
  and the entity's review      firm to review its procedures, systems and expertise at least annually. It gives no day:
                               30 June, the return's year end, is assumed and said.
  DIMS client reports          quarterly, within 20 working days (FMC Regulations regs 210 to 212). Calendar quarters are
                               assumed and working days are weekdays; both are said.
  DIMS limit break report      read from the limit monitor's own record (`dims_limits`), never recorded twice.
  what has no date             the DIMS annual information (its disclosure year was not read) and a custodian's reports
                               (its dates are not on file) are listed with why, never dated.

The levies stand beside the confirmation as figures from the register's fee schedule, each with its source, and the
adviser register's counts beside the per-person ones. No total is worked: who pays which class is the firm's to read.

A filing is what a person in compliance says was made, with its reference, once per obligation and period, added and never
edited, in the table India's calendar uses. Nothing is asked from before the firm came onto the platform. Nothing here
files anything, and none of it says the firm is compliant.
"""
from __future__ import annotations

import calendar as _cal
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import compliance_calendar, firm_time, law_figures, licences, nz_registration, nz_working_days as wd
from app.models.compliance_calendar import ComplianceFiling
from app.models.tenant import Firm
from app.provenance import ledger

CalendarError = compliance_calendar.CalendarError
DUE_SOON_DAYS = compliance_calendar.DUE_SOON_DAYS
LIMIT_REPORT = "nz_dims_limit_report"
NOT_COMPLIANCE = "A calendar of what is owed, from what was recorded; it does not make the firm compliant."
NOTES = [wd.WEEKDAYS_SAID, "Calendar quarters assumed; the regulations' quarters were not read", "Nothing is filed from here"]
LEVIES = (("nz_fspr_confirmation_fee", None), ("nz_fspr_criminal_check_fee", None), ("nz_levy_fap_base", licences.NZ_ADVICE),
          ("nz_levy_fap_per_nominated_rep", licences.NZ_ADVICE), ("nz_levy_fap_own_account", licences.NZ_ADVICE),
          ("nz_levy_financial_adviser", licences.NZ_ADVICE), ("nz_levy_client_money", None))


def applies(firm: Firm | None) -> bool:
    return nz_registration.is_nz(firm)


def _year_to_june(lo: date, hi: date, month: int, day: int):
    """A year from 1 July to 30 June, due on a fixed day after it ends (or on 30 June itself)."""
    for y in range(lo.year - 1, hi.year + 1):
        end = date(y, 6, 30)
        yield f"Year to 30 Jun {y}", date(y, month, day), end


def _return(lo: date, hi: date, firm: Firm):
    return [(label, due) for label, due, _end in _year_to_june(lo, hi, 9, 30)]


def _june(lo: date, hi: date, firm: Firm):
    return [(label, due) for label, due, _end in _year_to_june(lo, hi, 6, 30)]


def _quarters(lo: date, hi: date, firm: Firm):
    out = []
    days = int(law_figures.value("nz_dims_client_report_days", firm_time.today(firm)))
    for y in range(lo.year - 1, hi.year + 1):
        for q, m in enumerate((3, 6, 9, 12), start=1):
            end = date(y, m, _cal.monthrange(y, m)[1])
            out.append((f"Q{q} {y}", wd.add_weekdays(end, days)))
    return out


def _confirmation(lo: date, hi: date, firm: Firm):
    filed = nz_registration.confirmation_view(firm)
    if filed["state"] != "on_file":
        return []
    registered = date.fromisoformat(filed["registered_on"]).year if filed.get("registered_on") else None
    out = []
    for y in range(lo.year, hi.year + 1):
        if registered is not None and y <= registered:
            continue            # none is due in the calendar year of registration
        out.append((str(y), date(y, filed["month"], _cal.monthrange(y, filed["month"])[1])))
    return out


@dataclass(frozen=True)
class Obligation:
    key: str
    label: str
    licences: tuple[str, ...]          # () is every New Zealand firm
    figure: str                        # the law_figures row it rests on
    periods: Callable
    due_basis: str
    assumed: bool = False


OBLIGATIONS: tuple[Obligation, ...] = (
    Obligation("nz_fspr_confirmation", "FSPR annual confirmation", (), "nz_fspr_annual_confirmation", _confirmation,
               "assumed: the last day of the filing month, since the day in the month was not read", assumed=True),
    Obligation("nz_fap_regulatory_return", "FAP regulatory return to the FMA", (licences.NZ_ADVICE,), "nz_fap_regulatory_return",
               _return, "FMA excerpt, page not opened: 30 September"),
    Obligation("nz_learning_plans", "Each adviser's yearly learning plan made and completed", (licences.NZ_ADVICE,),
               "nz_code_learning_yearly", _june, "assumed: 30 June, the return's year end, since the Code gives no day", assumed=True),
    Obligation("nz_entity_review", "Yearly review of procedures, systems and expertise", (licences.NZ_ADVICE,),
               "nz_code_learning_yearly", _june, "assumed: 30 June, the return's year end, since the Code gives no day", assumed=True),
    Obligation("nz_dims_client_reports", "DIMS quarterly reports to clients", (licences.NZ_DIMS,), "nz_dims_client_report_days",
               _quarters, "20 working days after the quarter; calendar quarters assumed, working days counted as weekdays", assumed=True),
)
BY_KEY = {o.key: o for o in OBLIGATIONS}
# What is owed and carries no date here, with why.
UNDATED = (
    ("nz_dims_annual_information", "DIMS annual information to clients", (licences.NZ_DIMS,), "nz_dims_client_report_days",
     "The disclosure year was not read, so no day is worked"),
    ("nz_custodian_client_reports", "Custodian's six-monthly reports to clients", (licences.NZ_DIMS,), "nz_custodian_client_report_months",
     "The custodian's reporting dates are not on file"),
    ("nz_custodian_assurance", "Custodian's yearly assurance report, and its copy to the FMA", (licences.NZ_DIMS,),
     "nz_custodian_assurance_months", "The custodian's relevant date is not on file"),
)


def _held(firm: Firm) -> set[str]:
    return {l.key for l in licences.in_market(firm, "NZ")}


def obligations_for(firm: Firm) -> list[Obligation]:
    held = _held(firm)
    return [o for o in OBLIGATIONS if not o.licences or held & set(o.licences)]


def periods_of(firm: Firm, o: Obligation) -> list[tuple[str, date]]:
    """An obligation's periods from the firm's start to a year and more ahead, each with its due day."""
    lo, hi = compliance_calendar._start(firm), firm_time.today(firm) + timedelta(days=400)
    return [(label, due) for label, due in o.periods(lo, hi, firm) if due >= lo]


def _source(key: str, today: date) -> dict:
    return wd.cite([key], today)[0]


async def levies(session: AsyncSession, firm: Firm) -> dict:
    """The fee schedule's figures, with the adviser register's counts beside the per-person ones. No total is worked."""
    from app.aurea_core import adviser_register

    today = firm_time.today(firm)
    held = _held(firm)
    counts = (await adviser_register.overview(session, firm)).get("counts") or {}
    per = {"nz_levy_fap_per_nominated_rep": counts.get("nominated_representatives"),
           "nz_levy_financial_adviser": counts.get("financial_advisers")}
    lines = []
    for key, licence in LEVIES:
        if licence and licence not in held:
            continue
        f = _source(key, today)
        lines.append({"key": key, "label": f["label"], "amount": f["value"], "currency": "NZD", "plus_gst": True,
                      "on_register": per.get(key), "source": f["source"], "as_of": f["as_of"], "read_on_page": f["read_on_page"]})
    dims = None
    if licences.NZ_DIMS in held:
        f = _source("nz_levy_dims_bands", today)
        dims = {"key": f["key"], "label": f["label"], "amounts": list(law_figures.amounts("nz_levy_dims_bands", today)),
                "currency": "NZD", "plus_gst": True, "band": "not_assessed", "source": f["source"], "as_of": f["as_of"],
                "read_on_page": f["read_on_page"]}
    return {"lines": lines, "dims_bands": dims, "total": "not_worked"}


async def overview(session: AsyncSession, firm: Firm) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "market": "NZ", "as_of": today.isoformat(), "items": [], "counts": {}}
    start = compliance_calendar._start(firm)
    held = _held(firm)
    filings = {(f.obligation, f.period): f for f in (await session.execute(
        select(ComplianceFiling).where(ComplianceFiling.firm_id == firm.id))).scalars().all()}
    names = lambda keys: [licences.LICENCES[k].name for k in keys if k in licences.LICENCES]      # noqa: E731
    items = []
    for o in obligations_for(firm):
        src = _source(o.figure, today)
        shown = False
        for due, label in sorted({(due, label) for label, due in periods_of(firm, o)}):
            filed = filings.get((o.key, label))
            if due > today and not filed:
                if shown:
                    continue
                shown = True
            state = "filed" if filed else "overdue" if due < today else "due_soon" if (due - today).days <= DUE_SOON_DAYS else "upcoming"
            items.append({"obligation": o.key, "label": o.label, "period": label, "due_on": due.isoformat(), "days": (due - today).days,
                          "state": state, "citation": src["source"], "read_on_page": src["read_on_page"], "excerpt": src["excerpt"],
                          "due_basis": o.due_basis, "assumed": o.assumed, "licences": names(o.licences),
                          "filed_on": filed.filed_on.isoformat() if filed else None, "reference": filed.reference if filed else None,
                          "recorded_by": filed.recorded_by if filed else None, "recorded_with": "record_compliance_filing"})
    undated = []
    confirmation = nz_registration.confirmation_view(firm)
    if confirmation["state"] != "on_file":
        src = _source("nz_fspr_annual_confirmation", today)
        undated.append({"obligation": "nz_fspr_confirmation", "label": "FSPR annual confirmation", "why": "The filing month is not on file",
                        "citation": src["source"], "read_on_page": src["read_on_page"], "excerpt": src["excerpt"]})
    for key, label, need, figure, why in UNDATED:
        if held & set(need):
            src = _source(figure, today)
            undated.append({"obligation": key, "label": label, "why": why, "citation": src["source"],
                            "read_on_page": src["read_on_page"], "excerpt": src["excerpt"]})
    if licences.NZ_DIMS in held:
        # The quarterly limit break report is the limit monitor's record: read here, recorded there.
        from app.aurea_core import dims_limits

        q = await dims_limits.quarter(session, firm, today)
        if q["state"] != "not_asked":
            src = _source("nz_dims_limit_report_days", today)
            due = date.fromisoformat(q["due_on"])
            state = "filed" if q["state"] == "filed" else "overdue" if q["state"] == "overdue" else \
                "due_soon" if (due - today).days <= DUE_SOON_DAYS else "upcoming"
            filed = q.get("filed") or {}
            items.append({"obligation": LIMIT_REPORT, "label": "DIMS limit break report to the FMA",
                          "period": f"Quarter to {q['quarter_end']}", "due_on": q["due_on"], "days": (due - today).days, "state": state,
                          "citation": src["source"], "read_on_page": src["read_on_page"], "excerpt": src["excerpt"],
                          "due_basis": "10 working days after the quarter; calendar quarters assumed, working days counted as weekdays",
                          "assumed": True, "licences": names((licences.NZ_DIMS,)), "filed_on": filed.get("filed_on"),
                          "reference": filed.get("reference"), "recorded_by": filed.get("recorded_by"), "recorded_with": "record_limit_report"})
    order = {"overdue": 0, "due_soon": 1, "upcoming": 2, "filed": 3}
    items.sort(key=lambda i: (order[i["state"]], i["due_on"] if i["state"] != "filed" else "", i["label"]))
    counts = {s: sum(1 for i in items if i["state"] == s) for s in order}
    counts["undated"] = len(undated)
    return {"applies": True, "market": "NZ", "as_of": today.isoformat(), "since": start.isoformat(), "items": items,
            "undated": undated, "counts": counts, "levies": await levies(session, firm),
            "registration": {"confirmation": confirmation, "scheme": nz_registration.scheme_view(firm)},
            "licences": names(sorted(held)), "licences_on_file": bool(held), "notes": NOTES, "not_compliance": NOT_COMPLIANCE}


def said(v: dict) -> str:
    if not v.get("applies"):
        return "This calendar is New Zealand's, for a firm in New Zealand."
    c = v["counts"]
    return (f"{c['overdue']} overdue, {c['due_soon']} due within {DUE_SOON_DAYS} days, {c['upcoming']} upcoming, {c['filed']} "
            f"on record as filed; {c['undated']} owed with no date here because a fact is not on file or was not read. "
            + ("" if v["licences_on_file"] else "No New Zealand licence is on file, so only the registration's own line is shown. ")
            + "Days marked assumed are this calendar's, not the law's; the regulatory return's day is an FMA excerpt. "
              "Working days are counted as weekdays. Nothing is filed from here, and this does not say the firm is compliant.")


async def prepare_filing(session: AsyncSession, firm: Firm, *, obligation: str | None, period: str | None,
                         filed_on: date | None, reference: str | None) -> dict:
    if not applies(firm):
        raise CalendarError("This calendar is New Zealand's, for a firm in New Zealand.")
    key = (obligation or "").strip()
    if key == LIMIT_REPORT:
        raise CalendarError("The DIMS limit break report is recorded with record_limit_report, on the limit monitor's own record.")
    mine = obligations_for(firm)
    o = BY_KEY.get(key)
    if o is None or o not in mine:
        raise CalendarError(f"The obligation is one of {', '.join(x.key for x in mine)}.")
    today = firm_time.today(firm)
    known = dict(periods_of(firm, o))
    if not known:
        raise CalendarError(f"{o.label} has no date here: the filing month is not on file. The administrator records it with "
                            "record_nz_registration.")
    label = (period or "").strip()
    if label not in known:
        raise CalendarError(f"No {o.label} period called {label!r}; the calendar names them like {', '.join(list(known)[-3:])}.")
    day = filed_on or today
    if day > today:
        raise CalendarError("A filing cannot be dated in the future.")
    ref = (reference or "").strip()
    if len(ref) < 4:
        raise CalendarError("Say where it was filed or kept: the acknowledgement, the reference or the document.")
    existing = (await session.execute(select(ComplianceFiling).where(
        ComplianceFiling.firm_id == firm.id, ComplianceFiling.obligation == o.key, ComplianceFiling.period == label))).scalar_one_or_none()
    if existing is not None:
        raise CalendarError(f"{o.label} for {label} was recorded on {existing.filed_on.isoformat()} by {existing.recorded_by}.")
    src = _source(o.figure, today)
    return {"obligation": o, "period": label, "due_on": known[label], "filed_on": day, "reference": ref[:300],
            "citation": src["source"], "due_basis": o.due_basis}


async def record_filing(session: AsyncSession, firm: Firm, *, by: str, note: str | None = None, **terms) -> dict:
    p = await prepare_filing(session, firm, **terms)
    row = ComplianceFiling(firm_id=firm.id, obligation=p["obligation"].key, period=p["period"], due_on=p["due_on"],
                           filed_on=p["filed_on"], reference=p["reference"], recorded_by=by, note=(note or "").strip() or None)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="compliance_filing_recorded", actor=by, content={
        "obligation": row.obligation, "period": row.period, "due_on": row.due_on.isoformat(),
        "filed_on": row.filed_on.isoformat(), "reference": row.reference, "market": "NZ"})
    return await overview(session, firm)
