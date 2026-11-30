"""Corporate actions: entitlement computation, election and posting (L200-4 §5.1 steps 2 to 4, 6).

Mandatory cash dividends, splits and returns of capital are posted from the terms on record,
because the arithmetic is deterministic. A voluntary event, or any other type (merger, spin-off,
rights issue, tender offer, stock dividend, bonus issue), changes nothing this module can work
out: `post_entitlement` records the figures a person states for it and refuses when they state
none, rather than inventing a fair-value split it has no market data to compute.

For an Indian direct holder (the household's market), `holder_actions` holds the notice terms, the
election rules, the posting of bonus, demerger, rights, buyback, open offer and IDCW reinvestment,
verification and tasks: money goes to the holder's bank and account cash never changes.

Every read and write is scoped to a firm: another firm's event or entitlement reads as not found.
Electing and posting lock the entitlement and re-read its status, so each happens once, and each
goes on the ledger.

Entitlement is the book as it stood at the record date (`reconciliation.book_as_of`): the position
before the ex date where one is recorded, so a later buyer gets nothing. An event with no record date
(not computed for an Indian firm) is worked from the holdings as they stand now, and says so.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets, reconciliation, wash_sale
from app.core.db import utcnow
from app.foundation import owners
from app.models.corporate_actions import ACTION_TYPES, BONUS_ISSUE, SPLIT_SHARES, CorporateAction, CorporateActionEntitlement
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
               *, holding_on_file: bool, direct: bool = False) -> tuple[str, str] | None:
    """Why this entitlement cannot be posted from its terms alone, as (chip, sentence); None when it can.
    One reading for the conversation, the page and the write. `direct`: the holder is an Indian direct holder."""
    if _is_posted(row):
        return ("posted", "Entitlement already posted — corporate actions post exactly once.")
    if keeper := _owned_elsewhere(firm):
        return (f"kept by {keeper}",
                f"{keeper} keeps this firm's book, so the event is posted there and arrives by sync.")
    from app.aurea_core import holder_actions

    if direct and holder_actions.works_out(action):
        if found := holder_actions.block(action, row, firm_time.today(firm)):
            return found
        if action.action_type in _SPLITS and not holding_on_file:
            return ("holding gone",
                    "The holding this entitlement was worked from is no longer on file, so the split cannot be applied.")
        return None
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
                     *, holding_on_file: bool, direct: bool = False) -> dict:
    from app.aurea_core import holder_actions

    block = post_block(firm, action, row, holding_on_file=holding_on_file, direct=direct)
    ratio = holder_actions.ratio_shares(action, row.shares_entitled)
    open_election = (holder_actions.takes_election(action) and row.status == "pending" and row.posted_at is None
                     and not deadline_view(firm, action.election_deadline)["deadline_passed"])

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
        # B-469: the election as recorded, what the notice's ratio gives, and where verification stands.
        "direct_holder": direct, "elected_quantity": figure(row.elected_quantity), "evidence": row.evidence_ref,
        "ratio_shares": figure(ratio), "election_open": open_election, "tax_deducted": figure(row.tax_deducted),
        "verified_on": on(row.verified_at), "verified_by": row.verified_by, "claim": row.claim_detail,
        "verifiable": row.posted_at is not None and row.status in ("posted", "claim_raised"),
        "basis": row.cost_basis_adjustment or {},
    }


async def holders(session: AsyncSession, action: CorporateAction, *, firm_id: uuid.UUID,
                  households: set[str] | None = None) -> list[dict]:
    """Every entitlement under one of this firm's events: those still open first, then by client and account.
    `households`: only these households' holders (an adviser reads their own)."""
    from app.aurea_core import holder_actions

    firm = await session.get(Firm, firm_id)
    rows = (await session.execute(select(CorporateActionEntitlement).where(
        CorporateActionEntitlement.corporate_action_id == action.id,
        CorporateActionEntitlement.firm_id == firm_id))).scalars().all()
    out = []
    for row in rows:
        account = await _owned(session, Account, row.account_id, firm_id=firm_id)
        home = await holder_actions.household_of(session, firm, account) if account else None
        if households is not None and (home is None or str(home.id) not in households):
            continue
        holding = await _owned(session, Holding, row.holding_id, firm_id=firm_id)
        direct = account is not None and await holder_actions.is_direct(session, firm, account)
        out.append({**entitlement_view(firm, action, row, holding_on_file=holding is not None, direct=direct),
                    **await holder(session, row.account_id, firm_id=firm_id),
                    "household_id": str(home.id) if home else None})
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
               limit: int | None = READ_LIMIT, households: set[str] | None = None) -> list[dict]:
    """The firm's events with their dates, terms and each holder's entitlement."""
    from app.aurea_core import holder_actions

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
        every = await holders(session, a, firm_id=firm_id, households=households)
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
            "terms": holder_actions.terms_view(firm, a), "document": (a.details or {}).get("document"),
            "basis": position_words(a), "rule": holder_actions.rules_view(firm, a),
            "choices": list(holder_actions.CHOICES.get(a.action_type, {})),
            "entitlement_count": len(every), "entitlements_posted": sum(1 for e in every if e["posted_on"]),
            "entitlements": shown, "entitlements_not_shown": len(matching) - len(shown),
        })
    return out


