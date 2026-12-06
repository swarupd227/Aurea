"""India's construction scoreboard (B-448, L200-3 India section 9): the metric catalogue, each with its numerator, its
denominator and the names behind them, worked out from what is on file when it is read.

Nothing here is set by anyone and nothing is estimated. A metric with an empty denominator, or whose records do not
exist yet, reads "not assessed" and says what is missing. What cannot be counted is listed beside a figure and never
folded into the numerator: an accepted breach is outside its band, an excepted regular holding is not a direct one, a
budget with a sale nobody could work out is not "within".

**The eight, and what each rests on.**
  * Model coverage: managed holdings and cash inside an approved version of a model that is not retired
    (`model_governance.coverage`, B-431). A mandate with a holding on a synthetic price, or none, is left out of both
    sides and named.
  * Consent-to-execution: of the model-change instructions of every campaign that needed the client's consent, those
    consented and filled inside the campaign's window (`model_campaign`, B-437), with each campaign's completion (executed
    within the window over proposed) beside it. With no campaign on record there is no window: every request for a
    client's consent on a proposal (`consent`) is counted, and that is said. A withdrawn proposal is shown and left out.
  * Drift compliance: each mandate against its IPS, else its model (`ips`). A mandate with a holding on a synthetic
    price, or none, is not assessed. Age runs from the first day the worker saw it outside (`band_observation`), and
    says so. New money first (B-435) is counted over rebalance proposals worked with it (`new_money`): those that
    close the drift without a trim sale. Whether the flow then closed it is not measured.
  * Direct-plan share: mutual fund value on investment adviser mandates, of holdings with a recorded plan and a real
    price. A person records why a regular holding is kept (`plan_exception`).
  * Gain budget usage: each taxpayer alone, as `gain_budget` reads it. Nothing is netted between taxpayers.
  * Exit-load leakage: the load charged on filled mutual fund redemptions, over the value of those redemptions whose
    charge a person recorded from the confirmation (`mf_orders`, B-434). One with none recorded is listed and left out.
  * Program-suitability files: `program_selection`'s version in force, with no gate crossed and something deferred or
    declined on it.
  * Research currency: held products against their next review date on the shelf and their research thesis's review date
    (`research_file`, B-446), watch items by age, and watch triggers against their clocks: open, past the clock, and
    those first decided within it. Manager reviews (B-447) are not recorded.

**The shelf five (B-550, L200-6 R45 to R49).** Beside the eight, each read from what the shelf, the tiers and the files already say:
  * Wrapper-comparison coverage: households holding a product the research team placed in a SIF or Category III AIF category, with a
    comparison kept (`wrapper_comparison`). A client's own hedge is not counted: nothing says a holding is hedged.
  * Tier exposure: the managed book at real prices by product tier (`product_tiers`); a product with no tier is "Not tiered", never given one.
  * Legacy-product workdown: positions in a product that is closed, barred for the mandate holding it (`shelf.barred`, which carries the target
    market) or past its shelf review date. Progress over time is not measured: nothing records an exit decision.
  * Eligibility checks logged: households holding a SIF, PMS or AIF whose program-selection file carries that program's gate as recorded.
    The gate is read as stored with the file, never read again.
  * Review currency by tier: held products in date against the next review date research set, and how long since each tier was reviewed.

**Who reads what.** An adviser reads their own households (`advisers.of_households`); the other roles the firm's. A
metric whose source a role may not read is left out of its reading and named as left out, never shown blank.

**Adding a metric's records** (B-431, B-434, B-446): replace or extend its builder in `METRICS`. A builder takes a
`Book` and returns `_metric(...)` or `_not_assessed(...)`; its key, label, definition and readers live in the table.

The one write beside the worker's observations is `record_exception`: an adviser's or paraplanner's reason, from a
document, for keeping a regular-plan holding. It changes no holding, order or mandate.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from statistics import median
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, firm_time, licences, markets
from app.aurea_core import orders as order_engine
from app.aurea_core.billing import _mandate_households
from app.aurea_core.pricing import price_basis
from app.core.security import UserRole
from app.models.consent import TradeConsent
from app.models.construction_scoreboard import BandObservation, PlanException
from app.models.enums import AgentKey, OrderStatus, RecommendationStatus
from app.models.governance import Recommendation
from app.models.graph import Account, Household, Mandate
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, ModelPortfolio
from app.models.shelf import ProductDecision
from app.models.tenant import Firm
from app.models.trading import Order
from app.provenance import ledger

NOT_ASSESSED = "not assessed"
NOT_INDIA = "The construction scoreboard is kept for an Indian firm."
RIA = "investment_adviser"
CAMPAIGN_VIEW = "/studio/models?tab=campaigns"

_A, _P, _PT, _R, _C, _B, _AD = (UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.RESEARCH_CIO,
                                UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.ADMIN)
READERS = frozenset({_A, _P, _PT, _R, _C, _B, _AD})
# Who reads client advice, consent, tax and selection records. Research keeps the shelf and reads none of them.
CLIENT_FILES = frozenset({_A, _P, _PT, _C, _B, _AD})
REFUSED_READ = "The construction scoreboard is read by advisers, paraplanners, the portfolio team, research, compliance and branch leaders."
RECORDERS = frozenset({_A, _P})
REFUSED_RECORD = "An adviser or paraplanner records why a regular-plan holding is kept, from the document that shows it."
EXCEPTION_NOTE = "No exception on file does not mean no reason was ever given."


class ScoreboardError(ValueError):
    """A reading or a record that cannot be made, with the reason."""


def applies(firm: Firm | None) -> bool:
    return firm is not None and markets.code(firm.jurisdiction) == "IN"


# ── The book a reading is of ────────────────────────────────────────────────

@dataclass
class Book:
    """What every builder reads: the firm, its day, and the households and mandates this reading covers."""
    session: AsyncSession
    firm: Firm
    today: date
    say: Callable[[float], str]
    households: dict[uuid.UUID, Household]          # in scope, still with the firm
    mandates: list[Mandate]                         # active, in scope
    home: dict[uuid.UUID, uuid.UUID | None]         # every mandate of the firm -> its household
    advisers: dict[uuid.UUID, str]                  # household -> the recorded adviser's name
    scoped: bool                                    # one adviser's households only
    cache: dict = field(default_factory=dict)

    def covers(self, household_id: uuid.UUID | None) -> bool:
        """A household in this reading. A mandate with no household is the firm's, never one adviser's."""
        return household_id in self.households if household_id is not None else not self.scoped

    def client(self, household_id: uuid.UUID | None) -> str:
        h = self.households.get(household_id) if household_id else None
        return h.name if h else "No household"

    def adviser(self, household_id: uuid.UUID | None) -> str:
        return self.advisers.get(household_id, "Unassigned") if household_id else "Unassigned"


async def _book(session: AsyncSession, firm: Firm, *, role: UserRole, user_id: uuid.UUID | None) -> Book:
    held = await advisers.of_households(session, firm.id)
    homes = (await session.execute(select(Household).where(Household.firm_id == firm.id, Household.left_on.is_(None))
                                   .order_by(Household.name))).scalars().all()
    scoped = role == _A
    if scoped:
        homes = [h for h in homes if user_id is not None and held.get(h.id) == user_id]
    households = {h.id: h for h in homes}
    every = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id).order_by(Mandate.name, Mandate.id))).scalars().all()
    home = await _mandate_households(session, firm.id, list(every))
    names = {u.id: u.full_name for u in (await session.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
    book = Book(session=session, firm=firm, today=firm_time.today(firm), say=markets.money_for(firm), households=households,
                mandates=[], home=home, advisers={h: names[u] for h, u in held.items() if u in names}, scoped=scoped)
    book.mandates = [m for m in every if m.is_active and book.covers(home.get(m.id))]
    return book


async def _measurable(session: AsyncSession, firm_id: uuid.UUID) -> Callable[[uuid.UUID], bool]:
    """Whether an instrument is valued on a real figure today: a market price, or a valuation a person recorded. A
    synthetic price, or none at all, is not one."""
    from app.aurea_core.valuation import latest_prices

    prices = await latest_prices(session, firm_id)

    def real(instrument_id: uuid.UUID) -> bool:
        price = prices.get(instrument_id)
        return price is not None and price_basis(price.source, price.is_real) != "synthetic"

    return real


@dataclass
class Held:
    mandate: Mandate
    instrument: Instrument
    value: float
    real: bool          # valued on a real price


async def _holdings(book: Book) -> list[Held]:
    """Each mandate's position in each instrument, from the managed book."""
    if "holdings" in book.cache:
        return book.cache["holdings"]
    mandates = {m.id: m for m in book.mandates}
    out: dict[tuple, Held] = {}
    if mandates:
        real = await _measurable(book.session, book.firm.id)
        rows = (await book.session.execute(
            select(Account.mandate_id, Holding.instrument_id, Holding.market_value).join(Holding, Holding.account_id == Account.id)
            .where(Holding.firm_id == book.firm.id, Account.mandate_id.in_(list(mandates)), Holding.quantity > 0))).all()
        ids = {i for _, i, _ in rows}
        instruments = {i.id: i for i in (await book.session.execute(
            select(Instrument).where(Instrument.id.in_(list(ids))))).scalars().all()} if ids else {}
        for mandate_id, instrument_id, value in rows:
            row = out.get((mandate_id, instrument_id))
            if row is None:
                row = out[(mandate_id, instrument_id)] = Held(mandates[mandate_id], instruments[instrument_id], 0.0,
                                                              real(instrument_id))
            row.value += float(value or 0)
    book.cache["holdings"] = sorted(out.values(), key=lambda h: (book.client(book.home.get(h.mandate.id)), h.mandate.name,
                                                                 h.instrument.symbol))
    return book.cache["holdings"]


def _is_fund(inst: Instrument) -> bool:
    tags = inst.values_tags or {}
    return bool(tags.get("amfi_code") or tags.get("fund_plan"))


# ── The shape of a metric ───────────────────────────────────────────────────

def _side(label: str, value: float | int, said: str | None = None) -> dict:
    return {"label": label, "value": round(value, 2), "said": said if said is not None else f"{value:g}"}


def _metric(*, numerator: dict, denominator: dict, count: str, columns: list[str], rows: list[list[str]],
            chips: list[str] | None = None, missing: list[str] | None = None, data: dict | None = None,
            view: str | None = None) -> dict:
    """A metric as worked out. With nothing in the denominator it is not assessed, and says what is missing."""
    assessed = denominator["value"] > 0
    return {"assessed": assessed, "count": count if assessed else NOT_ASSESSED,
            "numerator": numerator if assessed else None, "denominator": denominator if assessed else None,
            "rate_pct": round(100 * numerator["value"] / denominator["value"], 1) if assessed else None,
            "columns": columns, "rows": rows, "chips": chips or [], "missing": missing or [], "data": data or {}, "view": view}


