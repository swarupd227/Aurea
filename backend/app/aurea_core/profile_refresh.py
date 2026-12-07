"""Risk profiles refreshed on the firm's stated cycle (B-563).

The cycle is the firm's own: compliance records how many months, the document that states it and why. There is no default
and no figure taken from a rule, so with none recorded every due date reads "not assessed". A profile in force is the
questionnaire a mandate rests on today, as `risk_profile` reads it: a person's or a trust's own answers, else the
household's. Its refresh falls that many calendar months after the day it was answered, and only new answers move it: an
adviser adopting or keeping a result does not.

It shows and it reminds. A profile past its date holds no advice, order or fee, and changes no mandate; `india_reminders`
gives the household's recorded adviser a task. Nothing here says the firm complies with anything.
"""
from __future__ import annotations

import calendar
import uuid
from datetime import date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, firm_time, governance, risk_profile
from app.models.enums import UserRole
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm
from app.provenance import ledger

KEY = "risk_profile_refresh"
KIND = "risk_refresh"
MOST_MONTHS = 120              # an input bound, not a rule
SOON_DAYS = 30                 # how far ahead a refresh shows as due soon and gets its task
NOT_APPLICABLE = "The risk profile refresh cycle is kept for a firm holding an Indian licence."
NO_CYCLE = "No refresh cycle is recorded, so when a profile falls due is not assessed."
BLOCKS_NOTHING = "A profile past its date holds nothing: it is shown, and its adviser is given a task."
# The most pressing first, so a book reads by what needs doing.
_ORDER = ("overdue", "due_soon", "not_assessed", "current", "not_taken")


class RefreshError(ValueError):
    """The request was refused, in words a person can act on."""


def applies(firm: Firm | None) -> bool:
    return governance.applies(firm)


def cycle(firm: Firm) -> dict | None:
    """The cycle on file, or None. Never a default."""
    held = (firm.settings or {}).get(KEY) or {}
    return dict(held) if held.get("months") else None


def due_day(answered: date, months: int) -> date:
    """That many calendar months on; a day the month does not have is its last."""
    year, month = divmod(answered.month - 1 + months, 12)
    year, month = answered.year + year, month + 1
    return date(year, month, min(answered.day, calendar.monthrange(year, month)[1]))


def _state(due: date, today: date) -> str:
    return "overdue" if due < today else "due_soon" if (due - today).days <= SOON_DAYS else "current"


def prepare_cycle(firm: Firm, role: UserRole | str, *, months=None, source: str | None = None, reason: str | None = None) -> dict:
    """What recording a cycle would refuse, refused without writing. 0 months records that there is none."""
    if not applies(firm):
        raise RefreshError(NOT_APPLICABLE)
    if role is None or str(role) != str(UserRole.COMPLIANCE):
        raise RefreshError("The refresh cycle is compliance's to record.")
    try:
        number = float(str(months).strip())
    except ValueError:
        number = -1.0
    if not (0 <= number <= MOST_MONTHS and number == int(number)):
        raise RefreshError(f"The cycle is a whole number of months from 1 to {MOST_MONTHS}, or 0 to record none.")
    number = int(number)
    document = " ".join(str(source or "").split())[:300]
    if number and len(document) < 3:
        raise RefreshError("Name the document that states the cycle, such as the firm's risk profiling policy and its clause.")
    words = " ".join(str(reason or "").split())[:500]
    if len(words) < 3:
        raise RefreshError("Give the reason for the change; it goes on the audit log.")
    was = cycle(firm)
    if (was is None and not number) or (was and was["months"] == number and was["source"] == document):
        raise RefreshError("That is already what is on file.")
    return {"was": was, "months": number or None, "source": document if number else None, "reason": words}


async def set_cycle(session: AsyncSession, firm: Firm, *, actor: User, **terms) -> dict:
    p = prepare_cycle(firm, actor.role, **terms)
    after = ({"months": p["months"], "source": p["source"], "recorded_by": actor.email,
              "recorded_on": firm_time.today(firm).isoformat()} if p["months"] else None)
    settings = dict(firm.settings or {})
    if after:
        settings[KEY] = after
    else:
        settings.pop(KEY, None)
    firm.settings = settings
    detail = {"before": p["was"], "after": after, "reason": p["reason"]}
    session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email, event_type="risk_profile.refresh_cycle_set",
                           subject="Risk profile refresh cycle", detail=detail))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="risk_refresh_cycle", actor=actor.email, content=detail)
    return await view(session, firm)


