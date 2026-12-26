"""The security and access log (B-604, L200-8 India section 6 and 8; gap analysis item 5).

Three things are recorded, each added and never edited, each inside its firm:

  sign-ins      a failed sign-in on an account, a sign-in refused (locked, deactivated, firm switched off) and a lockout, on the
                audit log (`AuditEvent`) beside the sign-ins already there
  reads         who opened which household: a member of staff reading through a route or a conversation tool that takes the
                household's id (`HouseholdAccess`)
  refusals      a role or firm-scope refusal as an entitlement event (`EntitlementViolation`): a route that answered 403, and a
                household of another firm asked for through a route or a tool, beside the conversation's own refusals

**It holds ids and fixed words only.** No password, token, PAN, Aadhaar number, name typed by a person or free text: a row
says who (a user id), their role, which household (its id), and the route's own pattern or the tool's key. A sign-in tried on
an address no account has is not recorded here at all, because what was typed there may be a password.

**Writing it never fails what it records.** Each write is fenced (a savepoint, or its own commit after the refusal), and a
failure is swallowed and logged to the server. A read is one statement on the request's own transaction.

**A lockout has no figure of ours.** No threshold was stated by anyone, so none is assumed: the administrator sets
`signin_lockout_failures` and `signin_lockout_minutes` (rulebook settings, with a reason on the audit log). Until both are
set there is no lockout, and the log says "not set". With them, that many failed sign-ins on one account inside that many
minutes, since its last successful sign-in, refuse every further attempt until the failures age out. Sessions already open
are not ended.

**Log first.** Every member of staff may still open any household of their firm: a switch that limits that is not built. Who
reads the log is compliance and the administrator (`decision_rights.ACCESS_LOG_READERS`); no adviser and no client reads
who looked at what. `NOT_LOGGED` says what is not recorded. The log is not complete, and nothing here says access is
controlled or that the firm is compliant.

    signin_state(session, firm, user)           whether the account is locked now
    signin_failed / signin_refused              record one, in its own commit
    note_read(...)                              a household read, once per person and household in SAME_READ_MINUTES
    note_refusal(...)                           a role or firm-scope refusal
    view(session, firm, role=, days=, household_id=)    the log for its readers
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import DateTime, String, Uuid, func, insert, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.core import decision_rights, foundation
from app.core.db import utcnow
from app.core.logging import get_logger
from app.models.access_log import HouseholdAccess
from app.models.ai_governance import EntitlementViolation
from app.models.engagement import Task
from app.models.enums import TaskStatus, UserRole
from app.models.graph import Household
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

log = get_logger("aurea.access_log")

READERS = decision_rights.ACCESS_LOG_READERS
REFUSED = "The security and access log is read by compliance and the administrator."

SIGNIN_FAILED, SIGNIN_REFUSED, SIGNIN_LOCKED = "auth.login_failed", "auth.login_refused", "auth.locked_out"
SIGNIN_EVENTS = {SIGNIN_FAILED: "Failed sign-in", SIGNIN_REFUSED: "Sign-in refused", SIGNIN_LOCKED: "Locked out"}
SIGNIN_SUCCESS = ("auth.login", "auth.login_mfa", "auth.invite_accepted", "auth.reset_accepted")
SIGNIN_REASONS = {"password": "Wrong password", "mfa_code": "Wrong verification code", "locked": "Account locked",
                  "deactivated": "Account deactivated", "firm_off": "Firm switched off", "threshold": "Failures reached the firm's line"}

ROUTE_FORBIDDEN, FIRM_SCOPE = "route_forbidden", "firm_scope_refused"
# The kinds this log adds. Everything else on the table is the conversation's or an agent's own refusal (ai_governance).
ACCESS_KINDS = (ROUTE_FORBIDDEN, FIRM_SCOPE)
REFUSAL_KINDS = {
    ROUTE_FORBIDDEN: "Route refused for the role", FIRM_SCOPE: "Household outside the firm asked for",
    "tool_role_forbidden": "Tool outside the role", "run_agent_forbidden": "Agent run outside the role",
    "decision_rights_forbidden": "Decision outside the role's rights",
}
SURFACES = {"route": "Page or route", "tool": "Conversation tool"}

SAME_READ_MINUTES = 10          # one row per person and household inside this; an engineering choice, not a rule
DEFAULT_DAYS, MAX_DAYS, ROWS = 30, 365, 200
TASK_SOURCE = "access_log"
LOCKOUT_KEYS = ("signin_lockout_failures", "signin_lockout_minutes")
LOCKED_SAID = "Sign-in is paused on this account after repeated failed attempts. Try again later, or ask your administrator."

NOT_LOGGED = [
    {"what": "A sign-in tried on an address no account has", "instead": "Counted in the server log only; the address typed is not kept"},
    {"what": "A household read through an account, case, meeting, task, report or a list of households", "instead": "Not recorded: only a route or tool that takes the household's id is"},
    {"what": "A second open of the same household by the same person inside 10 minutes", "instead": "One row"},
    {"what": "A client reading their own household", "instead": "Not recorded"},
    {"what": "An export of the whole firm's client master, transactions or SIP registry", "instead": "One audit entry with who and how many rows; not a row per household. An export of one household is recorded as a read of it"},
    {"what": "Scheduled agents and the worker", "instead": "Not recorded: no person is reading"},
    {"what": "The outside-agent endpoint (/api/mcp)", "instead": "Its tool calls are recorded as the person's tool reads, and each call is on the audit log"},
    {"what": "A refusal that answers without a 403", "instead": "Not recorded, apart from a household of another firm"},
    {"what": "The network address and device of a request", "instead": "Not recorded"},
    {"what": "Reads made in the database, a backup or the host", "instead": "Outside the application"},
    {"what": "How long the log is kept", "instead": "Not assessed: no period is set, and nothing is removed"},
    {"what": "Alerts", "instead": "A lockout and a household of another firm raise one task a day for compliance; nothing else alerts"},
    {"what": "Limiting staff to their own households", "instead": "Not built: staff may open any household of the firm"},
]
NOTE = ("What the application recorded. It is not complete, it does not show that access is controlled, "
        "and nothing here says the firm is compliant.")


class AccessLogError(ValueError):
    """A reading that cannot be made, with the reason."""


def _aware(moment: datetime | None) -> datetime | None:
    return moment if moment is None or moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def _staff(role) -> bool:
    try:
        return UserRole(role) not in (UserRole.CLIENT, UserRole.SUPERADMIN)
    except ValueError:
        return False


def as_uuid(value) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value).strip())
    except (ValueError, AttributeError, TypeError):
        return None


# -- The lockout line: the firm's own, or none ---------------------------------------------------------------

def lockout(firm: Firm | None) -> dict:
    """The firm's line as its administrator set it. Either figure missing means no lockout: none is assumed."""
    pol = foundation.policy(firm) if firm is not None else {}
    try:
        failures, minutes = int(pol.get(LOCKOUT_KEYS[0]) or 0), int(pol.get(LOCKOUT_KEYS[1]) or 0)
    except (TypeError, ValueError):
        failures = minutes = 0
    on = failures > 0 and minutes > 0
    return {"state": "set" if on else "not_set", "failures": failures if on else None, "minutes": minutes if on else None,
            "label": f"{failures} failed sign-ins in {minutes} minutes" if on else "Not set: no lockout",
            "set_by": "administrator", "keys": list(LOCKOUT_KEYS)}


