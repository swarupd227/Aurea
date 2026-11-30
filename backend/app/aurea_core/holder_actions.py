"""Corporate actions for an Indian direct holder (B-469, India L200-4 sections 4, 7 and 9).

In India the investor holds in their own demat or folio: dividends and sale money reach the linked bank, shares are credited
to the demat, and nobody elects for a holder who says nothing. So here, on top of `corporate_actions`:

  notice        a person records an announced event from the notice, with its terms as the notice states them
  election      an adviser or paraplanner records what the client chose, from its evidence, before the deadline, once. Nothing
                is advised, defaulted or placed
  posting       once, from the terms and the figures a person reads off the registrar's, depository's or bank's advice:
                  dividend, return of capital  income paid to the bank with tax as stated; no account cash
                  split                        the lots held at the record date are restated; total cost unchanged
                  bonus                        a lot at nil cost, dated the day the shares were allotted
                  demerger                     cost moves to the resulting company by the notified share, as typed; total
                                               cost unchanged, and each new lot keeps the original lot's date
                  rights                       allotted shares at the issue price, paid from the holder's bank; renounced
                                               rights as proceeds; a lapse changes nothing
                  buyback, open offer          accepted shares leave first-in first-out; money to the bank. No gain is taxed
                  IDCW reinvestment            income, and units bought with what was left after the tax stated
  verification  what the statement shows is compared with what was posted; a difference raises a claim and changes no book
  tasks         one for the client's adviser per holder and event while an election is open and unrecorded
  timeliness    whether each election was put to an adviser and recorded by its deadline, and postings verified; misses named

Nothing is worked out that a notice or an advice did not give: where lots, a ratio or a day are missing, or the position moved
since the record date, it is refused. Tax on a buyback awaits counsel and is not applied; no event feed is connected. Which
holder is an Indian direct holder follows the household's market. The cost and holding-date rules applied are assumed and
unreviewed (`law_figures`).
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_UP

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, corporate_actions as engine, firm_time, law_figures, markets, tasks, wash_sale
from app.aurea_core.corporate_actions import CorporateActionError
from app.aurea_core.orders import SettlementError, _relieve
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.corporate_actions import (
    ACTION_TYPES, BONUS_ISSUE, CorporateAction, CorporateActionEntitlement,
)
from app.models.engagement import Task
from app.models.graph import Account, Household, Mandate
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.tenant import Firm
from app.provenance import ledger

# The events a holder chooses in; and those whose posting this module works out for an Indian direct holder.
ELECTION_TYPES = ("rights_issue", "buyback", "open_offer")
MANDATORY_TYPES = ("cash_dividend", "return_of_capital", "split", "reverse_split", BONUS_ISSUE, "demerger", "idcw_reinvestment")
CHOICES = {
    "rights_issue": {"apply": "Apply", "renounce": "Renounce on market", "lapse": "Let lapse"},
    "buyback": {"tender": "Tender", "do_not_tender": "Do not tender"},
    "open_offer": {"tender": "Tender", "do_not_tender": "Do not tender"},
}
COUNTED = ("apply", "renounce", "tender")          # choices that say how many
NOTHING = ("lapse", "do_not_tender")
WORDS = {
    "cash_dividend": "dividend", "stock_dividend": "stock dividend", "split": "split", "reverse_split": "reverse split",
    "merger": "merger", "spin_off": "spin-off", "rights_issue": "rights issue", "tender_offer": "tender offer",
    "return_of_capital": "return of capital", BONUS_ISSUE: "bonus issue", "demerger": "demerger", "buyback": "buyback",
    "open_offer": "open offer", "idcw_reinvestment": "IDCW reinvestment",
}
# The terms a notice must state before it is recorded from the conversation.
REQUIRED = {
    "cash_dividend": ("cash_per_share",), "return_of_capital": ("cash_per_share",), "idcw_reinvestment": ("cash_per_share",),
    "split": ("ratio",), "reverse_split": ("ratio",), BONUS_ISSUE: ("new_shares", "held_shares"),
    "demerger": ("new_shares", "held_shares", "cost_percent", "resulting_symbol"),
    "rights_issue": ("new_shares", "held_shares", "price"), "buyback": ("new_shares", "held_shares", "price"),
    "open_offer": ("price",),
}
TERM_LABELS = {
    "cash_per_share": "Per share", "ratio": "New shares per share", "new_shares": "New shares", "held_shares": "For every",
    "price": "Price", "cost_percent": "Cost to resulting company", "resulting_symbol": "Resulting company",
    "allotment_date": "Allotment",
}
RULES = {BONUS_ISSUE: "in_bonus_cost_rule", "demerger": "in_demerger_cost_rule", "rights_issue": "in_rights_cost_rule"}
CAPTURERS = frozenset({UserRole.OPERATIONS, UserRole.COMPLIANCE, UserRole.ADMIN})      # the capture route's roles
ELECTORS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER})
VERIFIERS = frozenset({UserRole.OPERATIONS, UserRole.ADMIN})                           # the posting roles
SOURCE = "notice recorded by a person"
TASK_SOURCE = "corporate_action"
NOT_TAXED = "No tax is worked out here"
TOLERANCE = Decimal("0.000001")


def _d(v) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v or 0))


def _given(v) -> bool:
    return v is not None and str(v).strip() != ""


def _number(value, label: str, *, positive: bool = True, whole: bool = False) -> Decimal:
    try:
        out = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        raise CorporateActionError(f"{label} is not a number.")
    if not out.is_finite() or out < 0 or (positive and out == 0):
        raise CorporateActionError(f"{label} must be {'above zero' if positive else 'zero or more'}.")
    if whole and out != out.to_integral_value():
        raise CorporateActionError(f"{label} must be a whole number.")
    return out


def _day(value, label: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        raise CorporateActionError(f"Give the {label} as YYYY-MM-DD.")


def _text(value, ask: str, low: int = 5, high: int = 300) -> str:
    out = " ".join(str(value or "").split())
    if not low <= len(out) <= high:
        raise CorporateActionError(f"{ask} ({low} to {high} characters).")
    return out


def _require(role, allowed: frozenset, said: str) -> None:
    if UserRole(role) not in allowed:
        raise CorporateActionError(said)


def _count(value) -> str:
    """A quantity without trailing zeros."""
    out = f"{_d(value):f}"
    return out.rstrip("0").rstrip(".") if "." in out else out


def _at(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def works_out(action: CorporateAction) -> bool:
    """Whether posting this event for a direct holder is worked out here. A mandatory type recorded as voluntary is not:
    what the holder gets depends on a choice this module has no terms for."""
    return action.action_type in ELECTION_TYPES or (action.action_type in MANDATORY_TYPES and not action.is_voluntary)


def takes_election(action: CorporateAction) -> bool:
    return action.is_voluntary or action.action_type in ELECTION_TYPES


async def household_of(session: AsyncSession, firm: Firm, account: Account) -> Household | None:
    mandate = await session.get(Mandate, account.mandate_id) if account.mandate_id else None
    if mandate is None or mandate.firm_id != firm.id:
        return None
    hid = await wash_sale.household_of(session, mandate)
    home = await session.get(Household, hid) if hid else None
    return home if home is not None and home.firm_id == firm.id else None


async def is_direct(session: AsyncSession, firm: Firm, account: Account) -> bool:
    """An Indian direct holder: the household's own market, else the firm's, is India's."""
    home = await household_of(session, firm, account)
    market = markets.of_household(firm, home.values if home else None)
    return bool(market and market.code == "IN")


