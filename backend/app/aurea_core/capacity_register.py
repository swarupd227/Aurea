"""The client-to-capacity register (B-557): which capacity each mandate is in, on whose paper.

`licences.track_for` gives every mandate of a licensed firm a licence, so that an order is always held to one. A mandate
nobody recorded gets a strict default there, which is right for holding a trade and is no evidence of which clients are
advisory. This register keeps the two apart: a capacity is **recorded** only where a person recorded it from the client's
signed agreement, and anything else reads "not recorded", whatever is applied to it.

Recording writes `constraints["service_track"]`, which is what `track_for` reads, so the record and what is enforced are
one. A change to the mandate or its open accounts after a record makes it due for review. The daily reminder job gives
compliance a task for each review, and for a mandate opened after the register was started with none recorded
(`india_reminders`). Mandates that were there before are listed, not tasked one by one. Nothing here blocks an order,
moves anything or tells a client.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, licences
from app.core.db import utcnow
from app.models.capacity_register import CapacityRecord
from app.models.enums import UserRole
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = frozenset({UserRole.COMPLIANCE, UserRole.BRANCH_LEADER})
NOT_RECORDED = "Not recorded"
SOURCE = "The client-to-capacity register: what a person recorded from the signed agreement"


class CapacityError(ValueError):
    """Why a capacity cannot be recorded."""


def _uuid(value, what: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise CapacityError(f"Give the {what} from the capacity register.")


def _name(key: str | None) -> str | None:
    return licences.LICENCES[key].name if key in licences.LICENCES else key


async def _accounts(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, list[dict]]:
    """Each mandate's open accounts."""
    out: dict[uuid.UUID, list[dict]] = {}
    for a in (await session.execute(select(Account).where(Account.firm_id == firm_id, Account.mandate_id.is_not(None))
                                    .order_by(Account.name, Account.id))).scalars().all():
        if a.status != "closed":
            out.setdefault(a.mandate_id, []).append({"id": str(a.id), "name": a.name, "registration": a.registration_type})
    return out


async def _households(session: AsyncSession, firm_id: uuid.UUID) -> tuple[dict, dict]:
    """Which household each person or entity is in, and each household's name."""
    owners: dict[uuid.UUID, uuid.UUID] = {}
    for model in (Person, LegalEntity):
        for oid, hid in (await session.execute(select(model.id, model.household_id).where(model.firm_id == firm_id))).all():
            if hid:
                owners[oid] = hid
    names = dict((await session.execute(select(Household.id, Household.name).where(Household.firm_id == firm_id))).all())
    return owners, names


async def _records(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, list[CapacityRecord]]:
    """Every record by mandate, oldest first; the last one stands."""
    out: dict[uuid.UUID, list[CapacityRecord]] = {}
    for r in (await session.execute(select(CapacityRecord).where(CapacityRecord.firm_id == firm_id)
                                    .order_by(CapacityRecord.created_at, CapacityRecord.id))).scalars().all():
        out.setdefault(r.mandate_id, []).append(r)
    return out


def _instant(value: datetime) -> datetime:
    """A stored instant as naive UTC: SQLite hands one back naive and Postgres aware."""
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def changes_since(firm: Firm, mandate: Mandate, accounts: list[dict], record: CapacityRecord) -> list[str]:
    """What is different from the day the capacity was recorded."""
    out: list[str] = []
    if not mandate.is_active:
        return ["mandate no longer active"]
    if str(mandate.mandate_type) != record.mandate_type:
        out.append(f"mandate type {record.mandate_type} to {mandate.mandate_type}")
    before = {a["id"]: a for a in record.accounts or []}
    now = {a["id"]: a for a in accounts}
    out += [f"account added: {a['name']}" for k, a in now.items() if k not in before]
    out += [f"account gone or closed: {a['name']}" for k, a in before.items() if k not in now]
    out += [f"registration changed: {a['name']}" for k, a in now.items() if k in before and a["registration"] != before[k]["registration"]]
    applied = licences.track_for(firm, mandate)
    if applied is not None and applied.key != record.licence:
        out.append(f"applied now is {applied.name}, not {_name(record.licence)}")
    return out


