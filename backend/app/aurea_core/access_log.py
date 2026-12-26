"""The security and access log (B-604, L200-8 India section 6 and 8; gap analysis item 5).

Three things are recorded, each added and never edited, each inside its firm:

  sign-ins      a failed sign-in on an account, a sign-in refused (locked, deactivated, firm switched off) and a lockout, on the
                audit log (`AuditEvent`) beside the sign-ins already there
  reads         who opened which household: a member of staff reading through a route or a conversation tool that takes the
                household's id, or the id of a record that belongs to one household (an account, a mandate, an onboarding
                case, a meeting, an order, a proposal, a task, a report: `household_of_record`), as `HouseholdAccess`
  list reads    a list across households (the client list, a search, the cockpit: `LIST_READS`, by name) as one row per
                person and route or tool in ten minutes (`ListAccess`), and never a row per household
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

**How long it is kept is the firm's to state.** No period is assumed and none is worked out. Compliance may state one in the
firm's own words with where it comes from (`access_log_retention`, `access_log_retention_source`, rulebook settings with a
reason on the audit log), and the log then shows it as the firm's stated period. Stating it removes and hides nothing:
nothing here deletes a record, and the stated period is not enforced by anything.

**Log first.** Every member of staff may still open any household of their firm: a switch that limits that is not built. Who
reads the log is compliance and the administrator (`decision_rights.ACCESS_LOG_READERS`); no adviser and no client reads
who looked at what. `NOT_LOGGED` says what is not recorded. The log is not complete, and nothing here says access is
controlled or that the firm is compliant.

    signin_state(session, firm, user)           whether the account is locked now
    signin_failed / signin_refused              record one, in its own commit
    note_read(...)                              a household read, once per person and household in SAME_READ_MINUTES; the
                                                same write adds the client's "who opened my file" row (B-638)
    note_record_read(...)                       the same, for a record that belongs to one household
    note_list(...)                              a list read, once per person and route or tool in SAME_READ_MINUTES
    note_refusal(...)                           a role or firm-scope refusal
    view(session, firm, role=, days=, household_id=)    the log for its readers
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import Date, DateTime, String, Uuid, func, insert, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.core import decision_rights, foundation
from app.core.db import utcnow
from app.core.logging import get_logger
from app.models.access_log import HouseholdAccess, ListAccess
from app.models.ai_governance import EntitlementViolation
from app.models.engagement import Task
from app.models.enums import TaskStatus, UserRole
from app.models.file_access import FileAccess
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
RETENTION_KEYS = ("access_log_retention", "access_log_retention_source")
LOCKED_SAID = "Sign-in is paused on this account after repeated failed attempts. Try again later, or ask your administrator."

NOT_LOGGED = [
    {"what": "A sign-in tried on an address no account has", "instead": "Counted in the server log only; the address typed is not kept"},
    {"what": "A record that belongs to no single household", "instead": "Not recorded as a household read: an onboarding case not yet opened into a household, a firm-wide proposal, a product list that names several clients, a task or account tied to no household"},
    {"what": "A household reached through a person, a legal entity, an invoice, a transfer, an exit, a message thread or any record not named here", "instead": "Not recorded: resolved are an account, mandate, onboarding case, meeting, order, proposal, task and report"},
    {"what": "A list across households other than the client list, the search and the cockpit", "instead": "Not recorded: meetings, tasks, proposals, onboarding cases, reviews, billing, trades and every other list"},
    {"what": "Which households a list or search showed", "instead": "Not recorded: a list read is one row for the person and the route or tool, with no household on it"},
    {"what": "A record of another firm asked for by its own id", "instead": "Refused, and not recorded as a firm-scope refusal: only a household's id is"},
    {"what": "A second open of the same household by the same person inside 10 minutes", "instead": "One row"},
    {"what": "A client reading their own household", "instead": "Not recorded"},
    {"what": "An export of the whole firm's client master, transactions or SIP registry", "instead": "One audit entry with who and how many rows; not a row per household. An export of one household is recorded as a read of it"},
    {"what": "Scheduled agents and the worker", "instead": "Not recorded: no person is reading"},
    {"what": "The outside-agent endpoint (/api/mcp)", "instead": "Its tool calls are recorded as the person's tool reads, and each call is on the audit log"},
    {"what": "A refusal that answers without a 403", "instead": "Not recorded, apart from a household of another firm"},
    {"what": "The network address and device of a request", "instead": "Not recorded"},
    {"what": "Reads made in the database, a backup or the host", "instead": "Outside the application"},
    {"what": "How long the log is kept", "instead": "Not assessed unless the firm states a period: a stated period is the firm's own, is enforced by nothing and removes nothing"},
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


def retention(firm: Firm | None) -> dict:
    """How long the log is kept: the firm's stated period with its source, or not assessed. Whichever it is, nothing is
    removed and nothing enforces it."""
    pol = foundation.policy(firm) if firm is not None else {}
    period, source = (" ".join(str(pol.get(k) or "").split()) for k in RETENTION_KEYS)
    stated = bool(period and source)
    return {"state": "stated" if stated else "not_assessed", "period": period if stated else None, "source": source if stated else None,
            "label": f"Firm's stated period: {period}" if stated else "Not assessed: no period stated",
            "stated_by": "compliance", "keys": list(RETENTION_KEYS), "removes_records": False, "enforced": False}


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


# -- From a record to its household (B-635) -------------------------------------------------------------------

# The name a route or a tool gives the id, and the kind of record it is. An id that is not that kind of record in this firm
# resolves to nothing, so a name shared with another kind of record (a surveillance case's `case_id`) records no read.
RECORD_KEYS = {"account_id": "account", "mandate_id": "mandate", "case_id": "case", "meeting_id": "meeting", "order_id": "order",
               "rec_id": "proposal", "recommendation_id": "proposal", "task_id": "task", "report_id": "report"}
RECORD_KINDS = {"account": "Account", "mandate": "Mandate", "case": "Onboarding case", "meeting": "Meeting", "order": "Order",
                "proposal": "Proposal", "task": "Task", "report": "Report"}

# List reads, by name. A route's own pattern or a tool's key; anything not here is not recorded, and NOT_LOGGED says so.
LIST_READS = {
    "route": {"GET /api/core/households": "Client list", "GET /api/admin/clients": "Client list (administration)",
              "GET /api/advisers/my-day": "Cockpit", "GET /api/studio/feed": "Cockpit feed"},
    "tool": {"search_households": "Search", "search_holdings": "Search of holdings", "read_my_day": "Cockpit"},
}
# What a file_access row calls the place (B-591): the client reads "your page" or "a conversation".
FILE_SURFACES = {"route": "page", "tool": "conversation"}


async def _mandate_household(session: AsyncSession, fid: uuid.UUID, mandate_id) -> uuid.UUID | None:
    from app.models.graph import LegalEntity, Mandate, Person

    if mandate_id is None:
        return None
    m = (await session.execute(select(Mandate.person_id, Mandate.entity_id).where(Mandate.id == mandate_id, Mandate.firm_id == fid))).first()
    if m is None:
        return None
    if m.person_id:
        return (await session.execute(select(Person.household_id).where(Person.id == m.person_id, Person.firm_id == fid))).scalar_one_or_none()
    if m.entity_id:
        return (await session.execute(select(LegalEntity.household_id).where(LegalEntity.id == m.entity_id, LegalEntity.firm_id == fid))).scalar_one_or_none()
    return None


async def household_of_record(session: AsyncSession, firm_id, kind: str, record_id) -> uuid.UUID | None:
    """The one household a record of this firm belongs to, as the record says, or None. Reads only, and guesses nothing: a
    record tied to no household, or to several, has none."""
    from app.models.engagement import ClientReport, Meeting
    from app.models.governance import Recommendation
    from app.models.graph import Account, Person
    from app.models.onboarding import OnboardingCase
    from app.models.trading import Order

    rid, fid = as_uuid(record_id), as_uuid(firm_id)
    if rid is None or fid is None or kind not in RECORD_KINDS:
        return None

    async def one(column, model):
        return (await session.execute(select(column).where(model.id == rid, model.firm_id == fid))).scalar_one_or_none()

    if kind == "meeting":
        return await one(Meeting.household_id, Meeting)
    if kind == "task":
        return await one(Task.household_id, Task)
    if kind == "report":
        return await one(ClientReport.household_id, ClientReport)
    if kind == "mandate":
        return await _mandate_household(session, fid, rid)
    if kind == "account":
        return await _mandate_household(session, fid, await one(Account.mandate_id, Account))
    if kind == "order":
        account_id = await one(Order.account_id, Order)
        if account_id is None:
            return None
        return await _mandate_household(session, fid, (await session.execute(
            select(Account.mandate_id).where(Account.id == account_id, Account.firm_id == fid))).scalar_one_or_none())
    if kind == "case":
        row = (await session.execute(select(OnboardingCase.materialized, OnboardingCase.intake).where(
            OnboardingCase.id == rid, OnboardingCase.firm_id == fid))).first()
        if row is None:
            return None
        # The household it was opened into, else the one its intake names by id. A name is not an id, and a draft has none.
        return as_uuid((row.materialized or {}).get("household_id")) or as_uuid((row.intake or {}).get("household_id"))
    row = (await session.execute(select(Recommendation.subject_type, Recommendation.subject_id).where(
        Recommendation.id == rid, Recommendation.firm_id == fid))).first()
    if row is None or row.subject_id is None:
        return None
    if row.subject_type == "household":
        return row.subject_id
    if row.subject_type == "mandate":
        return await _mandate_household(session, fid, row.subject_id)
    if row.subject_type == "person":
        return (await session.execute(select(Person.household_id).where(Person.id == row.subject_id, Person.firm_id == fid))).scalar_one_or_none()
    if row.subject_type == "meeting":
        return (await session.execute(select(Meeting.household_id).where(Meeting.id == row.subject_id, Meeting.firm_id == fid))).scalar_one_or_none()
    if row.subject_type == "account":
        return await _mandate_household(session, fid, (await session.execute(
            select(Account.mandate_id).where(Account.id == row.subject_id, Account.firm_id == fid))).scalar_one_or_none())
    return None


def records_named(named) -> list[tuple[str, object]]:
    """The record ids a request or a tool call named, as (kind, id), in RECORD_KEYS' order. `named` is anything with .get."""
    found = []
    for key, kind in RECORD_KEYS.items():
        value = named.get(key) if named is not None else None
        if value not in (None, ""):
            found.append((kind, value))
    return found


