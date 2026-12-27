"""A New Zealand firm's outsourcing record, which names this platform (B-737).

A financial advice provider stays responsible for meeting its licence conditions when another person does the work
(standard condition 4, seen as an FMA excerpt and marked so). So the firm keeps a record of who does what for it. This is
that record, from what compliance recorded off each agreement: the provider, what it does in the agreement's words,
whether it holds client information as the agreement states, the agreement and where it is filed, and a review day only
where the firm's own document gives one. A row is added and never edited; a newer recording for the same provider stands
over the older, which stays on file, and an ended arrangement is a new row with its end day.

**The platform is always named.** The firm runs its advice records on this software, so the record lists it as a provider
whether or not the firm has recorded the arrangement: until compliance records the agreement it reads "not on file".
A breach at a provider holding information for the firm is the firm's to notify (Privacy Act ss 120, 121), which is said
beside the list.

Not on file does not mean there is no arrangement. Nothing here assesses a provider, and nothing says the firm is compliant.
"""
from __future__ import annotations

import re
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, nz_registration, nz_working_days as wd
from app.core.security import UserRole
from app.models.nz_registers import OutsourcingArrangement
from app.models.tenant import Firm
from app.provenance import ledger

PLATFORM = "Astra for Wealth"
PLATFORM_ROLE = "The software the firm keeps its client, advice and portfolio records on"
RECORDERS = frozenset({UserRole.COMPLIANCE})
READERS = frozenset({UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.OPERATIONS, UserRole.ADMIN})
LAW = ("nz_fap_outsourcing", "nz_privacy_notifiable_provider")
NOTES = ["The firm stays responsible when another person does the work: an FMA excerpt, page not opened",
         "Not on file does not mean there is no arrangement", "No provider is assessed here"]
NOT_COMPLIANCE = "What compliance recorded from each agreement. It does not say an arrangement meets a licence condition."


class OutsourcingError(ValueError):
    """Why an arrangement cannot be recorded or read."""


def applies(firm: Firm | None) -> bool:
    return nz_registration.is_nz(firm)


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:80]


def _words(value, least: int, most: int, ask: str) -> str:
    text = " ".join(str(value or "").split())
    if len(text) < least:
        raise OutsourcingError(ask)
    if len(text) > most:
        raise OutsourcingError(f"Keep it to {most} characters.")
    return text


def _day(value, what: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise OutsourcingError(f"Give the {what} as YYYY-MM-DD.")


def _flag(value, ask: str) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value if value is not None else "").strip().lower()
    if text not in ("yes", "no", "true", "false"):
        raise OutsourcingError(ask)
    return text in ("yes", "true")


async def _rows(session: AsyncSession, firm_id: uuid.UUID) -> list[OutsourcingArrangement]:
    return list((await session.execute(select(OutsourcingArrangement).where(OutsourcingArrangement.firm_id == firm_id)
                                       .order_by(OutsourcingArrangement.provider_key, OutsourcingArrangement.version))).scalars().all())


def _view(r: OutsourcingArrangement, firm: Firm, today: date, earlier: int) -> dict:
    state = "ended" if r.ended_on and r.ended_on <= today else "on_file"
    return {"id": str(r.id), "provider": r.provider, "is_platform": bool(r.is_platform), "version": r.version, "services": r.services,
            "holds_client_information": bool(r.holds_client_information), "document": r.document, "agreed_on": r.agreed_on.isoformat(),
            "next_review_on": r.next_review_on.isoformat() if r.next_review_on else None,
            "review_overdue": bool(r.next_review_on and state == "on_file" and r.next_review_on < today),
            "ended_on": r.ended_on.isoformat() if r.ended_on else None, "state": state, "earlier_versions": earlier,
            "recorded_by": r.recorded_by, "recorded_on": firm_time.today(firm, r.created_at).isoformat()}


async def overview(session: AsyncSession, firm: Firm) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "arrangements": []}
    by: dict[str, list[OutsourcingArrangement]] = {}
    for r in await _rows(session, firm.id):
        by.setdefault(r.provider_key, []).append(r)
    standing = [_view(rows[-1], firm, today, len(rows) - 1) for rows in by.values()]
    platform = next((a for a in standing if a["is_platform"]), None)
    others = sorted((a for a in standing if not a["is_platform"]), key=lambda a: (a["state"] == "ended", a["provider"].lower()))
    return {"applies": True, "as_of": today.isoformat(),
            "platform": {"name": PLATFORM, "role": PLATFORM_ROLE, "state": platform["state"] if platform else "not_on_file",
                         "record": platform},
            "arrangements": others,
            "counts": {"on_file": sum(1 for a in standing if a["state"] == "on_file"),
                       "ended": sum(1 for a in standing if a["state"] == "ended"),
                       "holding_client_information": sum(1 for a in standing if a["state"] == "on_file" and a["holds_client_information"]),
                       "review_overdue": sum(1 for a in standing if a["review_overdue"])},
            "law": wd.cite(LAW, today), "notes": NOTES, "not_compliance": NOT_COMPLIANCE}


async def staff_view(session: AsyncSession, firm: Firm, role) -> dict:
    if UserRole(role) not in READERS:
        raise OutsourcingError("The outsourcing record is read by compliance, a branch leader, operations and an administrator.")
    return {**await overview(session, firm), "can_record": UserRole(role) in RECORDERS}


