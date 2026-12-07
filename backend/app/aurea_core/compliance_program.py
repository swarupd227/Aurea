"""Conflicts inventory and supervisory grid (L200-7 §2.2, §3.1, §10; B-559).

What each obligation shows is read, not declared: a row a module evidences names the module and its latest record
(`compliance_artefacts.READERS`); anything else is evidenced by a person, with the document, added and never edited. A
conflict's review carries its document, and a change to a conflict or a row keeps what it said before with a reason
(`ComplianceProgramEvent`). A date stamped before B-559 has no document behind it: it is shown and does not count. An
empty grid or inventory is "not assessed", never 0 or 100 percent. Nothing here says the firm is compliant.

The writes are compliance's and an administrator's, from the page and the conversation alike, and each is on the ledger.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import compliance_artefacts, compliance_calendar, firm_time
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.compliance_program import CONFLICT_STATUSES, ComplianceProgramEvent, ConflictInventoryItem, WSPRule
from app.models.tenant import Firm
from app.provenance import ledger

_FREQUENCY_DAYS = {
    "daily": 1, "weekly": 7, "monthly": 31, "quarterly": 93, "half_yearly": 184, "annual": 366,
    "per_event": None, "not_stated": None,  # neither runs on a clock
}
FREQUENCIES = tuple(_FREQUENCY_DAYS)
WRITERS = frozenset({UserRole.COMPLIANCE, UserRole.ADMIN})
CONFLICT_FIELDS = {"title": 200, "mechanism_of_harm": 4000, "mitigation": 4000, "disclosure": 4000, "owner": 120, "status": 16,
                   "review_cadence_days": None, "notes": 4000}
RULE_FIELDS = {"obligation": 300, "designated_role": 120, "supervisory_activity": 4000, "frequency": 32,
               "evidence_description": 4000, "is_active": None}
NEW_CONFLICT = ("title", "mechanism_of_harm", "mitigation", "disclosure")
NEW_RULE = ("obligation", "designated_role", "supervisory_activity", "frequency", "evidence_description")


class ProgramError(ValueError):
    """This cannot be recorded, with the reason."""


def _aware(dt):
    """SQLite round-trips a DateTime(timezone=True) column as naive; Postgres does not."""
    return dt if dt is None or dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


async def _events(session: AsyncSession, *, firm_id: uuid.UUID, subject: str) -> dict[str, list[ComplianceProgramEvent]]:
    rows = (await session.execute(select(ComplianceProgramEvent).where(
        ComplianceProgramEvent.firm_id == firm_id, ComplianceProgramEvent.subject == subject)
        .order_by(ComplianceProgramEvent.happened_on, ComplianceProgramEvent.created_at))).scalars().all()
    out: dict[str, list] = {}
    for r in rows:
        out.setdefault(r.subject_key, []).append(r)
    return out


def _event_view(e: ComplianceProgramEvent) -> dict:
    return {"kind": e.kind, "on": e.happened_on.isoformat(), "document": e.document, "note": e.note,
            "changes": e.changes or {}, "by": e.recorded_by}


# ── Reads ────────────────────────────────────────────────────────────────────────────────────────────────────────────

async def conflicts(session: AsyncSession, *, firm_id: uuid.UUID) -> list[dict]:
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    events = await _events(session, firm_id=firm_id, subject="conflict")
    facts = await compliance_artefacts.conflict_facts(session, firm)
    items = (await session.execute(select(ConflictInventoryItem).where(ConflictInventoryItem.firm_id == firm_id)
                                   .order_by(ConflictInventoryItem.title))).scalars().all()
    out = []
    for c in items:
        history = events.get(c.conflict_key, [])
        reviews = [e for e in history if e.kind == "review"]
        stamp = c.last_reviewed_at or c.created_at
        anchor = firm_time.today(firm, _aware(stamp)) if stamp else today
        over = (today - (anchor + timedelta(days=c.review_cadence_days))).days if c.status == "active" else 0
        out.append({
            "id": str(c.id), "conflict_key": c.conflict_key, "title": c.title, "mechanism_of_harm": c.mechanism_of_harm,
            "mitigation": c.mitigation, "disclosure": c.disclosure, "owner": c.owner, "status": c.status,
            "review_cadence_days": c.review_cadence_days, "notes": c.notes, "fact": facts.get(c.conflict_key),
            "last_reviewed_at": c.last_reviewed_at.isoformat() if c.last_reviewed_at else None,
            "last_reviewed_by": c.last_reviewed_by,
            "review_document": reviews[-1].document if reviews else None,
            "days_overdue": max(over, 0), "history": [_event_view(e) for e in history],
        })
    return out


async def conflicts_summary(session: AsyncSession, *, firm_id: uuid.UUID, rows: list[dict] | None = None) -> dict:
    """Status counts and which conflicts are past their own review cadence (§2.2)."""
    rows = rows if rows is not None else await conflicts(session, firm_id=firm_id)
    active = sum(1 for c in rows if c["status"] == "active")
    return {
        "total": len(rows), "active": active, "retired": sum(1 for c in rows if c["status"] == "retired"),
        "state": "assessed" if active else "not_assessed",
        "overdue_review": sorted(({"conflict_key": c["conflict_key"], "title": c["title"], "last_reviewed_at": c["last_reviewed_at"],
                                   "days_overdue": c["days_overdue"]} for c in rows if c["days_overdue"] > 0),
                                 key=lambda r: r["conflict_key"]),
    }


async def grid(session: AsyncSession, *, firm_id: uuid.UUID, role=None) -> list[dict]:
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    events = await _events(session, firm_id=firm_id, subject="rule")
    rows = (await session.execute(select(WSPRule).where(WSPRule.firm_id == firm_id).order_by(WSPRule.rule_key))).scalars().all()
    overdue_filings: set[str] = set()
    if any((reader := compliance_artefacts.READERS.get(x.rule_key)) and reader.filing for x in rows):
        overdue_filings = {i["obligation"] for i in (await compliance_calendar.overview(session, firm))["items"]
                           if i["state"] == "overdue"}
    out = []
    for r in rows:
        reader = compliance_artefacts.READERS.get(r.rule_key)
        history = events.get(r.rule_key, [])
        recorded = [e for e in history if e.kind == "evidence"]
        hand = recorded[-1] if recorded else None
        restricted = bool(reader and reader.roles and role not in reader.roles)
        found = await reader.read(session, firm) if reader and not restricted else None
        last = max((d for d in (found[0] if found else None, hand.happened_on if hand else None) if d), default=None)
        window = _FREQUENCY_DAYS.get(r.frequency)
        if restricted:
            state = "restricted"
        elif reader and reader.filing:
            state = "overdue" if reader.filing in overdue_filings else "current" if last else "none"
        elif window is not None and last is not None and (today - last).days > window:
            state = "overdue"
        else:
            state = "current" if last else "none"
        stale = r.is_active and not restricted and (
            state == "overdue" or (state == "none" and window is not None and not (reader and reader.filing)))
        out.append({
            "id": str(r.id), "rule_key": r.rule_key, "ontology_rule_id": r.ontology_rule_id, "obligation": r.obligation,
            "designated_role": r.designated_role, "supervisory_activity": r.supervisory_activity, "frequency": r.frequency,
            "evidence_description": r.evidence_description, "is_active": r.is_active, "change_log": r.change_log,
            "module": reader.module if reader else None, "evidence_automated": reader is not None,
            "artefact": {"on": found[0].isoformat(), "said": found[1]} if found else None,
            "evidence": None if restricted or not hand else {"on": hand.happened_on.isoformat(), "document": hand.document,
                                                              "by": hand.recorded_by},
            "last_evidence_at": hand.happened_on.isoformat() if hand and not restricted else None,
            # A date stamped before evidence carried a document: shown, and counted nowhere.
            "undocumented_stamp": (firm_time.today(firm, _aware(r.last_evidence_at)).isoformat()
                                   if r.last_evidence_at and not recorded and not restricted else None),
            "state": state, "stale": stale,
            "history": [] if restricted else [_event_view(e) for e in history],
        })
    return out


async def evidence_coverage(session: AsyncSession, *, firm_id: uuid.UUID, role=None, rows: list[dict] | None = None) -> dict:
    """§10's evidence coverage: active rows a module evidences against those a person must, and which are stale."""
    rows = rows if rows is not None else await grid(session, firm_id=firm_id, role=role)
    live = [r for r in rows if r["is_active"]]
    automated = sum(1 for r in live if r["evidence_automated"])
    return {
        "total_rules": len(live), "inactive_rules": len(rows) - len(live),
        "automated_evidence": automated, "manual_attestation": len(live) - automated,
        "state": "assessed" if live else "not_assessed",
        "coverage_pct": round(100 * automated / len(live), 1) if live else None,
        "nothing_on_file": sum(1 for r in live if r["state"] == "none"),
        "stale_evidence": [{"rule_key": r["rule_key"], "obligation": r["obligation"], "frequency": r["frequency"],
                            "last_evidence_at": r["last_evidence_at"], "evidence_automated": r["evidence_automated"]}
                           for r in live if r["stale"]],
    }