# -- Who opened which household ------------------------------------------------------------------------------

async def note_read(session: AsyncSession, *, firm_id, user_id, role, household_id, surface: str, what: str) -> None:
    """A member of staff read a household of their own firm. One write feeds both records of it (B-638), inside one savepoint
    on the caller's transaction, so neither holds a read the other was not offered:

      household_access   who, which household, the route or tool: one row unless they have one for it inside SAME_READ_MINUTES
      file_access        role, household, the firm's day and the place, for the client's "who opened my file" (B-591): one
                         row per role, day and place. The client is shown the role and the day, never the person.

    Never raises."""
    try:
        hid, uid, fid = as_uuid(household_id), as_uuid(user_id), as_uuid(firm_id)
        if hid is None or uid is None or fid is None or not _staff(role) or surface not in SURFACES:
            return
        now = utcnow()
        role_value, place = str(UserRole(role).value), FILE_SURFACES[surface]
        recent = select(HouseholdAccess.id).where(
            HouseholdAccess.firm_id == fid, HouseholdAccess.actor_user_id == uid, HouseholdAccess.household_id == hid,
            HouseholdAccess.occurred_at > now - timedelta(minutes=SAME_READ_MINUTES)).exists()
        row = select(
            literal(uuid.uuid4(), Uuid), literal(fid, Uuid), literal(now, DateTime(timezone=True)), literal(uid, Uuid),
            literal(str(UserRole(role).value), String), Household.id, literal(surface, String), literal(str(what)[:160], String),
        ).where(Household.id == hid, Household.firm_id == fid, ~recent)
        firm = await session.get(Firm, fid)
        day = firm_time.today(firm) if firm is not None else now.date()
        seen = select(FileAccess.id).where(FileAccess.household_id == hid, FileAccess.role == role_value, FileAccess.on == day,
                                           FileAccess.surface == place).exists()
        file_row = select(
            literal(uuid.uuid4(), Uuid), literal(fid, Uuid), Household.id, literal(role_value, String), literal(day, Date),
            literal(place, String), literal(uid, Uuid),
        ).where(Household.id == hid, Household.firm_id == fid, ~seen)
        async with session.begin_nested():
            await session.execute(insert(HouseholdAccess).from_select(
                ["id", "firm_id", "occurred_at", "actor_user_id", "actor_role", "household_id", "surface", "what"], row))
            await session.execute(insert(FileAccess).from_select(
                ["id", "firm_id", "household_id", "role", "on", "surface", "user_id"], file_row))
    except Exception as exc:
        log.warning("access_log_write_failed", kind="household_read", error=type(exc).__name__)