def _not_assessed(missing: list[str], *, columns: list[str] | None = None, rows: list[list[str]] | None = None,
                  chips: list[str] | None = None, data: dict | None = None, view: str | None = None) -> dict:
    return {"assessed": False, "count": NOT_ASSESSED, "numerator": None, "denominator": None, "rate_pct": None,
            "columns": columns or [], "rows": rows or [], "chips": chips or [], "missing": missing, "data": data or {}, "view": view}


# ── 1. Model coverage ───────────────────────────────────────────────────────

OUTSIDE_WHY = {"no model": "No model", "model not governed": "Model not governed", "model retired": "Model retired"}


async def model_coverage(book: Book) -> dict:
    """The share of this reading's managed assets inside approved model versions (`model_governance.coverage`), and what is
    outside by name. A mandate with a holding on a synthetic price, or none, is left out of both sides and named."""
    from app.aurea_core import model_governance

    unpriced = {h.mandate.id for h in await _holdings(book) if not h.real}
    got = await model_governance.coverage(book.session, book.firm, mandate_ids={m.id for m in book.mandates} - unpriced)
    models = {m.id: m.name for m in (await book.session.execute(
        select(ModelPortfolio).where(ModelPortfolio.firm_id == book.firm.id))).scalars().all()}
    items = [{"client": book.client(book.home.get(uuid.UUID(r["mandate_id"]))), "mandate": r["mandate"],
              "model": r["model"] or "No model", "why": OUTSIDE_WHY[r["why"]], "value": r["value"]} for r in got["residue"]]
    items += sorted(({"client": book.client(book.home.get(m.id)), "mandate": m.name,
                      "model": models.get(m.model_portfolio_id) or "No model", "why": "No real price", "value": None}
                     for m in book.mandates if m.id in unpriced), key=lambda i: (i["client"], i["mandate"]))
    rows = [[i["client"], i["mandate"], i["model"], i["why"], book.say(i["value"]) if i["value"] is not None else NOT_ASSESSED]
            for i in items]
    columns = ["Client", "Mandate", "Model", "Outside because", "Value"]
    with_model = sum(1 for m in book.mandates if m.model_portfolio_id)
    data = {"mandates": len(book.mandates), "with_model": with_model, "without_model": len(book.mandates) - with_model,
            "inside": got["covered_mandates"], "covered_value": got["covered_value"], "total_value": got["total_value"],
            "unpriced": len(unpriced), "left_out_accounts": got["left_out_accounts"], "items": items}
    chips = [f"{got['covered_mandates']} of {got['mandates']} mandate(s) inside an approved version"] if got["mandates"] else []
    chips += [f"{label}: {n}" for label in OUTSIDE_WHY.values() if (n := sum(1 for i in items if i["why"] == label))]
    if got["mandates"]:
        chips.append(f"Managed holdings and cash in {got['currency']}")
    missing = []
    if unpriced:
        missing.append(f"{len(unpriced)} mandate(s) with a holding on a synthetic price, or none: left out of both sides")
    if got["left_out_accounts"]:
        missing.append(f"{got['left_out_accounts']} account(s) in another currency: left out")
    if got["total_value"] <= 0:
        return _not_assessed(["No managed assets on a real price to count", *missing], columns=columns, rows=rows, chips=chips,
                             data=data, view="/studio/models")
    return _metric(
        numerator=_side("Assets in approved models", got["covered_value"], book.say(got["covered_value"])),
        denominator=_side("Managed assets", got["total_value"], book.say(got["total_value"])),
        count=f"{book.say(got['covered_value'])} of {book.say(got['total_value'])} inside an approved model",
        columns=columns, rows=rows, chips=chips, missing=missing, data=data, view="/studio/models")


# ── 2. Consent-to-execution ─────────────────────────────────────────────────

CONSENT_STATES = {"awaiting": "Awaiting the client's answer", "not_executed": "Consented, not filled and booked in full", "declined": "Declined",
                  "withdrawn": "Withdrawn, left out", "executed": "Consented and filled"}
# A request closed unanswered after its stated last day (B-479): counted, in the denominator, and listed only where one is.
CONSENT_LABELS = {**dict(list(CONSENT_STATES.items())[:3]), "expired": "Expired unanswered", **dict(list(CONSENT_STATES.items())[3:])}


def _filled(lines: list[dict], orders: list[Order]) -> bool:
    """Every order the consent covered is on the book as filled, in full. A fill the book refused counts for nothing."""
    if not lines:
        return False
    got: dict[tuple, float] = {}
    for o in orders:
        if order_engine.booked(o):
            key = (str(o.account_id), str(o.instrument_id), str(o.side))
            got[key] = got.get(key, 0.0) + float(o.filled_quantity or 0)
    wanted: dict[tuple, float] = {}
    for line in lines:
        key = (str(line.get("account_id")), str(line.get("instrument_id")), str(line.get("side")))
        wanted[key] = wanted.get(key, 0.0) + float(line.get("quantity") or 0)
    return all(got.get(key, 0.0) >= quantity - 1e-4 for key, quantity in wanted.items())


async def consent_execution(book: Book) -> dict:
    pairs = (await book.session.execute(
        select(TradeConsent, Recommendation).join(Recommendation, Recommendation.id == TradeConsent.recommendation_id)
        .where(TradeConsent.firm_id == book.firm.id).order_by(TradeConsent.created_at, TradeConsent.id))).all()
    pairs = [(c, r) for c, r in pairs if book.covers(book.home.get(c.mandate_id))]
    ids = [r.id for _, r in pairs]
    orders: dict[uuid.UUID, list[Order]] = {}
    if ids:
        for o in (await book.session.execute(select(Order).where(
                Order.firm_id == book.firm.id, Order.recommendation_id.in_(ids)))).scalars().all():
            orders.setdefault(o.recommendation_id, []).append(o)
    items, answered = [], []
    for c, rec in pairs:
        filled = c.status == "given" and _filled(c.orders or [], orders.get(rec.id, []))
        live = str(rec.status) in (RecommendationStatus.APPROVED, RecommendationStatus.MODIFIED)
        if filled:
            state = "executed"
        elif str(rec.status) in (RecommendationStatus.ROLLED_BACK, RecommendationStatus.EXPIRED) or (c.status == "awaiting" and not live):
            state = "withdrawn"
        elif c.status in ("declined", "expired"):       # expired: its last day passed with no answer (B-479)
            state = c.status
        elif c.status == "awaiting":
            state = "awaiting"
        else:
            state = "not_executed"
        asked = firm_time.today(book.firm, c.created_at) if c.created_at else book.today
        if c.recorded_at and c.created_at:
            answered.append((firm_time.today(book.firm, c.recorded_at) - asked).days)
        household_id = book.home.get(c.mandate_id)
        items.append({"recommendation_id": str(rec.id), "household_id": str(household_id) if household_id else None,
                      "client": book.client(household_id), "instruction": rec.title, "state": state,
                      "settlement_breaks": sum(1 for o in orders.get(rec.id, []) if order_engine.is_break(o)),
                      "asked_on": asked.isoformat(), "days": (book.today - asked).days, "adviser": book.adviser(household_id),
                      "simulated": bool(c.simulated)})
    order = list(CONSENT_LABELS)
    items.sort(key=lambda i: (order.index(i["state"]), -i["days"], i["client"]))
    counts = {s: n for s in CONSENT_LABELS if (n := sum(1 for i in items if i["state"] == s)) or s in CONSENT_STATES}
    of = len(items) - counts["withdrawn"]
    if campaigns := await _campaigns(book):
        return _campaign_consent(book, campaigns, items, counts, of)
    rows = [[i["client"], i["instruction"], CONSENT_LABELS[i["state"]] + (" (simulated answer)" if i["simulated"] else "")
             + (" (settlement break)" if i["settlement_breaks"] else ""),
             i["asked_on"], f"{i['days']} d", i["adviser"]] for i in items]
    chips = [f"{CONSENT_LABELS[s]}: {n}" for s, n in counts.items() if n]
    if answered:
        chips.append(f"Median {median(answered):g} d from request to answer, {len(answered)} answered")
    simulated = sum(1 for i in items if i["simulated"])
    if simulated:
        chips.append(f"{simulated} simulated answer(s): demonstration only")
    if broken := sum(i["settlement_breaks"] for i in items):
        chips.append(f"{broken} settlement break(s): not counted as filled")
    missing = ["No model-change campaign is on record, so there is no window: every proposal needing consent is counted, "
               "whenever answered"]
    if not of:
        missing.insert(0, "No request for a client's consent is on record" if not items else "Every request on record was withdrawn")
    return _metric(
        numerator=_side("Consented and filled", counts["executed"]), denominator=_side("Consent requests, not withdrawn", of),
        count=f"{counts['executed']} of {of} filled", columns=["Client", "Proposal", "Where it stands", "Asked", "Since", "Adviser"],
        rows=rows, chips=chips, missing=missing, data={**counts, "requests": len(items), "items": items}, view="/studio/licences")


async def _campaigns(book: Book) -> list[tuple]:
    """Each model-change campaign with its members this reading covers (B-437). A campaign with none is left out."""
    from app.aurea_core import model_campaign

    out = []
    rows = await model_campaign._campaigns(book.session, book.firm.id)
    facts = await model_campaign._facts(book.session, book.firm.id) if rows else None
    names = dict((await book.session.execute(
        select(ModelPortfolio.id, ModelPortfolio.name).where(ModelPortfolio.firm_id == book.firm.id))).all()) if rows else {}
    for campaign in rows:
        mine = [m for m in await model_campaign.members(book.session, book.firm, campaign, facts)
                if book.covers(uuid.UUID(m["household_id"]) if m["household_id"] else None)]
        if mine:
            out.append((campaign, f"{names.get(campaign.model_id, 'Model')} {campaign.version_label}", mine))
    return out


