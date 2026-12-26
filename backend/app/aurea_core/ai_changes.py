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

  rebased      not a change: the same module, now fingerprinted as its instructions and no longer as the whole file
               (B-627). The entry pairs the two fingerprints, so what stood, what was detected and what was evaluated
               on the file's fingerprint still read as being of the code that runs.

Detecting is not stopping: instructions or tools a deployment changed are already running when they are detected, and stay
"awaiting acceptance" until a person accepts them. Nothing here pauses a use, rolls anything back or says a change is safe.
Reading what is awaiting writes nothing; only a model call (`observe`), the check at start-up (`at_startup`) or a person
adds an entry.

A change is looked for when a use is next called and, since B-627, when the product starts: `at_startup` reads every
use that already has a baseline against the code that has just been deployed, for every firm, so a changed prompt or
tool catalogue is on the log before anyone calls it. A use nobody has called has no baseline and gets none at start-up:
its first call still sets it.

What is awaiting acceptance is put to compliance as a task, one open task for each use (`raise_tasks`): a further change
to the same use rewrites that task, and a task a person closed is not raised again for the same change. Accepting the
last thing awaiting for a use completes its task. The task is a pointer to the register; it accepts nothing.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import ai_governance, ai_register
from app.core import decision_rights
from app.llm import fingerprint
from app.models.ai_governance import AIChangeLogEntry, AIEvaluation
from app.models.engagement import Task
from app.models.enums import TaskStatus, UserRole
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

KINDS = {"prompt": "Instructions", "tool_definition": "Tool catalogue", "model": "Model"}
_ALIASES = {"prompt": "prompt", "instructions": "prompt", "tools": "tool_definition", "tool": "tool_definition",
            "tool_definition": "tool_definition", "tool_catalogue": "tool_definition", "model": "model"}
SYSTEM = "system"
_SEEN_ORIGINS = ("first_seen", "detected", "accepted", "routing")
_STANDS_ORIGINS = ("first_seen", "accepted", "routing")
REBASED = "rebased"
TASK_SOURCE = "ai_change_control"
_LOCK = 608627          # one start-up check at a time across the processes that share a database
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
    """The entries that say what ran, oldest first, each read through the firm's rebasings: a fingerprint of a whole
    module that was later paired with the fingerprint of its instructions reads as the latter (`_Seen`)."""
    q = select(AIChangeLogEntry).where(AIChangeLogEntry.firm_id == firm_id, AIChangeLogEntry.origin.in_((*_SEEN_ORIGINS, REBASED)))
    if keys is not None:
        q = q.where(AIChangeLogEntry.use_key.in_(keys))
    rows = list((await session.execute(q.order_by(AIChangeLogEntry.changed_at, AIChangeLogEntry.created_at))).scalars().all())
    same = {(r.use_key, r.previous_value): r.new_value for r in rows if r.origin == REBASED}
    return [_Seen(r, same.get((r.use_key, r.new_value), r.new_value)) for r in rows if r.origin != REBASED]


class _Seen:
    """A log entry as the comparisons read it: its own row, and its value after any rebasing."""

    __slots__ = ("row", "new_value")

    def __init__(self, row: AIChangeLogEntry, value: str | None):
        self.row, self.new_value = row, value

    def __getattr__(self, name):
        return getattr(self.row, name)


async def rebasings(session: AsyncSession, firm_id: uuid.UUID) -> dict[tuple[str, str], str]:
    """(use, a whole module's fingerprint) -> the fingerprint of the instructions read out of that same module."""
    rows = (await session.execute(select(AIChangeLogEntry.use_key, AIChangeLogEntry.previous_value, AIChangeLogEntry.new_value)
                                  .where(AIChangeLogEntry.firm_id == firm_id, AIChangeLogEntry.origin == REBASED))).all()
    return {(k, before): after for k, before, after in rows}


def _latest(entries: list, key: str, kind: str, origins: tuple[str, ...]):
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


async def observe(session: AsyncSession, firm: Firm, use_key: str, *, baseline: bool = True) -> list[AIChangeLogEntry]:
    """Called when a model call has been recorded for a use (llm/usage.py): compare what the use runs on now with what
    the log last saw, and add a first_seen or a detected entry where they differ. Returns what it added. With
    `baseline` off (the check at start-up) a use the log has never met is left alone: nothing has called it."""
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
            if last is None and not baseline:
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
        if any(row.origin == "detected" for row in added):
            await raise_tasks(session, firm)
    return added


async def rebase(session: AsyncSession, firm: Firm) -> list[AIChangeLogEntry]:
    """For each use whose instructions are now read out of its module: where the log or an evaluation holds the
    fingerprint of that module as it is today, add the entry that pairs it with the instructions' fingerprint. It is the
    same code, so nothing has changed and nothing is detected. A module that was also edited in the same deployment
    matches nothing here and is detected as a change, because which of the two happened cannot be told apart."""
    have = await rebasings(session, firm.id)
    added = []
    for use in ai_register.catalogue():
        if not use.module_fp or not use.prompt_fp or (use.key, use.module_fp) in have:
            continue
        logged = (await session.execute(select(AIChangeLogEntry.id).where(
            AIChangeLogEntry.firm_id == firm.id, AIChangeLogEntry.use_key == use.key, AIChangeLogEntry.change_type == "prompt",
            AIChangeLogEntry.new_value == use.module_fp).limit(1))).first()
        evaluated = (await session.execute(select(AIEvaluation.id).where(
            AIEvaluation.firm_id == firm.id, AIEvaluation.use_key == use.key, AIEvaluation.prompt_fp == use.module_fp)
            .execution_options(include_withdrawn=True).limit(1))).first()
        if logged is None and evaluated is None:
            continue
        added.append(await ai_governance.log_change(
            session, firm.id, use_case_id=None, change_type="prompt",
            description=f"{use.name}: fingerprinted as its instructions, no longer as its whole module; nothing changed",
            changed_by=SYSTEM, previous_value=use.module_fp, new_value=use.prompt_fp, use_key=use.key, origin=REBASED))
    return added