async def note_record_read(session: AsyncSession, *, firm_id, user_id, role, records, surface: str, what: str) -> None:
    """A read that named a record, not a household: resolve the first of `records` ((kind, id) pairs) that belongs to one
    household of this firm and record the read of it. A record with no household records nothing. Never raises."""
    try:
        if not _staff(role) or surface not in SURFACES:
            return
        for kind, record_id in records or []:
            async with session.begin_nested():
                hid = await household_of_record(session, firm_id, kind, record_id)
            if hid is not None:
                await note_read(session, firm_id=firm_id, user_id=user_id, role=role, household_id=hid, surface=surface, what=what)
                return
    except Exception as exc:
        log.warning("access_log_write_failed", kind="record_read", error=type(exc).__name__)


async def note_list(session: AsyncSession, *, firm_id, user_id, role, surface: str, what: str) -> None:
    """A member of staff read a list across households that LIST_READS names: one row for the person and the route or tool,
    unless they have one inside SAME_READ_MINUTES. No household is on it. Never raises."""
    try:
        uid, fid = as_uuid(user_id), as_uuid(firm_id)
        if uid is None or fid is None or not _staff(role) or what not in LIST_READS.get(surface, {}):
            return
        now = utcnow()
        recent = select(ListAccess.id).where(
            ListAccess.firm_id == fid, ListAccess.actor_user_id == uid, ListAccess.surface == surface, ListAccess.what == what,
            ListAccess.occurred_at > now - timedelta(minutes=SAME_READ_MINUTES)).exists()
        row = select(
            literal(uuid.uuid4(), Uuid), Firm.id, literal(now, DateTime(timezone=True)), literal(uid, Uuid),
            literal(str(UserRole(role).value), String), literal(surface, String), literal(what, String),
        ).where(Firm.id == fid, ~recent)
        async with session.begin_nested():
            await session.execute(insert(ListAccess).from_select(
                ["id", "firm_id", "occurred_at", "actor_user_id", "actor_role", "surface", "what"], row))
    except Exception as exc:
        log.warning("access_log_write_failed", kind="list_read", error=type(exc).__name__)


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

    # List reads: the client list, a search, the cockpit. A person and a route or tool, and no household. With one household
    # asked for they are left out, because nothing on a list read says which households it showed.
    lists = {"total": 0, "people": 0, "same_read_minutes": SAME_READ_MINUTES, "rows": [], "shown": one is None,
             "logged": [{"surface": sf, "what": w, "label": label} for sf, named in LIST_READS.items() for w, label in named.items()]}
    if one is None:
        list_scope = [ListAccess.firm_id == firm.id, ListAccess.occurred_at >= since]
        lists["total"], lists["people"] = (await session.execute(
            select(func.count(), func.count(func.distinct(ListAccess.actor_user_id))).where(*list_scope))).one()
        lists["rows"] = [{**who(r.actor_user_id), "role": r.actor_role, "surface": r.surface, "surface_label": SURFACES.get(r.surface, r.surface),
                          "what": r.what, "list": LIST_READS.get(r.surface, {}).get(r.what, r.what),
                          "at": _iso(r.occurred_at, firm), "at_said": _said_at(r.occurred_at, firm)}
                         for r in (await session.execute(select(ListAccess).where(*list_scope).order_by(ListAccess.occurred_at.desc()).limit(ROWS))).scalars().all()]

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
            "signins": signins, "reads": reads, "lists": lists, "refusals": refusals, "retention": retention(firm),
            "complete": False, "not_logged": NOT_LOGGED, "note": NOTE}