def _campaign_consent(book: Book, campaigns: list[tuple], items: list[dict], counts: dict, of: int) -> dict:
    """Consent-to-execution as the document defines it: model-change instructions consented and executed within their
    campaign window. Each campaign's completion, and the figure over every consent request, stand beside it."""
    from app.aurea_core import model_campaign as mc

    summaries, instructions, chips, done, needing = [], [], [], 0, 0
    for campaign, name, mine in campaigns:
        got = mc.figures(mine)
        done += got["consent"]["executed"]
        needing += got["consent"]["of"]
        ends = campaign.window_end.isoformat()
        summaries.append({"campaign_id": str(campaign.id), "campaign": name, "window_ends": ends,
                          "open": book.today <= campaign.window_end, "completion": got["completion"], "consent": got["consent"],
                          "executed_late": got["executed_late"], "unfinished": got["unfinished"], "counts": got["counts"]})
        whole = got["completion"]
        chips.append(f"{name}: {whole['executed']} of {whole['of']} proposed executed within the window "
                     f"({'ends' if book.today <= campaign.window_end else 'closed'} {ends})"
                     + (f", {got['executed_late']} after it" if got["executed_late"] else ""))
        instructions += [{**{k: m[k] for k in ("household_id", "client", "mandate", "state", "adviser", "needs_consent", "in_window",
                                               "recommendation_id", "simulated", "executed_on", "days", "settlement_breaks")},
                          "campaign": name, "window_ends": ends} for m in mine if m["state"] in mc.PROPOSED_STATES]
    order = list(mc.STATES)
    instructions.sort(key=lambda i: (order.index(i["state"]), i["window_ends"], -(i["days"] or 0), i["client"]))

    def standing(i: dict) -> str:
        said = mc.STATES[i["state"]]
        if i["state"] == "executed":
            said += " within the window" if i["in_window"] else " after the window"
        if not i["needs_consent"]:
            said += " (no consent needed)"
        return said + (" (simulated answer)" if i["simulated"] else "") + (" (settlement break)" if i["settlement_breaks"] else "")

    rows = [[i["client"], i["mandate"], i["campaign"], standing(i), i["window_ends"], i["adviser"]] for i in instructions]
    chips.append(f"All consent requests, any window: {counts['executed']} of {of} filled")
    if broken := sum(i["settlement_breaks"] for i in instructions):
        chips.append(f"{broken} settlement break(s): not counted as executed")
    simulated = sum(1 for i in instructions if i["simulated"])
    if simulated:
        chips.append(f"{simulated} simulated answer(s): demonstration only")
    missing = [] if needing else ["No campaign instruction needed a client's consent"]
    columns = ["Client", "Mandate", "Campaign", "Where it stands", "Window ends", "Adviser"]
    data = {**counts, "requests": len(items), "items": items, "campaigns": summaries, "instructions": instructions}
    if not needing:
        return _not_assessed(missing, columns=columns, rows=rows, chips=chips, data=data, view=CAMPAIGN_VIEW)
    return _metric(numerator=_side("Consented and executed within the window", done),
                   denominator=_side("Instructions needing consent, not withdrawn", needing),
                   count=f"{done} of {needing} executed within the window", columns=columns, rows=rows, chips=chips,
                   missing=missing, data=data, view=CAMPAIGN_VIEW)


# ── 3. Drift compliance ─────────────────────────────────────────────────────

async def _unpriced(session: AsyncSession, firm_id: uuid.UUID) -> set[str]:
    """The mandates holding something with no real figure today, whose weights cannot be measured."""
    real = await _measurable(session, firm_id)
    rows = (await session.execute(
        select(Account.mandate_id, Holding.instrument_id).join(Holding, Holding.account_id == Account.id)
        .where(Holding.firm_id == firm_id, Holding.quantity > 0))).all()
    return {str(mandate_id) for mandate_id, instrument_id in rows if mandate_id and not real(instrument_id)}


def _band_state(row: dict, unpriced: set[str]) -> tuple[str, list[dict], str | None]:
    """One mandate from `ips`: inside, outside, accepted (outside, a person accepted it) or not_assessed, with the
    allocation findings that put it outside and why it was not assessed."""
    from app.aurea_core import ips

    if row["mandate_id"] in unpriced:
        return "not_assessed", [], NO_REAL_PRICE
    if row["status"] == "not_assessed":
        return "not_assessed", [], "nothing on the book to measure"
    if row["status"] == "no_ips":
        drift = row["model_drift"]
        if drift is None:
            return "not_assessed", [], "nothing on the book to measure" if row["targets"] else "no IPS and no model"
        if not drift["outside"]:
            return "inside", [], None
        found = [f for f in ips.findings_of({"targets": row["targets"], "drift_band": row["drift_band"], "profile": {}},
                                            weights=row["weights"], positions=[], profile={}) if f["kind"] == "allocation"]
        return "outside", found, None
    open_ = [f for f in row["findings"] if f["kind"] == "allocation"]
    accepted = [f for f in row["excepted"] if f["kind"] == "allocation"]
    if open_:
        return "outside", open_ + accepted, None
    if accepted:
        return "accepted", accepted, None
    return "inside", [], None


NO_REAL_PRICE = "a holding has no real price"
BAND_STATES = {"outside": "Outside", "accepted": "Outside, accepted", "not_assessed": "Not assessed", "inside": "Inside"}


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


async def _open_observations(session: AsyncSession, firm_id: uuid.UUID) -> dict[tuple, BandObservation]:
    rows = (await session.execute(select(BandObservation).where(
        BandObservation.firm_id == firm_id, BandObservation.closed_on.is_(None))
        .order_by(BandObservation.first_seen, BandObservation.created_at))).scalars().all()
    out: dict[tuple, BandObservation] = {}
    for r in rows:
        out.setdefault((r.mandate_id, r.term), r)
    return out


async def _rebalance_reasons(book: Book, since: dict[uuid.UUID, date | None]) -> dict[uuid.UUID, str]:
    """What the latest rebalance proposal for each of these mandates says about why it is still outside."""
    if not since:
        return {}
    recs = (await book.session.execute(select(Recommendation).where(
        Recommendation.firm_id == book.firm.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
        Recommendation.subject_type == "mandate", Recommendation.subject_id.in_(list(since)))
        .order_by(Recommendation.created_at))).scalars().all()
    latest = {r.subject_id: r for r in recs}
    waiting = set((await book.session.execute(select(TradeConsent.recommendation_id).where(
        TradeConsent.firm_id == book.firm.id, TradeConsent.status == "awaiting"))).scalars().all())
    out: dict[uuid.UUID, str] = {}
    for mandate_id, rec in latest.items():
        status = str(rec.status)
        if status == RecommendationStatus.PROPOSED:
            held = ((rec.payload or {}).get("new_money") or {}).get("deferred")
            out[mandate_id] = "Rebalance proposal waiting for a decision" + (": no trim sale, new money first" if held else "")
        elif status in (RecommendationStatus.APPROVED, RecommendationStatus.MODIFIED):
            note = ((rec.payload or {}).get("execution_result") or {}).get("note")
            if rec.id in waiting:
                out[mandate_id] = "Rebalance approved, waiting for the client's consent"
            elif note:
                out[mandate_id] = f"Rebalance approved: {note}"
        elif status == RecommendationStatus.DISMISSED:
            # A dismissal from before it was first seen outside says nothing about this breach.
            first = since[mandate_id]
            if first is not None and rec.created_at and firm_time.today(book.firm, rec.created_at) >= first:
                out[mandate_id] = f"Rebalance dismissed: {rec.decision_note or 'no reason recorded'}"
    return out


async def _new_money(book: Book, mandate_ids: list[uuid.UUID]) -> dict:
    """The rebalance proposals worked new money first (B-435) that still stand or were approved: how many hold back a
    trim sale for SIP flow, and how many free cash and the required sales close on their own."""
    recs = (await book.session.execute(select(Recommendation).where(
        Recommendation.firm_id == book.firm.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
        Recommendation.subject_type == "mandate", Recommendation.subject_id.in_(mandate_ids or [uuid.uuid4()]),
        Recommendation.status.in_([RecommendationStatus.PROPOSED, RecommendationStatus.APPROVED,
                                   RecommendationStatus.MODIFIED, RecommendationStatus.EXECUTED])))).scalars().all()
    found = [(r.payload or {}).get("new_money") for r in recs]
    found = [f for f in found if f]
    waited = sum(1 for f in found if f.get("deferred"))
    by_cash = sum(1 for f in found if f.get("basis") == "free_cash")
    return {"read": len(found), "waited": waited, "closed_by_cash": by_cash}