# ── the position at the record date ──────────────────────────────────────────

def position_day(action: CorporateAction) -> date | None:
    """The day whose closing book decides entitlement: the day before the ex date where one is recorded on or before the
    record date (a trade from the ex date on carries no entitlement), else the record date itself."""
    if action.record_date is None:
        return None
    if action.ex_date and action.ex_date <= action.record_date:
        return action.ex_date - timedelta(days=1)
    return action.record_date


def position_words(action: CorporateAction) -> str:
    if action.record_date is None:
        return "Holdings as they stand now (no record date)"
    if action.ex_date and action.ex_date <= action.record_date:
        return f"Held before the ex date {action.ex_date.isoformat()}"
    return f"Held at the end of the record date {action.record_date.isoformat()}"


async def holders_at(session: AsyncSession, action: CorporateAction, *, firm_id: uuid.UUID) -> tuple[list[tuple], list[str]]:
    """((account id, holding id or None, quantity) for each of the firm's accounts holding the instrument at the record
    date, and the names of accounts whose book cannot be taken back to that day). With no record date, the holdings as
    they stand."""
    holdings = (await session.execute(select(Holding).where(
        Holding.firm_id == firm_id, Holding.instrument_id == action.instrument_id)
        .order_by(Holding.account_id, Holding.id))).scalars().all()
    day = position_day(action)
    if day is None:
        return [(h.account_id, h.id, h.quantity) for h in holdings], []
    on_file: dict = {}
    for h in holdings:
        on_file.setdefault(h.account_id, h.id)
    traded = (await session.execute(select(Transaction.account_id).where(
        Transaction.firm_id == firm_id, Transaction.instrument_id == action.instrument_id).distinct())).scalars().all()
    found, unworked = [], []
    for account_id in sorted(set(on_file) | set(traded), key=str):
        account = await _owned(session, Account, account_id, firm_id=firm_id)
        if account is None:
            continue
        book = await reconciliation.book_as_of(session, account, day)
        if action.instrument_id in book["not_comparable"]:
            unworked.append(account.name)
            continue
        quantity = book["positions"].get(action.instrument_id, Decimal(0))
        if quantity > 0:
            found.append((account_id, on_file.get(account_id), quantity))
    return found, unworked


async def _computable(session: AsyncSession, action: CorporateAction, *, firm_id: uuid.UUID) -> tuple[list[tuple], list[str]]:
    firm = await session.get(Firm, firm_id)
    market = markets.for_firm(firm)
    if action.record_date is None and market and market.code == "IN":
        raise CorporateActionError("This event has no record date on file, and entitlement is the position at it.")
    if action.record_date and action.record_date > firm_time.today(firm):
        raise CorporateActionError("The record date has not arrived, so the position at it is not known yet.")
    return await holders_at(session, action, firm_id=firm_id)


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
    found, unworked = await _computable(session, action, firm_id=firm_id)
    held = [account_id for account_id, _holding, _quantity in found]
    done = set((await session.execute(select(CorporateActionEntitlement.account_id).where(
        CorporateActionEntitlement.corporate_action_id == action.id,
        CorporateActionEntitlement.firm_id == firm_id))).scalars().all())
    return {"action": action, "instrument": await _owned(session, Instrument, action.instrument_id, firm_id=firm_id),
            "holders": len(held), "new": sum(1 for account in held if account not in done), "existing": len(done),
            "basis": position_words(action), "unworked": unworked}