def said(result: dict) -> str:
    """The log in a few sentences for the conversation. Every figure is the result's."""
    s, r, x = result["signins"], result["reads"], result["refusals"]
    about = f" of {r['household']['name']}" if r["household"] else ""
    told = (f"Security and access log, last {result['window_days']} days, as of {result['as_of']}: {s['failed']} failed sign-in(s), "
            f"{s['refused']} refused, {s['locked_out']} lockout(s); lockout line: {result['lockout']['label'].lower()}. "
            f"{r['total']} household read(s){about} recorded, by {r['people']} member(s) of staff across {r['households']} household(s). "
            + (f"{result['lists']['total']} list read(s) (client list, search, cockpit) by {result['lists']['people']} member(s) of staff, "
               f"with no household on them. " if result["lists"]["shown"] else "")
            +            f"{x['total']} refusal(s): {x['role_refusals']} by role, {x['firm_scope']} for a household outside the firm.")
    if s["locked_now"]:
        told += f" Locked now: {len(s['locked_now'])} account(s)."
    return (f"{told} Not recorded: {'; '.join(n['what'].lower() for n in result['not_logged'][:5])}, among others. "
            + (f"The firm states it keeps the log {result['retention']['period']} (source: {result['retention']['source']}); that is the "
               "firm's statement, it is enforced by nothing and removes nothing. " if result["retention"]["state"] == "stated"
               else "How long the log is kept is not assessed. ") + NOTE)