async def drift_compliance(book: Book) -> dict:
    from app.aurea_core import ips

    mine = {str(m.id): m for m in book.mandates}
    measured = [r for r in (await ips.for_firm(book.session, book.firm.id))["mandates"] if r["mandate_id"] in mine]
    observed = await _open_observations(book.session, book.firm.id)
    unpriced = await _unpriced(book.session, book.firm.id)
    items = []
    for r in measured:
        mandate = mine[r["mandate_id"]]
        state, found, why = _band_state(r, unpriced)
        terms = []
        for f in found:
            seen = observed.get((mandate.id, f["term"]))
            terms.append({"term": f["term"], "asset_class": f["asset_class"], "weight": f["weight"], "low": f["low"], "high": f["high"],
                          "first_seen": seen.first_seen.isoformat() if seen else None,
                          "age_days": (book.today - seen.first_seen).days if seen else None})
        household_id = book.home.get(mandate.id)
        other = [f for f in r["findings"] if f["kind"] != "allocation"]
        items.append({"mandate_id": r["mandate_id"], "mandate": mandate.name, "household_id": str(household_id) if household_id else None,
                      "client": book.client(household_id), "state": state, "basis": r["measured_against"], "terms": terms,
                      "why_not": why, "other_breaches": len(other),
                      "reasons": [f"Accepted by {f['accepted_by']} until {f['until']}: {f['reason']}" for f in r["excepted"]
                                  if f["kind"] == "allocation"] + ([f"Mandate on hold: {mandate.exit_hold}"] if mandate.exit_hold else [])})
    outside = {uuid.UUID(i["mandate_id"]): min((date.fromisoformat(t["first_seen"]) for t in i["terms"] if t["first_seen"]), default=None)
               for i in items if i["state"] in ("outside", "accepted")}
    said = await _rebalance_reasons(book, outside)
    for i in items:
        extra = said.get(uuid.UUID(i["mandate_id"]))
        if extra:
            i["reasons"].append(extra)
    order = list(BAND_STATES)
    oldest = lambda i: max((t["age_days"] for t in i["terms"] if t["age_days"] is not None), default=-1)  # noqa: E731
    items.sort(key=lambda i: (order.index(i["state"]), -oldest(i), i["client"], i["mandate"]))
    rows = []
    for i in items:
        what = "; ".join(f"{t['asset_class'].replace('_', ' ')} {_pct(t['weight'])} (band {_pct(t['low'])} to {_pct(t['high'])})"
                         for t in i["terms"])
        age = "; ".join(f"{t['age_days']} d, since {t['first_seen']}" if t["first_seen"] else "not yet observed" for t in i["terms"])
        if i["state"] == "not_assessed":
            what, age, reason = i["why_not"], "", ""
        else:
            reason = " · ".join(i["reasons"]) or ("No reason on file" if i["terms"] else "")
        basis = {"ips": "IPS", "model": "Model"}.get(i["basis"] or "", "None")
        rows.append([i["client"], i["mandate"], BAND_STATES[i["state"]], basis, what, age, reason])
    counts = {s: sum(1 for i in items if i["state"] == s) for s in BAND_STATES}
    of = len(items) - counts["not_assessed"]
    chips = [f"{BAND_STATES[s]}: {n}" for s, n in counts.items() if n]
    other = sum(1 for i in items if i["state"] == "inside" and i["other_breaches"])
    if other:
        chips.append(f"{other} inside the bands with another IPS breach")
    chips += ["Counted by mandate, where a band is set", "Age runs from the first observation, not from the day it drifted",
              "Managed book only"]
    money = await _new_money(book, [m.id for m in book.mandates])
    if money["read"]:
        chips.append(f"New money first: {money['waited'] + money['closed_by_cash']} of {money['read']} rebalance proposal(s) "
                     "close the drift without a trim sale")
    missing = ["Whether SIP flow later closed a drift is not measured" if money["read"]
               else "No rebalance proposal has been worked new money first, so its absorption is not measured"]
    if counts["not_assessed"]:
        missing.insert(0, f"{counts['not_assessed']} mandate(s) not assessed: see why beside each")
    if not of:
        missing.insert(0, "No mandate has an IPS or a model and a book valued on real prices")
    return _metric(
        numerator=_side("Mandates inside their bands", counts["inside"]), denominator=_side("Mandates measured", of),
        count=f"{counts['inside']} of {of} inside", columns=["Client", "Mandate", "State", "Basis", "Outside band", "Age", "Reason on file"],
        rows=rows, chips=chips, missing=missing,
        data={**counts, "mandates": len(items), "measured": of, "items": items, "new_money": money},
        view="/studio/ips")


# ── 4. Direct-plan share ────────────────────────────────────────────────────

async def _exceptions(session: AsyncSession, firm_id: uuid.UUID) -> dict[tuple, PlanException]:
    """The record that stands for each mandate and scheme: the latest."""
    rows = (await session.execute(select(PlanException).where(PlanException.firm_id == firm_id)
                                  .order_by(PlanException.seq, PlanException.created_at))).scalars().all()
    return {(r.mandate_id, r.instrument_id): r for r in rows}


def _exception_view(row: PlanException | None) -> dict | None:
    if row is None:
        return None
    return {"reason": row.reason, "document": row.document, "recorded_by": row.recorded_by, "recorded_on": row.recorded_on.isoformat()}


FUND_STATES = {"regular": "Regular, no exception", "excepted": "Regular, exception on file", "not_recorded": "Plan not recorded",
               "not_valued": "No real price", "direct": "Direct"}


async def _cost_position(book: Book, funds: list[Held]) -> dict:
    """B-544: what these holders pay, each fund's recorded expense ratio weighted by the value held, beside the lowest recorded in its
    category on the shelf (`category_checks.weigh`). A fund with no recorded ratio or no real price is left out and counted."""
    from app.aurea_core import category_checks, scheme_facts
    from app.models.india_batch_c import SchemeTer

    ters = list((await book.session.execute(select(SchemeTer).where(SchemeTer.firm_id == book.firm.id))).scalars().all())
    shelf = await scheme_facts.schemes(book.session, firm_id=book.firm.id)
    return category_checks.weigh([{"instrument": h.instrument, "value": h.value, "real": h.real} for h in funds], ters, shelf)


async def direct_plan_share(book: Book) -> dict:
    if not licences.held(book.firm):
        return _not_assessed(["No licence on file, so no mandate is known to be an investment adviser's"])
    advised = {m.id for m in book.mandates if getattr(licences.track_for(book.firm, m), "key", None) == RIA}
    funds = [h for h in await _holdings(book) if h.mandate.id in advised and _is_fund(h.instrument)]
    kept = await _exceptions(book.session, book.firm.id)
    items = []
    for h in funds:
        plan = (h.instrument.values_tags or {}).get("fund_plan")
        exception = kept.get((h.mandate.id, h.instrument.id)) if plan == "regular" else None
        if plan not in ("direct", "regular"):
            state = "not_recorded"
        elif not h.real:
            state = "not_valued"
        else:
            state = "direct" if plan == "direct" else "excepted" if exception else "regular"
        household_id = book.home.get(h.mandate.id)
        items.append({"household_id": str(household_id) if household_id else None, "client": book.client(household_id),
                      "mandate_id": str(h.mandate.id), "mandate": h.mandate.name, "symbol": h.instrument.symbol,
                      "scheme": h.instrument.name, "plan": plan if plan in ("direct", "regular") else None,
                      "value": round(h.value, 2) if h.real else None, "state": state, "exception": _exception_view(exception)})
    order = list(FUND_STATES)
    items.sort(key=lambda i: (order.index(i["state"]), -(i["value"] or 0), i["client"], i["symbol"]))
    values = {s: round(sum(i["value"] or 0 for i in items if i["state"] == s), 2) for s in FUND_STATES}
    counts = {s: sum(1 for i in items if i["state"] == s) for s in FUND_STATES}
    of = round(values["direct"] + values["regular"] + values["excepted"], 2)
    rows = []
    for i in items:
        e = i["exception"]
        note = (f"{e['reason']} ({e['document']}; {e['recorded_by']}, {e['recorded_on']})" if e
                else "No exception on file" if i["plan"] == "regular" else "")
        rows.append([i["client"], i["mandate"], i["symbol"], FUND_STATES[i["state"]],
                     book.say(i["value"]) if i["value"] is not None else NOT_ASSESSED, note])
    say = book.say
    chips = []
    if counts["excepted"]:
        chips.append(f"Regular with an exception on file: {say(values['excepted'])}, {counts['excepted']} holding(s)")
    if counts["regular"]:
        chips.append(f"Regular with none: {say(values['regular'])}, {counts['regular']} holding(s)")
    if counts["not_recorded"]:
        chips.append(f"Plan not recorded, left out: {counts['not_recorded']} holding(s)")
    if counts["not_valued"]:
        chips.append(f"No real price, left out: {counts['not_valued']} holding(s)")
    others = len(book.mandates) - len(advised)
    if others:
        chips.append(f"{others} mandate(s) on other tracks not counted")
    chips += ["Managed book only", "A product with no scheme code and no plan on file is not read as a fund"]
    cost = await _cost_position(book, funds)
    if cost["assessed"]:
        chips.append(f"Client-weighted expense ratio {cost['weighted_ter_pct']:g}% on {say(cost['value'])}, "
                     "against the lowest recorded on the firm's shelf in each category: see the data")
    missing = []
    if counts["not_recorded"]:
        missing.append("The plan of some schemes is not recorded")
    if counts["not_valued"]:
        missing.append("Some holdings have no real price")
    if not of:
        missing.insert(0, "No mutual fund holding with a recorded plan and a real price on an investment adviser mandate")
    if not cost["assessed"] and of:
        missing.append(f"Client-weighted expense ratio not assessed: {cost['reason']}")
    return _metric(
        numerator=_side("In direct plans", values["direct"], say(values["direct"])),
        denominator=_side("Mutual funds with a recorded plan", of, say(of)),
        count=f"{say(values['direct'])} of {say(of)} direct", columns=["Client", "Mandate", "Scheme", "Plan", "Value", "Exception"],
        rows=rows, chips=chips, missing=missing,
        data={"values": values, "counts": counts, "advised_mandates": len(advised), "holdings": items, "cost_position": cost},
        view="/studio/products")


# ── 5. Realised-gain budget usage ───────────────────────────────────────────

GAIN_STATES = {"over": "Over budget", "unassessed": "Not fully assessed", "within": "Within", "none": "No budget on file"}


async def gain_budget_usage(book: Book) -> dict:
    from app.aurea_core import gain_budget

    view = await gain_budget.for_firm(book.session, book.firm.id)
    taxpayers = [t for t in view["taxpayers"] if t["household_id"] and uuid.UUID(t["household_id"]) in book.households]
    say = book.say
    items = []
    for t in taxpayers:
        unworked = sum(t["not_assessed"].values())
        state = "none" if not t["budget"] else "over" if t["over"] else "unassessed" if unworked else "within"
        exemption = t["exemption"]
        items.append({"household_id": t["household_id"], "client": t["household"], "person_id": t["person_id"], "entity_id": t["entity_id"],
                      "taxpayer": t["taxpayer"], "state": state, "budget": t["budget"]["amount"] if t["budget"] else None,
                      "basis": t["budget"]["basis"] if t["budget"] else None, "used": t["used"], "pending": t["pending"], "left": t["left"],
                      "exemption_used": exemption["used"] if exemption else None, "exemption_limit": exemption["limit"] if exemption else None,
                      "not_assessed": unworked})
    order = list(GAIN_STATES)
    items.sort(key=lambda i: (order.index(i["state"]), i["left"] if i["left"] is not None else 0.0, i["taxpayer"]))
    rows = []
    for i in items:
        rows.append([
            i["taxpayer"], i["client"], GAIN_STATES[i["state"]] + (f", {i['not_assessed']} sale(s) not assessed" if i["not_assessed"] else ""),
            f"{say(i['budget'])} ({i['basis']})" if i["budget"] is not None else "None", say(i["used"]), say(i["pending"]),
            say(i["left"]) if i["left"] is not None else NOT_ASSESSED,
            f"{say(i['exemption_used'])} of {say(i['exemption_limit'])}" if i["exemption_used"] is not None else NOT_ASSESSED])
    counts = {s: sum(1 for i in items if i["state"] == s) for s in GAIN_STATES}
    of = len(items) - counts["none"]
    with_exemption = [i for i in items if i["exemption_used"] is not None]
    full = sum(1 for i in with_exemption if i["exemption_used"] >= i["exemption_limit"] - 0.005)
    unused = sum(1 for i in with_exemption if i["exemption_used"] <= 0)
    chips = [f"{GAIN_STATES[s]}: {n}" for s, n in counts.items() if n]
    if with_exemption:
        chips.append(f"Long-term equity exemption used in full: {full} of {len(with_exemption)} taxpayer(s); none used: {unused}")
    if view.get("tax_year"):
        chips.append(f"Tax Year {view['tax_year']}")
    chips += ["Each taxpayer alone: nothing netted", "Estimate"]
    missing = []
    if counts["none"]:
        missing.append(f"{counts['none']} taxpayer(s) have no gain budget on file")
    if counts["unassessed"]:
        missing.append("Some sales could not be worked out")
    if not of:
        missing.insert(0, "No taxpayer has a gain budget on file")
    return _metric(
        numerator=_side("Taxpayers within budget", counts["within"]), denominator=_side("Taxpayers with a budget", of),
        count=f"{counts['within']} of {of} within", columns=["Taxpayer", "Client", "State", "Budget", "Used", "Pending", "Left", "Exemption used"],
        rows=rows, chips=chips, missing=missing,
        data={**counts, "with_budget": of, "exemption_full": full, "exemption_none": unused, "taxpayers": items}, view="/studio/tax")