async def scope(session: AsyncSession, *, firm_id: uuid.UUID, role, user_id) -> set[str] | None:
    """The households a reader is held to: an adviser their own (`advisers.of_households`), any other role the firm's (None)."""
    if UserRole(role) != UserRole.ADVISER:
        return None
    return {str(h) for h, u in (await advisers.of_households(session, firm_id)).items() if u == user_id}


def ratio_shares(action: CorporateAction, shares) -> Decimal | None:
    """Shares held times the notice's "new for every held", before any rounding. None where the notice gave no ratio."""
    new = engine._term(action.details or {}, "new_shares")
    held = engine._term(action.details or {}, "held_shares")
    return _d(shares) * new / held if new > 0 and held > 0 else None


def terms_view(firm: Firm, action: CorporateAction) -> list[dict]:
    details = action.details or {}
    out = []
    for key, label in TERM_LABELS.items():
        value = details.get(key)
        if value in (None, ""):
            continue
        if key in ("price", "cash_per_share"):
            amount = engine._term(details, key)
            value = markets.money(float(amount), firm.base_currency, dp=2) if amount > 0 else str(value)
        elif key == "cost_percent":
            value = f"{value}%"
        out.append({"label": label, "value": str(value)})
    return out


def rules_view(firm: Firm, action: CorporateAction) -> dict | None:
    key = RULES.get(action.action_type)
    market = markets.for_firm(firm)
    if key is None or not market or market.code != "IN":
        return None
    figure = law_figures.get(key)
    return {"key": key, "label": figure.label, "source": figure.source, "as_of": figure.as_of.isoformat(), "reviewed": False}


# -- The notice -------------------------------------------------------------------------------------------

