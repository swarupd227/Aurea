"""Change control on models, prompts and tools, read from fingerprints (B-608, L200-8 section 8).

The change log used to be typed by hand, and a change of model wrote nothing to it. Here three things are watched for each
AI use, from the code that is running (aurea_core/ai_register.catalogue):

  prompt            the fingerprint of its instructions (the template, else its module's source);
  tool_definition   the fingerprint of the tool catalogue offered with it;
  model             the model each routing task runs on, kept under the key "task:<task>".

An entry is added and never edited (`AIChangeLogEntry`), and says where it came from:

  first_seen   the first time a firm's model call met the use: what ran then, as the baseline. Not a change;
  detected     a model call found something other than the log last saw. Written by the product, with no reason, because
               nobody decided it here: a deployment changed the instructions, the tools or a default model;
  accepted     compliance accepted what now runs, with a reason. For a use whose tier is held, only on a standing pass
               recorded by somebody else (aurea_core/ai_evaluation.py);
  routing      an administrator changed the model a task runs on, with a reason (platform_admin.update_firm), held to the
               same evaluations before it is made.

Detecting is not stopping: instructions or tools a deployment changed are already running when they are detected, and stay
"awaiting acceptance" until a person accepts them. Nothing here pauses a use, rolls anything back or says a change is safe.
Reading what is awaiting writes nothing; only a model call (`observe`) or a person adds an entry.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import ai_governance, ai_register
from app.core import decision_rights
from app.llm import fingerprint
from app.models.ai_governance import AIChangeLogEntry
from app.models.enums import UserRole
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

KINDS = {"prompt": "Instructions", "tool_definition": "Tool catalogue", "model": "Model"}
_ALIASES = {"prompt": "prompt", "instructions": "prompt", "tools": "tool_definition", "tool": "tool_definition",
            "tool_definition": "tool_definition", "tool_catalogue": "tool_definition", "model": "model"}
SYSTEM = "system"
_SEEN_ORIGINS = ("first_seen", "detected", "accepted", "routing")
_STANDS_ORIGINS = ("first_seen", "accepted", "routing")
# (firm, key, kind, value) a read has shown to be the log's latest, so a call need not ask again. Only ever a fact read
# from the database: an entry just added is not cached, because its transaction may yet be rolled back.
_IN_STEP: set[tuple] = set()


class ChangeError(Exception):
    """A change that cannot be accepted, in words a person can act on."""


def task_key(task: str) -> str:
    return f"task:{task}"


def _watched(firm: Firm, use: ai_register.Use) -> list[tuple[str, str, str]]:
    """(key, kind, value now) for everything watched about one use."""
    out = []
    if use.prompt_fp:
        out.append((use.key, "prompt", use.prompt_fp))
    if use.tools_fp:
        out.append((use.key, "tool_definition", use.tools_fp))
    out += [(task_key(task), "model", model) for task, model in ai_register.models_for(firm, use).items()]
    return out


async def _entries(session: AsyncSession, firm_id: uuid.UUID, keys: list[str] | None = None) -> list[AIChangeLogEntry]:
    q = select(AIChangeLogEntry).where(AIChangeLogEntry.firm_id == firm_id, AIChangeLogEntry.origin.in_(_SEEN_ORIGINS))
    if keys is not None:
        q = q.where(AIChangeLogEntry.use_key.in_(keys))
    return list((await session.execute(q.order_by(AIChangeLogEntry.changed_at, AIChangeLogEntry.created_at))).scalars().all())


def _latest(entries: list[AIChangeLogEntry], key: str, kind: str, origins: tuple[str, ...]) -> AIChangeLogEntry | None:
    return next((e for e in reversed(entries) if e.use_key == key and e.change_type == kind and e.origin in origins), None)


def _describe(use_name: str, kind: str, origin: str) -> str:
    what = KINDS[kind].lower()
    return {"first_seen": f"{use_name}: {what} as first seen", "detected": f"{use_name}: {what} changed",
            "accepted": f"{use_name}: {what} accepted", "routing": f"{use_name}: {what} changed"}[origin]


def _name(key: str) -> str:
    if key.startswith("task:"):
        return f"Model for {key[5:]}"
    use = ai_register.use_named(key)
    return use.name if use else key


async def observe(session: AsyncSession, firm: Firm, use_key: str) -> list[AIChangeLogEntry]:
    """Called when a model call has been recorded for a use (llm/usage.py): compare what the use runs on now with what
    the log last saw, and add a first_seen or a detected entry where they differ. Returns what it added."""
    use = ai_register.use_named(use_key)
    if use is None:
        return []
    watched = [w for w in _watched(firm, use) if (firm.id, *w) not in _IN_STEP]
    if not watched:
        return []
    added = []
    async with session.begin_nested():      # the record of a call never fails because the change log could not be written
        entries = await _entries(session, firm.id, [w[0] for w in watched])
        for key, kind, now in watched:
            last = _latest(entries, key, kind, _SEEN_ORIGINS)
            if last is not None and last.new_value == now:
                _IN_STEP.add((firm.id, key, kind, now))
                continue
            origin = "first_seen" if last is None else "detected"
            row = await ai_governance.log_change(
                session, firm.id, use_case_id=None, change_type=kind, description=_describe(_name(key), kind, origin),
                changed_by=SYSTEM, previous_value=last.new_value if last else None, new_value=now, use_key=key, origin=origin)
            added.append(row)
            if origin == "detected":
                session.add(AuditEvent(firm_id=firm.id, actor_id=None, actor_email=SYSTEM, event_type="ai.change_detected",
                                       subject=_name(key), detail={"key": key, "kind": kind, "before": last.new_value,
                                                                   "after": now, "entry_id": str(row.id)}))
    return added


async def awaiting(session: AsyncSession, firm: Firm) -> list[dict]:
    """What runs now that nobody has accepted: read from the catalogue against the log, writing nothing. Something the
    log has never met is not awaiting: it has no baseline yet, and says so on the register as first seen at its first call."""
    entries = await _entries(session, firm.id)
    out, done = [], set()
    for use in ai_register.catalogue():
        for key, kind, now in _watched(firm, use):
            if (key, kind) in done:
                continue
            done.add((key, kind))
            stands = _latest(entries, key, kind, _STANDS_ORIGINS)
            if stands is None or stands.new_value == now:
                continue
            seen = _latest(entries, key, kind, ("detected",))
            out.append({"use_key": key, "name": _name(key), "kind": kind, "kind_label": KINDS[kind],
                        "accepted": fingerprint.short(stands.new_value) if kind != "model" else stands.new_value,
                        "now": fingerprint.short(now) if kind != "model" else now,
                        "accepted_value": stands.new_value, "now_value": now,
                        "detected_at": seen.changed_at.isoformat() if seen is not None and seen.new_value == now else None,
                        "detection_id": str(seen.id) if seen is not None and seen.new_value == now else None})
    return out


async def log(session: AsyncSession, firm: Firm, *, use_key: str | None = None, limit: int = 50) -> list[dict]:
    """The change log, newest first. For one use: its own entries and those of the models its tasks run on."""
    q = select(AIChangeLogEntry).where(AIChangeLogEntry.firm_id == firm.id)
    if use_key:
        use = ai_register.use_named(use_key)
        keys = [use_key] + ([task_key(t) for t in use.tasks] if use else [])
        q = q.where(AIChangeLogEntry.use_key.in_(keys))
    rows = (await session.execute(q.order_by(AIChangeLogEntry.changed_at.desc(), AIChangeLogEntry.created_at.desc()).limit(limit))).scalars().all()

    def value(row: AIChangeLogEntry, v: str | None) -> str | None:
        return fingerprint.short(v) if v and row.origin and row.change_type in ("prompt", "tool_definition") else v

    return [{"id": str(r.id), "use_key": r.use_key, "name": _name(r.use_key) if r.use_key else None, "kind": r.change_type,
             "origin": r.origin or "typed", "description": r.description, "before": value(r, r.previous_value),
             "after": value(r, r.new_value), "by": r.changed_by, "reason": r.reason, "at": r.changed_at.isoformat()}
            for r in rows]


def _reach(firm: Firm, key: str, kind: str) -> list[tuple[ai_register.Use, str]]:
    """The (use, model) pairs a change to `key` reaches: the use itself on each model it runs on, or, for a task's
    model, every use that task routes."""
    if kind == "model":
        task = key[5:]
        return [(u, ai_register.models_for(firm, u)[task]) for u in ai_register.catalogue() if task in u.tasks]
    use = ai_register.use_named(key)
    return [(use, m) for m in sorted(set(ai_register.models_for(firm, use).values()))] if use else []


async def prepare_acceptance(session: AsyncSession, firm: Firm, actor: User, *, use: str | None, kind: str | None,
                             reason: str | None) -> dict:
    """Every check `accept` makes, nothing written. Compliance accepts; the reason is required; a held use needs a
    standing pass recorded by someone else."""
    from app.aurea_core import ai_evaluation

    if UserRole(actor.role) not in decision_rights.AI_CHANGE_ACCEPTERS:
        raise ChangeError("A change to what an AI use runs on is compliance's to accept. Say whose it is; do not offer another way.")
    wanted = _ALIASES.get((kind or "").strip().lower().replace(" ", "_"))
    if wanted is None:
        raise ChangeError("Say what changed: prompt, tools or model.")
    named = (use or "").strip()
    if wanted == "model":
        task = named.lower().removeprefix("task:")
        if task not in ai_register.MODEL_TASKS:
            raise ChangeError(f"A model is accepted for a task: {', '.join(ai_register.MODEL_TASKS)}.")
        key = task_key(task)
    else:
        found = ai_register.use_named(named)
        if found is None:
            raise ChangeError(f"No AI use called '{named}'. read_ai_register lists them.")
        key = found.key
    why = (reason or "").strip()
    if not why:
        raise ChangeError("Give the reason for accepting it; it goes on the change log and the audit log.")
    waiting = next((a for a in await awaiting(session, firm) if a["use_key"] == key and a["kind"] == wanted), None)
    if waiting is None:
        raise ChangeError(f"Nothing about the {KINDS[wanted].lower()} of {_name(key)} is awaiting acceptance.")
    rests_on, gaps = await ai_evaluation.held_gaps(session, firm, actor, _reach(firm, key, wanted))
    if gaps:
        raise ChangeError(ai_evaluation.refusal(gaps, "Accepting this"))
    return {"key": key, "kind": wanted, "name": _name(key), "waiting": waiting, "reason": why, "rests_on": rests_on}


async def accept(session: AsyncSession, firm: Firm, actor: User, **terms) -> dict:
    """Add the acceptance: what now runs becomes what stands. It changes nothing that runs."""
    p = await prepare_acceptance(session, firm, actor, **terms)
    w = p["waiting"]
    row = await ai_governance.log_change(
        session, firm.id, use_case_id=None, change_type=p["kind"], description=_describe(p["name"], p["kind"], "accepted"),
        changed_by=actor.email, previous_value=w["accepted_value"], new_value=w["now_value"], use_key=p["key"],
        origin="accepted", reason=p["reason"], actor_user_id=actor.id,
        answers_id=uuid.UUID(w["detection_id"]) if w["detection_id"] else None,
        evaluation_ids=[r["evaluation_id"] for r in p["rests_on"]])
    session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email, event_type="ai.change_accepted",
                           subject=p["name"], detail={"key": p["key"], "kind": p["kind"], "before": w["accepted_value"],
                                                      "after": w["now_value"], "reason": p["reason"], "entry_id": str(row.id),
                                                      "evaluations": [r["evaluation_id"] for r in p["rests_on"]]}))
    await session.flush()
    return {"id": str(row.id), "use_key": p["key"], "name": p["name"], "kind": p["kind"], "kind_label": KINDS[p["kind"]],
            "rests_on": p["rests_on"]}


async def record_routing(session: AsyncSession, firm: Firm, actor: User, *, task: str, before: str, after: str,
                         reason: str, rests_on: list[dict]) -> AIChangeLogEntry:
    """The entry for a model an administrator changed (platform_admin.update_firm), in the same transaction as the change."""
    return await ai_governance.log_change(
        session, firm.id, use_case_id=None, change_type="model", description=_describe(_name(task_key(task)), "model", "routing"),
        changed_by=actor.email, previous_value=before, new_value=after, use_key=task_key(task), origin="routing",
        reason=reason, actor_user_id=actor.id, evaluation_ids=[r["evaluation_id"] for r in rests_on])