# ── 6. Exit-load leakage ────────────────────────────────────────────────────

async def exit_load_leakage(book: Book) -> dict:
    """The load charged on advised redemptions, as a person recorded it from each confirmation. A redemption with no
    charge recorded is listed and counted in neither side. A fund sold on an exchange is not a redemption."""
    from app.aurea_core import frictions, mf_orders, scheme_facts

    accounts = {a: m for a, m in (await book.session.execute(
        select(Account.id, Account.mandate_id).where(Account.firm_id == book.firm.id, Account.mandate_id.is_not(None)))).all()}
    mandates = {m.id: m.name for m in (await book.session.execute(
        select(Mandate).where(Mandate.firm_id == book.firm.id))).scalars().all()}
    sells = [o for o in (await book.session.execute(select(Order).where(Order.firm_id == book.firm.id).order_by(Order.created_at, Order.id))).scalars().all()
             if str(o.side) == "sell" and str(o.status) == OrderStatus.FILLED and not order_engine.is_break(o) and o.account_id in accounts
             and book.covers(book.home.get(accounts[o.account_id]))]
    instruments = {i.id: i for i in (await book.session.execute(select(Instrument).where(
        Instrument.id.in_([o.instrument_id for o in sells] or [uuid.uuid4()])))).scalars().all()}
    sells = [o for o in sells if _is_fund(instruments[o.instrument_id]) and not frictions.exchange_traded(instruments[o.instrument_id])]
    records = await mf_orders._latest(book.session, book.firm.id, [o.id for o in sells]) if sells else {}
    items = []
    for o in sells:
        record = records.get(o.id)
        value = (float(record.amount_inr) if record is not None and record.amount_inr is not None
                 else round(float(o.filled_quantity or 0) * float(o.avg_fill_price or 0), 2))
        charged = None if record is None or record.exit_load_charged is None else float(record.exit_load_charged)
        household_id = book.home.get(accounts[o.account_id])
        items.append({"order_id": str(o.id), "household_id": str(household_id) if household_id else None, "client": book.client(household_id),
                      "mandate": mandates.get(accounts[o.account_id]), "symbol": instruments[o.instrument_id].symbol, "value": value,
                      "charged": charged, "source": "proposal" if o.recommendation_id else "direct order",
                      "ordered_on": (record.order_on if record is not None else firm_time.today(book.firm, o.created_at)).isoformat()})
    items.sort(key=lambda i: (i["charged"] is None, -(i["charged"] or 0), i["client"], i["ordered_on"]))
    say = book.say
    rows = [[i["client"], i["mandate"] or "", i["symbol"], i["ordered_on"], say(i["value"]),
             say(i["charged"]) if i["charged"] is not None else "Not recorded", i["source"].capitalize()] for i in items]
    known = [i for i in items if i["charged"] is not None]
    charged, value = sum(i["charged"] for i in known), sum(i["value"] for i in known)
    loaded = sum(1 for i in known if i["charged"] > 0)

    # What is on file about the terms of the schemes held, beside what was charged.
    facts = await scheme_facts.standing(book.session, firm_id=book.firm.id)
    held = {h.instrument.id for h in await _holdings(book) if _is_fund(h.instrument)}
    terms = sum(1 for i in held if i in facts and facts[i].exit_load is not None)
    chips = [f"Exit load terms on file for {terms} of {len(held)} held scheme(s)"] if held else []
    data = {"redemptions": len(items), "recorded": len(known), "unrecorded": len(items) - len(known), "with_load": loaded,
            "charged": round(charged, 2), "held_schemes": len(held), "terms_recorded": terms, "items": items}
    columns = ["Client", "Mandate", "Scheme", "Ordered", "Redemption", "Load charged", "Raised by"]
    missing = []
    if len(items) > len(known):
        missing.append(f"{len(items) - len(known)} redemption(s) have no exit load recorded from the confirmation: left out of both sides")
    if value <= 0:
        missing.insert(0, "No mutual fund redemption is on the book" if not items else "No redemption has its exit load recorded")
        return _not_assessed(missing, columns=columns, rows=rows, chips=chips, data=data, view="/studio/licences")
    return _metric(
        numerator=_side("Exit load charged", charged, say(charged)), denominator=_side("Redemptions with the charge recorded", value, say(value)),
        count=f"{say(charged)} on {loaded} of {len(known)} redemption(s) recorded", columns=columns, rows=rows, chips=chips,
        missing=missing, data=data, view="/studio/licences")


# ── 7. Program-suitability files ────────────────────────────────────────────

FILE_STATES = {"refresh": "Refresh due", "none": "No file", "no_rejection": "Current, nothing deferred or declined", "current": "Current"}


async def program_files(book: Book) -> dict:
    from app.aurea_core import program_selection as ps

    view = await ps.for_firm(book.session, book.firm.id)
    items = []
    for h in view["households"]:
        household_id = uuid.UUID(h["household_id"])
        if household_id not in book.households:
            continue
        rejected: list[str] = []
        if h["version"]:
            file = await ps.current(book.session, household_id, firm_id=book.firm.id)
            rejected = [f"{o['program_label']}{' (' + o['product'] + ')' if o['product'] else ''} {o['status']}"
                        for o in file["options"] if o["status"] in ("deferred", "declined")]
        state = "none" if not h["version"] else "refresh" if h["refresh"] else "current" if rejected else "no_rejection"
        items.append({"household_id": h["household_id"], "client": h["household"], "state": state, "version": h["version"],
                      "decided_on": h["decided_on"], "rejected": rejected, "refresh": [c["said"] for c in h["refresh"]],
                      "adviser": book.adviser(household_id)})
    order = list(FILE_STATES)
    items.sort(key=lambda i: (order.index(i["state"]), i["client"]))
    rows = [[i["client"], FILE_STATES[i["state"]], f"v{i['version']}, {i['decided_on']}" if i["version"] else "",
             "; ".join(i["rejected"]), "; ".join(i["refresh"]), i["adviser"]] for i in items]
    counts = {s: sum(1 for i in items if i["state"] == s) for s in FILE_STATES}
    on_file = len(items) - counts["none"]
    chips = [f"{FILE_STATES[s]}: {n}" for s, n in counts.items() if n]
    chips.append("Current means no ticket-size gate crossed since it was recorded")
    missing = [] if on_file else ["No program-selection file is recorded for any of these households"]
    # With no file recorded at all there is nothing to measure, and no file does not mean no program was considered.
    return _metric(
        numerator=_side("Current file with a rejection", counts["current"]), denominator=_side("Households", len(items) if on_file else 0),
        count=f"{counts['current']} of {len(items)} current", columns=["Client", "State", "Version", "Deferred or declined", "Crossed", "Adviser"],
        rows=rows, chips=chips, missing=missing, data={**counts, "households": len(items), "on_file": on_file, "items": items},
        view="/studio/advice-file?tab=programs")


# ── 8. Research currency ────────────────────────────────────────────────────

REVIEW_STATES = {"past_due": "Past due", "never": "No decision on file", "no_date": "No next review date", "current": "In date",
                 "not_held": "Watch, not held"}


async def _watch(book: Book, held: dict) -> tuple[dict, dict]:
    """The research theses in force, and each product's watch items (B-446). One adviser's reading is of what their
    clients hold."""
    from app.aurea_core import research_file

    theses = await research_file.standing_theses(book.session, firm_id=book.firm.id)
    items: dict[uuid.UUID, list[dict]] = {}
    for item, rows in await research_file.items_on_file(book.session, firm_id=book.firm.id):
        if not book.scoped or item.instrument_id in held:
            items.setdefault(item.instrument_id, []).append(research_file.item_view(item, rows, book.today))
    return theses, items