async def signin_state(session: AsyncSession, firm: Firm | None, user: User, now: datetime | None = None) -> dict:
    """Whether this account is locked now: the failed sign-ins since its last success, inside the firm's minutes."""
    line = lockout(firm)
    if line["state"] != "set":
        return {"locked": False, "failures": None, "until": None, "line": line}
    now = _aware(now) or utcnow()
    rows = (await session.execute(
        select(AuditEvent.event_type, AuditEvent.created_at).where(
            AuditEvent.firm_id == user.firm_id, AuditEvent.actor_id == user.id,
            AuditEvent.event_type.in_((SIGNIN_FAILED, *SIGNIN_SUCCESS)))
        .order_by(AuditEvent.created_at.desc()).limit(200))).all()
    since = now - timedelta(minutes=line["minutes"])
    failed: list[datetime] = []
    for kind, at in sorted(((k, _aware(a) or now) for k, a in rows), key=lambda r: r[1], reverse=True):
        if kind != SIGNIN_FAILED or at < since:
            break           # a success, or a failure older than the window, ends the run
        failed.append(at)
    locked = len(failed) >= line["failures"]
    # The lock lifts when the oldest failure that makes up the line ages out.
    until = failed[line["failures"] - 1] + timedelta(minutes=line["minutes"]) if locked else None
    return {"locked": locked, "failures": len(failed), "until": until, "line": line}


