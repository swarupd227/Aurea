"""The error register and error account (B-476, India L200-4 sections 8, 9 and 10).

A firm records the errors it made handling transactions: the wrong scheme, a regular plan bought for a direct one, a missed cut-off, an
order placed with no recorded consent, a duplicate, the wrong folio. Each is added once, as found, and what is done about it is a later step,
added and never edited:

  root_cause   a code and what happened, in the recorder's words. The latest standing one is the error's. The codes are this build's own
  order        an order on the blotter linked as the one in error, one that offsets it or one that replaces it. A filled order is offset,
               never reversed: an offset is the opposite side of the same instrument in the same account, placed no earlier. The register
               places no order; an offset is placed the usual way, so it answers to `order_guard` and, where it needs one, to consent
  cost         an amount a named document states, charged to the error account or recovered into it. With no document there is no figure and
               the cost reads "not assessed"; nothing is worked out from the orders
  note         what else was done
  withdraw     an earlier cause, link or cost taken back, with the reason; the step stays on record
  review       compliance's: closed, returned, not an error, or reopened

Where an error stands is worked out from its steps and never set. Found the same day is read from the day it happened and the day it was
found; with no day it happened, it is not assessed. Operations records; compliance reviews; nobody reviews an error they recorded or added a
step to. Closing needs a standing root cause.

An error may be opened from a break, by its reference: a settlement break (the order or its confirmation), a mutual fund order whose NAV day
differs from the rule's, or a reconciliation break. What the break showed that day is kept with the error. **Opening an error resolves no
break**: no order, holding, unit, lot or cash is written here, and the break stays where it was.

The rate is errors per ten thousand booked orders over a window of days, and the error account is what the documents state. A root cause on
two or more errors is flagged as repeating. An empty register does not mean no error happened, so with no error in the window the rate is
"not assessed", never nil. Nothing here is filed with anyone, and nothing says the firm handles errors in good order.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, market_holidays, markets, mf_figures, mf_orders
from app.aurea_core.billing import account_owners
from app.aurea_core.blotter import confirmation
from app.aurea_core.orders import booked, is_break
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.enums import OrderStatus, SettlementStatus
from app.models.error_register import ErrorRecord, ErrorStep
from app.models.graph import Account, Household
from app.models.portfolio import Instrument
from app.models.reconciliation import CLOSED_STATUSES, ReconBreak
from app.models.tenant import Firm
from app.models.trading import Order
from app.provenance import ledger

RECORDERS = frozenset({UserRole.OPERATIONS})
REVIEWERS = frozenset({UserRole.COMPLIANCE})
READERS = frozenset({UserRole.OPERATIONS, UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.PORTFOLIO_TEAM, UserRole.ADMIN})

CLASSES = {"wrong_scheme": "Wrong scheme", "wrong_plan": "Wrong plan", "missed_cut_off": "Missed cut-off", "no_consent": "No recorded consent",
           "duplicate": "Duplicate", "wrong_folio": "Wrong folio", "other": "Other"}
# This build's own coding: no published list of causes was read.
ROOT_CAUSES = {"instruction_capture": "Instruction taken down wrongly", "reference_data": "Scheme, plan or folio data wrong",
               "check_missed": "A check not done", "timing": "Sent or funded late", "system": "System fault",
               "third_party": "Rail, registrar, custodian or bank", "other": "Another cause"}
STEP_KINDS = ("root_cause", "order", "cost", "note", "withdraw")
ORDER_ROLES = {"in_error": "In error", "offset": "Offset", "replacement": "Replacement"}
COST_KINDS = {"cost": "Charged to the error account", "recovery": "Recovered into the error account"}
OUTCOMES = {"closed": "Closed", "returned": "Returned", "not_an_error": "Not an error", "reopened": "Reopened"}
STATUSES = {"open": "Open", "awaiting_review": "Awaiting review", "returned": "Returned", "closed": "Closed", "not_an_error": "Not an error"}
FINAL = ("closed", "not_an_error")
SOURCES = {"settlement_break": "Settlement break", "nav_break": "NAV-day break", "recon_break": "Reconciliation break"}
DEAD_ORDERS = (OrderStatus.DRAFT, OrderStatus.REJECTED, OrderStatus.CANCELLED, OrderStatus.EXPIRED)
DEFAULT_DAYS = 365      # the window the rate is read over, unless another is asked for
EMPTY = "No error is on the register. That does not mean none happened."
NOTE = ("From what a person recorded. A cost is a document's figure and is otherwise not assessed. Opening an error resolves no break and writes "
        "no order, holding or cash.")


class ErrorRegisterError(ValueError):
    """This cannot be recorded or read, with the reason."""


def _words(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _day(value, label: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        raise ErrorRegisterError(f"Give the {label} as YYYY-MM-DD.")


def _same(a: str | None, b: str | None) -> bool:
    return (a or "").strip().lower() == (b or "").strip().lower()


def _instant(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


# -- Working an error from its steps -------------------------------------------------------------------------

def standing(steps: list[ErrorStep]) -> list[ErrorStep]:
    """The steps that count: every one a later withdrawal has not taken back."""
    withdrawn = {s.target_number for s in steps if s.kind == "withdraw"}
    return [s for s in sorted(steps, key=lambda s: s.number) if s.number not in withdrawn]


def status_of(steps: list[ErrorStep]) -> str:
    ordered = sorted(steps, key=lambda s: s.number)
    reviews = [s for s in ordered if s.kind == "review"]
    last = reviews[-1] if reviews else None
    if last is not None and last.outcome in FINAL:
        return last.outcome
    if last is not None and ordered[-1] is last:     # sent back or reopened, with nothing added since
        return "returned" if last.outcome == "returned" else "open"
    return "awaiting_review" if root_cause_of(ordered) is not None else "open"


def root_cause_of(steps: list[ErrorStep]) -> ErrorStep | None:
    found = [s for s in standing(steps) if s.kind == "root_cause"]
    return found[-1] if found else None


def found_state(row: ErrorRecord) -> tuple[str, int | None]:
    """"same_day", "later" or "not_assessed", with the days between, from the two dates."""
    if row.occurred_on is None:
        return "not_assessed", None
    days = (row.found_on - row.occurred_on).days
    return ("same_day" if days == 0 else "later"), days


def cost_of(steps: list[ErrorStep]) -> dict:
    lines = [s for s in standing(steps) if s.kind == "cost"]
    if not lines:
        return {"state": "not_assessed", "cost": None, "recovery": None, "net": None, "lines": []}
    cost = sum((Decimal(str(s.amount)) for s in lines if s.cost_kind == "cost"), Decimal(0))
    back = sum((Decimal(str(s.amount)) for s in lines if s.cost_kind == "recovery"), Decimal(0))
    return {"state": "recorded", "cost": float(cost), "recovery": float(back), "net": float(cost - back),
            "lines": [{"number": s.number, "kind": s.cost_kind, "label": COST_KINDS[s.cost_kind], "amount": float(s.amount), "currency": s.currency,
                       "document": s.document, "by": s.recorded_by} for s in lines]}


def repeats_among(rows: list[tuple[ErrorRecord, list[ErrorStep]]]) -> dict[str, list[str]]:
    """Root cause code -> the references that carry it, where two or more errors do. "Another cause" names nothing in common."""
    by_cause: dict[str, list[str]] = {}
    for row, steps in rows:
        cause = root_cause_of(steps)
        if cause is not None and cause.root_cause != "other" and status_of(steps) != "not_an_error":
            by_cause.setdefault(cause.root_cause, []).append(row.reference)
    return {k: sorted(v) for k, v in by_cause.items() if len(v) > 1}


# -- Orders and breaks ---------------------------------------------------------------------------------------

async def find_order(session: AsyncSession, firm: Firm, ref) -> Order:
    """An order of this firm by its id or its confirmation reference (TC-YYYYMMDD-XXXXXX)."""
    text = str(ref or "").strip()
    if not text:
        raise ErrorRegisterError("Give the order: its id or its confirmation, from the blotter.")
    try:
        order = await session.get(Order, uuid.UUID(text))
    except ValueError:
        wanted = text.upper()
        hits = []
        if wanted.startswith("TC-") and len(wanted) == 18:
            for oid, created in (await session.execute(select(Order.id, Order.created_at).where(Order.firm_id == firm.id))).all():
                if str(oid)[:6].upper() == wanted[-6:] and f"{firm_time.today(firm, created):%Y%m%d}" == wanted[3:11]:
                    hits.append(oid)
        if len(hits) > 1:
            raise ErrorRegisterError(f"{wanted} matches more than one order. Give the order's id.")
        order = await session.get(Order, hits[0]) if hits else None
    if order is None or order.firm_id != firm.id:
        raise ErrorRegisterError("That order was not found here. read_trades lists each with its id and confirmation.")
    return order


async def _symbol(session: AsyncSession, instrument_id) -> str:
    inst = await session.get(Instrument, instrument_id) if instrument_id else None
    return inst.symbol if inst else "?"


async def order_view(session: AsyncSession, firm: Firm, order: Order) -> dict:
    day = firm_time.today(firm, order.created_at)
    filled = float(order.filled_quantity or 0)
    account = await session.get(Account, order.account_id)
    state = "settlement break" if is_break(order) else "booked" if booked(order) else str(order.status).replace("_", " ")
    return {"order_id": str(order.id), "confirmation": confirmation(order, day) if filled else None, "side": str(order.side),
            "symbol": await _symbol(session, order.instrument_id), "quantity": filled or float(order.quantity),
            "price": float(order.avg_fill_price or 0) or None, "account": account.name if account else None, "trade_date": day.isoformat(),
            "state": state, "source": "proposal" if order.recommendation_id else "direct"}


async def _nav_check(session: AsyncSession, firm: Firm, order: Order) -> tuple[object, dict] | None:
    """The standing mutual fund record of an order and how it compares with the cut-off rule; None with no record."""
    if not mf_orders.in_force(firm):
        return None
    rec = (await mf_orders._latest(session, firm.id, [order.id])).get(order.id)
    if rec is None:
        return None
    return rec, mf_orders.compare(rec, order, firm_time.today(firm), await mf_figures.values(session, firm),
                                  (await market_holidays.standing(session, firm)).fund)


async def _recon_break(session: AsyncSession, firm: Firm, ref, *, lock: bool = False) -> ReconBreak:
    try:
        bid = uuid.UUID(str(ref or "").strip())
    except ValueError:
        raise ErrorRegisterError("A reconciliation break is named by its id, as read_reconciliation returns it.")
    stmt = select(ReconBreak).where(ReconBreak.id == bid, ReconBreak.firm_id == firm.id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise ErrorRegisterError("That reconciliation break was not found here.")
    return row


async def read_source(session: AsyncSession, firm: Firm, reference, kind: str | None = None) -> dict:
    """The break a reference names: its kind, the record behind it, what it shows now and the day it happened where the record says.
    Reads only."""
    kind = (kind or "").strip().lower() or None
    if kind is not None and kind not in SOURCES:
        raise ErrorRegisterError(f"The kind of break is one of {', '.join(SOURCES)}.")
    if kind in (None, "recon_break"):
        try:
            b = await _recon_break(session, firm, reference)
        except ErrorRegisterError:
            if kind == "recon_break":
                raise
        else:
            account = await session.get(Account, b.account_id)
            symbol = b.symbol or (await _symbol(session, b.instrument_id) if b.instrument_id else None)
            return {"kind": "recon_break", "id": str(b.id), "order": None, "account_id": b.account_id, "occurred_on": None,
                    "evidence": {"reference": str(b.id), "break": b.kind, "symbol": symbol, "account": account.name if account else None,
                                 "book": float(b.book_value), "custodian": float(b.custodian_value), "difference": float(b.difference),
                                 "cause": b.cause, "status": str(b.status), "first_seen": b.first_seen.isoformat(),
                                 "last_seen": b.last_seen.isoformat()}}
    order = await find_order(session, firm, reference)
    nav = await _nav_check(session, firm, order)
    differs = nav is not None and nav[1]["differs"]
    if kind is None:
        if is_break(order) and differs:
            raise ErrorRegisterError("That order is both a settlement break and a NAV-day break. Say which: settlement_break or nav_break.")
        kind = "settlement_break" if is_break(order) else "nav_break" if differs else None
        if kind is None:
            raise ErrorRegisterError("That order is no break: it is neither a settlement break nor a NAV day that differs from the rule's. "
                                     "To record an error on it, give it as the order in error.")
    day = firm_time.today(firm, order.created_at)
    base = {"symbol": await _symbol(session, order.instrument_id), "side": str(order.side), "trade_date": day.isoformat(),
            "reference": confirmation(order, day)}
    if kind == "settlement_break":
        if not is_break(order):
            raise ErrorRegisterError("That order is not a settlement break.")
        evidence = {**base, "quantity": float(order.filled_quantity or 0), "price": float(order.avg_fill_price or 0),
                    "reason": order.rejected_reason}
        occurred = day
    else:
        if not differs:
            raise ErrorRegisterError("That order has no NAV-day break: " + ("no rail and NAV day are recorded for it." if nav is None
                                     else "the NAV day recorded does not differ from the one the cut-off rule gives."))
        rec, found = nav
        evidence = {**base, "order_on": rec.order_on.isoformat(), "order_time": rec.order_time, "nav_expected": found["expected"],
                    "nav_reported": found["reported"], "likely_cause": found["likely_cause"], "folio": rec.folio, "document": rec.source_document}
        occurred = rec.order_on
    return {"kind": kind, "id": str(order.id), "order": order, "account_id": order.account_id, "occurred_on": occurred, "evidence": evidence}


async def source_now(session: AsyncSession, firm: Firm, row: ErrorRecord) -> dict | None:
    """What the break an error was opened from shows today. Opening or closing an error changes none of this."""
    if row.source_kind is None:
        return None
    evidence = row.source_evidence or {}
    out = {"kind": row.source_kind, "label": SOURCES.get(row.source_kind, row.source_kind), "reference": evidence.get("reference"),
           "id": row.source_id, "evidence": evidence, "open": None, "now": "not found"}
    try:
        sid = uuid.UUID(str(row.source_id))
    except ValueError:
        return out
    if row.source_kind == "recon_break":
        b = await session.get(ReconBreak, sid)
        if b is not None and b.firm_id == firm.id:
            out["open"], out["now"] = str(b.status) not in CLOSED_STATUSES, f"break {b.status}"
        return out
    order = await session.get(Order, sid)
    if order is None or order.firm_id != firm.id:
        return out
    if row.source_kind == "settlement_break":
        out["open"] = is_break(order)
    else:
        nav = await _nav_check(session, firm, order)
        if nav is None:
            return out
        out["open"] = bool(nav[1]["differs"])
    out["now"] = "break open" if out["open"] else "break no longer shows"
    return out


# -- Reading -------------------------------------------------------------------------------------------------

async def _rows(session: AsyncSession, firm_id: uuid.UUID) -> list[tuple[ErrorRecord, list[ErrorStep]]]:
    records = (await session.execute(select(ErrorRecord).where(ErrorRecord.firm_id == firm_id)
                                     .order_by(ErrorRecord.found_on.desc(), ErrorRecord.reference.desc()))).scalars().all()
    steps: dict[uuid.UUID, list[ErrorStep]] = {}
    for s in (await session.execute(select(ErrorStep).where(ErrorStep.firm_id == firm_id).order_by(ErrorStep.number))).scalars().all():
        steps.setdefault(s.error_id, []).append(s)
    return [(r, steps.get(r.id, [])) for r in records]


async def view(session: AsyncSession, firm: Firm, row: ErrorRecord, steps: list[ErrorStep], repeating: dict[str, list[str]],
               households: dict) -> dict:
    status, cause = status_of(steps), root_cause_of(steps)
    found, days = found_state(row)
    reviews = [s for s in sorted(steps, key=lambda s: s.number) if s.kind == "review"]
    linked = []
    for s in standing(steps):
        if s.kind != "order" or s.order_id is None:
            continue
        order = await session.get(Order, s.order_id)
        if order is not None and order.firm_id == firm.id:
            linked.append({"number": s.number, "role": s.order_role, "role_label": ORDER_ROLES[s.order_role], **await order_view(session, firm, order)})
    withdrawn = {s.target_number for s in steps if s.kind == "withdraw"}
    return {"id": str(row.id), "reference": row.reference, "error_class": row.error_class, "class_label": CLASSES.get(row.error_class, row.error_class),
            "summary": row.summary, "occurred_on": row.occurred_on.isoformat() if row.occurred_on else None, "found_on": row.found_on.isoformat(),
            "found": found, "days_to_find": days, "status": status, "status_label": STATUSES[status],
            "household": households.get(row.household_id), "household_id": str(row.household_id) if row.household_id else None,
            "source": await source_now(session, firm, row),
            "root_cause": None if cause is None else {"code": cause.root_cause, "label": ROOT_CAUSES.get(cause.root_cause, cause.root_cause),
                                                      "note": cause.note, "by": cause.recorded_by, "number": cause.number},
            "repeat": cause is not None and row.reference in repeating.get(cause.root_cause, []),
            "orders": linked, "cost": cost_of(steps),
            "review": None if not reviews else {"outcome": reviews[-1].outcome, "label": OUTCOMES[reviews[-1].outcome], "note": reviews[-1].note,
                                                "by": reviews[-1].recorded_by, "on": firm_time.today(firm, reviews[-1].created_at).isoformat()},
            "steps": [{"number": s.number, "kind": s.kind, "root_cause": s.root_cause, "order_role": s.order_role, "cost_kind": s.cost_kind,
                       "amount": None if s.amount is None else float(s.amount), "document": s.document, "outcome": s.outcome, "note": s.note,
                       "withdraws": s.target_number, "withdrawn": s.number in withdrawn, "by": s.recorded_by,
                       "on": firm_time.today(firm, s.created_at).isoformat()} for s in sorted(steps, key=lambda s: s.number)],
            "recorded_by": row.recorded_by, "recorded_on": firm_time.today(firm, row.created_at).isoformat()}


def counted(rows: list[tuple[ErrorRecord, list[ErrorStep]]], since: date, today: date) -> list[tuple[ErrorRecord, list[ErrorStep]]]:
    """The errors the rate counts: on the day each happened, or was found where that day is not known, inside the window."""
    return [(r, steps) for r, steps in rows
            if status_of(steps) != "not_an_error" and since <= (r.occurred_on or r.found_on) <= today]


async def booked_orders(session: AsyncSession, firm: Firm, since: date, today: date) -> list:
    """The orders the rate is over: each one the book took in full, placed inside the window, with its id, instant and account."""
    rows = (await session.execute(select(Order.id, Order.created_at, Order.account_id).where(
        Order.firm_id == firm.id, Order.status == OrderStatus.FILLED, Order.settlement_status == SettlementStatus.SETTLED)
        .order_by(Order.created_at, Order.id))).all()
    return [r for r in rows if since <= firm_time.today(firm, r.created_at) <= today]


async def rate(session: AsyncSession, firm: Firm, rows: list[tuple[ErrorRecord, list[ErrorStep]]], days: int, today: date) -> dict:
    """Errors per ten thousand booked orders, over the window ending today. An error counts on the day it happened, or the day it was found
    where that day is not known; one compliance found to be no error does not count. A booked order is one the book took in full."""
    since = today - timedelta(days=days - 1)
    count = len(counted(rows, since, today))
    orders = len(await booked_orders(session, firm, since, today))
    why = ("no booked order in the window" if not orders else
           "no error on the register in the window, which does not mean none happened" if not count else None)
    first = min((r.found_on for r, _ in rows), default=None)
    return {"days": days, "since": since.isoformat(), "errors": count, "booked_orders": orders,
            "per_ten_thousand": None if why else round(count / orders * 10000, 2), "state": "not_assessed" if why else "assessed", "why": why,
            "register_from": first.isoformat() if first else None}


async def overview(session: AsyncSession, firm: Firm, *, reference: str | None = None, days: int | None = None) -> dict:
    today = firm_time.today(firm)
    try:
        window = int(days) if days not in (None, "") else DEFAULT_DAYS
    except (TypeError, ValueError):
        raise ErrorRegisterError("Give the window as a number of days.")
    window = max(1, min(window, 3650))
    rows = await _rows(session, firm.id)
    repeating = repeats_among(rows)
    wanted = rows
    if reference:
        row = await find(session, reference, firm_id=firm.id)
        wanted = [(r, s) for r, s in rows if r.id == row.id]
    names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    items = [await view(session, firm, r, s, repeating, names) for r, s in wanted]
    rank = {"returned": 0, "open": 1, "awaiting_review": 2, "closed": 3, "not_an_error": 4}
    items.sort(key=lambda i: rank[i["status"]])
    states = [status_of(s) for _, s in rows]
    founds = [found_state(r)[0] for r, s in rows if status_of(s) != "not_an_error"]
    counted = [cost_of(s) for _, s in rows if status_of(s) != "not_an_error"]
    priced = [c for c in counted if c["state"] == "recorded"]
    account = {"currency": firm.base_currency, "errors_with_cost": len(priced), "errors_not_assessed": len(counted) - len(priced),
               "cost": round(sum(c["cost"] for c in priced), 2) if priced else None,
               "recovery": round(sum(c["recovery"] for c in priced), 2) if priced else None,
               "net": round(sum(c["net"] for c in priced), 2) if priced else None}
    return {"applies": True, "as_of": today.isoformat(), "currency": firm.base_currency, "errors": items, "one": bool(reference),
            "counts": {"total": len(rows), **{k: states.count(k) for k in STATUSES},
                       **{f"found_{k}": founds.count(k) for k in ("same_day", "later", "not_assessed")}},
            "rate": await rate(session, firm, rows, window, today), "account": account,
            "repeats": [{"root_cause": k, "label": ROOT_CAUSES.get(k, k), "count": len(v), "references": v} for k, v in sorted(repeating.items())],
            "classes": CLASSES, "root_causes": ROOT_CAUSES, "empty": None if rows else EMPTY, "note": NOTE}


async def staff_view(session: AsyncSession, firm: Firm, role, **terms) -> dict:
    """The register for a role that may read it."""
    if UserRole(role) not in READERS:
        raise ErrorRegisterError("The error register is read by operations, compliance, the portfolio team, a branch leader and an administrator.")
    return {**await overview(session, firm, **terms), "can_record": UserRole(role) in RECORDERS, "can_review": UserRole(role) in REVIEWERS}


async def find(session: AsyncSession, ref, *, firm_id: uuid.UUID, lock: bool = False) -> ErrorRecord:
    text = str(ref or "").strip()
    try:
        match = ErrorRecord.id == uuid.UUID(text)
    except ValueError:
        match = ErrorRecord.reference == text.upper()
    stmt = select(ErrorRecord).where(ErrorRecord.firm_id == firm_id, match)
    if lock:     # exactly once: the record is locked and its steps read again under the lock
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise ErrorRegisterError("That error is not on the register here. read_errors lists them by reference.")
    return row


async def _steps(session: AsyncSession, row: ErrorRecord) -> list[ErrorStep]:
    return list((await session.execute(select(ErrorStep).where(ErrorStep.error_id == row.id).order_by(ErrorStep.number))).scalars().all())


# -- Opening an error ----------------------------------------------------------------------------------------

async def _next_reference(session: AsyncSession, firm: Firm, today: date) -> str:
    n = (await session.execute(select(func.count()).select_from(ErrorRecord).where(ErrorRecord.firm_id == firm.id))).scalar_one() + 1
    while True:
        ref = f"ERR-{today.year}-{n:04d}"
        if not (await session.execute(select(ErrorRecord.id).where(ErrorRecord.firm_id == firm.id, ErrorRecord.reference == ref))).first():
            return ref
        n += 1


async def prepare_open(session: AsyncSession, firm: Firm, role, *, error_class: str | None = None, summary: str | None = None,
                       occurred_on=None, found_on=None, household_id=None, break_reference: str | None = None, break_kind: str | None = None,
                       order_reference: str | None = None, lock: bool = False) -> dict:
    """Everything opening an error would refuse, refused without writing."""
    if UserRole(role) not in RECORDERS:
        raise ErrorRegisterError("An error is recorded by operations. Compliance reviews it and does not record it.")
    cls = (error_class or "").strip().lower()
    if cls not in CLASSES:
        raise ErrorRegisterError(f"The class of error is one of {', '.join(CLASSES)}.")
    words = _words(summary, 1000)
    if len(words) < 10:
        raise ErrorRegisterError("Say what happened, in a sentence.")
    if break_kind and not break_reference:
        raise ErrorRegisterError("Give the break's reference.")
    source = await read_source(session, firm, break_reference, break_kind) if break_reference else None
    if source is not None:
        if lock:     # two confirmations of one break: the break's own row is locked, then the register is read
            if source["kind"] == "recon_break":
                await _recon_break(session, firm, source["id"], lock=True)
            else:
                await session.execute(select(Order).where(Order.id == uuid.UUID(source["id"])).with_for_update())
        for row, steps in await _rows(session, firm.id):
            if row.source_kind == source["kind"] and row.source_id == source["id"] and status_of(steps) != "not_an_error":
                raise ErrorRegisterError(f"{row.reference} is already on the register for that break.")
    orders = [source["order"]] if source and source["order"] is not None else []
    if order_reference:
        order = await find_order(session, firm, order_reference)
        if order.id not in {o.id for o in orders}:
            orders.append(order)
    today = firm_time.today(firm)
    found = _day(found_on, "day it was found") if found_on else today
    occurred = _day(occurred_on, "day it happened") if occurred_on else (source["occurred_on"] if source else None)
    if found > today:
        raise ErrorRegisterError("An error cannot be found in the future.")
    if occurred is not None and occurred > found:
        raise ErrorRegisterError(f"It was found on {found.isoformat()}, so it cannot have happened after that.")
    owners = await account_owners(session, firm.id)
    accounts = [o.account_id for o in orders] + ([source["account_id"]] if source else [])
    theirs = {owners[a]["household_id"] for a in accounts if a in owners and owners[a]["household_id"]}
    household = None
    if household_id:
        try:
            household = await session.get(Household, uuid.UUID(str(household_id)))
        except ValueError:
            raise ErrorRegisterError("Give the household id as a tool returned it.")
        if household is None or household.firm_id != firm.id:
            raise ErrorRegisterError("That household is not this firm's.")
        if theirs and str(household.id) not in theirs:
            raise ErrorRegisterError("The order or break is on another household's account.")
    elif len(theirs) == 1:
        household = await session.get(Household, uuid.UUID(next(iter(theirs))))
    return {"error_class": cls, "summary": words, "occurred_on": occurred, "found_on": found, "household": household, "source": source,
            "orders": orders, "reference": await _next_reference(session, firm, today)}


def _step(row: ErrorRecord, number: int, kind: str, by: str, **values) -> ErrorStep:
    return ErrorStep(firm_id=row.firm_id, error_id=row.id, number=number, kind=kind, recorded_by=by, created_at=utcnow(), **values)


async def record_error(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_open(session, firm, role, lock=True, **terms)
    source = p["source"]
    row = ErrorRecord(firm_id=firm.id, reference=p["reference"], error_class=p["error_class"], summary=p["summary"],
                      occurred_on=p["occurred_on"], found_on=p["found_on"], household_id=p["household"].id if p["household"] else None,
                      source_kind=source["kind"] if source else None, source_id=source["id"] if source else None,
                      source_evidence=source["evidence"] if source else {}, recorded_by=by, created_at=utcnow())
    session.add(row)
    await session.flush()
    for number, order in enumerate(p["orders"], start=1):
        session.add(_step(row, number, "order", by, order_id=order.id, order_role="in_error"))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="error_recorded", actor=by, content={
        "error_id": str(row.id), "reference": row.reference, "error_class": row.error_class, "found_on": row.found_on.isoformat(),
        "occurred_on": row.occurred_on.isoformat() if row.occurred_on else None, "source_kind": row.source_kind, "source_id": row.source_id,
        "orders": [str(o.id) for o in p["orders"]]})
    return {"recorded": row.reference, **await staff_view(session, firm, role)}


# -- Adding a step -------------------------------------------------------------------------------------------

async def prepare_step(session: AsyncSession, firm: Firm, role, *, by: str, error: str | None = None, kind: str | None = None,
                       root_cause: str | None = None, note: str | None = None, order_reference: str | None = None, order_role: str | None = None,
                       cost_kind: str | None = None, amount=None, document: str | None = None, step_number=None, lock: bool = False) -> dict:
    """Everything adding a step would refuse, refused without writing."""
    if UserRole(role) not in RECORDERS:
        raise ErrorRegisterError("Operations records what was done about an error. Compliance reviews it with review_error.")
    row = await find(session, error, firm_id=firm.id, lock=lock)
    steps = await _steps(session, row)
    status = status_of(steps)
    if status in FINAL:
        raise ErrorRegisterError(f"{row.reference} is {STATUSES[status].lower()}. Compliance reopens it before anything is added.")
    k = (kind or "").strip().lower()
    if k not in STEP_KINDS:
        raise ErrorRegisterError(f"A step is one of {', '.join(STEP_KINDS)}.")
    words = _words(note, 2000) or None
    live = standing(steps)
    values: dict = {"note": words}
    order = target = None
    if k == "root_cause":
        code = (root_cause or "").strip().lower()
        if code not in ROOT_CAUSES:
            raise ErrorRegisterError(f"The root cause is one of {', '.join(ROOT_CAUSES)}.")
        if not words or len(words) < 10:
            raise ErrorRegisterError("Say in a sentence what led to it.")
        values["root_cause"] = code
    elif k == "order":
        role_ = (order_role or "").strip().lower()
        if role_ not in ORDER_ROLES:
            raise ErrorRegisterError(f"An order is linked as one of {', '.join(ORDER_ROLES)}.")
        order = await find_order(session, firm, order_reference)
        if any(s.kind == "order" and s.order_id == order.id for s in live):
            raise ErrorRegisterError(f"That order is already linked to {row.reference}.")
        if role_ != "in_error" and str(order.status) in DEAD_ORDERS:
            raise ErrorRegisterError(f"That order is {str(order.status).replace('_', ' ')}, so it offsets and replaces nothing.")
        owner = (await account_owners(session, firm.id)).get(order.account_id) or {}
        if row.household_id and owner.get("household_id") and owner["household_id"] != str(row.household_id):
            raise ErrorRegisterError("That order is on another household's account.")
        if role_ == "offset":
            wrong = [await session.get(Order, s.order_id) for s in live if s.kind == "order" and s.order_role == "in_error" and s.order_id]
            if not wrong:
                raise ErrorRegisterError("Link the order in error first: an offset is read against it.")
            if not any(w is not None and order.instrument_id == w.instrument_id and order.account_id == w.account_id
                       and str(order.side) != str(w.side) and _instant(order.created_at) >= _instant(w.created_at) for w in wrong):
                raise ErrorRegisterError("An offset is the opposite side of the same instrument in the same account as an order in error, and "
                                         "placed no earlier. Link an order that does something else as the replacement.")
            for other, theirs in await _rows(session, firm.id):
                if other.id != row.id and status_of(theirs) != "not_an_error" and any(
                        s.kind == "order" and s.order_role == "offset" and s.order_id == order.id for s in standing(theirs)):
                    raise ErrorRegisterError(f"That order already offsets {other.reference}.")
        values.update(order_id=order.id, order_role=role_)
    elif k == "cost":
        what = (cost_kind or "cost").strip().lower()
        if what not in COST_KINDS:
            raise ErrorRegisterError(f"A cost line is one of {', '.join(COST_KINDS)}.")
        source = _words(document, 300)
        if len(source) < 5:
            raise ErrorRegisterError("Name the document that states the amount. With no document the cost stays not assessed.")
        try:
            figure = Decimal(str(amount).replace(",", "").strip())
        except InvalidOperation:
            raise ErrorRegisterError("Give the amount as the document states it.")
        if not figure.is_finite() or figure < 0 or figure >= Decimal(10) ** 15:
            raise ErrorRegisterError("Give the amount as the document states it: nil or more.")
        if figure != figure.quantize(Decimal("0.01")):
            raise ErrorRegisterError("Give the amount to no more than two decimal places, as the document states it.")
        if any(s.kind == "cost" and s.cost_kind == what and Decimal(str(s.amount)) == figure and _same(s.document, source) for s in live):
            raise ErrorRegisterError("That amount from that document is already on the error.")
        values.update(cost_kind=what, amount=figure, currency=firm.base_currency, document=source)
    elif k == "note":
        if not words or len(words) < 10:
            raise ErrorRegisterError("Say what was done, in a sentence.")
        values["document"] = _words(document, 300) or None
    else:
        try:
            number = int(step_number)
        except (TypeError, ValueError):
            raise ErrorRegisterError("Give the number of the step being withdrawn, from read_errors.")
        target = next((s for s in live if s.number == number and s.kind in ("root_cause", "order", "cost")), None)
        if target is None:
            raise ErrorRegisterError("Only a standing root cause, linked order or cost line on this error can be withdrawn.")
        if not words or len(words) < 5:
            raise ErrorRegisterError("Say why it is withdrawn.")
        values["target_number"] = number
    return {"error": row, "kind": k, "values": values, "order": order, "target": target, "number": max((s.number for s in steps), default=0) + 1,
            "by": by}


async def record_step(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_step(session, firm, role, by=by, lock=True, **terms)
    row = p["error"]
    step = _step(row, p["number"], p["kind"], by, **p["values"])
    session.add(step)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="error_step_recorded", actor=by, content={
        "error_id": str(row.id), "reference": row.reference, "number": step.number, "kind": step.kind, "root_cause": step.root_cause,
        "order_id": str(step.order_id) if step.order_id else None, "order_role": step.order_role, "cost_kind": step.cost_kind,
        "amount": None if step.amount is None else float(step.amount), "currency": step.currency, "document": step.document,
        "withdraws": step.target_number, "note": step.note})
    return {"recorded": f"{row.reference}: step {step.number}", **await staff_view(session, firm, role, reference=row.reference)}


# -- Compliance's review -------------------------------------------------------------------------------------

async def prepare_review(session: AsyncSession, firm: Firm, role, *, by: str, error: str | None = None, outcome: str | None = None,
                         note: str | None = None, lock: bool = False) -> dict:
    if UserRole(role) not in REVIEWERS:
        raise ErrorRegisterError("An error is reviewed and closed by compliance.")
    row = await find(session, error, firm_id=firm.id, lock=lock)
    steps = await _steps(session, row)
    status = status_of(steps)
    what = (outcome or "").strip().lower()
    if what not in OUTCOMES:
        raise ErrorRegisterError(f"A review's outcome is one of {', '.join(OUTCOMES)}.")
    if any(_same(by, who) for who in [row.recorded_by, *(s.recorded_by for s in steps if s.kind != "review")]):
        raise ErrorRegisterError(f"You recorded {row.reference} or a step on it, so someone else reviews it.")
    if what == "reopened":
        if status not in FINAL:
            raise ErrorRegisterError(f"{row.reference} is not closed, so there is nothing to reopen.")
    elif status in FINAL:
        raise ErrorRegisterError(f"{row.reference} is already {STATUSES[status].lower()}.")
    cause = root_cause_of(steps)
    if what == "closed" and cause is None:
        raise ErrorRegisterError(f"{row.reference} has no root cause on file. It cannot be closed without one.")
    if what == "not_an_error" and cost_of(steps)["state"] == "recorded":
        raise ErrorRegisterError(f"{row.reference} carries a cost line. Operations withdraws it before it can be found to be no error.")
    words = _words(note, 2000) or None
    if not words or len(words) < 10:
        raise ErrorRegisterError("Say what the review found, in a sentence.")
    return {"error": row, "outcome": what, "note": words, "status": status, "cause": cause, "cost": cost_of(steps),
            "orders": [s for s in standing(steps) if s.kind == "order"], "number": max((s.number for s in steps), default=0) + 1}


async def review_error(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_review(session, firm, role, by=by, lock=True, **terms)
    row = p["error"]
    session.add(_step(row, p["number"], "review", by, outcome=p["outcome"], note=p["note"]))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="error_reviewed", actor=by, content={
        "error_id": str(row.id), "reference": row.reference, "outcome": p["outcome"], "note": p["note"],
        "root_cause": p["cause"].root_cause if p["cause"] else None, "cost_state": p["cost"]["state"], "cost_net": p["cost"]["net"]})
    return {"recorded": f"{row.reference}: {OUTCOMES[p['outcome']].lower()}", **await staff_view(session, firm, role, reference=row.reference)}


def said(result: dict) -> str:
    """The register in a sentence or two, for the tool's message. Every figure is the result's."""
    if result["empty"]:
        return result["empty"]
    c, r, a = result["counts"], result["rate"], result["account"]
    ccy = result["currency"]
    told = (f"{c['total']} error(s) on the register: {c['open']} open, {c['returned']} returned, {c['awaiting_review']} awaiting review, "
            f"{c['closed']} closed, {c['not_an_error']} found to be no error. ")
    if r["state"] == "assessed":
        told += f"{r['per_ten_thousand']:g} errors per ten thousand booked orders over {r['days']} days ({r['errors']} against {r['booked_orders']}). "
    else:
        told += f"The error rate over {r['days']} days is not assessed: {r['why']}. "
    if a["net"] is None:
        told += "The error account's cost is not assessed: no amount from a document is recorded. "
    else:
        told += (f"Error account: net {markets.money(a['net'], ccy, dp=2)} from {a['errors_with_cost']} error(s) with a documented amount; "
                 f"{a['errors_not_assessed']} not assessed. ")
    if result["repeats"]:
        told += "Repeating root causes: " + ", ".join(f"{x['label'].lower()} ({x['count']})" for x in result["repeats"]) + "."
    return told.strip()