async def research_currency(book: Book) -> dict:
    from app.aurea_core import scheme_facts, shelf

    decided = await shelf.decisions(book.session, book.firm.id)
    history: dict[uuid.UUID, list[ProductDecision]] = {}
    for d in (await book.session.execute(select(ProductDecision).where(ProductDecision.firm_id == book.firm.id)
                                         .order_by(ProductDecision.reviewed_on, ProductDecision.created_at))).scalars().all():
        history.setdefault(d.instrument_id, []).append(d)
    facts = await scheme_facts.standing(book.session, firm_id=book.firm.id)
    holdings = await _holdings(book)
    held: dict[uuid.UUID, set] = {}
    for h in holdings:
        held.setdefault(h.instrument.id, set()).add(h.mandate.id)
    instruments = {h.instrument.id: h.instrument for h in holdings}
    theses, triggers = await _watch(book, held)
    # A watch item nobody holds is still research's to see; one adviser's reading is of what their clients hold.
    waiting = {i for i, rows in triggers.items() if any(t["state"] == "open" for t in rows)}
    unheld = [] if book.scoped else sorted(({i for i, d in decided.items() if d.status == "watch"} | waiting) - set(held), key=str)
    if unheld:
        instruments.update({i.id: i for i in (await book.session.execute(
            select(Instrument).where(Instrument.id.in_(unheld)))).scalars().all()})
    items = []
    for instrument_id, inst in instruments.items():
        row = decided.get(instrument_id)
        if instrument_id not in held:
            state = "not_held"
        else:
            # Each review date on file: the shelf's next review and the research thesis's. Any one past is past due.
            thesis = theses.get(instrument_id)
            dates = [d for d in (row.next_review_on if row else None, thesis.review_due if thesis else None) if d is not None]
            if any(d < book.today for d in dates):
                state = "past_due"
            elif row is None:
                state = "never"
            else:
                state = "current" if row.next_review_on is not None else "no_date"
        watch_since = None
        if row is not None and row.status == "watch":
            # The first decision of the unbroken run of "watch" that ends in the one in force.
            for d in reversed(history[instrument_id]):
                if d.status != "watch":
                    break
                watch_since = d.reviewed_on
        sources = facts[instrument_id].sources.values() if instrument_id in facts else []
        latest = max((s.as_of for s in sources), default=None)
        thesis = theses.get(instrument_id)
        past = [d for d in (row.next_review_on if row else None, thesis.review_due if thesis else None) if d and d < book.today]
        waiting_here = [t for t in triggers.get(instrument_id, []) if t["state"] == "open"]
        items.append({"symbol": inst.symbol, "name": inst.name, "state": state, "status": row.status if row else "not_reviewed",
                      "next_review_on": row.next_review_on.isoformat() if row and row.next_review_on else None,
                      "days_past": (book.today - min(past)).days if state == "past_due" else None,
                      "thesis_version": thesis.version if thesis else None,
                      "thesis_review_due": thesis.review_due.isoformat() if thesis else None,
                      "triggers_open": len(waiting_here), "triggers_past_clock": sum(1 for t in waiting_here if t["past_clock"]),
                      "trigger_oldest_days": max((t["age_days"] for t in waiting_here), default=None),
                      "watch_since": watch_since.isoformat() if watch_since else None,
                      "watch_days": (book.today - watch_since).days if watch_since else None,
                      "mandates": len(held.get(instrument_id, ())), "scheme": _is_fund(inst),
                      "facts_as_of": latest.isoformat() if latest else None})
    order = list(REVIEW_STATES)
    items.sort(key=lambda i: (order.index(i["state"]), -(i["days_past"] or 0), -(i["watch_days"] or 0), i["symbol"]))
    rows = []
    for i in items:
        state = REVIEW_STATES[i["state"]] + (f", {i['days_past']} d" if i["days_past"] else "")
        rows.append([i["symbol"], state, i["status"].replace("_", " "), i["next_review_on"] or "",
                     f"{i['watch_days']} d, since {i['watch_since']}" if i["watch_since"] else "", str(i["mandates"]),
                     (i["facts_as_of"] or "None on file") if i["scheme"] else "",
                     (f"v{i['thesis_version']}, review due {i['thesis_review_due']}" if i["thesis_version"] else "None on file")
                     if i["scheme"] else "",
                     f"{i['triggers_open']} open, {i['triggers_past_clock']} past clock, oldest {i['trigger_oldest_days']} d"
                     if i["triggers_open"] else ""])
    counts = {s: sum(1 for i in items if i["state"] == s) for s in REVIEW_STATES}
    of = len(items) - counts["not_held"]
    dated = counts["current"] + counts["past_due"]
    watched = [i for i in items if i["watch_since"]]
    chips = [f"{REVIEW_STATES[s]}: {n}" for s, n in counts.items() if n]
    if watched:
        chips.append(f"On watch: {len(watched)}, oldest {max(i['watch_days'] for i in watched)} d")
    schemes = [i for i in items if i["scheme"] and i["state"] != "not_held"]
    if schemes:
        chips.append(f"Scheme facts on file for {sum(1 for i in schemes if i['facts_as_of'])} of {len(schemes)} held scheme(s)")
    every = [t for rows_ in triggers.values() for t in rows_]
    open_ = [t for t in every if t["state"] == "open"]
    decided_ = [t for t in every if t["within_clock"] is not None]
    clock = {"raised": len(every), "open": len(open_), "past_clock": sum(1 for t in open_ if t["past_clock"]),
             "oldest_open_days": max((t["age_days"] for t in open_), default=None), "decided": len(decided_),
             "within_clock": sum(1 for t in decided_ if t["within_clock"])}
    filed = sum(1 for i in schemes if i["thesis_version"])
    if schemes:
        chips.append(f"Research file on file for {filed} of {len(schemes)} held scheme(s)")
    if every:
        oldest = f", oldest {clock['oldest_open_days']} d" if open_ else ""
        chips.append(f"Watch triggers open: {clock['open']}, past their clock: {clock['past_clock']}{oldest}")
        if decided_:
            chips.append(f"Decided within their clock: {clock['within_clock']} of {clock['decided']}")
    chips.append("Held in the managed book")
    missing = ["Manager review dates (B-447)", "A review date for scheme facts: none is set, so none reads past due"]
    if schemes and filed < len(schemes):
        missing.insert(0, f"{len(schemes) - filed} held scheme(s) have no research file, so no trigger is watched for them")
    if not every:
        missing.insert(0, "No watch trigger has been raised: none on a clock to measure")
    if not dated:
        missing.insert(0, "No held product has a next review date on file")
    return _metric(
        numerator=_side("Held products in date", counts["current"]), denominator=_side("Held products", of if dated else 0),
        count=f"{counts['current']} of {of} in date; {counts['past_due']} past due",
        columns=["Product", "Review", "Shelf", "Next review", "On watch", "Mandates", "Latest scheme document", "Research file",
                 "Triggers waiting"],
        rows=rows, chips=chips, missing=missing,
        data={**counts, "held": of, "watch": len(watched), "triggers": clock, "items": items},
        view="/studio/products")


# ── 9 to 13. The shelf: what is held, by tier, on what footing (B-550, L200-6 R45 to R49) ─────────────────

WRAPPER_CATEGORIES = ("sif", "aif_3")
TIER_ROWS = (1, 2, 3, 4, None)
NOT_TIERED_LABEL = "Not tiered"
PROGRAM_OF = {"sif": "sif", "pms": "pms", "aif_1": "aif_1_2", "aif_2": "aif_1_2", "aif_3": "aif_3"}
SHELF_VIEW = "/studio/products"
PROGRAM_VIEW = "/studio/advice-file?tab=programs"


@dataclass
class Shelf:
    decided: dict       # instrument -> the shelf decision in force
    tiers: dict         # instrument -> product_tiers.current_tier (only products with a decision)
    held: list          # the managed book's positions


async def _shelf(book: Book) -> Shelf:
    """What the research team has decided and tiered, beside what the book holds. Read once per reading."""
    if "shelf" not in book.cache:
        from app.aurea_core import product_tiers, shelf

        book.cache["shelf"] = Shelf(await shelf.decisions(book.session, book.firm.id),
                                    await product_tiers.tiers_for_firm(book.session, book.firm.id), await _holdings(book))
    return book.cache["shelf"]


def _tier_of(sh: Shelf, instrument_id: uuid.UUID) -> int | None:
    """A product's tier as research recorded it. A product with no tier on file is None, never a default."""
    row = sh.tiers.get(instrument_id)
    return row["tier"] if row else None


def _tier_label(tier: int | None) -> str:
    return f"Tier {tier}" if tier else NOT_TIERED_LABEL


async def wrapper_coverage(book: Book) -> dict:
    """Households holding a product the research team put in a wrapper the comparison lays out (a SIF or a Category III AIF), and
    whether a comparison is kept for them (`wrapper_comparison`, B-534). Whether it was made before the product was bought is not
    read; nothing says a client's own hedge exists, so that wrapper is not counted."""
    from app.models.wrapper_comparison import WrapperComparison

    sh = await _shelf(book)
    holders: dict[uuid.UUID, set[str]] = {}
    for h in sh.held:
        row = sh.decided.get(h.instrument.id)
        household_id = book.home.get(h.mandate.id)
        if row is not None and row.category in WRAPPER_CATEGORIES and household_id in book.households:
            holders.setdefault(household_id, set()).add(h.instrument.symbol)
    kept: dict[uuid.UUID, WrapperComparison] = {}
    if holders:
        for r in (await book.session.execute(select(WrapperComparison).where(
                WrapperComparison.firm_id == book.firm.id, WrapperComparison.household_id.in_(list(holders)))
                .order_by(WrapperComparison.version))).scalars().all():
            kept[r.household_id] = r            # the latest version stands
    items = [{"household_id": str(hid), "client": book.client(hid), "products": sorted(syms), "state": "kept" if hid in kept else "none",
              "version": kept[hid].version if hid in kept else None, "recorded_on": kept[hid].recorded_on.isoformat() if hid in kept else None,
              "adviser": book.adviser(hid)} for hid, syms in holders.items()]
    items.sort(key=lambda i: (i["state"] == "kept", i["client"]))
    rows = [[i["client"], ", ".join(i["products"]), f"Kept, v{i['version']}, {i['recorded_on']}" if i["version"] else "None kept", i["adviser"]]
            for i in items]
    have = sum(1 for i in items if i["state"] == "kept")
    chips = [f"Kept: {have}", f"None kept: {len(items) - have}",
             "A comparison counts whenever it was recorded; its age and its stated return are not judged",
             "An advisory hedge in a client's own account is not counted: nothing here says a holding is hedged"]
    missing = [] if items else ["No household holds a product the research team placed in a SIF or Category III AIF category on the shelf"]
    return _metric(
        numerator=_side("Households with a comparison kept", have), denominator=_side("Households holding a SIF or Category III AIF", len(items)),
        count=f"{have} of {len(items)} with a comparison kept", columns=["Client", "Held", "Comparison", "Adviser"], rows=rows, chips=chips,
        missing=missing, data={"kept": have, "holders": len(items), "items": items}, view=PROGRAM_VIEW)