async def _task_once(session: AsyncSession, firm: Firm, title: str, detail: str) -> None:
    """One task for compliance for this title, whatever its state. The title carries the day, so there is one a day."""
    from app.aurea_core import india_reminders

    if (await session.execute(select(Task.id).where(Task.firm_id == firm.id, Task.source == TASK_SOURCE, Task.title == title)
                              .limit(1))).first() is not None:
        return
    owner = await india_reminders.compliance_owner(session, firm)
    session.add(Task(firm_id=firm.id, household_id=None, title=title, detail=detail, status=TaskStatus.OPEN,
                     due_date=firm_time.today(firm), source=TASK_SOURCE, subject_label="The firm",
                     assigned_to=owner.id if owner else None, assigned_by=None))


def _signin_event(user: User, kind: str, reason: str) -> AuditEvent:
    return AuditEvent(firm_id=user.firm_id, actor_id=user.id, actor_email=user.email, event_type=kind, subject=None,
                      detail={"reason": reason}, created_at=utcnow())


async def signin_failed(session: AsyncSession, user: User, *, reason: str) -> bool:
    """Record a failed sign-in on this account, in its own commit, because the request it belongs to is refused and rolled
    back. The sign-in path has written nothing by then, so the commit carries this alone. Returns whether the account is
    locked after it. Never raises."""
    try:
        firm = await session.get(Firm, user.firm_id)
        session.add(_signin_event(user, SIGNIN_FAILED, reason))
        await session.flush()
        state = await signin_state(session, firm, user)
        if state["locked"] and state["failures"] == state["line"]["failures"]:      # this failure reached the line
            session.add(_signin_event(user, SIGNIN_LOCKED, "threshold"))
            if firm is not None:
                day = firm_time.today(firm).isoformat()
                await _task_once(session, firm, f"Access log: an account was locked out on {day}",
                                 "Failed sign-ins on an account reached the firm's line. The security and access log lists them. "
                                 "Nothing was changed on the account, and the lock lifts by itself.")
        await session.commit()
        return bool(state["locked"])
    except Exception as exc:        # the log never fails the sign-in path
        log.warning("access_log_write_failed", kind="signin_failed", error=type(exc).__name__)
        try:
            await session.rollback()
        except Exception:
            pass
        return False


async def signin_refused(session: AsyncSession, user: User, *, reason: str) -> None:
    """Record a sign-in refused for a reason other than the password, in its own commit. Never raises."""
    try:
        session.add(_signin_event(user, SIGNIN_REFUSED, reason))
        await session.commit()
    except Exception as exc:
        log.warning("access_log_write_failed", kind="signin_refused", error=type(exc).__name__)
        try:
            await session.rollback()
        except Exception:
            pass