async def prepare_post(session: AsyncSession, entitlement_id: uuid.UUID, *, firm_id: uuid.UUID,
                       **figures) -> dict:
    """What posting from a conversation would refuse, and what it would do. Writes nothing. An event whose
    terms do not say what posting does is refused: it would post nothing, and a posting cannot be undone.
    For an Indian direct holder, `figures` are what a person read off the advice (`holder_actions.plan`)."""
    from app.aurea_core import holder_actions

    row = await _entitlement(session, entitlement_id, firm_id=firm_id)
    action = await _action(session, row.corporate_action_id, firm_id=firm_id)
    firm = await session.get(Firm, firm_id)
    holding = await _owned(session, Holding, row.holding_id, firm_id=firm_id)
    account = await _owned(session, Account, row.account_id, firm_id=firm_id)
    direct = account is not None and await holder_actions.is_direct(session, firm, account)
    given = {k: v for k, v in figures.items() if v is not None and str(v).strip() != ""}
    named = {"row": row, "action": action, **await holder(session, row.account_id, firm_id=firm_id),
             "instrument": await _owned(session, Instrument, action.instrument_id, firm_id=firm_id)}
    if direct and holder_actions.works_out(action):
        if _is_posted(row) or _owned_elsewhere(firm):
            raise CorporateActionError(post_block(firm, action, row, holding_on_file=holding is not None)[1])
        plan = await holder_actions.plan(session, firm, action, row, account, holding, **given)
        return {**named, "direct": True, "plan": plan}
    block = post_block(firm, action, row, holding_on_file=holding is not None)
    if block:
        raise CorporateActionError(block[1])
    if given:
        raise CorporateActionError("This event posts from the terms on record, so it takes no figures.")
    return {**named, "direct": False, "effect": mechanical_effect(action, row.shares_entitled)}


async def compute_entitlements(session: AsyncSession, corporate_action_id: uuid.UUID, *,
                               firm_id: uuid.UUID) -> list[CorporateActionEntitlement]:
    """One entitlement row per account holding the instrument at the record date."""
    action = await _action(session, corporate_action_id, firm_id=firm_id)
    found, _unworked = await _computable(session, action, firm_id=firm_id)

    existing = {
        e.account_id for e in (await session.execute(
            select(CorporateActionEntitlement).where(
                CorporateActionEntitlement.corporate_action_id == action.id,
                CorporateActionEntitlement.firm_id == firm_id,
            )
        )).scalars().all()
    }

    created = []
    for account_id, holding_id, quantity in found:
        if account_id in existing:
            continue
        row = CorporateActionEntitlement(
            firm_id=firm_id, corporate_action_id=action.id, account_id=account_id,
            holding_id=holding_id, status="pending", shares_entitled=quantity,
        )
        session.add(row)
        created.append(row)

    if created:
        action.status = "election_open" if action.is_voluntary else action.status
    await session.flush()
    return created


async def elect(session: AsyncSession, entitlement_id: uuid.UUID, *, firm_id: uuid.UUID, choice: str,
                actor: str, evidence: str | None = None, quantity=None) -> CorporateActionEntitlement:
    """Record one holder's choice, once, before the deadline, with what shows the client made it. Who may record is
    `holder_actions.record_election`'s to check."""
    from app.aurea_core import holder_actions

    row = await _entitlement(session, entitlement_id, firm_id=firm_id, lock=True)
    action = await _action(session, row.corporate_action_id, firm_id=firm_id)
    firm = await session.get(Firm, firm_id)
    account = await _owned(session, Account, row.account_id, firm_id=firm_id)
    direct = account is not None and await holder_actions.is_direct(session, firm, account)
    values = holder_actions.check_election(firm, action, row, direct=direct, choice=choice, quantity=quantity,
                                           evidence=evidence)
    row.election_choice = values["choice"]
    row.elected_quantity = values["quantity"]
    row.evidence_ref = values["evidence"]
    row.election_made_at = utcnow()
    row.election_made_by = actor[:CorporateActionEntitlement.election_made_by.type.length]
    row.status = "elected"
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="corporate_action_elected", actor=actor, content={
        "entitlement_id": str(row.id), "corporate_action_id": str(row.corporate_action_id),
        "account_id": str(row.account_id), "choice": row.election_choice,
        "quantity": str(values["quantity"]) if values["quantity"] is not None else None, "evidence": row.evidence_ref})
    return row