async def tier_exposure(book: Book) -> dict:
    """The managed book by the research team's product tier, on real prices. A product with no tier on file is its own row and is
    never given one; a tier 3 or 4 still awaiting compliance's sign-off is counted and said."""
    sh = await _shelf(book)
    buckets: dict[int | None, dict] = {t: {"value": 0.0, "products": set(), "households": set(), "awaiting": set()} for t in TIER_ROWS}
    unpriced = set()
    for h in sh.held:
        if not h.real:
            unpriced.add(h.instrument.id)
            continue
        b = buckets[_tier_of(sh, h.instrument.id)]
        b["value"] += h.value
        b["products"].add(h.instrument.symbol)
        household_id = book.home.get(h.mandate.id)
        if household_id is not None:
            b["households"].add(household_id)
        info = sh.tiers.get(h.instrument.id)
        if info and info["needs_signoff"] and not info["signed"]:
            b["awaiting"].add(h.instrument.symbol)
    total = sum(b["value"] for b in buckets.values())
    tiered = sum(b["value"] for t, b in buckets.items() if t is not None)
    items = [{"tier": t, "label": _tier_label(t), "value": round(b["value"], 2), "share_pct": round(100 * b["value"] / total, 1) if total else None,
              "products": sorted(b["products"]), "households": len(b["households"]), "awaiting_signoff": sorted(b["awaiting"])}
             for t, b in buckets.items()]
    rows = [[i["label"], book.say(i["value"]), f"{i['share_pct']:g}%" if i["share_pct"] is not None else "", str(len(i["products"])),
             str(i["households"]), ", ".join(i["awaiting_signoff"])] for i in items]
    awaiting = sorted({s for i in items for s in i["awaiting_signoff"]})
    chips = [f"{i['label']}: {book.say(i['value'])}" for i in items if i["products"]]
    if awaiting:
        chips.append(f"Tier 3 or 4 awaiting compliance's sign-off: {len(awaiting)}")
    if unpriced:
        chips.append(f"Left out, no real price: {len(unpriced)} product(s)")
    chips.append("Held in the managed book")
    missing = ["Tier 4 against a liquidity budget: the AIF budget is shown and blocks nothing, and is not read here"]
    if not total:
        missing.insert(0, "No managed holding is valued on a real price")
    return _metric(
        numerator=_side("Value in a tiered product", tiered, book.say(tiered)), denominator=_side("Managed value at a real price", total, book.say(total)),
        count=f"{book.say(tiered)} of {book.say(total)} in a tiered product", columns=["Tier", "Value", "Share", "Products", "Households", "Awaiting sign-off"],
        rows=rows, chips=chips, missing=missing, data={"tiered": round(tiered, 2), "total": round(total, 2), "unpriced": len(unpriced), "items": items},
        view=SHELF_VIEW)


async def legacy_workdown(book: Book) -> dict:
    """Positions in a product that is closed, barred for the mandate that holds it, or past its shelf review date: what the shelf already
    says about what is held. No record says a decision to exit was taken or carried out, so how far the book has been worked down is not
    measured: this is the book as it stands today."""
    from app.aurea_core import shelf

    sh = await _shelf(book)
    barred = {m.id: await shelf.barred(book.session, book.firm, m) for m in book.mandates}
    items = []
    total = 0.0
    for h in sh.held:
        if h.real:
            total += h.value
        row = sh.decided.get(h.instrument.id)
        why = []
        if row is not None and row.status == "closed":
            why.append("closed to new money")
        elif h.instrument.id in barred[h.mandate.id]:
            why.append(f"barred: {barred[h.mandate.id][h.instrument.id]}")
        if row is not None and row.next_review_on is not None and row.next_review_on < book.today:
            why.append(f"review {(book.today - row.next_review_on).days} d past due")
        if why:
            household_id = book.home.get(h.mandate.id)
            items.append({"client": book.client(household_id), "mandate": h.mandate.name, "symbol": h.instrument.symbol,
                          "value": round(h.value, 2) if h.real else None, "real": h.real, "why": why, "adviser": book.adviser(household_id)})
    items.sort(key=lambda i: (-(i["value"] or 0), i["client"], i["symbol"]))
    legacy = sum(i["value"] or 0 for i in items)
    rows = [[i["client"], i["mandate"], i["symbol"], book.say(i["value"]) if i["real"] else "No real price", "; ".join(i["why"])] for i in items]
    chips = [f"Positions: {len(items)}"]
    unpriced = sum(1 for i in items if not i["real"])
    if unpriced:
        chips.append(f"No real price, not in the value: {unpriced}")
    chips.append("Held in the managed book")
    missing = ["No record says a decision to exit was taken or carried out, so progress over time is not measured",
               "Insurance and ULIP policies a client holds are recorded as held and are not in this count"]
    if not total:
        missing.insert(0, "No managed holding is valued on a real price")
    return _metric(
        numerator=_side("Value in closed, barred or past-review products", legacy, book.say(legacy)),
        denominator=_side("Managed value at a real price", total, book.say(total)),
        count=f"{len(items)} position(s), {book.say(legacy)} of {book.say(total)}", columns=["Client", "Mandate", "Product", "Value", "Why"],
        rows=rows, chips=chips, missing=missing, data={"positions": len(items), "legacy": round(legacy, 2), "total": round(total, 2), "items": items},
        view=SHELF_VIEW)


async def eligibility_logged(book: Book) -> dict:
    """For each household holding a ticket-size product (a SIF, PMS or AIF, on the shelf's own category), whether the program-selection
    file in force carries that program's gate as it was read when the file was recorded (`program_selection`). What is counted is what
    is recorded: no gate is read again and none is worked out here."""
    from app.aurea_core import program_selection as ps

    sh = await _shelf(book)
    pairs: dict[tuple[uuid.UUID, str], set[str]] = {}
    for h in sh.held:
        row = sh.decided.get(h.instrument.id)
        household_id = book.home.get(h.mandate.id)
        if row is not None and row.category in PROGRAM_OF and household_id in book.households:
            pairs.setdefault((household_id, PROGRAM_OF[row.category]), set()).add(h.instrument.symbol)
    files = {hid: await ps.current(book.session, hid, firm_id=book.firm.id) for hid in {hid for hid, _ in pairs}}
    items = []
    for (hid, program), symbols in pairs.items():
        file = files[hid]
        gate = ((file or {}).get("gates") or {}).get(program)
        items.append({"household_id": str(hid), "client": book.client(hid), "program": program, "label": ps.PROGRAMS[program]["label"],
                      "products": sorted(symbols), "state": "logged" if gate else "no_file" if file is None else "no_gate",
                      "gate": gate.get("state") if gate else None, "gate_text": (gate.get("state_text") or gate.get("state")) if gate else None,
                      "version": file["version"] if file else None, "decided_on": file["decided_on"] if file else None,
                      "adviser": book.adviser(hid)})
    items.sort(key=lambda i: (i["state"] == "logged", i["client"], i["label"]))
    shown = {"logged": "Gate on file", "no_file": "No selection file", "no_gate": "File carries no gate"}
    rows = [[i["client"], i["label"], ", ".join(i["products"]),
             f"{shown[i['state']]}: {i['gate_text']}, v{i['version']} {i['decided_on']}" if i["state"] == "logged" else shown[i["state"]], i["adviser"]]
            for i in items]
    done = sum(1 for i in items if i["state"] == "logged")
    below = sum(1 for i in items if i["gate"] == "below")
    chips = [f"Gate on file: {done}", f"Nothing on file: {len(items) - done}"]
    if below:
        chips.append(f"Held while the recorded gate read below the minimum: {below}")
    chips.append("The gate as recorded with the file, not read again")
    missing = ["A check is not tied to a recommendation: the file in force today is read, whenever the product was bought",
               "No selection file does not mean no check was made"]
    if not items:
        missing.insert(0, "No household holds a product the research team placed in a SIF, PMS or AIF category")
    return _metric(
        numerator=_side("Household and program with a gate on file", done), denominator=_side("Household and program held", len(items)),
        count=f"{done} of {len(items)} with a gate on file", columns=["Client", "Program", "Held", "Gate", "Adviser"], rows=rows, chips=chips,
        missing=missing, data={"logged": done, "held": len(items), "below": below, "items": items}, view=PROGRAM_VIEW)


REVIEW_TIER_STATES = {"past_due": "Past due", "no_date": "No next review date", "in_date": "In date", "never": "No decision on file"}


async def review_by_tier(book: Book) -> dict:
    """Held products against the next review date research set, by tier: how many are in date, and how long ago each tier's products were
    last reviewed (the decision in force). A product with no tier is its own row. No cadence is set per tier here, so none is assumed."""
    sh = await _shelf(book)
    products: dict[uuid.UUID, Instrument] = {h.instrument.id: h.instrument for h in sh.held}
    items = []
    for instrument_id, inst in products.items():
        row = sh.decided.get(instrument_id)
        if row is None:
            state, since = "never", None
        else:
            since = (book.today - row.reviewed_on).days
            state = "no_date" if row.next_review_on is None else "past_due" if row.next_review_on < book.today else "in_date"
        tier = _tier_of(sh, instrument_id)
        items.append({"symbol": inst.symbol, "tier": tier, "label": _tier_label(tier), "state": state, "days_since_review": since,
                      "next_review_on": row.next_review_on.isoformat() if row and row.next_review_on else None})
    items.sort(key=lambda i: (i["tier"] is None, -(i["tier"] or 0), i["state"] != "past_due", -(i["days_since_review"] or 0), i["symbol"]))
    rows = []
    for t in TIER_ROWS:
        mine = [i for i in items if i["tier"] == t]
        ages = [i["days_since_review"] for i in mine if i["days_since_review"] is not None]
        rows.append([_tier_label(t), str(len(mine))] + [str(sum(1 for i in mine if i["state"] == s)) for s in REVIEW_TIER_STATES]
                    + [f"{max(ages)} d" if ages else "", f"{median(ages):g} d" if ages else ""])
    counts = {s: sum(1 for i in items if i["state"] == s) for s in REVIEW_TIER_STATES}
    dated = counts["in_date"] + counts["past_due"]
    senior = [i["symbol"] for i in items if i["tier"] in (3, 4) and i["state"] == "past_due"]
    chips = [f"{REVIEW_TIER_STATES[s]}: {n}" for s, n in counts.items() if n]
    if senior:
        chips.append(f"Tier 3 or 4 past due: {', '.join(sorted(senior))}")
    chips.append("Held in the managed book")
    missing = ["No review cadence is set per tier, so how long since a review is shown and judged against nothing"]
    if not dated:
        missing.insert(0, "No held product has a next review date on file")
    return _metric(
        numerator=_side("Held products in date", counts["in_date"]), denominator=_side("Held products with a next review date", dated),
        count=f"{counts['in_date']} of {dated} in date; {counts['past_due']} past due",
        columns=["Tier", "Held", *REVIEW_TIER_STATES.values(), "Longest since review", "Median since review"], rows=rows, chips=chips,
        missing=missing, data={**counts, "held": len(items), "items": items}, view=SHELF_VIEW)


# ── The catalogue ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Spec:
    key: str
    label: str
    definition: str
    readers: frozenset
    build: Callable[[Book], Awaitable[dict]]


