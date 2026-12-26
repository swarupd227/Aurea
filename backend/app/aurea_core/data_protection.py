"""Personal data: the firm's notice, and each consent's purposes (B-609, L200-8 India section 6; gap analysis item 10).

**A notice is what compliance recorded from the firm's own document.** One row per version: the day it took effect, the
purposes and the kinds of data it names, in its own words, and where the document is filed. Nothing here writes a notice,
words a purpose or says which lawful basis a purpose rests on: that waits for counsel, and reads "not assessed".

**A consent says what it covers.** The consent registry (aurea_core/consents.py) takes two kinds for a firm in India: the
notice given to a client (`data_notice`), and the client's consent to purposes that notice names (`personal_data`). Either
names its notice version; the consent carries the purposes and kinds of data it covers, each one of that notice's own.
Every other kind may carry them too. A withdrawal is a new record, and may withdraw some purposes and leave the rest.
Not on file does not mean not given, and nothing is backfilled.

**A withdrawal stops what the product can stop.** Compliance may record, on a notice, which of the product's own processing
a purpose covers (`PROCESSING`). Where a household's consent to that purpose was withdrawn, that processing does not run for
it (`stopped`). Today that is persona profiling alone. Every other read is listed as not stopped, because no rule read here
says which reads rest on consent.

    notices(session, firm_id)                      every version on file, newest first
    prepare_notice / record_notice                 compliance records a version, once
    purposes_for(session, firm_id, household_id)   each purpose a household consented to or withdrew, as it stands
    stopped(session, firm_id, household_id, key)   why this processing does not run for the household, or None
    view(session, firm, household_id=None)         the block the consent registry carries
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets
from app.core import decision_rights
from app.models.consent_registry import DPDP_KINDS, ConsentRecord
from app.models.data_protection import DataNotice
from app.models.enums import UserRole
from app.models.graph import Household
from app.models.onboarding import OnboardingCase
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = decision_rights.DATA_NOTICE_RECORDERS
REFUSED = "The firm's privacy notice is recorded by compliance."
# What the product can stop for one household when a purpose is withdrawn. A key is added only with the gate that reads it.
PROCESSING = {"persona": "Persona profiling from public sources"}
NOT_STOPPED = "Every other read"
LAWFUL_BASIS = {"state": "not_assessed", "label": "Lawful basis by purpose: not assessed", "waits_for": "Counsel"}
NOTE = "As recorded. Not read against the Act."
MAX_ITEMS, ITEM_MAX = 20, 120


class DataProtectionError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return markets.code(getattr(firm, "jurisdiction", None)) == "IN"


def _role(role) -> UserRole | None:
    try:
        return UserRole(role)
    except ValueError:
        return None


def _items(given) -> list[str]:
    """A list as a person gave it: an array, or one string with an item per line or between semicolons."""
    if given is None:
        return []
    parts = given if isinstance(given, (list, tuple)) else str(given).replace("\n", ";").split(";")
    out: list[str] = []
    for part in parts:
        text = " ".join(str(part).split())
        if text and text.lower() not in (o.lower() for o in out):
            out.append(text)
    return out


def _purposes(given) -> list[dict]:
    """Each purpose in the notice's words. `Words = persona` says which processing here it covers."""
    out = []
    for item in _items(given):
        label, _, key = item.rpartition("=") if "=" in item else (item, "", "")
        label, key = label.strip(), key.strip().lower()
        if key and key not in PROCESSING:
            raise DataProtectionError(f"After = give one of: {', '.join(PROCESSING)}. That is the processing a withdrawal stops here.")
        if not label:
            raise DataProtectionError("Give each purpose in the notice's own words.")
        out.append({"label": label, "processing": key or None})
    return out


def notice_view(n: DataNotice, today: date) -> dict:
    return {"id": str(n.id), "version": n.version, "effective_on": n.effective_on.isoformat(), "in_effect": n.effective_on <= today,
            "purposes": [{"label": p["label"], "processing": p.get("processing"),
                          "processing_label": PROCESSING.get(p.get("processing") or "")} for p in n.purposes or []],
            "data_categories": list(n.data_categories or []), "document": n.document, "recorded_by": n.recorded_by,
            "simulated": bool(n.simulated)}


async def notices(session: AsyncSession, firm_id: uuid.UUID) -> list[DataNotice]:
    return list((await session.execute(select(DataNotice).where(DataNotice.firm_id == firm_id)
                                       .order_by(DataNotice.effective_on.desc(), DataNotice.created_at.desc()))).scalars().all())


def standing_notice(rows: list[DataNotice], today: date) -> DataNotice | None:
    """The version in effect: the latest whose day has come. `rows` newest first."""
    return next((n for n in rows if n.effective_on <= today), None)


async def by_version(session: AsyncSession, firm_id: uuid.UUID, version: str | None) -> DataNotice:
    want = " ".join(str(version or "").split())
    if not want:
        raise DataProtectionError("Name the notice version, as read_consents lists it.")
    for n in await notices(session, firm_id):
        if n.version.lower() == want.lower():
            return n
    raise DataProtectionError(f"No privacy notice version {want!r} is on file. Compliance records one from the document.")