def _row(firm: Firm, mandate: Mandate, household: tuple, accounts: list[dict], history: list[CapacityRecord]) -> dict:
    applied = licences.track_for(firm, mandate)
    record = history[-1] if history else None
    changes = changes_since(firm, mandate, accounts, record) if record else []
    on_mandate = (mandate.constraints or {}).get("service_track")
    if record is not None and applied is not None and applied.key == record.licence:
        basis = "recorded"
    else:
        basis = "on_mandate" if applied is not None and on_mandate == applied.key else "default"
    state = "not_recorded" if record is None else "ended" if not mandate.is_active else "review_due" if changes else "recorded"
    return {
        "mandate_id": str(mandate.id), "mandate": mandate.name, "mandate_type": str(mandate.mandate_type),
        "household_id": str(household[0]) if household[0] else None, "household": household[1],
        "state": state,
        "capacity": record.licence if record else None,
        "capacity_name": _name(record.licence) if record else NOT_RECORDED,
        # What the product holds this mandate to now, and why: not evidence of its capacity unless `basis` is recorded.
        "applied": applied.key if applied else None, "applied_name": applied.name if applied else None, "basis": basis,
        "per_trade_consent": applied.per_trade_consent if applied else None,
        "agreement_on": record.agreement_on.isoformat() if record else None,
        "document": record.source_document if record else None,
        "recorded_by": record.recorded_by if record else None,
        "recorded_on": firm_time.today(firm, record.created_at).isoformat() if record else None,
        "changes": changes, "records": len(history),
        "history": [{"capacity": h.licence, "capacity_name": _name(h.licence), "agreement_on": h.agreement_on.isoformat(),
                     "document": h.source_document, "reason": h.reason, "recorded_by": h.recorded_by,
                     "recorded_on": firm_time.today(firm, h.created_at).isoformat()} for h in reversed(history)],
    }


async def register(session: AsyncSession, firm: Firm, *, household_id=None) -> dict:
    """The register: every active mandate, and an ended one that had a capacity recorded. Writes nothing."""
    today = firm_time.today(firm)
    if not licences.held(firm):
        return {"applies": False, "as_of": today.isoformat(), "rows": []}
    owners, names = await _households(session, firm.id)
    hid = None
    if household_id not in (None, ""):
        hid = _uuid(household_id, "household")
        if hid not in names:
            raise CapacityError("Household not found.")
    accounts, records = await _accounts(session, firm.id), await _records(session, firm.id)
    started = min((_instant(h[0].created_at) for h in records.values()), default=None)
    rows = []
    for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id).order_by(Mandate.name, Mandate.id))).scalars().all():
        home = owners.get(m.person_id or m.entity_id)
        if (not m.is_active and m.id not in records) or (hid is not None and home != hid):
            continue
        row = _row(firm, m, (home, names.get(home)), accounts.get(m.id, []), records.get(m.id, []))
        row["opened_since_register"] = started is not None and _instant(m.created_at) > started
        rows.append(row)
    rows.sort(key=lambda r: (r["household"] or "", r["mandate"]))
    count = {s: sum(1 for r in rows if r["state"] == s) for s in ("recorded", "review_due", "not_recorded", "ended")}
    return {"applies": True, "as_of": today.isoformat(), "household": names.get(hid) if hid else None, "rows": rows,
            "counts": {"mandates": len(rows) - count["ended"], **count},
            "licences": [{"key": l.key, "name": l.name} for l in licences.held(firm)]}