async def profiles(session: AsyncSession, firm: Firm, household_id: uuid.UUID | None = None) -> list[dict]:
    """Each questionnaire in force with its refresh date, and each mandate with none. Clients who have left are not listed."""
    held, today = cycle(firm), firm_time.today(firm)
    active = {str(h.id) for h in await advisers._active(session, firm.id)}
    out: list[dict] = []
    for h in await risk_profile._views(session, firm.id, household_id):
        if h["household_id"] not in active:
            continue
        in_force: dict[str | None, dict] = {}
        for m in h["mandates"]:
            own = m["assessment"]
            a = own or h["assessment"]
            a = a if a and a["indicated"] else None
            key = a["id"] if a else None
            row = in_force.setdefault(key, {"assessment": a, "of": m["owner"] if a and own else None, "mandates": []})
            row["mandates"].append(m["mandate"])
        if not h["mandates"] and h["assessment"] and h["assessment"]["indicated"]:
            in_force[h["assessment"]["id"]] = {"assessment": h["assessment"], "of": None, "mandates": []}
        for row in in_force.values():
            a = row["assessment"]
            answered = firm_time.today(firm, datetime.fromisoformat(a["completed_at"])) if a else None
            due = due_day(answered, held["months"]) if held and answered else None
            out.append({
                "household_id": h["household_id"], "household": h["household"], "of": row["of"], "mandates": row["mandates"],
                "indicated": a["indicated"] if a else None, "answered_on": answered.isoformat() if answered else None,
                "due_on": due.isoformat() if due else None, "days": (due - today).days if due else None,
                "state": "not_taken" if a is None else _state(due, today) if due else "not_assessed",
            })
    return sorted(out, key=lambda r: (_ORDER.index(r["state"]), r["due_on"] or r["answered_on"] or "", r["household"], r["of"] or ""))


async def view(session: AsyncSession, firm: Firm, household_id: uuid.UUID | None = None) -> dict:
    if not applies(firm):
        return {"applies": False, "why": NOT_APPLICABLE}
    rows = await profiles(session, firm, household_id)
    counts = {state: sum(1 for r in rows if r["state"] == state) for state in _ORDER}
    return {"applies": True, "as_of": firm_time.today(firm).isoformat(), "cycle": cycle(firm), "soon_days": SOON_DAYS,
            "profiles": rows, "counts": counts, "note": BLOCKS_NOTHING}


def summary(v: dict) -> str:
    """The refresh position in a sentence, for the conversation."""
    if not v.get("applies"):
        return ""
    if not v["cycle"]:
        return f" {NO_CYCLE}"
    c = v["counts"]
    return (f" Refresh, every {v['cycle']['months']} months ({v['cycle']['source']}): {c['overdue']} past its date, "
            f"{c['due_soon']} due within {v['soon_days']} days. {BLOCKS_NOTHING}")


async def reminder_items(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> list[dict]:
    """The household's profiles past their date or due soon, as `india_reminders` raises them. The title carries the day
    answered, so one set of answers gets one task, whatever the cycle is later changed to."""
    held = cycle(firm)
    if held is None:
        return []
    return [{
        "kind": KIND, "label": f"Risk profile answered {r['answered_on']} is due for refresh: {r['of'] or r['household']}",
        "due_on": r["due_on"], "days": r["days"], "state": "overdue" if r["state"] == "overdue" else "due_soon",
        "source": f"The firm's stated cycle of {held['months']} months: {held['source']}", "assumed": None,
        "checklist": "New answers need the client's consent to the profile again before advice; the date itself holds nothing",
    } for r in await profiles(session, firm, household_id) if r["state"] in ("overdue", "due_soon")]


def at_advice(firm: Firm, basis: dict | None, advised_on: date) -> str | None:
    """Whether the answers a recommendation rested on were past the cycle that day, read against the cycle on file now.
    None where there is no cycle or no profile to read."""
    held = cycle(firm) if applies(firm) else None
    if held is None or not basis or basis.get("status") != "on_file":
        return None
    return "past_refresh" if advised_on > due_day(date.fromisoformat(basis["answered_on"]), held["months"]) else "within_cycle"