async def prepare_notice(session: AsyncSession, firm: Firm, *, role, version: str | None, effective_on: date | None, purposes,
                         data_categories, document: str | None) -> dict:
    if _role(role) not in RECORDERS:
        raise DataProtectionError(REFUSED)
    if not applies(firm):
        raise DataProtectionError("A privacy notice is recorded here for a firm in India only.")
    today = firm_time.today(firm)
    name = " ".join(str(version or "").split())
    if not 1 <= len(name) <= 60:
        raise DataProtectionError("Give the version as the document names it, up to 60 characters.")
    if any(n.version.lower() == name.lower() for n in await notices(session, firm.id)):
        raise DataProtectionError(f"Version {name} is already on file. A notice is not edited: a change is a new version.")
    listed, kinds = _purposes(purposes), _items(data_categories)
    if not listed:
        raise DataProtectionError("Give the purposes the notice names, in its own words.")
    if not kinds:
        raise DataProtectionError("Give the kinds of personal data the notice names, in its own words.")
    if len(listed) > MAX_ITEMS or len(kinds) > MAX_ITEMS or any(len(x) > ITEM_MAX for x in [p["label"] for p in listed] + kinds):
        raise DataProtectionError(f"Up to {MAX_ITEMS} purposes and {MAX_ITEMS} kinds of data, each up to {ITEM_MAX} characters.")
    where = (document or "").strip()
    if len(where) < 5:
        raise DataProtectionError("Say where the notice is filed: the document and its date.")
    return {"version": name, "effective_on": effective_on or today, "purposes": listed, "data_categories": kinds, "document": where[:300]}


async def record_notice(session: AsyncSession, firm: Firm, *, by: str, role, simulated: bool = False, **terms) -> dict:
    r = await prepare_notice(session, firm, role=role, **terms)
    row = DataNotice(firm_id=firm.id, recorded_by=by, simulated=simulated, **r)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="data_notice_recorded", actor=by, content={
        "notice_id": str(row.id), "version": row.version, "effective_on": row.effective_on.isoformat(),
        "purposes": len(r["purposes"]), "data_categories": len(r["data_categories"])})
    return await view(session, firm)


async def tags(session: AsyncSession, firm: Firm, *, kind: str, status: str, notice_version: str | None, purposes, data_categories) -> dict:
    """The notice, purposes and kinds of data a consent carries, checked against the notice it names. For consents.prepare."""
    asked, kinds = _items(purposes), _items(data_categories)
    if kind not in DPDP_KINDS and not (notice_version or asked or kinds):
        return {"notice": None, "purposes": None, "data_categories": None}
    if not applies(firm):
        raise DataProtectionError("A notice version and purposes are recorded on a consent for a firm in India only.")
    notice = await by_version(session, firm.id, notice_version)
    own = {p["label"].lower(): p["label"] for p in notice.purposes or []}
    own_kinds = {c.lower(): c for c in notice.data_categories or []}
    for given, known, what in ((asked, own, "purpose"), (kinds, own_kinds, "kind of data")):
        missing = [g for g in given if g.lower() not in known]
        if missing:
            raise DataProtectionError(f"{missing[0]!r} is not a {what} notice {notice.version} names. It names: {', '.join(known.values())}.")
    if kind == "data_notice":
        if status != "granted":
            raise DataProtectionError("A notice given is recorded as given. A consent the client withdraws is personal_data.")
        return {"notice": notice, "purposes": None, "data_categories": None}
    covered = [own[a.lower()] for a in asked] or (list(own.values()) if kind == "personal_data" else None)
    return {"notice": notice, "purposes": covered,
            "data_categories": [own_kinds[k.lower()] for k in kinds] or (list(own_kinds.values()) if kind == "personal_data" else None)}


async def _household_rows(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID | None = None) -> dict[uuid.UUID, list[ConsentRecord]]:
    """The notice and personal-data records by household, a case's counted for the household it became."""
    rows = (await session.execute(select(ConsentRecord).where(ConsentRecord.firm_id == firm_id, ConsentRecord.kind.in_(DPDP_KINDS)))).scalars().all()
    became: dict[uuid.UUID, uuid.UUID] = {}
    if any(r.household_id is None and r.case_id for r in rows):
        for c in (await session.execute(select(OnboardingCase).where(OnboardingCase.firm_id == firm_id))).scalars().all():
            made = (c.materialized or {}).get("household_id")
            if made:
                became[c.id] = uuid.UUID(str(made))
    out: dict[uuid.UUID, list[ConsentRecord]] = {}
    for r in sorted(rows, key=lambda r: (r.given_on, r.created_at)):
        home = r.household_id or became.get(r.case_id)
        if home and (household_id is None or home == household_id):
            out.setdefault(home, []).append(r)
    return out


