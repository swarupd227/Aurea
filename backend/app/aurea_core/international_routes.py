"""International routes: the three ways to hold an overseas exposure, side by side (B-548, India L200-6 section 7, row R33).

The document names three routes: an Indian feeder fund or fund of funds (bought in rupees, under the industry's overseas limits that have
at times been full), direct investing through an overseas broker under the Liberalised Remittance Scheme (the limit, tax at source, and a
foreign-asset disclosure in the return), and a GIFT City fund. Each is read from what a person recorded, and nothing is estimated:

  - **Overseas fund headroom** is what a fund house's notice says is left under the limit that binds a scheme, in dollars, with the notice's
    day and its document (`record_headroom`). The industry figures in `law_figures` are shown beside it as held, assumed and unreviewed, and
    a recorded headroom above one is flagged, not refused: the figure could be the one that is wrong. It blocks nothing. No notice on file
    reads "not assessed", never open and never full.
  - **A GIFT City fund** is a kind a person records from the fund's document (`record_gift_city_fund`): its structure as the document names it,
    the fund house, currency, minimum, expense ratio, redemption terms, lock-in, whether a remittance counts as the document says, and the
    tax note as the document words it. A term the document does not state is "not recorded".
  - **The foreign-asset checklist** (`disclosure_checklist`) lays out, for each direct overseas holding of a person, the items to have
    ready, each as "on file", "not on file" or "to confirm", beside counsel's state for the rule. Its wording is not reviewed by counsel, it
    is not legal advice, and it never says what the law requires or that anyone complies.
  - **The comparison** (`compare_routes`) puts the routes in columns on cost, tax and liquidity, each cell a recorded fact, an estimate named
    as one, or "not assessed". It advises nothing and ranks nothing.

Added and never edited; the latest row by its own date stands. Nothing here writes a holding, cash, a remittance or an order.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import category_checks, consolidation, counsel_review, firm_time, law_figures, lrs, markets, scheme_facts
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.graph import Account, Mandate, Person
from app.models.india_batch_a import LrsRemittance
from app.models.international_routes import ForeignHoldingFact, GiftCityFund, OverseasFundHeadroom
from app.models.india_batch_c import SchemeTer
from app.models.portfolio import Holding, Instrument, Price, TaxLot
from app.models.tenant import Firm
from app.provenance import ledger

FUND_RECORDERS = frozenset({UserRole.RESEARCH_CIO, UserRole.PORTFOLIO_TEAM})
HOLDING_RECORDERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS})
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.RESEARCH_CIO, UserRole.COMPLIANCE,
                     UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.ADMIN})
LIMIT_KINDS = {"securities": "Overseas securities", "etf": "Overseas exchange traded funds"}
CAP_KEYS = {"securities": "in_mf_overseas_securities_cap_usd", "etf": "in_mf_overseas_etf_cap_usd"}
SUBSCRIPTIONS = ("open", "limited", "suspended")
DISCLOSURE_KEY, GIFT_KEY = "in_foreign_asset_disclosure_rule", "in_gift_city_fund_rule"
FIGURES = (*CAP_KEYS.values(), DISCLOSURE_KEY, GIFT_KEY, *lrs.FIGURES)
NOT_ASSESSED = "Not assessed"
NOT_MODELLED = ["Whether a holding must be disclosed, on which form, and from when (counsel's)", "A GIFT City fund's tax treatment beyond what its document says",
                "Foreign exchange cost and an overseas broker's charges", "Tax credit for tax paid abroad", "An entity's overseas direct investment"]
DISCLAIMER = ("Items to confirm with a qualified person: this is not legal advice and the wording is not reviewed by counsel. It does not say what the law "
              "requires, and nothing here says a person or the firm complies.")
COMPARISON_NOTE = ("Laid out from what a person recorded, and not advised on. A cell that reads 'not assessed' has no recorded fact behind it, and an estimate says so. "
                   "No route is ranked.")


class RouteError(ValueError):
    """This cannot be recorded or read, with the reason."""


# -- Parsing what a person gave ---------------------------------------------------------------------------------------------

def _text(value, limit: int, what: str, *, required: bool = False, minimum: int = 1) -> str | None:
    said = " ".join(str(value or "").split())
    if len(said) > limit:
        raise RouteError(f"Keep the {what} to {limit} characters.")
    if required and len(said) < minimum:
        raise RouteError(f"Give the {what}.")
    return said or None


def _document(value) -> str:
    named = _text(value, 300, "document's name")
    if not named or len(named) < 5:
        raise RouteError("Name the document this is read from, and where it is filed.")
    return named


def _day(value, what: str, today: date, *, required: bool = True) -> date | None:
    if value in (None, ""):
        if required:
            raise RouteError(f"Give the {what} as YYYY-MM-DD.")
        return None
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value))
    except ValueError:
        raise RouteError(f"Give the {what} as YYYY-MM-DD.")
    if day > today:
        raise RouteError(f"The {what} cannot be ahead.")
    return day


def _number(value, what: str, *, required: bool = False, low: float = 0.0, high: float | None = None, zero_ok: bool = True) -> float | None:
    if value in (None, ""):
        if required:
            raise RouteError(f"Give the {what}.")
        return None
    try:
        out = round(float(str(value).replace(",", "")), 3)
    except ValueError:
        raise RouteError(f"The {what} must be a number.")
    if out < low or (out == 0 and not zero_ok) or (high is not None and out > high):
        raise RouteError(f"The {what} is out of range.")
    return out


def _yes_no(value, what: str) -> str | None:
    said = str(value or "").strip().lower()
    if not said:
        return None
    if said not in ("yes", "no"):
        raise RouteError(f"The {what} is yes or no, as the document says, or left out if it does not say.")
    return said


def applies(firm: Firm | None) -> bool:
    market = markets.for_firm(firm) if firm else None
    return market is not None and market.code == "IN"


def _check_role(firm: Firm, role, allowed, who: str) -> None:
    if not applies(firm):
        raise RouteError("International routes are recorded for an Indian firm.")
    if role not in allowed:
        raise RouteError(who)


async def _instrument(session: AsyncSession, firm_id: uuid.UUID, ref, *, what: str = "the instrument") -> Instrument:
    said = " ".join(str(ref or "").split())
    if not said:
        raise RouteError(f"Name {what}: its symbol or name.")
    every = list((await session.execute(select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all())
    hits = [i for i in every if i.symbol.upper() == said.upper()]
    if not hits:
        words = [w for w in said.lower().replace("-", " ").split() if w not in ("the", "a", "an")]
        hits = [i for i in every if words and all(w in i.name.lower() for w in words)]
    if len(hits) > 1:
        raise RouteError(f"'{said}' names more than one: {', '.join(f'{i.symbol} ({i.name})' for i in hits[:6])}.")
    if not hits:
        raise RouteError(f"Nothing on the shelf is called {said}. Add the instrument first.")
    return hits[0]


# -- Standing rows ----------------------------------------------------------------------------------------------------------

async def _rows(session: AsyncSession, model, firm_id: uuid.UUID, day_col):
    return list((await session.execute(select(model).where(model.firm_id == firm_id).order_by(day_col, model.created_at, model.id))).scalars().all())


async def headroom_standing(session: AsyncSession, firm_id: uuid.UUID) -> dict[tuple[uuid.UUID, str], OverseasFundHeadroom]:
    out: dict = {}
    for r in await _rows(session, OverseasFundHeadroom, firm_id, OverseasFundHeadroom.notice_on):
        out[(r.instrument_id, r.limit_kind)] = r
    return out


async def gift_standing(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, GiftCityFund]:
    out: dict = {}
    for r in await _rows(session, GiftCityFund, firm_id, GiftCityFund.notice_on):
        out[r.instrument_id] = r
    return out


async def foreign_standing(session: AsyncSession, firm_id: uuid.UUID, person_id: uuid.UUID | None = None) -> dict[tuple[uuid.UUID, uuid.UUID], ForeignHoldingFact]:
    out: dict = {}
    for r in await _rows(session, ForeignHoldingFact, firm_id, ForeignHoldingFact.statement_on):
        if person_id is None or r.person_id == person_id:
            out[(r.person_id, r.instrument_id)] = r
    return out


def is_gift_city_fund(instrument_id: uuid.UUID, gift: dict) -> bool:
    return instrument_id in gift


# -- Views ------------------------------------------------------------------------------------------------------------------

def headroom_row(r: OverseasFundHeadroom, inst: Instrument, today: date) -> dict:
    cap = law_figures.value(CAP_KEYS[r.limit_kind])
    left = float(r.headroom_usd)
    return {"id": str(r.id), "symbol": inst.symbol, "name": inst.name, "limit_kind": r.limit_kind, "limit_label": LIMIT_KINDS[r.limit_kind],
            "headroom_usd": left, "notice_on": r.notice_on.isoformat(), "days_since_notice": (today - r.notice_on).days, "subscriptions": r.subscriptions,
            "no_headroom": left == 0, "industry_figure_usd": cap, "above_industry_figure": left > cap, "document": r.source_document}


def gift_row(r: GiftCityFund, inst: Instrument, today: date) -> dict:
    return {"id": str(r.id), "symbol": inst.symbol, "name": inst.name, "kind": "gift_city_fund", "structure": r.structure, "fund_house": r.fund_house,
            "fund_currency": r.fund_currency, "minimum_usd": float(r.minimum_usd) if r.minimum_usd is not None else None,
            "expense_ratio_pct": float(r.expense_ratio_pct) if r.expense_ratio_pct is not None else None, "redemption_terms": r.redemption_terms,
            "lock_in_months": r.lock_in_months, "lrs_applies": r.lrs_applies, "tax_note": r.tax_note, "notice_on": r.notice_on.isoformat(),
            "days_since_notice": (today - r.notice_on).days, "document": r.source_document}


async def overview(session: AsyncSession, firm: Firm, role=None) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "headroom": [], "gift_city_funds": []}
    if role is not None and role not in READERS:
        raise RouteError("A client does not read this: it goes through their adviser.")
    ids = {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
    head = await headroom_standing(session, firm.id)
    gift = await gift_standing(session, firm.id)
    facts = await foreign_standing(session, firm.id)
    funds = [headroom_row(r, ids[k[0]], today) for k, r in head.items() if k[0] in ids]
    gifts = [gift_row(r, ids[k], today) for k, r in gift.items() if k in ids]
    standing = await scheme_facts.standing(session, firm_id=firm.id)
    schemes = [ids[i] for i, f in standing.items() if f.cap_segment == "international" and i in ids]
    unrecorded = [i.symbol for i in schemes if not any(k[0] == i.id for k in head)]
    reviews = await counsel_review.standing(session, firm.id)
    watches = await counsel_review.standing_watch(session, firm.id)
    return {"applies": True, "as_of": today.isoformat(), "headroom": sorted(funds, key=lambda r: r["symbol"]), "gift_city_funds": sorted(gifts, key=lambda r: r["symbol"]),
            "foreign_holding_facts": len(facts), "schemes_without_notice": sorted(unrecorded),
            "figures": [{**f, "counsel": counsel_review.status_of(f["key"], reviews.get(f["key"]), today, watches.get(f["key"]))}
                        for f in law_figures.cited(list(FIGURES), today)],
            "not_modelled": NOT_MODELLED, "disclaimer": DISCLAIMER,
            "note": "A scheme with no notice recorded is not assessed: that does not mean it is open or that it is full. A recorded headroom blocks nothing."}


# -- Recording: overseas fund headroom --------------------------------------------------------------------------------------

async def prepare_headroom(session: AsyncSession, firm: Firm, role, *, symbol=None, limit_kind=None, headroom_usd=None, notice_on=None, document=None,
                           subscriptions=None) -> dict:
    _check_role(firm, role, FUND_RECORDERS, "The research team or the portfolio team records an overseas fund's headroom, from the fund house's notice.")
    today = firm_time.today(firm)
    try:
        inst = await scheme_facts.find(session, firm_id=firm.id, ref=symbol)
    except scheme_facts.SchemeError as exc:
        raise RouteError(str(exc))
    kind = str(limit_kind or "").strip().lower()
    if kind not in LIMIT_KINDS:
        raise RouteError(f"The limit is one of {', '.join(LIMIT_KINDS)}: overseas securities, or overseas exchange traded funds.")
    left = _number(headroom_usd, "headroom in dollars the notice states", required=True)
    day = _day(notice_on, "notice's date", today)
    said = str(subscriptions or "").strip().lower()
    if said and said not in SUBSCRIPTIONS:
        raise RouteError(f"Subscriptions are one of {', '.join(SUBSCRIPTIONS)}, as the notice says, or left out if it does not say.")
    cap = law_figures.value(CAP_KEYS[kind])
    return {"instrument": inst, "limit_kind": kind, "headroom_usd": left, "notice_on": day, "document": _document(document), "subscriptions": said or None,
            "industry_figure_usd": cap, "above_industry_figure": left > cap,
            "previous": (await headroom_standing(session, firm.id)).get((inst.id, kind)), "today": today}


async def record_headroom(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_headroom(session, firm, role, **terms)
    row = OverseasFundHeadroom(created_at=utcnow(), firm_id=firm.id, instrument_id=p["instrument"].id, limit_kind=p["limit_kind"], headroom_usd=p["headroom_usd"],
                               notice_on=p["notice_on"], subscriptions=p["subscriptions"], source_document=p["document"], recorded_by=by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="overseas_fund_headroom_recorded", actor=by, content={
        "instrument": p["instrument"].symbol, "limit_kind": row.limit_kind, "headroom_usd": float(row.headroom_usd), "notice_on": row.notice_on.isoformat(),
        "document": row.source_document})
    return await overview(session, firm)


# -- Recording: a GIFT City fund ---------------------------------------------------------------------------------------------

async def prepare_gift_fund(session: AsyncSession, firm: Firm, role, *, symbol=None, structure=None, fund_house=None, notice_on=None, document=None,
                            fund_currency=None, minimum_usd=None, expense_ratio_pct=None, redemption_terms=None, lock_in_months=None, lrs_applies=None,
                            tax_note=None) -> dict:
    _check_role(firm, role, FUND_RECORDERS, "The research team or the portfolio team records a GIFT City fund's terms, from its document.")
    today = firm_time.today(firm)
    inst = await _instrument(session, firm.id, symbol, what="the fund")
    ccy = (_text(fund_currency, 3, "currency") or "").upper() or None
    if ccy and len(ccy) != 3:
        raise RouteError("The currency is a three letter code.")
    months = _number(lock_in_months, "lock-in in months", low=0, high=240)
    return {"instrument": inst, "structure": _text(structure, 120, "structure as the document names it", required=True),
            "fund_house": _text(fund_house, 160, "fund house", required=True), "fund_currency": ccy, "minimum_usd": _number(minimum_usd, "minimum in dollars"),
            "expense_ratio_pct": _number(expense_ratio_pct, "expense ratio in percent", low=0, high=20),
            "redemption_terms": _text(redemption_terms, 200, "redemption terms"), "lock_in_months": int(months) if months is not None else None,
            "lrs_applies": _yes_no(lrs_applies, "statement on whether a remittance counts"), "tax_note": _text(tax_note, 300, "tax note"),
            "notice_on": _day(notice_on, "document's date", today), "document": _document(document), "previous": (await gift_standing(session, firm.id)).get(inst.id),
            "today": today}


async def record_gift_fund(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_gift_fund(session, firm, role, **terms)
    row = GiftCityFund(created_at=utcnow(), firm_id=firm.id, instrument_id=p["instrument"].id, structure=p["structure"], fund_house=p["fund_house"],
                       fund_currency=p["fund_currency"], minimum_usd=p["minimum_usd"], expense_ratio_pct=p["expense_ratio_pct"], redemption_terms=p["redemption_terms"],
                       lock_in_months=p["lock_in_months"], lrs_applies=p["lrs_applies"], tax_note=p["tax_note"], notice_on=p["notice_on"],
                       source_document=p["document"], recorded_by=by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="gift_city_fund_recorded", actor=by, content={
        "instrument": p["instrument"].symbol, "structure": row.structure, "fund_house": row.fund_house, "notice_on": row.notice_on.isoformat(), "document": row.source_document})
    return await overview(session, firm)


# -- Recording: a direct foreign holding's particulars -----------------------------------------------------------------------

async def prepare_foreign_holding(session: AsyncSession, firm: Firm, role, *, person_id=None, symbol=None, broker=None, country=None, statement_on=None,
                                  document=None, first_acquired_on=None) -> dict:
    _check_role(firm, role, HOLDING_RECORDERS, "An adviser, paraplanner or operations records a foreign holding's particulars, from the overseas broker's statement.")
    today = firm_time.today(firm)
    try:
        pid = person_id if isinstance(person_id, uuid.UUID) else uuid.UUID(str(person_id))
    except ValueError:
        raise RouteError("Give the person from the client's page.")
    person = await session.get(Person, pid)
    if person is None or person.firm_id != firm.id:
        raise RouteError("Person not found.")
    inst = await _instrument(session, firm.id, symbol, what="the holding")
    if not lrs.is_overseas(inst, firm):
        raise RouteError(f"{inst.symbol} trades in {firm.base_currency or 'INR'} and carries no overseas tag, so it is not read as a direct overseas holding.")
    return {"person": person, "instrument": inst, "broker": _text(broker, 160, "overseas broker or custodian, as the statement names it", required=True),
            "country": _text(country, 80, "country the holding is held in", required=True), "statement_on": _day(statement_on, "statement's date", today),
            "first_acquired_on": _day(first_acquired_on, "day first acquired", today, required=False), "document": _document(document),
            "previous": (await foreign_standing(session, firm.id, pid)).get((pid, inst.id)), "today": today}


async def record_foreign_holding(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_foreign_holding(session, firm, role, **terms)
    row = ForeignHoldingFact(created_at=utcnow(), firm_id=firm.id, person_id=p["person"].id, instrument_id=p["instrument"].id, broker=p["broker"], country=p["country"],
                             first_acquired_on=p["first_acquired_on"], statement_on=p["statement_on"], source_document=p["document"], recorded_by=by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="foreign_holding_recorded", actor=by, content={
        "person_id": str(p["person"].id), "instrument": p["instrument"].symbol, "country": row.country, "statement_on": row.statement_on.isoformat(),
        "document": row.source_document})
    return await disclosure_checklist(session, firm, role, person_id=p["person"].id)


# -- The foreign-asset checklist ----------------------------------------------------------------------------------------------

async def _latest_real_price(session: AsyncSession, instrument_id: uuid.UUID) -> Price | None:
    return (await session.execute(select(Price).where(Price.instrument_id == instrument_id, Price.is_real.is_(True)).order_by(Price.as_of.desc()).limit(1))).scalars().first()


def _item(key: str, label: str, state: str, value: str | None = None, source: str | None = None) -> dict:
    return {"key": key, "label": label, "state": state, "value": value, "source": source}


async def disclosure_checklist(session: AsyncSession, firm: Firm, role, *, person_id) -> dict:
    """For each of a person's direct overseas holdings, the items to have ready for the return's foreign-asset disclosure, and where each stands."""
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "holdings": []}
    if role not in READERS:
        raise RouteError("A client does not read this: it goes through their adviser.")
    try:
        pid = person_id if isinstance(person_id, uuid.UUID) else uuid.UUID(str(person_id))
    except ValueError:
        raise RouteError("Give the person from the client's page.")
    person = await session.get(Person, pid)
    if person is None or person.firm_id != firm.id:
        raise RouteError("Person not found.")
    facts = await foreign_standing(session, firm.id, pid)
    remitted = await lrs.effective(session, firm.id, pid)
    rows = (await session.execute(select(Holding, Account, Instrument).join(Account, Holding.account_id == Account.id)
                                  .join(Mandate, Account.mandate_id == Mandate.id).join(Instrument, Holding.instrument_id == Instrument.id)
                                  .where(Holding.firm_id == firm.id, Mandate.person_id == pid, Holding.quantity > 0))).all()
    holdings = []
    for holding, account, inst in rows:
        if not lrs.is_overseas(inst, firm):
            continue
        fact = facts.get((pid, inst.id))
        lots = list((await session.execute(select(TaxLot).where(TaxLot.holding_id == holding.id))).scalars().all())
        first = min((l.acquired_on for l in lots), default=None)
        price = await _latest_real_price(session, inst.id)
        qty = float(holding.quantity)
        items = [
            _item("broker", "Overseas broker or custodian", "on_file" if fact else "not_on_file", fact.broker if fact else None, fact.source_document if fact else None),
            _item("country", "Country the holding is held in", "on_file" if fact else "not_on_file", fact.country if fact else None, fact.source_document if fact else None),
            _item("first_acquired", "Day first acquired", "on_file" if (first or (fact and fact.first_acquired_on)) else "not_on_file",
                  (first or fact.first_acquired_on).isoformat() if (first or (fact and fact.first_acquired_on)) else None, "the book's lots" if first else (fact.source_document if fact and fact.first_acquired_on else None)),
            _item("cost", "Cost of acquisition", "on_file" if float(holding.cost_basis or 0) > 0 else "not_on_file",
                  f"{account.currency} {float(holding.cost_basis):,.2f}" if float(holding.cost_basis or 0) > 0 else None, "the book"),
            _item("value", "Value at the latest real price", "on_file" if price else "not_on_file",
                  f"{(price.currency or inst.currency)} {qty * float(price.close):,.2f}, {qty:g} units, priced {price.as_of.isoformat()}" if price else None,
                  "a real price" if price else None),
            _item("remittances", "Remittances recorded for this person", "on_file" if remitted else "not_on_file",
                  f"{len(remitted)} remittance(s), USD {sum(float(r.amount_usd) for r in remitted):,.2f}" if remitted else None, "the bank's advices"),
            _item("income", "Income received from it", "not_on_file", None, None),
            _item("period", "Which return period, form and schedule this belongs in", "to_confirm"),
            _item("whether", "Whether this holding is within what the return asks to be disclosed", "to_confirm"),
        ]
        holdings.append({"symbol": inst.symbol, "name": inst.name, "account": account.name, "currency": inst.currency, "items": items,
                         "on_file": sum(1 for i in items if i["state"] == "on_file"), "not_on_file": sum(1 for i in items if i["state"] == "not_on_file"),
                         "to_confirm": sum(1 for i in items if i["state"] == "to_confirm")})
    reviews = await counsel_review.standing(session, firm.id)
    watches = await counsel_review.standing_watch(session, firm.id)
    fig = law_figures.get(DISCLOSURE_KEY, today).view(today)
    return {"applies": True, "as_of": today.isoformat(), "person_id": str(pid), "person": person.full_name, "holdings": holdings,
            "state": "assessed" if holdings else "none_on_file",
            "said": None if holdings else "No direct overseas holding is on file for this person. That does not mean they hold none.",
            "figure": {**fig, "counsel": counsel_review.status_of(DISCLOSURE_KEY, reviews.get(DISCLOSURE_KEY), today, watches.get(DISCLOSURE_KEY))},
            "disclaimer": DISCLAIMER}


# -- The three routes, side by side -------------------------------------------------------------------------------------------

def _cell(text: str | None, state: str = "recorded", source: str | None = None) -> dict:
    return {"text": text if text is not None else NOT_ASSESSED, "state": state if text is not None else "not_assessed", "source": source}


def _usd(v) -> str:
    return f"USD {v:,.0f}"


def _tcs_estimate(say, today: date, rows_year: list[LrsRemittance], ever: list[LrsRemittance], amount_inr: float | None) -> dict:
    """The tax at source this amount would carry, as lrs.order_review works it: the rate on the year's remittances above the threshold. An estimate."""
    if amount_inr is None:
        return _cell(None)
    pos = lrs.position(rows_year, today)
    if not ever or pos["inr_unknown"]:
        return _cell(None)
    above = max(pos["remitted_inr"] + amount_inr - max(pos["tcs_threshold"], pos["remitted_inr"]), 0.0)
    tax = round(above * law_figures.value("in_lrs_tcs_rate_other"), 2)
    return _cell(f"{say(tax)} on {say(above)} above the threshold", "estimate", lrs.ESTIMATE)