def unknown_account() -> None:
    """A sign-in on an address no account has: counted in the server log, and the address is not kept."""
    log.warning("signin_failed_unknown_account")


# -- Who opened which household ------------------------------------------------------------------------------

async def note_read(session: AsyncSession, *, firm_id, user_id, role, household_id, surface: str, what: str) -> None:
    """One row for a member of staff reading a household of their own firm, unless they have one for it inside
    SAME_READ_MINUTES. One statement, fenced by a savepoint, on the caller's transaction. Never raises."""
    try:
        hid, uid, fid = as_uuid(household_id), as_uuid(user_id), as_uuid(firm_id)
        if hid is None or uid is None or fid is None or not _staff(role) or surface not in SURFACES:
            return
        now = utcnow()
        recent = select(HouseholdAccess.id).where(
            HouseholdAccess.firm_id == fid, HouseholdAccess.actor_user_id == uid, HouseholdAccess.household_id == hid,
            HouseholdAccess.occurred_at > now - timedelta(minutes=SAME_READ_MINUTES)).exists()
        row = select(
            literal(uuid.uuid4(), Uuid), literal(fid, Uuid), literal(now, DateTime(timezone=True)), literal(uid, Uuid),
            literal(str(UserRole(role).value), String), Household.id, literal(surface, String), literal(str(what)[:160], String),
        ).where(Household.id == hid, Household.firm_id == fid, ~recent)
        async with session.begin_nested():
            await session.execute(insert(HouseholdAccess).from_select(
                ["id", "firm_id", "occurred_at", "actor_user_id", "actor_role", "household_id", "surface", "what"], row))
    except Exception as exc:
        log.warning("access_log_write_failed", kind="household_read", error=type(exc).__name__)


async def outside_firm(session: AsyncSession, firm_id, household_id) -> bool:
    """Whether this id is a household of another firm. An id that is no household at all is not a scope refusal."""
    hid, fid = as_uuid(household_id), as_uuid(firm_id)
    if hid is None or fid is None:
        return False
    owner = (await session.execute(select(Household.firm_id).where(Household.id == hid))).scalar_one_or_none()
    return owner is not None and owner != fid


async def note_refusal(session: AsyncSession, *, firm_id, user_id, role, kind: str, subject: str, own_commit: bool) -> None:
    """A role or firm-scope refusal as an entitlement event. `subject` is the route's pattern or the tool's key, never what
    was asked for: a household of another firm is not named. With `own_commit` the caller's transaction, which the refusal
    is about to roll back, is rolled back here and the event committed by itself; otherwise it is fenced by a savepoint.
    Never raises."""
    try:
        fid, uid = as_uuid(firm_id), as_uuid(user_id)
        if fid is None or kind not in ACCESS_KINDS:
            return
        if own_commit:
            await session.rollback()
        fence = None if own_commit else await session.begin_nested()
        try:
            session.add(EntitlementViolation(
                firm_id=fid, occurred_at=utcnow(), actor_user_id=uid, actor_role=str(getattr(role, "value", role))[:32],
                violation_type=kind, subject_key=str(subject)[:64], detail=f"{REFUSAL_KINDS[kind]}: {str(subject)[:200]}", blocked=True))
            if kind == FIRM_SCOPE:
                firm = await session.get(Firm, fid)
                if firm is not None:
                    day = firm_time.today(firm).isoformat()
                    await _task_once(session, firm, f"Access log: a household outside the firm was asked for on {day}",
                                     "A signed-in person asked for a household that belongs to another firm, and was refused. "
                                     "The security and access log lists who and through what. Nothing was shown or changed.")
            await session.flush()
        except Exception:
            if fence is not None:
                await fence.rollback()
            raise
        if fence is not None:
            await fence.commit()
        else:
            await session.commit()
    except Exception as exc:
        log.warning("access_log_write_failed", kind=kind, error=type(exc).__name__)
        if own_commit:
            try:
                await session.rollback()
            except Exception:
                pass