def _fold(rows: list[ConsentRecord], by_id: dict[uuid.UUID, DataNotice]) -> dict:
    """What stands for one household, from its records in the order they were given."""
    given, purposes = None, {}
    for r in rows:
        notice = by_id.get(r.notice_id)
        if r.kind == "data_notice":
            if r.status == "granted":
                given = {"version": notice.version if notice else None, "on": r.given_on.isoformat(), "method": r.method, "evidence": r.evidence}
            continue
        maps = {p["label"].lower(): p.get("processing") for p in (notice.purposes if notice else None) or []}
        for label in r.purposes or []:
            purposes[label.lower()] = {"purpose": label, "state": r.status, "on": r.given_on.isoformat(),
                                       "notice_version": notice.version if notice else None, "processing": maps.get(label.lower())}
    return {"notice_given": given, "purposes": list(purposes.values())}


async def purposes_for(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> list[dict]:
    rows = (await _household_rows(session, firm_id, household_id)).get(household_id, [])
    return _fold(rows, {n.id: n for n in await notices(session, firm_id)})["purposes"]


async def stopped(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID, processing: str) -> dict | None:
    """Why this processing does not run for the household: a purpose covering it stands withdrawn, or the household's data
    is restricted on an erasure request compliance accepted (aurea_core/data_requests.py). None when nothing stops it."""
    for p in await purposes_for(session, firm_id, household_id):
        if p["processing"] == processing and p["state"] == "withdrawn":
            return {"why": "consent_withdrawn", "purpose": p["purpose"], "on": p["on"],
                    "said": (f"{PROCESSING[processing]} does not run for this household: its consent to {p['purpose']!r} was withdrawn on "
                             f"{firm_time.spoken(date.fromisoformat(p['on']))}. A new consent is recorded from the client's evidence (record_consent).")}
    from app.aurea_core import data_requests

    held = await data_requests.restriction(session, firm_id, household_id)
    if held:
        return {"why": "restricted", "reference": held["reference"], "on": held["on"],
                "said": (f"{PROCESSING[processing]} does not run for this household: its data is restricted under request "
                         f"{held['reference']}, which compliance accepted.")}
    return None


async def view(session: AsyncSession, firm: Firm, *, household_id: uuid.UUID | None = None) -> dict:
    """The notices on file and, by household, the notice given and the purposes as they stand. Counts say "on file"."""
    today = firm_time.today(firm)
    base = {"applies": applies(firm), "as_of": today.isoformat(), "note": NOTE, "lawful_basis": LAWFUL_BASIS,
            "recorded_by": "Compliance", "household_id": str(household_id) if household_id else None,
            "stops": [{"processing": k, "label": v, "enforced": True} for k, v in PROCESSING.items()], "not_stopped": NOT_STOPPED}
    if not base["applies"]:
        return {**base, "notices": [], "standing": None, "households": [], "counts": None}
    on_file = await notices(session, firm.id)
    by_id = {n.id: n for n in on_file}
    stands = standing_notice(on_file, today)
    stmt = select(Household).where(Household.firm_id == firm.id)
    if household_id is not None:
        stmt = stmt.where(Household.id == household_id)
    homes = (await session.execute(stmt.order_by(Household.name))).scalars().all()
    if household_id is not None and not homes:
        raise DataProtectionError("Household not found.")
    records = await _household_rows(session, firm.id, household_id)
    out = []
    for h in homes:
        if getattr(h, "left_on", None) and household_id is None:
            continue
        f = _fold(records.get(h.id, []), by_id)
        granted = [p for p in f["purposes"] if p["state"] == "granted"]
        withdrawn = [p for p in f["purposes"] if p["state"] == "withdrawn"]
        out.append({"household_id": str(h.id), "household": h.name, "notice_given": f["notice_given"],
                    "notice_current": bool(stands and f["notice_given"] and f["notice_given"]["version"] == stands.version),
                    "purposes": f["purposes"], "granted": len(granted), "withdrawn": len(withdrawn),
                    "stopped": sorted({p["processing"] for p in withdrawn if p["processing"]})})
    return {**base, "notices": [notice_view(n, today) for n in on_file], "standing": notice_view(stands, today) if stands else None,
            "households": out,
            "counts": {"households": len(out), "notice_on_file": sum(1 for h in out if h["notice_given"]),
                       "notice_current": sum(1 for h in out if h["notice_current"]),
                       "consent_on_file": sum(1 for h in out if h["purposes"]),
                       "with_withdrawal": sum(1 for h in out if h["withdrawn"])}}


def said(v: dict) -> str:
    if not v["applies"]:
        return "A privacy notice and consent by purpose are recorded here for a firm in India only."
    c = v["counts"]
    head = (f"Notice version {v['standing']['version']} is in effect ({len(v['notices'])} on file)." if v["standing"] else
            f"No privacy notice version is in effect ({len(v['notices'])} on file); compliance records one from the document.")
    return (f"{head} Of {c['households']} household(s), {c['notice_on_file']} have a notice given on file and {c['consent_on_file']} a "
            f"personal data consent; {c['with_withdrawal']} have a purpose withdrawn. Not on file does not mean not given. "
            "The lawful basis for each purpose is not assessed and waits for counsel; nothing here says a notice or consent meets the Act.")