async def check_firm(session: AsyncSession, firm: Firm) -> dict:
    """What start-up does for one firm: pair the fingerprints of code that has not changed, read every use that has a
    baseline against the code that runs, and put what is awaiting acceptance to compliance as tasks."""
    rebased = await rebase(session, firm)
    _IN_STEP.clear()
    detected = []
    for use in ai_register.catalogue():
        detected += await observe(session, firm, use.key, baseline=False)
    tasks = await raise_tasks(session, firm)
    return {"rebased": len(rebased), "detected": len(detected), "tasks": tasks}


async def at_startup(session: AsyncSession) -> dict:
    """Read every firm against the code that has just started (B-627). One process at a time where the database can
    hold a lock, so two replicas starting together do not both write the same detection."""
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK})
    out = {"firms": 0, "rebased": 0, "detected": 0, "tasks": 0}
    for firm in (await session.execute(select(Firm))).scalars().all():
        done = await check_firm(session, firm)
        out["firms"] += 1
        out["rebased"] += done["rebased"]
        out["detected"] += done["detected"]
        out["tasks"] += done["tasks"]["raised"] + done["tasks"]["refreshed"]
    return out


# --- telling someone -----------------------------------------------------------------------------------------------------

def _task_title(name: str) -> str:
    return f"AI change awaiting acceptance: {name}"[:280]


def _task_detail(waiting: list[dict]) -> str:
    lines = [f"{w['kind_label']}: accepted {w['accepted']}, runs now {w['now']}" for w in sorted(waiting, key=lambda w: w["kind"])]
    return ("\n".join(lines) + "\nIt is already running. Accepting it is compliance's, with a reason, from the AI register; a "
            "high-tier use needs a passing evaluation recorded by someone else first.")


async def raise_tasks(session: AsyncSession, firm: Firm) -> dict:
    """One open task for compliance for each use with something awaiting acceptance. A further change to the same use
    rewrites its open task; a task a person closed is not raised again while the same change is all that is awaiting."""
    from app.aurea_core import firm_time, india_reminders

    by_key: dict[str, list[dict]] = {}
    for w in await awaiting(session, firm):
        by_key.setdefault(w["use_key"], []).append(w)
    out = {"raised": 0, "refreshed": 0}
    if not by_key:
        return out
    mine = (await session.execute(select(Task).where(Task.firm_id == firm.id, Task.source == TASK_SOURCE))).scalars().all()
    owner = None
    for key, waiting in by_key.items():
        name = waiting[0]["name"]
        title, detail = _task_title(name), _task_detail(waiting)
        same_use = [t for t in mine if t.title == title]
        open_one = next((t for t in same_use if str(t.status) == TaskStatus.OPEN.value), None)
        if open_one is not None:
            if open_one.detail != detail:
                open_one.detail = detail
                out["refreshed"] += 1
            continue
        if any(t.detail == detail for t in same_use):
            continue      # a person closed the task for exactly this change
        owner = owner or await india_reminders.compliance_owner(session, firm)
        session.add(Task(firm_id=firm.id, household_id=None, title=title, detail=detail, status=TaskStatus.OPEN,
                         due_date=firm_time.today(firm), source=TASK_SOURCE, subject_label=name,
                         assigned_to=owner.id if owner else None, assigned_by=None))
        out["raised"] += 1
    await session.flush()
    return out


async def _settle_task(session: AsyncSession, firm: Firm, key: str, name: str) -> None:
    """After an acceptance: the use's open task is completed when nothing of its is still awaiting, else rewritten."""
    left = [w for w in await awaiting(session, firm) if w["use_key"] == key]
    for t in (await session.execute(select(Task).where(Task.firm_id == firm.id, Task.source == TASK_SOURCE,
                                                       Task.title == _task_title(name), Task.status == TaskStatus.OPEN))).scalars().all():
        if left:
            t.detail = _task_detail(left)
        else:
            t.status = TaskStatus.DONE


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
    await _settle_task(session, firm, p["key"], p["name"])
    return {"id": str(row.id), "use_key": p["key"], "name": p["name"], "kind": p["kind"], "kind_label": KINDS[p["kind"]],
            "rests_on": p["rests_on"]}


async def record_routing(session: AsyncSession, firm: Firm, actor: User, *, task: str, before: str, after: str,
                         reason: str, rests_on: list[dict]) -> AIChangeLogEntry:
    """The entry for a model an administrator changed (platform_admin.update_firm), in the same transaction as the change."""
    return await ai_governance.log_change(
        session, firm.id, use_case_id=None, change_type="model", description=_describe(_name(task_key(task)), "model", "routing"),
        changed_by=actor.email, previous_value=before, new_value=after, use_key=task_key(task), origin="routing",
        reason=reason, actor_user_id=actor.id, evaluation_ids=[r["evaluation_id"] for r in rests_on])