async def post_entitlement(
    session: AsyncSession, entitlement_id: uuid.UUID, *, firm_id: uuid.UUID, actor: str,
    cash_amount: float | None = None, share_amount: float | None = None,
    cost_basis_adjustment: dict | None = None, tax_deducted=None, effective_on=None, document: str | None = None,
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

    from app.aurea_core import holder_actions

    if await holder_actions.is_direct(session, firm, account) and holder_actions.works_out(action):
        if _owned_elsewhere(firm):
            raise CorporateActionError(post_block(firm, action, row, holding_on_file=holding is not None)[1])
        if cost_basis_adjustment:
            raise CorporateActionError("Cost is worked out from the notice's terms for this holder, so none is typed.")
        plan = await holder_actions.plan(
            session, firm, action, row, account, holding, cash_amount=cash_amount, share_amount=share_amount,
            tax_deducted=tax_deducted, effective_on=effective_on, document=document)
        applied = await holder_actions.apply(session, firm, action, row, account, holding, plan)
    else:
        if tax_deducted is not None or effective_on is not None:
            raise CorporateActionError("Tax deducted and the day credited are recorded for an Indian direct holder only.")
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
        "cost_basis_adjustment": row.cost_basis_adjustment or {}, "tax_deducted": text(row.tax_deducted),
        # False: the figures were recorded as stated, and no cash, holding or tax lot was changed.
        "book_changed": applied})
    return row


def split_line(session: AsyncSession, action: CorporateAction, row: CorporateActionEntitlement, account: Account, *,
               added: Decimal, ratio: Decimal, today: date, restated_through: date, document: str | None = None) -> None:
    """The ledger line of a posted split (B-505): the units it added, at no money, dated the day the price changed - the ex
    date where one is on record, else the record or payable date - and never after the day it was posted. `restated_through`
    is the latest acquisition day among the lots it restated."""
    day = min(action.ex_date or action.record_date or action.payable_date or today, today)
    session.add(Transaction(
        firm_id=action.firm_id, account_id=account.id, instrument_id=action.instrument_id, txn_type=SPLIT_SHARES,
        quantity=added, price=Decimal(0), amount=Decimal(0), trade_date=day,
        lineage={"corporate_action_id": str(action.id), "entitlement_id": str(row.id), "ratio": float(ratio),
                 "restated_through": restated_through.isoformat(), "outside_account": True,     # no cash moved
                 **({"document": document} if document else {})}))


async def _apply_mechanical(session: AsyncSession, action: CorporateAction, row: CorporateActionEntitlement,
                            account: Account, holding: Holding | None, *, bank: dict | None = None) -> None:
    """`bank`: the money went to the holder's bank (an Indian direct holder), so account cash is left alone; it carries
    what the transaction records about it, and under "on" the day it was credited."""
    details = action.details or {}
    lineage = {k: v for k, v in bank.items() if k != "on"} if bank else {"corporate_action_id": str(action.id)}
    paid_on = bank["on"] if bank else None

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
        today = await firm_time.today_of(session, action.firm_id)
        split_line(session, action, row, account, added=new_qty - old_qty, ratio=ratio, today=today, restated_through=today)

    elif action.action_type == "return_of_capital":
        per_share = _d(details.get("cash_per_share"))
        amount = (_d(row.shares_entitled) * per_share).quantize(Decimal("0.01"))
        if bank is None:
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
            trade_date=paid_on or action.payable_date or await firm_time.today_of(session, action.firm_id),
            lineage=lineage,
        ))