async def prepare(session: AsyncSession, firm: Firm, role, *, mandate_id=None, capacity: str | None = None,
                  agreement_signed_on=None, document: str | None = None, reason: str | None = None) -> dict:
    """Every check `record` makes, with nothing written."""
    if not licences.held(firm):
        raise CapacityError("A capacity is recorded for a firm that holds licences.")
    if role not in RECORDERS:
        raise CapacityError("Compliance or a branch leader records a mandate's capacity, from the client's signed agreement.")
    mandate = await session.get(Mandate, _uuid(mandate_id, "mandate"))
    if mandate is None or mandate.firm_id != firm.id:
        raise CapacityError("Mandate not found.")
    if not mandate.is_active:
        raise CapacityError("This mandate is not active.")
    held = licences.held(firm)
    wanted = " ".join((capacity or "").split()).lower()
    licence = next((l for l in held if wanted in (l.key, l.name.lower())), None)
    if licence is None:
        raise CapacityError(f"The capacity is one the firm holds: {', '.join(l.key for l in held)}.")
    today = firm_time.today(firm)
    try:
        day = agreement_signed_on if isinstance(agreement_signed_on, date) else date.fromisoformat(str(agreement_signed_on or "").strip())
    except ValueError:
        raise CapacityError("Give the day the agreement was signed, as YYYY-MM-DD.")
    if day > today:
        raise CapacityError("The agreement's day cannot be in the future.")
    doc = " ".join((document or "").split())
    if len(doc) < 5:
        raise CapacityError("Name the signed agreement and where it is filed.")
    if len(doc) > 300:
        raise CapacityError("Name the agreement in 300 characters or fewer.")
    why = " ".join((reason or "").split()) or None
    accounts = (await _accounts(session, firm.id)).get(mandate.id, [])
    history = (await _records(session, firm.id)).get(mandate.id, [])
    before = history[-1] if history else None
    if before is not None:
        if why is None:
            raise CapacityError("A capacity is already on record: say why it is recorded again.")
        if (before.licence, before.agreement_on, before.source_document) == (licence.key, day, doc) \
                and not changes_since(firm, mandate, accounts, before):
            raise CapacityError("Nothing changes: this capacity is already on file.")
    owners, names = await _households(session, firm.id)
    home = owners.get(mandate.person_id or mandate.entity_id)
    return {"mandate": mandate, "household_id": home, "household": names.get(home), "licence": licence, "agreement_on": day,
            "document": doc, "reason": why, "accounts": accounts, "before": before, "applied": licences.track_for(firm, mandate)}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare(session, firm, role, **terms)
    mandate, licence = p["mandate"], p["licence"]
    row = CapacityRecord(created_at=utcnow(), firm_id=firm.id, mandate_id=mandate.id, licence=licence.key, agreement_on=p["agreement_on"],
                         source_document=p["document"], reason=p["reason"], mandate_type=str(mandate.mandate_type), accounts=p["accounts"],
                         recorded_by=by)
    session.add(row)
    mandate.constraints = {**(mandate.constraints or {}), "service_track": licence.key}      # what licences.track_for reads
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="mandate_capacity_recorded", actor=by, content={
        "mandate_id": str(mandate.id), "capacity": licence.key, "was_applied": p["applied"].key if p["applied"] else None,
        "agreement_on": row.agreement_on.isoformat(), "document": row.source_document, "reason": row.reason})
    return {"mandate_id": str(mandate.id), "mandate": mandate.name, "household": p["household"], "capacity": licence.key,
            "capacity_name": licence.name, "register": await register(session, firm, household_id=p["household_id"])}


async def review_items(session: AsyncSession, firm: Firm) -> list[tuple[Household | None, dict]]:
    """For the reminder job: one item per recorded mandate due for review, and per mandate opened since the register was
    started with none recorded, with its household.

    The label carries the mandate, and for a review the record it is measured from and what changed, so each is raised
    once and a later change is raised again."""
    view = await register(session, firm)
    if not view["applies"]:
        return []
    today = view["as_of"]
    homes = {str(h.id): h for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    out = []
    for r in view["rows"]:
        if r["state"] == "recorded" or (r["state"] == "not_recorded" and not r["opened_since_register"]):
            continue
        label = (f"Capacity not recorded: {r['mandate']}" if r["state"] == "not_recorded"
                 else f"Capacity review, record {r['records']}: {r['mandate']}: {'; '.join(r['changes'])}")
        out.append((homes.get(r["household_id"]), {"kind": "capacity", "label": label, "due_on": today, "state": "due_soon",
                                                   "source": SOURCE, "assumed": None, "days": 0}))
    return out