async def overview(session: AsyncSession, *, firm_id: uuid.UUID, role=None) -> dict:
    inventory = await conflicts(session, firm_id=firm_id)
    rows = await grid(session, firm_id=firm_id, role=role)
    return {"conflicts": inventory, "wsp_rules": rows, "summary": {
        "conflicts": await conflicts_summary(session, firm_id=firm_id, rows=inventory),
        "evidence_coverage": await evidence_coverage(session, firm_id=firm_id, rows=rows)}}


def said(result: dict) -> str:
    c, e = result["summary"]["conflicts"], result["summary"]["evidence_coverage"]
    first = ("Conflicts: not assessed, none is active on file." if c["state"] == "not_assessed" else
             f"{c['active']} active conflict(s), {len(c['overdue_review'])} overdue for review.")
    if e["state"] == "not_assessed":
        return f"{first} Obligations grid: not assessed, no row is on file."
    return (f"{first} {e['total_rules']} obligation(s): {e['automated_evidence']} read from a module, "
            f"{e['manual_attestation']} evidenced by a person; {len(e['stale_evidence'])} stale, "
            f"{e['nothing_on_file']} with nothing on file.")


# ── Writes ───────────────────────────────────────────────────────────────────────────────────────────────────────────

def _may(role) -> None:
    if role not in WRITERS:
        raise ProgramError("Compliance or an administrator keeps the conflicts inventory and the obligations grid.")