async def prepare_notice(
    session: AsyncSession, firm: Firm, role, *, symbol=None, action_type=None, record_date=None, ex_date=None,
    payable_date=None, election_deadline=None, document=None, allotment_date=None, cash_per_share=None, ratio=None,
    new_shares=None, held_shares=None, price=None, cost_percent=None, resulting_symbol=None,
) -> dict:
    """An announced event as the notice states it. Writes nothing."""
    _require(role, CAPTURERS, "Operations, compliance or an administrator records a corporate action notice.")
    kind = str(action_type or "").strip().lower()
    if kind not in ACTION_TYPES:
        raise CorporateActionError(f"action_type must be one of {', '.join(ACTION_TYPES)}.")

    async def instrument(sym, label: str) -> Instrument:
        wanted = str(sym or "").strip().upper()
        rows = (await session.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()
        found = next((i for i in rows if i.symbol.upper() == wanted), None) if wanted else None
        if found is None:
            raise CorporateActionError(f"{label}: no instrument with the symbol '{wanted}' is on file for this firm.")
        return found

    parent = await instrument(symbol, "Instrument")
    proof = _text(document, "Name the notice it comes from, and where it is filed")
    market = markets.for_firm(firm)
    record = _day(record_date, "record date") if _given(record_date) else None
    if record is None and market and market.code == "IN":
        raise CorporateActionError("Give the record date the notice states: entitlement is the position at it.")
    ex = _day(ex_date, "ex date") if _given(ex_date) else None
    if ex and record and ex > record:
        raise CorporateActionError("The ex date is on or before the record date.")
    payable = _day(payable_date, "payable date") if _given(payable_date) else None

    given = {"cash_per_share": cash_per_share, "ratio": ratio, "new_shares": new_shares, "held_shares": held_shares,
             "price": price, "cost_percent": cost_percent, "resulting_symbol": resulting_symbol, "allotment_date": allotment_date}
    missing = [TERM_LABELS[k].lower() + f" ({k})" for k in REQUIRED.get(kind, ()) if not _given(given[k])]
    if missing:
        raise CorporateActionError(f"A {WORDS[kind]} notice needs: {', '.join(missing)}. Give only what the notice states.")
    details: dict = {"document": proof}
    for key in ("cash_per_share", "ratio", "price"):
        if _given(given[key]):
            details[key] = float(_number(given[key], TERM_LABELS[key]))
    for key in ("new_shares", "held_shares"):
        if _given(given[key]):
            details[key] = int(_number(given[key], TERM_LABELS[key], whole=True))
    if _given(cost_percent):
        share = _number(cost_percent, "The cost share")
        if share >= 100:
            raise CorporateActionError("The share of cost that moves is above 0 and below 100 percent.")
        details["cost_percent"] = float(share)
    if _given(resulting_symbol):
        child = await instrument(resulting_symbol, "Resulting company")
        if child.id == parent.id:
            raise CorporateActionError("The resulting company is another instrument.")
        details.update(resulting_symbol=child.symbol, resulting_instrument_id=str(child.id))
    if _given(allotment_date):
        allotted = _day(allotment_date, "allotment date")
        if record and allotted < record:
            raise CorporateActionError("Shares are allotted on or after the record date.")
        details["allotment_date"] = allotted.isoformat()

    deadline = None
    if _given(election_deadline):
        raw = str(election_deadline).strip()
        try:
            deadline = datetime.fromisoformat(raw)
        except ValueError:
            deadline = None
        if deadline is None or len(raw) < 16:
            raise CorporateActionError("Give the election deadline as YYYY-MM-DD HH:MM, the closing day and time the notice states.")
        if record and deadline.date() < record:
            raise CorporateActionError("The deadline is on or after the record date.")
    if kind in ELECTION_TYPES and deadline is None:
        raise CorporateActionError(f"A {WORDS[kind]} needs the closing day and time for elections, as the notice states it.")

    query = select(CorporateAction.id).where(CorporateAction.firm_id == firm.id, CorporateAction.instrument_id == parent.id,
                                             CorporateAction.action_type == kind)
    query = query.where(CorporateAction.record_date == record) if record else query.where(CorporateAction.record_date.is_(None))
    if (await session.execute(query.limit(1))).first():
        raise CorporateActionError(f"This {WORDS[kind]} on {parent.symbol} with that record date is already on file.")
    return {"instrument": parent, "action_type": kind, "record_date": record, "ex_date": ex, "payable_date": payable,
            "election_deadline": deadline, "details": details,
            "is_voluntary": kind in ELECTION_TYPES or kind == "tender_offer"}


async def record_notice(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> CorporateAction:
    p = await prepare_notice(session, firm, role, **terms)
    row = await engine.create_action(
        session, firm_id=firm.id, instrument_id=p["instrument"].id, action_type=p["action_type"], is_voluntary=p["is_voluntary"],
        record_date=p["record_date"], ex_date=p["ex_date"], payable_date=p["payable_date"],
        election_deadline=p["election_deadline"], details=p["details"], source=SOURCE)
    await ledger.append_entry(session, firm_id=firm.id, event_type="corporate_action_recorded", actor=by, content={
        "corporate_action_id": str(row.id), "symbol": p["instrument"].symbol, "action_type": row.action_type,
        "record_date": row.record_date.isoformat() if row.record_date else None, "terms": p["details"]})
    return row


# -- Elections --------------------------------------------------------------------------------------------

def check_election(firm: Firm, action: CorporateAction, row: CorporateActionEntitlement, *, direct: bool, choice=None,
                   quantity=None, evidence=None) -> dict:
    """What an election must be, for the card and again under the row's lock. Nothing is advised or filled in."""
    if row.status != "pending" or row.posted_at is not None:
        raise CorporateActionError(f"Entitlement is '{row.status}', not open for election.")
    said = (choice or "").strip()
    limit = CorporateActionEntitlement.election_choice.type.length
    if not said or len(said) > limit:
        raise CorporateActionError(f"An election needs a choice of at most {limit} characters.")
    if not takes_election(action):
        raise CorporateActionError("This event is mandatory, so it takes no election.")
    deadline = action.election_deadline
    if deadline is not None and utcnow() > _at(deadline):
        local = _at(deadline).astimezone(firm_time.zone(firm))
        raise CorporateActionError(f"The deadline to elect passed on {firm_time.spoken(local.date())} at {local:%H:%M}, "
                                   "so no election can be recorded.")
    proof = _text(evidence, "Say what shows the client made this choice, and where it is filed")
    count = None
    if direct and action.action_type in ELECTION_TYPES:
        options = CHOICES[action.action_type]
        said = said.lower().replace(" ", "_")
        if said not in options:
            raise CorporateActionError(f"A {WORDS[action.action_type]} choice is one of: {', '.join(options)}.")
        if said in COUNTED:
            if not _given(quantity):
                raise CorporateActionError("Say how many the choice is for, as the client gave it.")
            count = _number(quantity, "The quantity", whole=True)
            if action.action_type == "rights_issue":
                most = ratio_shares(action, row.shares_entitled)
                if most is not None and count > most:
                    raise CorporateActionError(f"The holding carries {_count(most.to_integral_value(ROUND_DOWN))} rights. "
                                               "Applying for additional shares is not modelled.")
            elif count > _d(row.shares_entitled):
                raise CorporateActionError(f"Only {_count(row.shares_entitled)} share(s) were held at the record date.")
        elif _given(quantity) and _number(quantity, "The quantity", positive=False) != 0:
            raise CorporateActionError(f"'{options[said]}' takes no quantity.")
    elif _given(quantity):
        count = _number(quantity, "The quantity")
    return {"choice": said, "quantity": count, "evidence": proof}


async def prepare_election(session: AsyncSession, firm: Firm, role, user_id, *, entitlement_id: uuid.UUID, choice=None,
                           quantity=None, evidence=None) -> dict:
    """What recording an election would refuse. Writes nothing."""
    row = await engine._entitlement(session, entitlement_id, firm_id=firm.id)
    action = await engine._action(session, row.corporate_action_id, firm_id=firm.id)
    _require(role, ELECTORS, "An adviser or paraplanner records the client's election, from its evidence.")
    account = await engine._owned(session, Account, row.account_id, firm_id=firm.id)
    if account is None:
        raise CorporateActionError("The account is no longer on file.")
    held = await scope(session, firm_id=firm.id, role=role, user_id=user_id)
    if held is not None:
        home = await household_of(session, firm, account)
        if home is None or str(home.id) not in held:
            raise CorporateActionError("An adviser records elections for their own clients only.")
    direct = await is_direct(session, firm, account)
    values = check_election(firm, action, row, direct=direct, choice=choice, quantity=quantity, evidence=evidence)
    return {**values, "row": row, "action": action,
            "instrument": await engine._owned(session, Instrument, action.instrument_id, firm_id=firm.id),
            **await engine.holder(session, row.account_id, firm_id=firm.id)}


async def record_election(session: AsyncSession, firm: Firm, role, user_id, *, by: str, entitlement_id: uuid.UUID,
                          choice=None, quantity=None, evidence=None) -> CorporateActionEntitlement:
    await prepare_election(session, firm, role, user_id, entitlement_id=entitlement_id, choice=choice, quantity=quantity,
                           evidence=evidence)
    return await engine.elect(session, entitlement_id, firm_id=firm.id, choice=choice, quantity=quantity, evidence=evidence,
                              actor=by)


# -- Posting ----------------------------------------------------------------------------------------------

def block(action: CorporateAction, row: CorporateActionEntitlement, today: date | None = None) -> tuple[str, str] | None:
    """Why a direct holder's entitlement cannot be posted from the terms alone, as (chip, sentence)."""
    kind, details = action.action_type, action.details or {}
    name = WORDS.get(kind, kind)
    if kind in ("cash_dividend", "return_of_capital"):
        try:
            engine.mechanical_effect(action, row.shares_entitled)
        except CorporateActionError as exc:
            return ("no cash per share", str(exc))
        if action.payable_date is None:
            return ("needs credit day", "The notice gives no payable date: give the day the money was credited (effective_on).")
        if today is not None and action.payable_date > today:
            return ("not paid yet", "The payable date is after today: nothing is posted ahead of the day it happened.")
        return None
    if kind in ("split", "reverse_split"):
        try:
            engine.mechanical_effect(action, row.shares_entitled)
        except CorporateActionError as exc:
            return ("no split ratio", str(exc))
        return None
    if kind in (BONUS_ISSUE, "demerger"):
        shares = ratio_shares(action, row.shares_entitled)
        if shares is None:
            return ("no ratio", f"This {name} has no ratio on record, so there is nothing to post.")
        if kind == "demerger" and not (details.get("cost_percent") and details.get("resulting_instrument_id")):
            return ("no cost split", "This demerger needs the resulting company and the notified share of cost on record.")
        if not details.get("allotment_date"):
            return ("needs allotment day", f"Give the day the {name} shares were allotted (effective_on), as the advice shows it.")
        if shares != shares.to_integral_value():
            return ("needs shares credited", "The ratio leaves a fraction: give the shares credited (share_amount), "
                                             "as the depository statement shows.")
        return None
    asks = {"rights_issue": "shares allotted or sale proceeds", "buyback": "shares accepted", "open_offer": "shares accepted",
            "idcw_reinvestment": "units allotted and tax deducted"}
    return ("needs amounts", f"A {name} posts only with its amounts stated from the advice: {asks.get(kind, 'the figures')}, "
                             "the day and the document.")


async def _lots(session: AsyncSession, holding: Holding | None) -> list[TaxLot]:
    if holding is None:
        return []
    return list((await session.execute(select(TaxLot).where(TaxLot.holding_id == holding.id)
                                       .order_by(TaxLot.acquired_on, TaxLot.id))).scalars().all())


async def _record_date_lots(session: AsyncSession, action: CorporateAction, row: CorporateActionEntitlement,
                            holding: Holding) -> list[TaxLot]:
    """The lots held at the record date. Refused when they no longer add up to the entitlement: shares sold since cannot be
    told from the ones the event reaches, so nothing is guessed."""
    lots = await _lots(session, holding)
    if not lots:
        return []
    day = engine.position_day(action)
    held = [lot for lot in lots if day is None or lot.acquired_on <= day]
    if abs(sum((_d(lot.quantity) for lot in held), Decimal(0)) - _d(row.shares_entitled)) > TOLERANCE:
        raise CorporateActionError("The lots held at the record date no longer add up to the entitlement, so the position moved "
                                   "since and this cannot be applied from the book.")
    return held


def _credited(action: CorporateAction, row: CorporateActionEntitlement, stated) -> Decimal:
    """Shares a ratio event credits: the ratio's own figure when whole, else what the statement shows, within one share."""
    raw = ratio_shares(action, row.shares_entitled)
    if raw == raw.to_integral_value():
        if _given(stated) and _number(stated, "The shares credited", positive=False) != raw:
            raise CorporateActionError(f"The notified ratio gives {_count(raw)} share(s). Post that, and record what the "
                                       "statement shows when verifying.")
        return raw
    if not _given(stated):
        raise CorporateActionError(f"The ratio gives {_count(raw.quantize(Decimal('0.000001')))} share(s): give the shares "
                                   "credited (share_amount), as the depository statement shows.")
    count = _number(stated, "The shares credited", positive=False, whole=True)
    if not raw.to_integral_value(ROUND_DOWN) <= count <= raw.to_integral_value(ROUND_UP):
        raise CorporateActionError("The shares credited are the ratio's figure rounded to a whole share, down or up.")
    return count


async def plan(session: AsyncSession, firm: Firm, action: CorporateAction, row: CorporateActionEntitlement,
               account: Account, holding: Holding | None, *, cash_amount=None, share_amount=None, tax_deducted=None,
               effective_on=None, document=None) -> dict:
    """What posting a direct holder's entitlement would do, refusing what it cannot. Writes nothing."""
    kind, name = action.action_type, WORDS[action.action_type]
    details = action.details or {}
    today = firm_time.today(firm)
    entitled = _d(row.shares_entitled)
    asks_amounts = kind in ELECTION_TYPES or kind == "idcw_reinvestment"
    if asks_amounts and not _given(share_amount) and not _given(cash_amount):
        raise CorporateActionError(block(action, row)[1])
    proof = (_text(document, "Name the advice or statement the figures come from, and where it is filed")
             if asks_amounts or _given(document) else None)
    out: dict = {"kind": kind, "document": proof, "cash": None, "shares": None, "tax": None, "effective": None, "price": None,
                 "note": None, "no_election": False}

    def effective(fallback, label: str) -> date:
        value = effective_on if _given(effective_on) else fallback
        if not _given(value):
            raise CorporateActionError(f"Give the day {label} (effective_on), as the advice shows it.")
        day = _day(value, f"day {label}")
        if day > today:
            raise CorporateActionError(f"The day {label} is after today: nothing is posted ahead of the day it happened.")
        if action.record_date and day < action.record_date:
            raise CorporateActionError(f"The day {label} cannot be before the record date.")
        return day

    def tax(gross: Decimal) -> Decimal | None:
        if not _given(tax_deducted):
            return None
        value = _number(tax_deducted, "The tax deducted", positive=False)
        if value > gross:
            raise CorporateActionError("The tax deducted cannot be more than the money it was deducted from.")
        return value.quantize(Decimal("0.01"))

    def no_figures(*pairs) -> None:
        for value, label in pairs:
            if _given(value):
                raise CorporateActionError(f"A {name} takes no {label}: it is worked out from the notice's terms.")

    if kind in ("cash_dividend", "return_of_capital"):
        no_figures((cash_amount, "cash figure"), (share_amount, "share figure"))
        effect = engine.mechanical_effect(action, entitled)
        out.update(cash=effect["cash"], price=effect["per_share"], effective=effective(action.payable_date, "the money was credited"))
        out["tax"] = tax(effect["cash"])
        return out

    if kind in ("split", "reverse_split"):
        no_figures((cash_amount, "cash figure"), (share_amount, "share figure"), (tax_deducted, "tax figure"))
        effect = engine.mechanical_effect(action, entitled)
        if holding is None:
            raise CorporateActionError("The holding this entitlement was worked from is no longer on file, so the split cannot be applied.")
        lots = await _record_date_lots(session, action, row, holding)
        if not lots and abs(_d(holding.quantity) - entitled) > TOLERANCE:
            raise CorporateActionError("No lots are on file and the position moved since the record date, so the split cannot be applied from the book.")
        out.update(lots=lots, ratio=effect["ratio"], shares=effect["new_quantity"] - entitled)
        return out

    if kind in (BONUS_ISSUE, "demerger"):
        no_figures((cash_amount, "cash figure"), (tax_deducted, "tax figure"))
        if ratio_shares(action, entitled) is None:
            raise CorporateActionError(f"This {name} has no ratio on record, so there is nothing to post.")
        shares = _credited(action, row, share_amount)
        out.update(shares=shares, effective=effective(details.get("allotment_date"), "the shares were allotted"))
        if kind == "demerger":
            percent = engine._term(details, "cost_percent")
            child_id = details.get("resulting_instrument_id")
            child = await engine._owned(session, Instrument, uuid.UUID(str(child_id)), firm_id=firm.id) if child_id else None
            if child is None or not 0 < percent < 100:
                raise CorporateActionError("This demerger needs the resulting company and the notified share of cost on record.")
            if shares <= 0:
                raise CorporateActionError("No share is credited, so no cost can move to the resulting company.")
            if holding is None:
                raise CorporateActionError("The holding this entitlement was worked from is no longer on file.")
            lots = await _record_date_lots(session, action, row, holding)
            if not lots:
                raise CorporateActionError("No tax lots are on file for this holding, so its cost cannot be allocated.")
            moved = [(lot, (_d(lot.quantity) * _d(lot.cost_per_unit) * percent / 100).quantize(Decimal("0.000001"))) for lot in lots]
            out.update(lots=lots, moves=moved, child=child, percent=percent, moved=sum((m for _, m in moved), Decimal(0)))
        return out

    if kind == "idcw_reinvestment":
        per = engine._term(details, "cash_per_share")
        if per <= 0:
            raise CorporateActionError("This event has no amount per unit on record, so there is nothing to post.")
        gross = (entitled * per).quantize(Decimal("0.01"))
        if not _given(tax_deducted):
            raise CorporateActionError("State the tax deducted (0 if none): what was reinvested depends on it.")
        deducted = tax(gross)
        if not _given(share_amount):
            raise CorporateActionError("Give the units allotted (share_amount), as the registrar's statement shows.")
        units = _number(share_amount, "The units allotted")
        left = gross - deducted
        invested = _number(cash_amount, "The amount reinvested").quantize(Decimal("0.01")) if _given(cash_amount) else left
        if invested <= 0 or invested > left:
            raise CorporateActionError("The amount reinvested is above zero and no more than the income after the tax deducted.")
        out.update(cash=gross, tax=deducted, shares=units, invested=invested, price=per,
                   effective=effective(action.payable_date, "the units were allotted"))
        return out

    # Rights, buyback, open offer: what the holder chose and what the advice says came of it.
    price = engine._term(details, "price")
    chosen = row.election_choice if row.election_made_at is not None else None
    passed = action.election_deadline is not None and utcnow() > _at(action.election_deadline)
    if chosen is None and not passed:
        raise CorporateActionError("No election is on file for this holder. Record the client's election first (record_election).")
    out.update(choice=chosen, no_election=chosen is None)
    stated_shares = _number(share_amount, "The shares", positive=False, whole=True) if _given(share_amount) else None
    stated_cash = _number(cash_amount, "The money", positive=False).quantize(Decimal("0.01")) if _given(cash_amount) else None

    if chosen in NOTHING:
        if (stated_shares or 0) != 0 or (stated_cash or 0) != 0:
            raise CorporateActionError(f"The election on file is '{CHOICES[kind][chosen]}', so nothing is allotted, accepted or paid.")
        out.update(shares=Decimal(0), note=CHOICES[kind][chosen])
        return out

    # The most the book can carry: the rights on the holding, or the shares held. An election's own quantity narrows it
    # (one recorded before quantities were kept has none).
    if kind == "rights_issue":
        raw = ratio_shares(action, entitled)
        limit = raw.to_integral_value(ROUND_DOWN) if raw is not None else None
    else:
        limit = entitled
    elected = _d(row.elected_quantity) if chosen is not None and row.elected_quantity is not None else None

    if chosen == "renounce":
        if stated_cash is None:
            raise CorporateActionError("Give the proceeds of the rights sold (cash_amount), as the broker's note shows.")
        sold = stated_shares if stated_shares is not None else elected
        if sold is None:
            raise CorporateActionError("Give the number of rights sold (share_amount).")
        if elected is not None and sold > elected:
            raise CorporateActionError(f"The election was to renounce {_count(elected)}.")
        deducted = tax(stated_cash)
        out.update(cash=stated_cash, tax=deducted, rights=sold,
                   effective=effective(None, "the proceeds were paid") if stated_cash > 0 else None)
        return out

    verb = "allotted" if kind == "rights_issue" else "accepted"
    if stated_shares is None:
        raise CorporateActionError(f"Give the shares {verb} (share_amount, 0 if none), as the advice shows.")
    most = elected if elected is not None else limit
    if most is not None and stated_shares > most:
        raise CorporateActionError(f"At most {_count(most)} share(s) can be {verb} here.")
    if price <= 0:
        raise CorporateActionError(f"This {name} has no price on record, so there is nothing to post.")
    money = (stated_shares * price).quantize(Decimal("0.01"))
    if stated_cash is not None and stated_cash != money:
        raise CorporateActionError(f"{_count(stated_shares)} share(s) at the notice's price come to "
                                   f"{markets.money(float(money), firm.base_currency, dp=2)}. Record a different bank figure when verifying.")
    out.update(shares=stated_shares, cash=money, price=price,
               effective=effective(None, f"the shares were {verb}") if stated_shares > 0 else None)
    if kind == "rights_issue":
        no_figures((tax_deducted, "tax figure"))
        return out
    out["tax"] = tax(money)
    if stated_shares > 0:
        if holding is None or stated_shares > _d(holding.quantity):
            raise CorporateActionError("The account no longer holds that many shares, so they cannot leave the book.")
        from app.aurea_core import pledges

        pledged = (await pledges.pledged_units(session, firm.id, account.id, action.instrument_id)) if pledges.in_force(firm) else 0
        if pledged and stated_shares > _d(holding.quantity) - _d(pledged):
            raise CorporateActionError(f"{pledged:g} of the shares are pledged to a lender and cannot be accepted.")
        if sum((_d(lot.quantity) for lot in await _lots(session, holding)), Decimal(0)) < stated_shares:
            raise CorporateActionError("The tax lots on file do not cover the shares accepted, so nothing is posted.")
    return out


async def _holding(session: AsyncSession, firm_id: uuid.UUID, account_id: uuid.UUID, instrument_id: uuid.UUID) -> Holding:
    """The account's holding of an instrument, locked; created empty where there is none."""
    found = (await session.execute(select(Holding).where(
        Holding.firm_id == firm_id, Holding.account_id == account_id, Holding.instrument_id == instrument_id)
        .order_by(Holding.created_at, Holding.id).limit(1).with_for_update())).scalars().first()
    if found is None:
        found = Holding(firm_id=firm_id, account_id=account_id, instrument_id=instrument_id, quantity=Decimal(0),
                        market_value=Decimal(0), cost_basis=Decimal(0), lineage={"source": "corporate action"})
        session.add(found)
        await session.flush()
    return found


def _requantify(holding: Holding, change: Decimal) -> None:
    """Move a holding's quantity, keeping the value per share it already carried; the next price run values it afresh."""
    before = _d(holding.quantity)
    after = before + change
    if before > 0:
        holding.market_value = (_d(holding.market_value) * after / before).quantize(Decimal("0.01"))
    holding.quantity = after


async def apply(session: AsyncSession, firm: Firm, action: CorporateAction, row: CorporateActionEntitlement,
                account: Account, holding: Holding | None, p: dict) -> bool:
    """Write what `plan` worked out. True where the book changed. Account cash never changes: the money is the bank's."""
    kind, on = p["kind"], p["effective"]
    base = {"corporate_action_id": str(action.id), "entitlement_id": str(row.id), "outside_account": True,
            "document": p["document"]}

    def txn(txn_type: str, *, instrument_id=None, quantity=0, price=0, amount=0, day=None, **lineage) -> None:
        session.add(Transaction(firm_id=firm.id, account_id=account.id, instrument_id=instrument_id or action.instrument_id,
                                txn_type=txn_type, quantity=quantity, price=price, amount=amount, trade_date=day or on,
                                lineage={**base, **lineage}))

    taxed = float(p["tax"]) if p["tax"] is not None else None
    basis: dict = {"kind": kind}
    changed = True
    if on:
        basis["effective_on"] = on.isoformat()
    if p["document"]:
        basis["document"] = p["document"]

    if kind == "cash_dividend":
        txn("dividend", quantity=row.shares_entitled, price=p["price"], amount=p["cash"], paid_to="bank", tax_deducted=taxed)
        row.cash_amount = p["cash"]
    elif kind == "return_of_capital":
        await engine._apply_mechanical(session, action, row, account, holding,
                                       bank={**base, "paid_to": "bank", "tax_deducted": taxed, "on": on})
        basis = {**row.cost_basis_adjustment, **basis}
    elif kind in ("split", "reverse_split"):
        ratio = p["ratio"]
        for lot in p["lots"]:
            lot.quantity = _d(lot.quantity) * ratio
            lot.cost_per_unit = _d(lot.cost_per_unit) / ratio
        holding.quantity = _d(holding.quantity) + p["shares"]
        row.share_amount = p["shares"]
        basis["ratio"] = float(ratio)
        today = firm_time.today(firm)
        engine.split_line(session, action, row, account, added=p["shares"], ratio=ratio, today=today,
                          restated_through=engine.position_day(action) or today, document=p["document"])
    elif kind == BONUS_ISSUE:
        own = await _holding(session, firm.id, account.id, action.instrument_id)
        if p["shares"] > 0:
            session.add(TaxLot(firm_id=firm.id, holding_id=own.id, quantity=p["shares"], cost_per_unit=Decimal(0), acquired_on=on))
            own.quantity = _d(own.quantity) + p["shares"]
            txn("bonus_shares", quantity=p["shares"], ex_date=action.ex_date.isoformat() if action.ex_date else None)
        row.share_amount = p["shares"]
        changed = p["shares"] > 0
    elif kind == "demerger":
        child = await _holding(session, firm.id, account.id, p["child"].id)
        entitled = _d(row.shares_entitled)
        left, parts = p["shares"], []
        for i, (lot, moved) in enumerate(p["moves"]):
            quantity = (left if i == len(p["moves"]) - 1
                        else (p["shares"] * _d(lot.quantity) / entitled).quantize(Decimal("0.000001"), ROUND_DOWN))
            left -= quantity
            total = _d(lot.quantity) * _d(lot.cost_per_unit)
            lot.cost_per_unit = (total - moved) / _d(lot.quantity)
            if quantity > 0:
                # The resulting company's lot keeps the original lot's date.
                session.add(TaxLot(firm_id=firm.id, holding_id=child.id, quantity=quantity, cost_per_unit=moved / quantity,
                                   acquired_on=lot.acquired_on))
                parts.append({"acquired_on": lot.acquired_on.isoformat(), "quantity": float(quantity), "cost": float(moved)})
        holding.cost_basis = _d(holding.cost_basis) - p["moved"]
        price = (await session.execute(select(Price).where(Price.instrument_id == p["child"].id, Price.is_real.is_(True),
                                                           Price.as_of <= firm_time.today(firm))
                                       .order_by(Price.as_of.desc()).limit(1))).scalars().first()
        child.quantity = _d(child.quantity) + p["shares"]
        child.cost_basis = _d(child.cost_basis) + p["moved"]
        if price is not None:
            child.market_value = (_d(child.quantity) * _d(price.close)).quantize(Decimal("0.01"))
        txn("demerger_shares", instrument_id=p["child"].id, quantity=p["shares"], price=p["moved"] / p["shares"],
            amount=p["moved"].quantize(Decimal("0.01")), from_instrument_id=str(action.instrument_id), lots=parts,
            cost_percent=float(p["percent"]))
        row.share_amount = p["shares"]
        basis.update(cost_percent=float(p["percent"]), cost_moved=float(p["moved"].quantize(Decimal("0.01"))), into=p["child"].symbol)
    elif kind == "idcw_reinvestment":
        own = await _holding(session, firm.id, account.id, action.instrument_id)
        units, invested = p["shares"], p["invested"]
        txn("dividend", quantity=row.shares_entitled, price=p["price"], amount=p["cash"], paid_to="reinvested", tax_deducted=taxed)
        session.add(TaxLot(firm_id=firm.id, holding_id=own.id, quantity=units, cost_per_unit=invested / units, acquired_on=on))
        _requantify(own, units)
        own.cost_basis = _d(own.cost_basis) + invested
        txn("idcw_units", quantity=units, price=invested / units, amount=invested)
        row.cash_amount, row.share_amount = p["cash"], units
        basis["reinvested"] = float(invested)
    elif p.get("choice") in NOTHING:
        row.share_amount, row.cash_amount, changed = Decimal(0), Decimal(0), False
        basis["kind"] = p["choice"]
    elif p.get("choice") == "renounce":
        if p["cash"] > 0:
            txn("rights_renounced", quantity=p["rights"], amount=p["cash"], paid_to="bank", tax_deducted=taxed, tax="not_applied")
        row.cash_amount, row.share_amount = p["cash"], None
        changed = p["cash"] > 0
        basis.update(kind="rights_renounced", rights=float(p["rights"]), tax="not_applied")
    elif kind == "rights_issue":
        shares, money = p["shares"], p["cash"]
        if shares > 0:
            own = await _holding(session, firm.id, account.id, action.instrument_id)
            session.add(TaxLot(firm_id=firm.id, holding_id=own.id, quantity=shares, cost_per_unit=p["price"], acquired_on=on))
            _requantify(own, shares)
            own.cost_basis = _d(own.cost_basis) + money
            txn("rights_allotment", quantity=shares, price=p["price"], amount=money, paid_from="bank")
        row.cash_amount, row.share_amount = None, shares
        changed = shares > 0
        basis.update(kind="rights_allotment", paid_from_bank=float(money))
    else:   # buyback, open offer
        shares, money = p["shares"], p["cash"]
        if shares > 0:
            lots = await _lots(session, holding)
            try:
                # A depository book is relieved first-in first-out (law_figures in_fifo_rule): the lot is not chosen.
                consumed, cost = _relieve(lots, shares, "fifo")
            except SettlementError as exc:
                raise CorporateActionError(str(exc))
            relieved = [{"acquired_on": lot.acquired_on.isoformat(), "quantity": float(take), "cost": float(c)}
                        for lot, take, c in consumed]
            for lot, take, _cost in consumed:
                lot.quantity = _d(lot.quantity) - take
                if _d(lot.quantity) <= 0:
                    await session.delete(lot)
            _requantify(holding, -shares)
            holding.cost_basis = _d(holding.cost_basis) - cost
            if _d(holding.quantity) <= 0:
                holding.quantity = holding.cost_basis = holding.market_value = Decimal(0)
            txn(kind, quantity=shares, price=p["price"], amount=money, paid_to="bank", tax_deducted=taxed, tax="not_applied",
                lots=relieved, lot_method="fifo")
            basis.update(lots=relieved)
        row.cash_amount, row.share_amount = money, shares
        changed = shares > 0
        basis["tax"] = "not_applied"

    if p.get("no_election"):
        basis["election"] = "none_on_file"
    row.tax_deducted = p["tax"]
    row.cost_basis_adjustment = basis
    return changed


def plan_rows(firm: Firm, action: CorporateAction, row: CorporateActionEntitlement, p: dict) -> list[tuple[str, str | None]]:
    """The Confirm card's rows for a direct holder's posting."""
    money = lambda v: markets.money(float(v), firm.base_currency, dp=2)  # noqa: E731
    kind, count = p["kind"], _count
    out: list[tuple[str, str | None]] = []
    if kind in ("cash_dividend", "return_of_capital"):
        out += [("Gross", f"{money(p['cash'])} at {float(p['price']):g} a share"),
                ("Tax deducted", money(p["tax"]) if p["tax"] is not None else "Not stated"),
                ("Paid to", "The holder's bank: account cash unchanged"),
                ("Tax lots", "Reduced in cost" if kind == "return_of_capital" else None)]
    elif kind in ("split", "reverse_split"):
        out += [("Holding", f"{count(row.shares_entitled)} becomes {count(_d(row.shares_entitled) + p['shares'])}"),
                ("Tax lots", "Held at the record date, restated at the same total cost")]
    elif kind == BONUS_ISSUE:
        out += [("Bonus shares", count(p["shares"])), ("New lot", f"Nil cost, dated {firm_time.spoken(p['effective'])}")]
    elif kind == "demerger":
        out += [("Resulting company", p["child"].symbol), ("Shares credited", count(p["shares"])),
                ("Cost moved", f"{money(p['moved'])}, {float(p['percent']):g}% as notified; total cost unchanged"),
                ("Lot dates", "Each keeps the original lot's date")]
    elif kind == "idcw_reinvestment":
        out += [("Income", money(p["cash"])), ("Tax deducted", money(p["tax"])), ("Reinvested", money(p["invested"])),
                ("Units", count(p["shares"])), ("Cash", "Account cash unchanged")]
    else:
        choice = p.get("choice")
        out.append(("Election", CHOICES[kind][choice] if choice else "None on file; the deadline has passed"))
        if choice in NOTHING:
            out.append(("Book", "Nothing changes"))
        elif choice == "renounce":
            out += [("Rights renounced", count(p["rights"])), ("Proceeds", f"{money(p['cash'])}, to the holder's bank"),
                    ("Tax deducted", money(p["tax"]) if p["tax"] is not None else "Not stated"), ("Tax", NOT_TAXED)]
        elif kind == "rights_issue":
            out += [("Shares allotted", count(p["shares"])),
                    ("Paid from bank", f"{money(p['cash'])} at {float(p['price']):g}; account cash unchanged")]
        else:
            out += [("Shares accepted", count(p["shares"])), ("Proceeds", f"{money(p['cash'])}, to the holder's bank"),
                    ("Lots", "First-in first-out"), ("Tax deducted", money(p["tax"]) if p["tax"] is not None else "Not stated"),
                    ("Tax", NOT_TAXED)]
    if p["effective"] and kind != BONUS_ISSUE:
        out.append(("Day", firm_time.spoken(p["effective"])))
    out.append(("Document", p["document"]))
    return out


# -- Verification -----------------------------------------------------------------------------------------

def expected(row: CorporateActionEntitlement) -> dict:
    """What the statements should show for a posted entitlement: money to receive and shares moved. None: nothing to check."""
    kind = (row.cost_basis_adjustment or {}).get("kind")
    cash, shares = row.cash_amount, row.share_amount
    if kind in ("rights_allotment", "idcw_reinvestment"):
        cash = None             # paid by the holder, or reinvested: no money arrives
    net = _d(cash) - _d(row.tax_deducted) if cash is not None else None
    return {"cash": net if net else None, "gross": _d(cash) if cash else None,
            "shares": _d(shares) if shares else None}


async def prepare_verification(session: AsyncSession, firm: Firm, role, *, entitlement_id: uuid.UUID, shares_received=None,
                               cash_received=None, tax_deducted=None, document=None, lock: bool = False) -> dict:
    row = await engine._entitlement(session, entitlement_id, firm_id=firm.id, lock=lock)
    action = await engine._action(session, row.corporate_action_id, firm_id=firm.id)
    _require(role, VERIFIERS, "Operations or an administrator verifies a posting against the statement.")
    if row.posted_at is None or row.status not in ("posted", "claim_raised"):
        raise CorporateActionError("Only a posted entitlement, or one with a claim open, is verified. "
                                   f"This one is '{row.status}'.")
    proof = _text(document, "Name the statement that shows what arrived, and where it is filed")
    want = expected(row)
    deducted = _d(row.tax_deducted) if row.tax_deducted is not None else None
    if _given(tax_deducted):
        value = _number(tax_deducted, "The tax deducted", positive=False).quantize(Decimal("0.01"))
        if deducted is not None and value != deducted:
            raise CorporateActionError("A different tax deducted is already on record for this posting.")
        if want["gross"] is None or value > want["gross"]:
            raise CorporateActionError("The tax deducted cannot be more than the money it was deducted from.")
        if deducted is None:
            deducted = value
            want["cash"] = (want["gross"] - value) or None
    got_cash = _number(cash_received, "The money received", positive=False).quantize(Decimal("0.01")) if _given(cash_received) else None
    got_shares = _number(shares_received, "The shares shown", positive=False) if _given(shares_received) else None
    if want["cash"] is not None and got_cash is None:
        raise CorporateActionError("Give the money the bank statement shows (cash_received, 0 if none).")
    if want["shares"] is not None and got_shares is None:
        raise CorporateActionError("Give the shares the depository or registrar statement shows (shares_received, 0 if none).")
    if (want["cash"] is not None and deducted is None and want["gross"] is not None and got_cash < want["gross"]
            and action.action_type in ("cash_dividend",)):
        raise CorporateActionError("Less than the gross arrived and no tax is on record: state the tax deducted "
                                   "(tax_deducted, 0 if none) from the statement.")
    money = lambda v: markets.money(float(v), firm.base_currency, dp=2)  # noqa: E731
    differences = []
    want_cash, want_shares = want["cash"] or Decimal(0), want["shares"] or Decimal(0)
    if got_cash is not None and abs(got_cash - want_cash) > Decimal("0.005"):
        differences.append(f"Money: expected {money(want_cash)}, the statement shows {money(got_cash)} "
                           f"({'short' if got_cash < want_cash else 'over'} by {money(abs(want_cash - got_cash))}).")
    if got_shares is not None and abs(got_shares - want_shares) > TOLERANCE:
        differences.append(f"Shares: expected {_count(want_shares)}, the statement shows {_count(got_shares)} "
                           f"({'short' if got_shares < want_shares else 'over'} by {_count(abs(want_shares - got_shares))}).")
    return {"row": row, "action": action, "expected": want, "cash_received": got_cash, "shares_received": got_shares,
            "tax_deducted": deducted, "document": proof, "differences": differences,
            "outcome": "claim_raised" if differences else "verified",
            "instrument": await engine._owned(session, Instrument, action.instrument_id, firm_id=firm.id),
            **await engine.holder(session, row.account_id, firm_id=firm.id)}


async def verify(session: AsyncSession, firm: Firm, role, *, by: str, entitlement_id: uuid.UUID, **terms) -> CorporateActionEntitlement:
    """Record what the statement shows. A difference raises a claim; no book is changed either way."""
    p = await prepare_verification(session, firm, role, entitlement_id=entitlement_id, lock=True, **terms)
    row = p["row"]
    row.status = p["outcome"]
    row.verified_by = by[:200]
    row.tax_deducted = p["tax_deducted"]
    if p["differences"]:
        row.claim_detail = " ".join(p["differences"]) + f" ({p['document']})"
    else:
        row.verified_at = utcnow()
    await session.flush()
    text = lambda v: str(v) if v is not None else None  # noqa: E731
    await ledger.append_entry(session, firm_id=firm.id, event_type="corporate_action_verified", actor=by, content={
        "entitlement_id": str(row.id), "corporate_action_id": str(row.corporate_action_id), "outcome": p["outcome"],
        "cash_received": text(p["cash_received"]), "shares_received": text(p["shares_received"]),
        "tax_deducted": text(p["tax_deducted"]), "differences": p["differences"], "document": p["document"]})
    return row


# -- Tasks and timeliness ---------------------------------------------------------------------------------

async def _holders(session: AsyncSession, firm: Firm, action: CorporateAction) -> list[dict]:
    """Every direct holder of an event: its entitlements, and, before they are computed, whoever the book shows holding
    at the record date. Writes nothing."""
    rows = {r.account_id: r for r in (await session.execute(select(CorporateActionEntitlement).where(
        CorporateActionEntitlement.corporate_action_id == action.id,
        CorporateActionEntitlement.firm_id == firm.id))).scalars().all()}
    ids = list(rows)
    if action.record_date and action.record_date <= firm_time.today(firm):
        found, _ = await engine.holders_at(session, action, firm_id=firm.id)
        ids += [account_id for account_id, _holding_id, _quantity in found if account_id not in rows]
    out = []
    for account_id in ids:
        account = await engine._owned(session, Account, account_id, firm_id=firm.id)
        if account is None or not await is_direct(session, firm, account):
            continue
        home = await household_of(session, firm, account)
        out.append({"account": account, "household": home, "row": rows.get(account_id),
                    "client": (await engine.holder(session, account_id, firm_id=firm.id))["client"]})
    return sorted(out, key=lambda h: (h["client"] or "", h["account"].name))


def task_title(action: CorporateAction, symbol: str, holder: dict) -> str:
    """One per holder and event: the title is what stops a second being raised."""
    record = f", record date {action.record_date.isoformat()}" if action.record_date else ""
    return (f"{holder['client'] or holder['account'].name}: {symbol} {WORDS[action.action_type]}{record}, "
            f"client election needed ({holder['account'].name})")[:tasks.TITLE_MAX]


async def _election_events(session: AsyncSession, firm: Firm) -> list[CorporateAction]:
    return list((await session.execute(select(CorporateAction).where(
        CorporateAction.firm_id == firm.id, CorporateAction.action_type.in_(ELECTION_TYPES))
        .order_by(CorporateAction.election_deadline, CorporateAction.id))).scalars().all())


async def sweep(session: AsyncSession, firm: Firm) -> dict:
    """One task for the household's recorded adviser for each holder whose election is open and not recorded, before the
    deadline. Run again it adds nothing. It records no election and changes no book."""
    raised = 0
    now, today = utcnow(), firm_time.today(firm)
    for action in await _election_events(session, firm):
        deadline = action.election_deadline
        if deadline is None or _at(deadline) <= now or (action.record_date and action.record_date > today):
            continue
        instrument = await engine._owned(session, Instrument, action.instrument_id, firm_id=firm.id)
        local = _at(deadline).astimezone(firm_time.zone(firm))
        for h in await _holders(session, firm, action):
            row = h["row"]
            if row is not None and (row.election_made_at is not None or row.posted_at is not None):
                continue
            title = task_title(action, instrument.symbol if instrument else "?", h)
            if (await session.execute(select(Task.id).where(Task.firm_id == firm.id, Task.source == TASK_SOURCE,
                                                            Task.title == title).limit(1))).first():
                continue
            home = h["household"]
            adviser = await advisers.adviser_of(session, firm.id, home.id) if home else None
            task = tasks.new(firm.id, title, household=home, due_date=local.date(),
                             assignee=adviser if adviser and adviser.is_active else None, by=None)
            task.source = TASK_SOURCE
            task.detail = (f"Elections close {firm_time.spoken(local.date())} at {local:%H:%M}. Record the client's choice from "
                           "their instruction (record_election). No choice is made for them if none is recorded.")
            session.add(task)
            await session.flush()
            raised += 1
    return {"raised": raised}


async def timeliness(session: AsyncSession, firm: Firm, households: set[str] | None = None, *, listed: bool = False) -> dict:
    """The corporate-action timeliness measure (L200-4 section 9): of the holders whose deadline has passed, how many had a
    task before it and an election recorded by it; of the postings, how many are verified. Each miss is named. With nothing
    to count, a rate is None: not assessed. `listed` adds every holder-event and posting counted, met or missed, with its
    ids, for the operations scoreboard (B-481)."""
    holders: list[dict] = []
    postings: list[dict] = []
    now = utcnow()
    due = surfaced = elected = without_deadline = 0
    misses: list[dict] = []
    raised = {t.title: t for t in (await session.execute(select(Task).where(
        Task.firm_id == firm.id, Task.source == TASK_SOURCE).order_by(Task.created_at.desc()))).scalars().all()}
    for action in await _election_events(session, firm):
        if action.election_deadline is None:
            without_deadline += 1
            continue
        deadline = _at(action.election_deadline)
        if deadline > now:
            continue
        instrument = await engine._owned(session, Instrument, action.instrument_id, firm_id=firm.id)
        symbol = instrument.symbol if instrument else "?"
        local = deadline.astimezone(firm_time.zone(firm))
        for h in await _holders(session, firm, action):
            if households is not None and (h["household"] is None or str(h["household"].id) not in households):
                continue
            due += 1
            task = raised.get(task_title(action, symbol, h))
            told = task is not None and _at(task.created_at) <= deadline
            row = h["row"]
            chose = row is not None and row.election_made_at is not None and _at(row.election_made_at) <= deadline
            surfaced += told
            elected += chose
            counted = {"symbol": symbol, "event": WORDS[action.action_type], "client": h["client"],
                       "account": h["account"].name, "deadline": local.date().isoformat(),
                       "missed": ([] if told else ["No task before the deadline"])
                       + ([] if chose else ["No election recorded by the deadline"])}
            if not (told and chose):
                misses.append(counted)
            holders.append({**counted, "surfaced": told, "elected": chose, "corporate_action_id": str(action.id),
                            "entitlement_id": str(row.id) if row else None,
                            "household_id": str(h["household"].id) if h["household"] else None})
    posted = verified = 0
    claims: list[dict] = []
    waiting: list[dict] = []
    pairs = (await session.execute(
        select(CorporateActionEntitlement, CorporateAction)
        .join(CorporateAction, CorporateAction.id == CorporateActionEntitlement.corporate_action_id)
        .where(CorporateActionEntitlement.firm_id == firm.id, CorporateActionEntitlement.posted_at.is_not(None))
        .order_by(CorporateActionEntitlement.posted_at))).all()
    for row, action in pairs:
        account = await engine._owned(session, Account, row.account_id, firm_id=firm.id)
        if account is None or not await is_direct(session, firm, account):
            continue
        home = await household_of(session, firm, account)
        if households is not None and (home is None or str(home.id) not in households):
            continue
        posted += 1
        instrument = await engine._owned(session, Instrument, action.instrument_id, firm_id=firm.id)
        named = {"symbol": instrument.symbol if instrument else "?", "event": WORDS.get(action.action_type, action.action_type),
                 "client": (await engine.holder(session, row.account_id, firm_id=firm.id))["client"], "account": account.name,
                 "posted_on": firm_time.today(firm, row.posted_at).isoformat()}
        if row.status == "verified":
            verified += 1
        elif row.status == "claim_raised":
            claims.append({**named, "claim": row.claim_detail})
        else:
            waiting.append(named)
        postings.append({**named, "state": {"verified": "verified", "claim_raised": "claim"}.get(row.status, "waiting"),
                         "claim": row.claim_detail, "entitlement_id": str(row.id),
                         "household_id": str(home.id) if home else None})
    rate = lambda n, d: round(n / d, 4) if d else None  # noqa: E731
    return {"elections": {"due": due, "surfaced": surfaced, "elected": elected, "surfaced_rate": rate(surfaced, due),
                          "elected_rate": rate(elected, due), "misses": misses, "events_without_deadline": without_deadline,
                          **({"holders": holders} if listed else {})},
            "verification": {"posted": posted, "verified": verified, "verified_rate": rate(verified, posted),
                             "claims": claims, "waiting": waiting, **({"postings": postings} if listed else {})}}