def said(v: dict) -> str:
    if not v.get("applies"):
        return "The outsourcing record is kept for a firm in New Zealand."
    c, p = v["counts"], v["platform"]
    return (f"{c['on_file']} arrangement(s) on file, {c['holding_client_information']} holding client information as the agreement "
            f"states, {c['ended']} ended. {p['name']} is listed as a provider: its arrangement is "
            + ("on file. " if p["state"] == "on_file" else "not on file, which does not mean there is no agreement. " if p["state"] == "not_on_file" else "recorded as ended. ")
            + "The firm stays responsible when another person does the work; that condition was seen as an FMA excerpt. "
              "No provider is assessed here, and this does not say the firm is compliant.")


async def prepare(session: AsyncSession, firm: Firm, role, *, provider: str | None = None, platform=None, services: str | None = None,
                  holds_client_information=None, document: str | None = None, agreed_on=None, next_review_on=None, ended_on=None,
                  reason: str | None = None) -> dict:
    """Every check `record` makes, with nothing written."""
    if not applies(firm):
        raise OutsourcingError("The outsourcing record is kept for a firm in New Zealand.")
    if UserRole(role) not in RECORDERS:
        raise OutsourcingError("Compliance records an outsourcing arrangement, from the agreement.")
    today = firm_time.today(firm)
    is_platform = _flag(platform, "") if platform not in (None, "") else False
    name = " ".join(str(provider or "").split())
    if is_platform:
        if name and _key(name) != _key(PLATFORM):
            raise OutsourcingError(f"The platform's own arrangement is recorded under its name, {PLATFORM}.")
        name = PLATFORM
    elif _key(name) == _key(PLATFORM):
        is_platform = True
        name = PLATFORM
    if len(name) < 2:
        raise OutsourcingError("Name the provider, as the agreement names it.")
    if len(name) > 200:
        raise OutsourcingError("Give the provider's name in 200 characters or fewer.")
    key = _key(name)
    before = [r for r in await _rows(session, firm.id) if r.provider_key == key]
    last = before[-1] if before else None
    what = _words(services if services not in (None, "") else (last.services if last else None), 10, 500,
                  "Say what the provider does for the firm, in the agreement's words.")
    if holds_client_information in (None, ""):
        if last is None:
            raise OutsourcingError("Say whether the provider holds client information, as the agreement states (yes or no).")
        holds = bool(last.holds_client_information)
    else:
        holds = _flag(holds_client_information, "Say whether the provider holds client information: yes or no, as the agreement states.")
    doc = _words(document if document not in (None, "") else (last.document if last else None), 5, 300,
                 "Name the agreement this is recorded from and where it is filed.")
    agreed = _day(agreed_on, "agreement date") or (last.agreed_on if last else None)
    if agreed is None:
        raise OutsourcingError("Give the day the agreement was made (agreed_on).")
    if agreed > today:
        raise OutsourcingError("An agreement cannot be dated in the future.")
    review = _day(next_review_on, "review day") if next_review_on not in (None, "") else (last.next_review_on if last else None)
    ended = _day(ended_on, "end day")
    if ended is not None and ended < agreed:
        raise OutsourcingError("An arrangement cannot end before it was agreed.")
    if ended is not None and ended > today:
        raise OutsourcingError("Record the end when it has happened: an end day cannot be in the future.")
    if last is not None and last.ended_on and ended is None and agreed <= last.ended_on:
        raise OutsourcingError(f"{name}'s arrangement was recorded as ended on {last.ended_on.isoformat()}. A new arrangement carries "
                               "its own, later agreement date.")
    why = _words(reason, 5, 500, "Give the reason for recording this.")
    same = last is not None and (last.services, bool(last.holds_client_information), last.document, last.agreed_on, last.next_review_on,
                                 last.ended_on) == (what, holds, doc, agreed, review, ended)
    if same:
        raise OutsourcingError("Nothing changes: this is what is on file.")
    return {"provider": name, "provider_key": key, "is_platform": is_platform, "services": what, "holds_client_information": holds,
            "document": doc, "agreed_on": agreed, "next_review_on": review, "ended_on": ended, "reason": why, "before": last,
            "version": (last.version if last else 0) + 1}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    await session.execute(select(Firm.id).where(Firm.id == firm.id).with_for_update())
    p = await prepare(session, firm, role, **terms)
    row = OutsourcingArrangement(firm_id=firm.id, provider=p["provider"], provider_key=p["provider_key"], version=p["version"],
                                 is_platform=p["is_platform"], services=p["services"], holds_client_information=p["holds_client_information"],
                                 document=p["document"], agreed_on=p["agreed_on"], next_review_on=p["next_review_on"],
                                 ended_on=p["ended_on"], reason=p["reason"], recorded_by=by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="outsourcing_recorded", actor=by, content={
        "arrangement_id": str(row.id), "provider": row.provider, "version": row.version, "is_platform": row.is_platform,
        "holds_client_information": row.holds_client_information, "agreed_on": row.agreed_on.isoformat(),
        "ended_on": row.ended_on.isoformat() if row.ended_on else None, "document": row.document, "reason": row.reason})
    return {"recorded": f"{row.provider}, version {row.version}", **await staff_view(session, firm, role)}
