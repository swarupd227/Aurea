"""Corporate actions: entitlement computation and posting (L200-4 §5.1 steps 2, 4, 6).

Mandatory cash dividends, splits and returns of capital are posted from the terms on record,
because the arithmetic is deterministic. A voluntary event, or any other type (merger, spin-off,
rights issue, tender offer, stock dividend, bonus issue), changes nothing this module can work
out: `post_entitlement` records the figures a person states for it and refuses when they state
none, rather than inventing a fair-value split it has no market data to compute.

Every read and write is scoped to a firm: another firm's event or entitlement reads as not found.
Electing and posting lock the entitlement and re-read its status, so each happens once, and each
goes on the ledger.

No historical position tracking exists yet, so entitlement is computed off the account's
current Holding as of now, not a true as-of-record-date snapshot — a disclosed
simplification worth revisiting once corporate-actions volume justifies it.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, wash_sale
from app.core.db import utcnow
from app.foundation import owners
from app.models.corporate_actions import ACTION_TYPES, BONUS_ISSUE, CorporateAction, CorporateActionEntitlement
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.portfolio import Holding, Instrument, TaxLot, Transaction
from app.models.tenant import Firm
from app.provenance import ledger

_MECHANICAL_TYPES = {"cash_dividend", "split", "reverse_split", "return_of_capital"}
_SPLITS = {"split", "reverse_split"}
# Not yet posted: the only states an entitlement may be posted from.
_OPEN_STATUSES = ("pending", "elected")
# How many holders one reading lists across all its events. The rest are counted, and a narrower
# reading (one event, or one client) lists them.
READ_LIMIT = 100


def _d(v) -> Decimal:
    """Money and quantities stay Decimal end to end (app.aurea_core.orders._d's rule) — a
    float here is a rounding bug that only shows up once a position is reconciled."""
    return v if isinstance(v, Decimal) else Decimal(str(v or 0))


class CorporateActionError(Exception):
    """A posting was attempted that the arithmetic cannot support (e.g. double-post)."""


class CorporateActionNotFound(CorporateActionError):
    """No such event, entitlement or instrument in this firm."""


def _term(details: dict, key: str) -> Decimal:
    """A term as recorded; one that is not a number reads as not recorded."""
    try:
        value = _d(details.get(key))
    except ArithmeticError:
        return Decimal(0)
    return value if value.is_finite() else Decimal(0)


def mechanical_effect(action: CorporateAction, shares) -> dict:
    """What a mechanical event does to a position. Refused when its terms are missing: a dividend with
    no amount or a split with no ratio would otherwise post nothing, and a posting cannot be redone."""
    details = action.details or {}
    if action.action_type in ("cash_dividend", "return_of_capital"):
        per_share = _term(details, "cash_per_share")
        if per_share <= 0:
            raise CorporateActionError("This event has no cash per share on record, so there is nothing to post.")
        return {"per_share": per_share, "cash": (_d(shares) * per_share).quantize(Decimal("0.01"))}
    ratio = _term(details, "ratio")
    if ratio <= 0:
        raise CorporateActionError("This event has no split ratio on record, so there is nothing to post.")
    return {"ratio": ratio, "new_quantity": _d(shares) * ratio}


def is_mechanical(action: CorporateAction) -> bool:
    """Whether the terms alone say what posting does. A voluntary event never does: what the holder
    gets depends on their choice."""
    return action.action_type in _MECHANICAL_TYPES and not action.is_voluntary


def _is_posted(row: CorporateActionEntitlement) -> bool:
    """Posted, or past it (verified, claim raised)."""
    return row.posted_at is not None or row.status not in _OPEN_STATUSES


def _owned_elsewhere(firm: Firm) -> str | None:
    """Posting writes holdings, cash and the trade record. Where another product owns them, it does."""
    for domain in ("positions", "activity"):
        if not owners.is_native(firm, domain):
            return owners.owner_name(owners.owner(firm, domain))
    return None


def post_block(firm: Firm, action: CorporateAction, row: CorporateActionEntitlement,
               *, holding_on_file: bool) -> tuple[str, str] | None:
    """Why this entitlement cannot be posted from its terms alone, as (chip, sentence); None when it can.
    One reading for the conversation, the page and the write."""
    if _is_posted(row):
        return ("posted", "Entitlement already posted — corporate actions post exactly once.")
    if keeper := _owned_elsewhere(firm):
        return (f"kept by {keeper}",
                f"{keeper} keeps this firm's book, so the event is posted there and arrives by sync.")
    if not is_mechanical(action):
        kind = ("voluntary " if action.is_voluntary else "") + action.action_type.replace("_", " ")
        return ("needs amounts",
                f"A {kind} posts only with its cash and share amounts stated. Neither this conversation nor "
                "the Corporate actions page takes them yet, so it stays unposted.")
    try:
        mechanical_effect(action, row.shares_entitled)
    except CorporateActionError as exc:
        return ("no split ratio" if action.action_type in _SPLITS else "no cash per share", str(exc))
    if action.action_type in _SPLITS and not holding_on_file:
        return ("holding gone",
                "The holding this entitlement was worked from is no longer on file, so the split cannot be applied.")
    return None


# ── scoped reads ─────────────────────────────────────────────────────────────

async def _action(session: AsyncSession, corporate_action_id: uuid.UUID, *, firm_id: uuid.UUID) -> CorporateAction:
    row = (await session.execute(select(CorporateAction).where(
        CorporateAction.id == corporate_action_id, CorporateAction.firm_id == firm_id))).scalar_one_or_none()
    if row is None:
        raise CorporateActionNotFound(f"Corporate action {corporate_action_id} not found.")
    return row


async def _entitlement(session: AsyncSession, entitlement_id: uuid.UUID, *, firm_id: uuid.UUID,
                       lock: bool = False) -> CorporateActionEntitlement:
    query = select(CorporateActionEntitlement).where(
        CorporateActionEntitlement.id == entitlement_id, CorporateActionEntitlement.firm_id == firm_id)
    if lock:
        # Held to the end of the transaction, and read again: a copy already in this session is stale
        # the moment someone else posts.
        query = query.with_for_update().execution_options(populate_existing=True)
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None:
        raise CorporateActionNotFound(f"Entitlement {entitlement_id} not found.")
    return row


async def _owned(session: AsyncSession, model, row_id, *, firm_id: uuid.UUID, lock: bool = False):
    """One of this firm's rows by id, or None."""
    if row_id is None:
        return None
    query = select(model).where(model.id == row_id, model.firm_id == firm_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return (await session.execute(query)).scalar_one_or_none()


async def holder(session: AsyncSession, account_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict:
    """The account and the client it belongs to, by name, so a posting can be confirmed in words."""
    account = await _owned(session, Account, account_id, firm_id=firm_id)
    mandate = await _owned(session, Mandate, account.mandate_id if account else None, firm_id=firm_id)
    client = None
    if mandate:
        household = await _owned(session, Household, await wash_sale.household_of(session, mandate), firm_id=firm_id)
        if household:
            client = household.name
        elif person := await _owned(session, Person, mandate.person_id, firm_id=firm_id):
            client = person.full_name
        elif entity := await _owned(session, LegalEntity, mandate.entity_id, firm_id=firm_id):
            client = entity.name
    return {"account_name": account.name if account else None, "client": client}


def entitlement_view(firm: Firm, action: CorporateAction, row: CorporateActionEntitlement,
                     *, holding_on_file: bool) -> dict:
    block = post_block(firm, action, row, holding_on_file=holding_on_file)

    def figure(v):
        return float(v) if v is not None else None

    def on(moment: datetime | None):
        if moment is None:
            return None
        return firm_time.today(firm, moment).isoformat()

    return {
        "entitlement_id": str(row.id), "account_id": str(row.account_id), "status": row.status,
        "shares_entitled": float(row.shares_entitled), "election_choice": row.election_choice,
        "elected_on": on(row.election_made_at), "posted_on": on(row.posted_at),
        "cash_amount": figure(row.cash_amount), "share_amount": figure(row.share_amount),
        "postable": block is None, "post_block": block[0] if block and block[0] != "posted" else None,
    }


async def holders(session: AsyncSession, action: CorporateAction, *, firm_id: uuid.UUID) -> list[dict]:
    """Every entitlement under one of this firm's events: those still open first, then by client and account."""
    firm = await session.get(Firm, firm_id)
    rows = (await session.execute(select(CorporateActionEntitlement).where(
        CorporateActionEntitlement.corporate_action_id == action.id,
        CorporateActionEntitlement.firm_id == firm_id))).scalars().all()
    out = []
    for row in rows:
        holding = await _owned(session, Holding, row.holding_id, firm_id=firm_id)
        out.append({**entitlement_view(firm, action, row, holding_on_file=holding is not None),
                    **await holder(session, row.account_id, firm_id=firm_id)})
    return sorted(out, key=lambda e: (e["posted_on"] is not None, e["client"] or "", e["account_name"] or ""))


def deadline_view(firm: Firm, deadline: datetime | None) -> dict:
    """The election deadline on the firm's calendar and clock. A stored moment with no zone is UTC."""
    if deadline is None:
        return {"election_deadline": None, "deadline_date": None, "deadline_time": None, "deadline_passed": None}
    moment = deadline if deadline.tzinfo else deadline.replace(tzinfo=timezone.utc)
    local = moment.astimezone(firm_time.zone(firm))
    return {"election_deadline": moment.isoformat(), "deadline_date": local.date().isoformat(),
            "deadline_time": f"{local:%H:%M}", "deadline_passed": moment < utcnow()}


async def read(session: AsyncSession, *, firm_id: uuid.UUID, status: str | None = None,
               corporate_action_id: uuid.UUID | None = None, client: str | None = None,
               limit: int | None = READ_LIMIT) -> list[dict]:
    """The firm's events with their dates and each holder's entitlement."""
    firm = await session.get(Firm, firm_id)
    if corporate_action_id is not None:
        actions = [await _action(session, corporate_action_id, firm_id=firm_id)]
    else:
        query = select(CorporateAction).where(CorporateAction.firm_id == firm_id)
        if status:
            query = query.where(CorporateAction.status == status)
        actions = (await session.execute(query.order_by(CorporateAction.ex_date))).scalars().all()
    wanted = (client or "").strip().lower()
    left, out = limit, []
    for a in actions:
        every = await holders(session, a, firm_id=firm_id)
        matching = [e for e in every if wanted in (e["client"] or "").lower()] if wanted else every
        if wanted and not matching:
            continue
        shown = matching[:left]
        left = left - len(shown) if left is not None else None
        instrument = await _owned(session, Instrument, a.instrument_id, firm_id=firm_id)
        out.append({
            "id": str(a.id), "symbol": instrument.symbol if instrument else None,
            "instrument": instrument.name if instrument else None, "action_type": a.action_type,
            "status": a.status, "is_voluntary": a.is_voluntary,
            "record_date": a.record_date.isoformat() if a.record_date else None,
            "ex_date": a.ex_date.isoformat() if a.ex_date else None,
            "payable_date": a.payable_date.isoformat() if a.payable_date else None,
            **deadline_view(firm, a.election_deadline),
            "entitlement_count": len(every), "entitlements_posted": sum(1 for e in every if e["posted_on"]),
            "entitlements": shown, "entitlements_not_shown": len(matching) - len(shown),
        })
    return out


# ── capture, entitlement, election, posting ──────────────────────────────────

async def create_action(
    session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID, action_type: str,
    is_voluntary: bool = False, record_date: date | None = None, ex_date: date | None = None,
    payable_date: date | None = None, election_deadline: datetime | None = None,
    details: dict | None = None, source: str | None = None,
) -> CorporateAction:
    """One announced event on one of this firm's instruments. A deadline given with no zone is on the
    firm's clock."""
    if action_type not in ACTION_TYPES:
        raise CorporateActionError(f"action_type must be one of {ACTION_TYPES}.")
    if await _owned(session, Instrument, instrument_id, firm_id=firm_id) is None:
        raise CorporateActionNotFound(f"Instrument {instrument_id} not found.")
    # The bonus-stripping guard counts from the record date; without one it could never fire.
    if action_type == BONUS_ISSUE and record_date is None:
        raise CorporateActionError("A bonus issue needs its record date.")
    if election_deadline is not None:
        if election_deadline.tzinfo is None:
            election_deadline = election_deadline.replace(tzinfo=firm_time.zone(await session.get(Firm, firm_id)))
        election_deadline = election_deadline.astimezone(timezone.utc)
    row = CorporateAction(
        firm_id=firm_id, instrument_id=instrument_id, action_type=action_type, status="announced",
        is_voluntary=is_voluntary, record_date=record_date, ex_date=ex_date, payable_date=payable_date,
        election_deadline=election_deadline, details=details or {}, source=source)
    session.add(row)
    await session.flush()
    return row


async def prepare_compute(session: AsyncSession, corporate_action_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict:
    """What computing would add. Writes nothing."""
    action = await _action(session, corporate_action_id, firm_id=firm_id)
    held = (await session.execute(select(Holding.account_id).where(
        Holding.firm_id == firm_id, Holding.instrument_id == action.instrument_id))).scalars().all()
    done = set((await session.execute(select(CorporateActionEntitlement.account_id).where(
        CorporateActionEntitlement.corporate_action_id == action.id,
        CorporateActionEntitlement.firm_id == firm_id))).scalars().all())
    return {"action": action, "instrument": await _owned(session, Instrument, action.instrument_id, firm_id=firm_id),
            "holders": len(held), "new": sum(1 for account in held if account not in done), "existing": len(done)}


async def prepare_post(session: AsyncSession, entitlement_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict:
    """What posting from a conversation would refuse, and what it would do. Writes nothing. An event whose
    terms do not say what posting does is refused: it would post nothing, and a posting cannot be undone."""
    row = await _entitlement(session, entitlement_id, firm_id=firm_id)
    action = await _action(session, row.corporate_action_id, firm_id=firm_id)
    holding = await _owned(session, Holding, row.holding_id, firm_id=firm_id)
    block = post_block(await session.get(Firm, firm_id), action, row, holding_on_file=holding is not None)
    if block:
        raise CorporateActionError(block[1])
    return {"row": row, "action": action, "effect": mechanical_effect(action, row.shares_entitled),
            **await holder(session, row.account_id, firm_id=firm_id),
            "instrument": await _owned(session, Instrument, action.instrument_id, firm_id=firm_id)}


async def compute_entitlements(session: AsyncSession, corporate_action_id: uuid.UUID, *,
                               firm_id: uuid.UUID) -> list[CorporateActionEntitlement]:
    """One entitlement row per account currently holding the instrument."""
    action = await _action(session, corporate_action_id, firm_id=firm_id)

    holdings = (await session.execute(
        select(Holding).where(
            Holding.firm_id == firm_id, Holding.instrument_id == action.instrument_id
        )
    )).scalars().all()

    existing = {
        e.account_id for e in (await session.execute(
            select(CorporateActionEntitlement).where(
                CorporateActionEntitlement.corporate_action_id == action.id,
                CorporateActionEntitlement.firm_id == firm_id,
            )
        )).scalars().all()
    }

    created = []
    for h in holdings:
        if h.account_id in existing:
            continue
        row = CorporateActionEntitlement(
            firm_id=firm_id, corporate_action_id=action.id, account_id=h.account_id,
            holding_id=h.id, status="pending", shares_entitled=h.quantity,
        )
        session.add(row)
        created.append(row)

    if created:
        action.status = "election_open" if action.is_voluntary else action.status
    await session.flush()
    return created


async def elect(session: AsyncSession, entitlement_id: uuid.UUID, *, firm_id: uuid.UUID, choice: str,
                actor: str) -> CorporateActionEntitlement:
    """Record one holder's choice, once."""
    row = await _entitlement(session, entitlement_id, firm_id=firm_id, lock=True)
    if row.status != "pending" or row.posted_at is not None:
        raise CorporateActionError(f"Entitlement is '{row.status}', not open for election.")
    choice = (choice or "").strip()
    limit = CorporateActionEntitlement.election_choice.type.length
    if not choice or len(choice) > limit:
        raise CorporateActionError(f"An election needs a choice of at most {limit} characters.")
    row.election_choice = choice
    row.election_made_at = utcnow()
    row.election_made_by = actor[:CorporateActionEntitlement.election_made_by.type.length]
    row.status = "elected"
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="corporate_action_elected", actor=actor, content={
        "entitlement_id": str(row.id), "corporate_action_id": str(row.corporate_action_id),
        "account_id": str(row.account_id), "choice": choice})
    return row


async def post_entitlement(
    session: AsyncSession, entitlement_id: uuid.UUID, *, firm_id: uuid.UUID, actor: str,
    cash_amount: float | None = None, share_amount: float | None = None,
    cost_basis_adjustment: dict | None = None,
) -> CorporateActionEntitlement:
    """Post the entitlement, once. A mandatory dividend, split or return of capital is applied to the
    account's cash, holding and tax lots from the terms on record. Anything else records the figures a
    person states and changes no position, and is refused when they state none. The row is locked and
    re-read, so two postings apply once (the discipline `runtime.decide` uses for recommendations)."""
    row = await _entitlement(session, entitlement_id, firm_id=firm_id, lock=True)
    if _is_posted(row):
        raise CorporateActionError("Entitlement already posted — corporate actions post exactly once.")
    action = await _action(session, row.corporate_action_id, firm_id=firm_id)
    firm = await session.get(Firm, firm_id)
    account = await _owned(session, Account, row.account_id, firm_id=firm_id, lock=True)
    if account is None:
        raise CorporateActionNotFound(f"Account {row.account_id} not found.")
    holding = await _owned(session, Holding, row.holding_id, firm_id=firm_id, lock=True)

    applied = is_mechanical(action)
    stated = cash_amount is not None or share_amount is not None or bool(cost_basis_adjustment)
    block = post_block(firm, action, row, holding_on_file=holding is not None)
    # Stated figures answer one block only: that the terms alone do not say what happens.
    if block and (applied or not stated or _owned_elsewhere(firm)):
        raise CorporateActionError(block[1])

    if applied:
        await _apply_mechanical(session, action, row, account, holding)
    else:
        row.cash_amount = _d(cash_amount) if cash_amount is not None else None
        row.share_amount = _d(share_amount) if share_amount is not None else None
        row.cost_basis_adjustment = cost_basis_adjustment or {}

    row.posted_at = utcnow()
    row.status = "posted"
    await session.flush()

    def text(v):
        return str(v) if v is not None else None

    await ledger.append_entry(session, firm_id=firm_id, event_type="corporate_action_posted", actor=actor, content={
        "entitlement_id": str(row.id), "corporate_action_id": str(action.id), "account_id": str(row.account_id),
        "action_type": action.action_type, "shares_entitled": text(row.shares_entitled),
        "cash_amount": text(row.cash_amount), "share_amount": text(row.share_amount),
        "cost_basis_adjustment": row.cost_basis_adjustment or {},
        # False: the figures were recorded as stated, and no cash, holding or tax lot was changed.
        "book_changed": applied})
    return row


async def _apply_mechanical(session: AsyncSession, action: CorporateAction, row: CorporateActionEntitlement,
                            account: Account, holding: Holding | None) -> None:
    details = action.details or {}

    if action.action_type == "cash_dividend":
        per_share = _d(details.get("cash_per_share"))
        amount = (_d(row.shares_entitled) * per_share).quantize(Decimal("0.01"))
        account.cash_balance = _d(account.cash_balance) + amount
        row.cash_amount = amount
        session.add(Transaction(
            firm_id=action.firm_id, account_id=account.id, instrument_id=action.instrument_id,
            txn_type="dividend", quantity=row.shares_entitled, price=per_share, amount=amount,
            trade_date=action.payable_date or await firm_time.today_of(session, action.firm_id),
            lineage={"corporate_action_id": str(action.id)},
        ))

    elif action.action_type in _SPLITS:
        ratio = _d(details.get("ratio"))  # new shares per old share, e.g. 2 for 2-for-1
        old_qty = _d(holding.quantity)
        new_qty = old_qty * ratio
        holding.quantity = new_qty
        lots = (await session.execute(
            select(TaxLot).where(TaxLot.holding_id == holding.id)
        )).scalars().all()
        for lot in lots:
            lot.quantity = _d(lot.quantity) * ratio
            lot.cost_per_unit = _d(lot.cost_per_unit) / ratio  # total cost basis unchanged
        row.share_amount = new_qty - old_qty
        row.cost_basis_adjustment = {"kind": "split", "ratio": float(ratio)}

    elif action.action_type == "return_of_capital":
        per_share = _d(details.get("cash_per_share"))
        amount = (_d(row.shares_entitled) * per_share).quantize(Decimal("0.01"))
        account.cash_balance = _d(account.cash_balance) + amount
        row.cash_amount = amount
        if holding is not None:
            lots = (await session.execute(
                select(TaxLot).where(TaxLot.holding_id == holding.id)
            )).scalars().all()
            total_qty = sum((_d(l.quantity) for l in lots), Decimal(0)) or Decimal(1)
            for lot in lots:
                share = _d(lot.quantity) / total_qty
                # A basis reduction below zero becomes an immediate capital gain in a real
                # tax engine — recorded here as the adjustment; the tax layer reads it later.
                reduced = _d(lot.cost_per_unit) - (amount * share) / _d(lot.quantity)
                lot.cost_per_unit = max(Decimal(0), reduced)
            holding.cost_basis = sum((_d(l.quantity) * _d(l.cost_per_unit) for l in lots), Decimal(0))
        row.cost_basis_adjustment = {"kind": "return_of_capital", "amount": float(amount)}
        session.add(Transaction(
            firm_id=action.firm_id, account_id=account.id, instrument_id=action.instrument_id,
            txn_type="distribution", quantity=row.shares_entitled, price=per_share, amount=amount,
            trade_date=action.payable_date or await firm_time.today_of(session, action.firm_id),
            lineage={"corporate_action_id": str(action.id)},
        ))