def _text(value, label: str, limit: int) -> str:
    text = str(value or "").strip()
    if not text:
        raise ProgramError(f"Give the {label}.")
    if len(text) > limit:
        raise ProgramError(f"The {label} is longer than {limit} characters.")
    return text


def _document(value) -> str:
    text = str(value or "").strip()
    if len(text) < 5:
        raise ProgramError("Name the document the record rests on, and where it is filed.")
    return _text(text, "document", 300)


def _day(value, firm: Firm) -> date:
    today = firm_time.today(firm)
    if value in (None, ""):
        return today
    try:
        d = value if isinstance(value, date) else date.fromisoformat(str(value))
    except ValueError:
        raise ProgramError("Give the date as YYYY-MM-DD.")
    if d > today:
        raise ProgramError("The date cannot be ahead.")
    return d


async def _one(session: AsyncSession, firm: Firm, model, column, key, what: str):
    key = _text(key, f"{what} key", 64)
    row = (await session.execute(select(model).where(model.firm_id == firm.id, column == key))).scalar_one_or_none()
    return key, row


async def prepare_evidence(session: AsyncSession, firm: Firm, role, *, rule_key=None, document=None, evidenced_on=None,
                           note=None) -> dict:
    _may(role)
    key, row = await _one(session, firm, WSPRule, WSPRule.rule_key, rule_key, "obligation")
    if row is None:
        raise ProgramError(f"No WSP rule with key '{key}'")
    if not row.is_active:
        raise ProgramError("That obligation is inactive here.")
    return {"row": row, "document": _document(document), "on": _day(evidenced_on, firm), "note": str(note or "").strip() or None}


async def prepare_review(session: AsyncSession, firm: Firm, role, *, conflict_key=None, document=None, reviewed_on=None,
                         notes=None) -> dict:
    _may(role)
    key, row = await _one(session, firm, ConflictInventoryItem, ConflictInventoryItem.conflict_key, conflict_key, "conflict")
    if row is None:
        raise ProgramError(f"No conflict-inventory item with key '{key}'")
    if row.status != "active":
        raise ProgramError("That conflict is retired here.")
    return {"row": row, "document": _document(document), "on": _day(reviewed_on, firm), "note": str(notes or "").strip() or None}


async def _record(session: AsyncSession, firm: Firm, by: str, *, subject: str, key: str, kind: str, on: date,
                  document=None, note=None, changes=None) -> None:
    session.add(ComplianceProgramEvent(firm_id=firm.id, subject=subject, subject_key=key, kind=kind, happened_on=on,
                                       document=document, note=note, changes=changes or {}, recorded_by=by[:200]))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type=f"compliance_{subject}_{kind}", actor=by, content={
        "key": key, "on": on.isoformat(), "document": document, "note": note, "changes": changes or {}})


def _stamp(firm: Firm, on: date, current):
    """The row's latest date: now for today, midday for an earlier day, and never moved back."""
    new = utcnow() if on == firm_time.today(firm) else datetime.combine(on, time(12), tzinfo=timezone.utc)
    return new if current is None or _aware(current) < new else current