# The document's catalogue, in its order.
METRICS: tuple[Spec, ...] = (
    Spec("model_coverage", "Model coverage", "Share of advised assets inside versioned, committee-approved models", READERS, model_coverage),
    Spec("consent_execution", "Consent-to-execution rate",
         "Model-change instructions needing consent, executed within their campaign window; with no campaign, every proposal "
         "needing consent", CLIENT_FILES, consent_execution),
    Spec("drift_compliance", "Drift compliance", "Mandates inside their bands; those outside with their age and the reason on file",
         CLIENT_FILES, drift_compliance),
    Spec("direct_plan_share", "Direct-plan share", "Mutual fund value in direct plans on investment adviser mandates", READERS,
         direct_plan_share),
    Spec("gain_budget", "Realised-gain budget usage", "Gains taken against each taxpayer's budget, and the exemption used",
         CLIENT_FILES, gain_budget_usage),
    Spec("exit_load", "Exit-load leakage", "Exit loads paid on advised transactions", CLIENT_FILES, exit_load_leakage),
    Spec("program_files", "Program-suitability files", "Households with a current program-selection file that records what was rejected",
         CLIENT_FILES, program_files),
    Spec("research_currency", "Research currency",
         "Held products within their review dates; watch items by age, and watch triggers against their clocks", READERS,
         research_currency),
    Spec("wrapper_coverage", "Wrapper-comparison coverage",
         "Households holding a SIF or Category III AIF that have a wrapper comparison kept", CLIENT_FILES, wrapper_coverage),
    Spec("tier_exposure", "Tier exposure", "The managed book by the research team's product tier; a product with no tier is its own row", READERS,
         tier_exposure),
    Spec("legacy_workdown", "Legacy-product workdown", "Positions in products that are closed, barred for the mandate or past their review date",
         READERS, legacy_workdown),
    Spec("eligibility_logged", "Eligibility checks logged",
         "Households holding a SIF, PMS or AIF whose program-selection file carries that program's gate as recorded", CLIENT_FILES,
         eligibility_logged),
    Spec("review_by_tier", "Review currency by tier", "Held products in date against their next review, and the time since each tier was last reviewed",
         READERS, review_by_tier),
)


async def view(session: AsyncSession, firm: Firm, *, role: UserRole | str, user_id: uuid.UUID | None) -> dict:
    """The catalogue as this person may read it. Reads only."""
    if role is None or str(role) not in READERS:
        raise ScoreboardError(REFUSED_READ)
    role = UserRole(str(role))
    if not applies(firm):
        return {"applies": False, "metrics": [], "message": NOT_INDIA}
    from app.core.tools import OPEN_VIEWS

    # A measure links to a page only for someone whose menu has it.
    pages = {route: roles for route, _, roles in OPEN_VIEWS.values()}
    book = await _book(session, firm, role=role, user_id=user_id)
    metrics, left_out = [], []
    for spec in METRICS:
        if role not in spec.readers:
            left_out.append(spec.label)
            continue
        metric = {"key": spec.key, "label": spec.label, "definition": spec.definition, **await spec.build(book)}
        if metric["view"] and role != _AD and role not in pages.get(metric["view"].split("?")[0], set()):
            metric["view"] = None
        metrics.append(metric)
    return {"applies": True, "as_of": book.today.isoformat(), "scope": "yours" if book.scoped else "firm",
            "households": len(book.households), "metrics": metrics, "assessed": sum(1 for m in metrics if m["assessed"]),
            "left_out": left_out, "can_record": role in RECORDERS,
            "note": "Worked out from what is on file. A measure with nothing to count is not assessed; this does not say the firm "
                    "meets any rule."}


def said(result: dict) -> str:
    """The catalogue in a few lines for the conversation: each count, and what is missing where there is none."""
    scope = f"your {result['households']} household(s)" if result["scope"] == "yours" else f"{result['households']} household(s)"
    parts = [f"Construction scoreboard, {scope}, as of {result['as_of']}."]
    for m in result["metrics"]:
        if m["assessed"]:
            rate = f" ({m['rate_pct']:g}%)" if m["rate_pct"] is not None else ""
            parts.append(f"{m['label']}: {m['count']}{rate}.")
        else:
            parts.append(f"{m['label']}: not assessed. Missing: {'; '.join(m['missing'])}.")
    if result["left_out"]:
        parts.append(f"Not read by your role: {', '.join(result['left_out'])}.")
    return " ".join(parts)


# ── The worker's observations ───────────────────────────────────────────────

async def observe(session: AsyncSession, firm: Firm) -> dict:
    """What the worker records each day: which mandates are outside a band today. A sighting is opened the first day,
    moved on while it stays outside, and closed the day it is seen back inside or the mandate stops being managed. A
    mandate that cannot be measured today is left as it was. Writes observations only."""
    if not applies(firm):
        return {"applies": False, "opened": 0, "seen": 0, "closed": 0}
    from app.aurea_core import ips

    today = firm_time.today(firm)
    homes = set((await session.execute(select(Household.id).where(
        Household.firm_id == firm.id, Household.left_on.is_(None)))).scalars().all())
    measured: dict[uuid.UUID, tuple[str, set[str]]] = {}
    unpriced = await _unpriced(session, firm.id)
    for r in (await ips.for_firm(session, firm.id))["mandates"]:
        if r["household_id"] and uuid.UUID(r["household_id"]) not in homes:
            continue
        state, found, _ = _band_state(r, unpriced)
        measured[uuid.UUID(r["mandate_id"])] = (state, {f["term"] for f in found})
    open_ = await _open_observations(session, firm.id)
    opened = seen = closed = 0
    for (mandate_id, term), row in open_.items():
        now = measured.get(mandate_id)
        if now is not None and now[0] == "not_assessed":
            continue
        if now is not None and term in now[1]:
            row.last_seen = today
            seen += 1
        else:
            row.closed_on = today
            closed += 1
    for mandate_id, (_, terms) in measured.items():
        for term in sorted(terms):
            if (mandate_id, term) not in open_:
                session.add(BandObservation(firm_id=firm.id, mandate_id=mandate_id, term=term[:80], first_seen=today, last_seen=today))
                opened += 1
    await session.flush()
    return {"applies": True, "opened": opened, "seen": seen, "closed": closed}


# ── Why a regular-plan holding is kept ──────────────────────────────────────

async def prepare_exception(session: AsyncSession, firm_id: uuid.UUID, *, role: str | None, user_id: uuid.UUID | None,
                            mandate_id: Any, symbol: Any, reason: Any, document: Any) -> dict:
    """Everything recording would refuse, refused without writing, and what would be recorded."""
    from app.aurea_core import pre_advice

    if role is None or str(role) not in RECORDERS:
        raise ScoreboardError(REFUSED_RECORD)
    firm = await session.get(Firm, firm_id)
    if not applies(firm):
        raise ScoreboardError(NOT_INDIA)
    try:
        key = uuid.UUID(str(mandate_id))
    except (TypeError, ValueError):
        raise ScoreboardError("mandate_id must be an id from read_construction_scoreboard.")
    mandate = await session.get(Mandate, key)
    if mandate is None or mandate.firm_id != firm.id or not mandate.is_active:
        raise ScoreboardError("That mandate is not an active mandate of this firm.")
    household_id = (await _mandate_households(session, firm.id, [mandate])).get(mandate.id)
    household = await session.get(Household, household_id) if household_id else None
    if household is None or household.firm_id != firm.id or household.left_on is not None:
        raise ScoreboardError("That mandate belongs to no household still with the firm.")
    if str(role) == _A and (await advisers.of_households(session, firm.id)).get(household.id) != user_id:
        raise ScoreboardError(f"{household.name} is not one of your households. Their adviser records it.")
    track = licences.track_for(firm, mandate)
    if track is None or track.key != RIA:
        raise ScoreboardError("An exception is recorded for a holding on an investment adviser mandate, where direct plans are the measure.")
    wanted = " ".join(str(symbol or "").split()).upper()
    rows = (await session.execute(
        select(Instrument, Holding.market_value).join(Holding, Holding.instrument_id == Instrument.id)
        .join(Account, Account.id == Holding.account_id)
        .where(Instrument.firm_id == firm.id, Account.mandate_id == mandate.id, Holding.quantity > 0))).all()
    mine = [(i, float(v or 0)) for i, v in rows if i.symbol.upper() == wanted]
    if not mine:
        raise ScoreboardError(f"{mandate.name} holds nothing with the symbol {wanted or '(none given)'}.")
    instrument = mine[0][0]
    plan = (instrument.values_tags or {}).get("fund_plan")
    if plan != "regular":
        raise ScoreboardError(f"{instrument.symbol} is " + (f"the {plan} plan" if plan else "not recorded as a regular plan")
                              + ": an exception is for keeping a regular plan.")
    why = " ".join(str(reason or "").split())
    if not 5 <= len(why) <= 1000:
        raise ScoreboardError("Say why the regular plan is kept, in the adviser's words, in 5 to 1000 characters.")
    shown = " ".join(str(document or "").split())
    if not 5 <= len(shown) <= 300:
        raise ScoreboardError("Name the document that shows it (a signed note, mail or file note), in 5 to 300 characters.")
    held = await pre_advice.household_refusal(session, firm, household.id)
    if held:
        raise ScoreboardError(held)
    prior = (await _exceptions(session, firm.id)).get((mandate.id, instrument.id))
    if prior is not None and (prior.reason, prior.document) == (why, shown):
        raise ScoreboardError("That reason and document are already on file for this holding.")
    return {"firm": firm, "household": household, "mandate": mandate, "instrument": instrument, "value": sum(v for _, v in mine),
            "reason": why, "document": shown, "prior": prior, "today": firm_time.today(firm)}


async def record_exception(session: AsyncSession, firm_id: uuid.UUID, *, by: str, role: str | None, user_id: uuid.UUID | None,
                           mandate_id: Any, symbol: Any, reason: Any, document: Any) -> dict:
    """Add the record. Edits nothing, places nothing and sends nothing."""
    p = await prepare_exception(session, firm_id, role=role, user_id=user_id, mandate_id=mandate_id, symbol=symbol, reason=reason,
                                document=document)
    session.add(PlanException(firm_id=firm_id, mandate_id=p["mandate"].id, instrument_id=p["instrument"].id, reason=p["reason"],
                              document=p["document"], recorded_on=p["today"], recorded_by=by[:200], recorded_by_role=str(role),
                              seq=(p["prior"].seq + 1) if p["prior"] else 1))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="plan_exception_recorded", actor=by, content={
        "household_id": str(p["household"].id), "mandate_id": str(p["mandate"].id), "symbol": p["instrument"].symbol,
        "reason": p["reason"], "document": p["document"]})
    return {"household_id": str(p["household"].id), "client": p["household"].name, "mandate": p["mandate"].name,
            "symbol": p["instrument"].symbol, "reason": p["reason"], "document": p["document"]}