# -- Reading it ----------------------------------------------------------------------------------------------

def _said_at(moment: datetime | None, firm: Firm) -> str | None:
    if moment is None:
        return None
    local = _aware(moment).astimezone(firm_time.zone(firm))
    return f"{local.day} {local:%b %Y}, {local:%H:%M}"


def _iso(moment: datetime | None, firm: Firm) -> str | None:
    return None if moment is None else _aware(moment).astimezone(firm_time.zone(firm)).isoformat(timespec="seconds")


async def view(session: AsyncSession, firm: Firm, *, role, days=None, household_id=None) -> dict:
    """The log for compliance or the administrator: sign-ins, household reads and refusals inside the window, newest first,
    with what is not recorded. Reads only."""
    if role is None or UserRole(role) not in READERS:
        raise AccessLogError(REFUSED)
    try:
        window = DEFAULT_DAYS if days in (None, "") else int(days)
    except (TypeError, ValueError):
        raise AccessLogError("Give the window as a number of days.")
    if not 1 <= window <= MAX_DAYS:
        raise AccessLogError(f"The window is between 1 and {MAX_DAYS} days.")
    one = None
    if household_id not in (None, ""):
        hid = as_uuid(household_id)
        one = await session.get(Household, hid) if hid else None
        if one is None or one.firm_id != firm.id:
            raise AccessLogError("That household is not on file here. search_households finds one by name.")
    now = utcnow()
    since = now - timedelta(days=window)
    people = {u.id: u for u in (await session.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}

    def who(user_id) -> dict:
        u = people.get(user_id)
        return {"user_id": str(user_id) if user_id else None, "name": u.full_name if u else None}

    # Sign-ins: on the audit log.
    signin_q = select(AuditEvent).where(AuditEvent.firm_id == firm.id, AuditEvent.event_type.in_(tuple(SIGNIN_EVENTS)),
                                        AuditEvent.created_at >= since)
    signin_rows = sorted((await session.execute(signin_q.order_by(AuditEvent.created_at.desc()).limit(ROWS))).scalars().all(),
                         key=lambda r: _aware(r.created_at), reverse=True)
    counted = dict((await session.execute(
        select(AuditEvent.event_type, func.count()).where(AuditEvent.firm_id == firm.id, AuditEvent.event_type.in_(tuple(SIGNIN_EVENTS)),
                                                          AuditEvent.created_at >= since).group_by(AuditEvent.event_type))).all())
    locked_now = []
    if lockout(firm)["state"] == "set":
        for uid in {r.actor_id for r in signin_rows if r.actor_id in people}:
            state = await signin_state(session, firm, people[uid], now)
            if state["locked"]:
                locked_now.append({**who(uid), "role": str(people[uid].role), "until": _iso(state["until"], firm),
                                   "until_said": _said_at(state["until"], firm)})
    signins = {
        "failed": counted.get(SIGNIN_FAILED, 0), "refused": counted.get(SIGNIN_REFUSED, 0), "locked_out": counted.get(SIGNIN_LOCKED, 0),
        "locked_now": locked_now,
        "rows": [{**who(r.actor_id), "role": str(people[r.actor_id].role) if r.actor_id in people else None,
                  "event": r.event_type, "event_label": SIGNIN_EVENTS[r.event_type],
                  "reason": (r.detail or {}).get("reason"), "reason_label": SIGNIN_REASONS.get((r.detail or {}).get("reason")),
                  "at": _iso(r.created_at, firm), "at_said": _said_at(r.created_at, firm)} for r in signin_rows],
    }

    # Reads: who opened which household.
    scope = [HouseholdAccess.firm_id == firm.id, HouseholdAccess.occurred_at >= since]
    if one is not None:
        scope.append(HouseholdAccess.household_id == one.id)
    total, readers, opened = (await session.execute(
        select(func.count(), func.count(func.distinct(HouseholdAccess.actor_user_id)),
               func.count(func.distinct(HouseholdAccess.household_id))).where(*scope))).one()
    read_rows = (await session.execute(select(HouseholdAccess).where(*scope).order_by(HouseholdAccess.occurred_at.desc()).limit(ROWS))).scalars().all()
    names = {}
    if read_rows:
        names = dict((await session.execute(select(Household.id, Household.name).where(
            Household.firm_id == firm.id, Household.id.in_({r.household_id for r in read_rows})))).all())
    reads = {
        "total": total, "people": readers, "households": opened, "same_read_minutes": SAME_READ_MINUTES,
        "household": None if one is None else {"household_id": str(one.id), "name": one.name},
        "rows": [{**who(r.actor_user_id), "role": r.actor_role, "household_id": str(r.household_id),
                  "household": names.get(r.household_id), "surface": r.surface, "surface_label": SURFACES.get(r.surface, r.surface),
                  "what": r.what, "at": _iso(r.occurred_at, firm), "at_said": _said_at(r.occurred_at, firm)} for r in read_rows],
    }

    # Refusals: entitlement events, this log's kinds and the conversation's own.
    ref_scope = [EntitlementViolation.firm_id == firm.id, EntitlementViolation.occurred_at >= since]
    by_kind = dict((await session.execute(select(EntitlementViolation.violation_type, func.count()).where(*ref_scope)
                                          .group_by(EntitlementViolation.violation_type))).all())
    ref_rows = (await session.execute(select(EntitlementViolation).where(*ref_scope)
                                      .order_by(EntitlementViolation.occurred_at.desc()).limit(ROWS))).scalars().all()
    refusals = {
        "total": sum(by_kind.values()), "by_kind": [{"kind": k, "label": REFUSAL_KINDS.get(k, k), "count": n} for k, n in sorted(by_kind.items())],
        "role_refusals": sum(n for k, n in by_kind.items() if k != FIRM_SCOPE), "firm_scope": by_kind.get(FIRM_SCOPE, 0),
        # The row's own detail is left out: an older kind's may carry words a person typed.
        "rows": [{**who(r.actor_user_id), "role": r.actor_role, "kind": r.violation_type,
                  "kind_label": REFUSAL_KINDS.get(r.violation_type, r.violation_type), "subject": r.subject_key,
                  "at": _iso(r.occurred_at, firm), "at_said": _said_at(r.occurred_at, firm)} for r in ref_rows],
    }
    return {"as_of": firm_time.today(firm).isoformat(), "window_days": window, "rows_shown": ROWS, "lockout": lockout(firm),
            "signins": signins, "reads": reads, "refusals": refusals, "retention": {"state": "not_assessed", "label": "Not assessed: no period set"},
            "complete": False, "not_logged": NOT_LOGGED, "note": NOTE}


def said(result: dict) -> str:
    """The log in a few sentences for the conversation. Every figure is the result's."""
    s, r, x = result["signins"], result["reads"], result["refusals"]
    about = f" of {r['household']['name']}" if r["household"] else ""
    told = (f"Security and access log, last {result['window_days']} days, as of {result['as_of']}: {s['failed']} failed sign-in(s), "
            f"{s['refused']} refused, {s['locked_out']} lockout(s); lockout line: {result['lockout']['label'].lower()}. "
            f"{r['total']} household read(s){about} recorded, by {r['people']} member(s) of staff across {r['households']} household(s). "
            f"{x['total']} refusal(s): {x['role_refusals']} by role, {x['firm_scope']} for a household outside the firm.")
    if s["locked_now"]:
        told += f" Locked now: {len(s['locked_now'])} account(s)."
    return (f"{told} Not recorded: {'; '.join(n['what'].lower() for n in result['not_logged'][:5])}, among others. "
            f"How long the log is kept is not assessed. {NOTE}")