async def compare_routes(session: AsyncSession, firm: Firm, role, *, feeder=None, direct=None, gift=None, person_id=None, amount=None) -> dict:
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "rows": []}
    if role not in READERS:
        raise RouteError("A client does not read this: it goes through their adviser.")
    say = markets.money_for(firm)
    amount_inr = _number(amount, "amount in rupees", low=0, zero_ok=False)
    if not any((feeder, direct, gift)):
        raise RouteError("Name at least one route's instrument: a feeder fund, an overseas holding, a GIFT City fund.")
    head = await headroom_standing(session, firm.id)
    gifts = await gift_standing(session, firm.id)
    # The person's remittances: the tax at source and the limit's headroom both read what is on file for them.
    person = None
    ever, year_rows = [], []
    if person_id not in (None, ""):
        try:
            pid = person_id if isinstance(person_id, uuid.UUID) else uuid.UUID(str(person_id))
        except ValueError:
            raise RouteError("Give the person from the client's page.")
        person = await session.get(Person, pid)
        if person is None or person.firm_id != firm.id:
            raise RouteError("Person not found.")
        ever = await lrs.effective(session, firm.id, pid)
        year_rows = await lrs.effective(session, firm.id, pid, lrs._year(today))
    pos = lrs.position(year_rows, today) if ever else None
    left_cell = (_cell(f"{_usd(pos['headroom_usd'])} left of {_usd(pos['limit_usd'])} for {lrs._year(today)['label']}", "recorded", "the bank's advices")
                 if pos else _cell(None))

    routes: dict[str, dict] = {}
    # Feeder: an Indian scheme bought in rupees.
    if feeder:
        try:
            inst = await scheme_facts.find(session, firm_id=firm.id, ref=feeder)
        except scheme_facts.SchemeError as exc:
            raise RouteError(str(exc))
        ters = category_checks.latest_ters(list((await session.execute(select(SchemeTer).where(SchemeTer.firm_id == firm.id))).scalars().all()))
        ids = scheme_facts.identity(inst)
        ter = ters.get(((ids.get("scheme") or "").lower(), ids.get("plan"))) if ids.get("scheme") and ids.get("plan") in scheme_facts.PLANS else None
        facts = await scheme_facts.facts_of(session, firm_id=firm.id, instrument_id=inst.id)
        hs = [r for (iid, _), r in head.items() if iid == inst.id]
        hs.sort(key=lambda r: r.notice_on, reverse=True)
        h = hs[0] if hs else None
        if facts.exit_load is None:
            exit_cell = _cell(None)
        elif not facts.exit_load:
            exit_cell = _cell("The document states none", "recorded", (facts.sources.get("exit_load") and facts.sources["exit_load"].document) or None)
        else:
            exit_cell = _cell("; ".join(f"{s['rate'] * 100:g}% within {s['within_days']} days" for s in facts.exit_load), "recorded",
                              facts.sources["exit_load"].document if facts.sources.get("exit_load") else None)
        tax_class = ids.get("tax_class")
        routes["feeder"] = {
            "label": "Indian feeder fund", "symbol": inst.symbol, "name": inst.name, "currency": inst.currency,
            "cost_ratio": _cell(f"{float(ter.ter_pct):g}% a year, {ter.plan} plan" if ter else None, "recorded", ter.source_document if ter else None),
            "cost_tcs": _cell("None: bought in rupees, which is not a remittance", "recorded", "Overseas remittance rules, as held"),
            "cost_minimum": _cell(None),
            "tax_class": _cell(scheme_facts.TAX_CLASSES.get(tax_class, tax_class) if tax_class else None, "recorded", "the scheme's tax class, as a person recorded it"),
            "tax_disclosure": _cell(None),
            "liq_access": _cell(f"{_usd(float(h.headroom_usd))} left of the {LIMIT_KINDS[h.limit_kind].lower()} limit, notice of {h.notice_on.isoformat()}"
                                + (f", subscriptions {h.subscriptions}" if h.subscriptions else ""), "recorded", h.source_document) if h else _cell(None),
            "liq_exit": exit_cell}
    if direct:
        inst = await _instrument(session, firm.id, direct, what="the overseas holding")
        if not lrs.is_overseas(inst, firm):
            raise RouteError(f"{inst.symbol} trades in {firm.base_currency or 'INR'} and carries no overseas tag, so it is not a direct overseas route.")
        tax_class = (inst.values_tags or {}).get("tax_class")
        checklist = await disclosure_checklist(session, firm, role, person_id=person.id) if person else None
        mine = next((h for h in (checklist or {}).get("holdings", []) if h["symbol"] == inst.symbol), None)
        routes["direct"] = {
            "label": "Direct, under the Liberalised Remittance Scheme", "symbol": inst.symbol, "name": inst.name, "currency": inst.currency,
            "cost_ratio": _cell(None),
            "cost_tcs": _tcs_estimate(say, today, year_rows, ever, amount_inr),
            "cost_minimum": _cell(None),
            "tax_class": _cell(consolidation.TAX_CLASSES.get(str(tax_class), str(tax_class)) if tax_class else None, "recorded", "the instrument's tax class, as a person recorded it"),
            "tax_disclosure": _cell(f"{mine['on_file']} items on file, {mine['not_on_file']} not on file, {mine['to_confirm']} to confirm" if mine else None, "recorded", "the checklist"),
            "liq_access": left_cell,
            "liq_exit": _cell(None)}
    if gift:
        inst = await _instrument(session, firm.id, gift, what="the GIFT City fund")
        g = gifts.get(inst.id)
        if g is None:
            raise RouteError(f"{inst.symbol} is not recorded as a GIFT City fund. Record it from the fund's document first.")
        if g.lrs_applies == "yes":
            tcs = _tcs_estimate(say, today, year_rows, ever, amount_inr)
            access = left_cell
        elif g.lrs_applies == "no":
            tcs = _cell("The document states a remittance does not count", "recorded", g.source_document)
            access = _cell("The document states a remittance does not count", "recorded", g.source_document)
        else:
            tcs = _cell(None)
            access = _cell(None)
        routes["gift"] = {
            "label": "GIFT City fund", "symbol": inst.symbol, "name": inst.name, "currency": g.fund_currency or inst.currency, "structure": g.structure, "fund_house": g.fund_house,
            "cost_ratio": _cell(f"{float(g.expense_ratio_pct):g}% a year" if g.expense_ratio_pct is not None else None, "recorded", g.source_document),
            "cost_tcs": tcs,
            "cost_minimum": _cell(_usd(float(g.minimum_usd)) if g.minimum_usd is not None else None, "recorded", g.source_document),
            "tax_class": _cell(g.tax_note, "recorded", g.source_document),
            "tax_disclosure": _cell(None),
            "liq_access": access,
            "liq_exit": _cell("; ".join(x for x in (g.redemption_terms, f"lock-in {g.lock_in_months} months" if g.lock_in_months is not None else None) if x) or None,
                              "recorded", g.source_document)}
    lenses = [("cost", "Cost", [("cost_ratio", "Expense ratio"), ("cost_tcs", "Tax collected at source on the remittance"), ("cost_minimum", "Minimum")]),
              ("tax", "Tax", [("tax_class", "How the holding is classed"), ("tax_disclosure", "Disclosure items for the return")]),
              ("liquidity", "Liquidity", [("liq_access", "Room to invest now"), ("liq_exit", "Getting out")])]
    rows = []
    for lens, label, parts in lenses:
        for key, name in parts:
            rows.append({"lens": lens, "lens_label": label, "key": key, "label": name,
                         **{r: (routes[r][key] if routes.get(r) else None) for r in ("feeder", "direct", "gift")}})
    return {"applies": True, "as_of": today.isoformat(), "person": person.full_name if person else None, "amount_inr": amount_inr,
            "routes": {r: ({k: v for k, v in routes[r].items() if not isinstance(v, dict)} if routes.get(r) else None) for r in ("feeder", "direct", "gift")},
            "rows": rows, "estimate": lrs.ESTIMATE, "not_modelled": NOT_MODELLED, "note": COMPARISON_NOTE, "disclaimer": DISCLAIMER}