async def record_evidence(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_evidence(session, firm, role, **terms)
    row = p["row"]
    row.last_evidence_at = _stamp(firm, p["on"], row.last_evidence_at)
    await _record(session, firm, by, subject="rule", key=row.rule_key, kind="evidence", on=p["on"], document=p["document"],
                  note=p["note"])
    return {"rule_key": row.rule_key, "obligation": row.obligation, "evidenced_on": p["on"].isoformat(), "document": p["document"]}


async def record_review(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_review(session, firm, role, **terms)
    row = p["row"]
    stamp = _stamp(firm, p["on"], row.last_reviewed_at)
    if stamp is not row.last_reviewed_at:
        row.last_reviewed_at, row.last_reviewed_by = stamp, by[:120]
    await _record(session, firm, by, subject="conflict", key=row.conflict_key, kind="review", on=p["on"],
                  document=p["document"], note=p["note"])
    return {"conflict_key": row.conflict_key, "title": row.title, "reviewed_on": p["on"].isoformat(), "document": p["document"]}


def _value(field: str, value, limit):
    if field == "review_cadence_days":
        if not str(value).strip().isdigit() or int(value) < 1:
            raise ProgramError("The review cadence is a number of days.")
        return int(value)
    if field == "is_active":
        if str(value).lower() not in ("true", "false"):
            raise ProgramError("is_active is true or false.")
        return str(value).lower() == "true"
    text = _text(value, field.replace("_", " "), limit)
    if field == "status" and text not in CONFLICT_STATUSES:
        raise ProgramError(f"status must be one of {', '.join(CONFLICT_STATUSES)}.")
    if field == "frequency" and text not in FREQUENCIES:
        raise ProgramError(f"frequency must be one of {', '.join(FREQUENCIES)}.")
    return text


async def _prepare_row(session: AsyncSession, firm: Firm, role, *, model, column, key, what, fields, needed, reason, values) -> dict:
    _may(role)
    key, row = await _one(session, firm, model, column, key, what)
    given = {f: _value(f, v, fields[f]) for f, v in values.items() if f in fields and v not in (None, "")}
    why = str(reason or "").strip() or None
    if row is None:
        missing = [f for f in needed if f not in given]
        if missing:
            raise ProgramError(f"A new {what} needs: {', '.join(m.replace('_', ' ') for m in missing)}.")
        return {"key": key, "row": None, "values": given, "changes": {}, "reason": why}
    changes = {f: [getattr(row, f), v] for f, v in given.items() if v != getattr(row, f)}
    if not changes:
        raise ProgramError("Say what to change: nothing given differs from what is on file.")
    if why is None or len(why) < 5:
        raise ProgramError("Give the reason for the change.")
    return {"key": key, "row": row, "values": given, "changes": changes, "reason": why}


async def prepare_conflict(session: AsyncSession, firm: Firm, role, *, conflict_key=None, reason=None, **values) -> dict:
    return await _prepare_row(session, firm, role, model=ConflictInventoryItem, column=ConflictInventoryItem.conflict_key,
                              key=conflict_key, what="conflict", fields=CONFLICT_FIELDS, needed=NEW_CONFLICT, reason=reason,
                              values=values)


async def prepare_obligation(session: AsyncSession, firm: Firm, role, *, rule_key=None, reason=None, **values) -> dict:
    return await _prepare_row(session, firm, role, model=WSPRule, column=WSPRule.rule_key, key=rule_key, what="obligation",
                              fields=RULE_FIELDS, needed=NEW_RULE, reason=reason, values=values)


async def record_conflict(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_conflict(session, firm, role, **terms)
    row, kind = p["row"], "changed"
    if row is None:
        row, kind = ConflictInventoryItem(firm_id=firm.id, conflict_key=p["key"], **{"status": "active", **p["values"]}), "added"
        session.add(row)
    for field, (_, after) in p["changes"].items():
        setattr(row, field, after)
    await _record(session, firm, by, subject="conflict", key=p["key"], kind=kind, on=firm_time.today(firm), note=p["reason"],
                  changes=p["changes"])
    return {"conflict_key": p["key"], "title": row.title, "recorded": kind, "id": str(row.id)}


async def record_obligation(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_obligation(session, firm, role, **terms)
    row, kind = p["row"], "changed"
    if row is None:
        row, kind = WSPRule(firm_id=firm.id, rule_key=p["key"], change_log=[],
                            evidence_automated=p["key"] in compliance_artefacts.READERS, **{"is_active": True, **p["values"]}), "added"
        session.add(row)
    for field, (_, after) in p["changes"].items():
        setattr(row, field, after)
    if p["changes"]:
        row.change_log = [*(row.change_log or []), {"at": utcnow().isoformat(), "by": by, "changed": sorted(p["changes"]),
                                                    "reason": p["reason"]}]
    await _record(session, firm, by, subject="rule", key=p["key"], kind=kind, on=firm_time.today(firm), note=p["reason"],
                  changes=p["changes"])
    return {"rule_key": p["key"], "obligation": row.obligation, "recorded": kind, "id": str(row.id)}
