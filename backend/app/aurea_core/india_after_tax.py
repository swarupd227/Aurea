"""What is left after tax: deposits against debt, arbitrage and equity savings funds, and growth plans against income plans
(B-396, L200-2 India section 3.2; B-438, L200-3 India sections 2, 3 and 6). Figures laid out, never a recommendation.

**The rates are stated, never invented.** An adviser, a paraplanner or the portfolio team records a yearly return before
tax from a document: a bank's rate sheet for a deposit, a scheme's factsheet, or the firm's own investment note. It is
added and never edited; the statement with the latest date stands for its vehicle. A vehicle with none on file is not
assessed, and no market figure or assumption set stands in for it. A stated rate is a number to compare tax on, not a
forecast, and a fund's return is not promised.

**The tax is each taxpayer's own.** A person or an HUF with a slab rate on file; without one they are not assessed. The
surcharge is read from the income on file, and with no income on file it is left off and said so. An amount and a holding
period are the question's, and the ones assumed when none is given are named. The rules are `law_figures` rows, assumed
and unreviewed:

  deposit      the interest is taxed at slab in the year it accrues.
  debt fund    bought now, the gain is taxed at slab when sold, however long it was held.
  arbitrage    taxed as equity: the short-term rate up to twelve months, the long-term rate beyond, shown without the yearly
  and equity   exemption and, beside it, with the whole of it unused in the year of sale.
  equity       as the tax class recorded on the scheme the return names (`scheme_facts`): equity-oriented as equity, specified
  savings      as a debt fund. With no tax class recorded, or any other class, it is not assessed: no category or name says it.
  IDCW         every distribution is income at slab. For the comparison the whole return is taken to be paid out each year
               and put back after tax, against the growth plan of the same scheme at the same stated return.

**After inflation** is (1 + the yearly return after tax) / (1 + inflation) - 1, on the planning assumptions' consumer price
inflation, named with whose it is: the firm's record, or its market's sourced suggestion. A platform default is not used.
Beside it stands the debt class's volatility only where the firm recorded one. A household's mutual fund holdings in an
IDCW option are listed from the option recorded on the scheme; no option recorded is never read as growth. A switch between
schemes is a sale and a purchase for tax (`in_switch_rule`, `fund_switches`).

Nothing here ranks, picks or recommends, and a client reads none of it.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import assumptions, consolidation, counsel_review, firm_time, law_figures, markets, scheme_facts
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.held_away import HeldAwayHolding
from app.models.india_tax_planning import StatedReturn
from app.models.portfolio import Holding, Instrument
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM})
VEHICLES = {"deposit": "Deposit", "debt_fund": "Debt fund", "arbitrage_fund": "Arbitrage fund", "equity_savings": "Equity savings fund",
            "equity_fund": "Equity fund"}
FUNDS = ("debt_fund", "arbitrage_fund", "equity_savings", "equity_fund")
# How each vehicle's return is taxed. An equity savings fund has no entry: its scheme's recorded tax class says, by BY_TAX_CLASS.
TREATMENT = {"deposit": "interest", "debt_fund": "slab_on_sale", "arbitrage_fund": "equity", "equity_fund": "equity"}
SCHEME_READ = ("equity_savings",)
BY_TAX_CLASS = {"equity_fund": "equity", "specified_fund": "slab_on_sale"}
FIGURES = ("in_deposit_interest_rule", "in_specified_fund_rule", "in_arbitrage_equity_rule", "in_idcw_rule", "in_switch_rule",
           "in_cg_equity_st_rate", "in_cg_equity_lt_rate", "in_cg_equity_lt_exemption", "in_cg_equity_months", "in_surcharge_special_cap",
           "in_cess")
DEFAULT_AMOUNT, DEFAULT_MONTHS = 1_000_000, 36
RATE_MAX, MONTHS_MAX, AMOUNT_MAX = 30.0, 360, 10_000_000_000
ADULT = 18
NOT_MODELLED = [
    "Differences in risk, liquidity and deposit insurance between these",
    "That a fund's return varies and may be negative",
    "Exit loads, securities transaction tax and a deposit broken early",
    "Fund expenses, beyond what the stated return already carries",
    "Tax deducted at source and when it is paid",
    "The surcharge band moving because of this income",
    "The section 87A rebate and losses set off",
    "Debt fund units bought before 1 April 2023",
    "A trust's rate of tax",
    "Inflation that turns out other than the planning figure",
    "An equity savings fund recorded as neither equity-oriented nor a specified fund",
    "A scheme's own holdings: its tax class is read as recorded",
    "The option of a holding that matches no scheme on file",
    "A listed bond's gain on a sale or redemption away from par: its whole stated yield is taken as interest",
]
ASSUMPTIONS = [
    "The stated return is the same every year and compounds yearly",
    "Deposit interest is taxed each year at slab and the rest is left in",
    "An income plan pays out the whole return each year, and it is put back after tax",
    "A fund is sold, and taxed, at the end of the period",
    "After inflation, a year: (1 + the return after tax) / (1 + inflation) - 1, with inflation the same every year",
]
NOTE = "Figures laid out for a qualified person to check. Nothing here recommends a product, a plan or a switch."


class AfterTaxError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    market = markets.for_firm(firm) if firm else None
    return market is not None and market.code == "IN"


# ── Stated returns ───────────────────────────────────────────────────────────

async def standing_returns(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, StatedReturn]:
    rows = (await session.execute(select(StatedReturn).where(StatedReturn.firm_id == firm_id)
                                  .order_by(StatedReturn.stated_on, StatedReturn.created_at, StatedReturn.id))).scalars().all()
    return {r.vehicle: r for r in rows}


def scheme_tax(instrument: Instrument | None) -> dict | None:
    """The scheme a return names, with the tax class recorded on it and the document that says so."""
    if instrument is None:
        return None
    klass = scheme_facts.identity(instrument)["tax_class"]
    return {"symbol": instrument.symbol, "name": instrument.name, "tax_class": klass,
            "tax_class_label": consolidation.TAX_CLASSES.get(klass or ""),
            "tax_class_document": (instrument.values_tags or {}).get("tax_class_document")}


def _unread(scheme: dict | None) -> tuple[str, str] | None:
    """Why a return taxed by its scheme's class cannot be worked, as a chip's words and the reason; None where it can."""
    if scheme is None:
        return "No scheme named", "The stated return names no scheme on file, so no tax class says how it is taxed."
    if not scheme["tax_class"]:
        return "Tax class not recorded", (f"No tax class is recorded for {scheme['symbol']}: the research or portfolio team records it from "
                                          "the scheme document.")
    if scheme["tax_class"] not in BY_TAX_CLASS:
        return "Tax class not worked", (f"{scheme['symbol']} is recorded as {scheme['tax_class_label'] or scheme['tax_class']}. Only an "
                                        "equity-oriented or a specified fund is worked here.")
    return None


def return_view(row: StatedReturn, instrument: Instrument | None = None) -> dict:
    out = {"id": str(row.id), "vehicle": row.vehicle, "label": VEHICLES.get(row.vehicle, row.vehicle), "name": row.name,
           "rate": float(row.rate), "stated_on": row.stated_on.isoformat(), "document": row.source_document, "recorded_by": row.recorded_by}
    if row.vehicle in SCHEME_READ:
        out["scheme"] = scheme_tax(instrument)
        unread = _unread(out["scheme"])
        if unread:
            out["short"], out["needs"] = unread
    return out


async def _rate_views(session: AsyncSession, firm_id: uuid.UUID) -> list[dict]:
    standing = await standing_returns(session, firm_id)
    ids = [r.instrument_id for r in standing.values() if r.instrument_id]
    named = {i.id: i for i in (await session.execute(select(Instrument).where(
        Instrument.firm_id == firm_id, Instrument.id.in_(ids)))).scalars().all()} if ids else {}
    return [{**return_view(standing[k], named.get(standing[k].instrument_id)), "state": "on_file"} if k in standing else
            {"vehicle": k, "label": label, "state": "not_on_file", "rate": None} for k, label in VEHICLES.items()]


def _number(value, label: str) -> float:
    try:
        n = float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        raise AfterTaxError(f"Give {label} as a number.") from None
    if n != n or n in (float("inf"), float("-inf")):
        raise AfterTaxError(f"Give {label} as a number.")
    return n


async def prepare_return(session: AsyncSession, firm: Firm, role, *, vehicle=None, name=None, rate_percent=None, stated_on=None,
                         document=None, scheme=None) -> dict:
    if not applies(firm):
        raise AfterTaxError("A stated return for the after-tax comparison is recorded for an Indian firm.")
    if role not in RECORDERS:
        raise AfterTaxError("A stated return is recorded by an adviser, a paraplanner or the portfolio team, from its document.")
    kind = str(vehicle or "").strip().lower().replace(" ", "_")
    if kind not in VEHICLES:
        raise AfterTaxError(f"The vehicle is one of {', '.join(VEHICLES)}.")
    named, instrument = str(scheme or "").strip(), None
    if kind in SCHEME_READ:
        if not named:
            raise AfterTaxError("Name the equity savings fund on file (symbol, AMFI code or name): the tax class recorded on it says how it "
                                "is taxed. A scheme not on file is added by its AMFI code first.")
        try:
            instrument = await scheme_facts.find(session, firm_id=firm.id, ref=named)
        except scheme_facts.SchemeError as exc:
            raise AfterTaxError(str(exc)) from None
    elif named:
        raise AfterTaxError("A scheme on file is named for an equity savings fund only: the others are taxed by their own rule.")
    said = str(name or "").strip()
    if len(said) < 3:
        raise AfterTaxError("Name the deposit, the scheme or the note the return belongs to, as the document names it.")
    rate = _number(rate_percent, "the yearly return before tax, in percent")
    if not 0 <= rate <= RATE_MAX:
        raise AfterTaxError(f"The yearly return before tax is a percentage from 0 to {RATE_MAX:g}.")
    today = firm_time.today(firm)
    try:
        day = stated_on if isinstance(stated_on, date) else date.fromisoformat(str(stated_on or "")[:10])
    except ValueError:
        raise AfterTaxError("Give the document's date as YYYY-MM-DD.") from None
    if day > today:
        raise AfterTaxError("A document cannot be dated ahead.")
    source = str(document or "").strip()
    if len(source) < 5:
        raise AfterTaxError("Say which document states the return: the rate sheet, the factsheet or the firm's note.")
    before = (await standing_returns(session, firm.id)).get(kind)
    if before is not None and day < before.stated_on:
        raise AfterTaxError(f"A return of {firm_time.spoken(before.stated_on)} is already on file for this, which is newer than this one.")
    if before is not None and day == before.stated_on and float(before.rate) == round(rate, 4) and before.name == said[:200] \
            and before.instrument_id == (instrument.id if instrument else None):
        raise AfterTaxError("That return is already on file.")
    return {"vehicle": kind, "name": said[:200], "rate": round(rate, 4), "stated_on": day, "document": source[:300], "replaces": before,
            "instrument": instrument}


async def record_return(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    ready = await prepare_return(session, firm, role, **terms)
    instrument = ready["instrument"]
    row = StatedReturn(created_at=utcnow(), firm_id=firm.id, vehicle=ready["vehicle"], name=ready["name"], rate=ready["rate"],
                       stated_on=ready["stated_on"], source_document=ready["document"], recorded_by=by[:200],
                       instrument_id=instrument.id if instrument else None)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="stated_return_recorded", actor=by, content={
        "return_id": str(row.id), "vehicle": row.vehicle, "name": row.name, "rate": float(row.rate), "stated_on": row.stated_on.isoformat(),
        "document": row.source_document, "replaces": str(ready["replaces"].id) if ready["replaces"] else None,
        **({"scheme": instrument.symbol, "tax_class": scheme_tax(instrument)["tax_class"]} if instrument else {})})
    return return_view(row, instrument)


# ── The arithmetic ───────────────────────────────────────────────────────────

def _result(amount: float, months: int, before: float, after: float, inflation: float | None = None) -> dict:
    """`inflation` is a fraction a year. Without one, nothing after inflation is worked."""
    yearly = (after / amount) ** (12 / months) - 1
    real = None if inflation is None else (1 + yearly) / (1 + inflation) - 1
    return {"before_tax_value": round(before, 2), "after_tax_value": round(after, 2), "tax_takes": round(before - after, 2),
            "after_tax_return": round(yearly * 100, 2),
            "real_return": None if real is None else round(real * 100, 2),
            "real_value": None if inflation is None else round(after / (1 + inflation) ** (months / 12), 2)}


def effective_rates(slab: float, surcharge: float) -> dict:
    """The rate each kind of income bears for one taxpayer, with surcharge and cess."""
    cess, cap = law_figures.value("in_cess"), law_figures.value("in_surcharge_special_cap")
    capped = min(surcharge, cap)
    return {"slab": slab * (1 + surcharge) * (1 + cess),                # interest, and a debt fund's gain
            "distribution": slab * (1 + capped) * (1 + cess),          # an income distribution
            "equity_short": law_figures.value("in_cg_equity_st_rate") * (1 + capped) * (1 + cess),
            "equity_long": law_figures.value("in_cg_equity_lt_rate") * (1 + capped) * (1 + cess)}


def held(vehicle: str, rate_percent: float, amount: float, months: int, rates: dict, *, treatment: str | None = None,
         inflation: float | None = None) -> dict:
    """One vehicle bought now and ended after `months`, at one taxpayer's rates. A fund here is its growth plan. `treatment`
    is given for a vehicle taxed by its scheme's recorded class."""
    treatment = treatment or TREATMENT[vehicle]
    r, years = rate_percent / 100, months / 12
    before = amount * (1 + r) ** years
    gain = before - amount
    if treatment == "interest":
        return {**_result(amount, months, before, amount * (1 + r * (1 - rates["slab"])) ** years, inflation),
                "basis": "Interest at slab each year", "rate_borne": round(rates["slab"], 6)}
    if treatment == "slab_on_sale":
        return {**_result(amount, months, before, before - gain * rates["slab"], inflation),
                "basis": "Gain at slab when sold", "rate_borne": round(rates["slab"], 6)}
    long_term = months > int(law_figures.value("in_cg_equity_months"))
    borne = rates["equity_long" if long_term else "equity_short"]
    out = {**_result(amount, months, before, before - gain * borne, inflation), "rate_borne": round(borne, 6),
           "basis": "Long-term equity gain" if long_term else "Short-term equity gain"}
    if long_term:
        exempt = law_figures.value("in_cg_equity_lt_exemption")
        out["if_exemption_unused"] = _result(amount, months, before, before - max(gain - exempt, 0.0) * borne, inflation)
    return out


def income_plan(rate_percent: float, amount: float, months: int, rates: dict, *, inflation: float | None = None) -> dict:
    r, years = rate_percent / 100, months / 12
    return {**_result(amount, months, amount * (1 + r) ** years, amount * (1 + r * (1 - rates["distribution"])) ** years, inflation),
            "basis": "Each distribution at slab", "rate_borne": round(rates["distribution"], 6)}


def bond_line(bond: dict, amount: float, months: int, rates: dict, inflation: float | None) -> dict:
    """A listed bond held by the household, at the same amount and period as the other vehicles. Its stated yield is what a person recorded
    from the contract note or term sheet; with none it is not assessed. The whole yield is taken as interest at slab each year."""
    row = {"id": bond["id"], "label": bond["label"], "institution": bond["institution"], "stated_yield": bond["stated_yield"],
           "rating": bond["rating"], "maturity_on": bond["maturity_on"]}
    if bond["stated_yield"] is None:
        return {**row, "state": "not_assessed", "short": "No stated yield", "needs": "The bond's yield, recorded from the contract note or term sheet."}
    return {**row, "state": "assessed", **held("deposit", bond["stated_yield"], amount, months, rates, treatment="interest", inflation=inflation),
            "basis": "The whole stated yield as interest at slab each year"}


# ── The reading ──────────────────────────────────────────────────────────────

def _treatment(rate: dict) -> str | None:
    """How a stated return on file is taxed: the vehicle's own rule, or the recorded class of the scheme it names."""
    return TREATMENT.get(rate["vehicle"]) or BY_TAX_CLASS.get((rate.get("scheme") or {}).get("tax_class") or "")


def _held_row(vehicle: str, label: str, rate: dict | None, amount: float, months: int, borne: dict, inflation: float | None) -> dict:
    row = {"vehicle": vehicle, "label": label}
    if rate is None:
        return {**row, "state": "not_assessed", "short": "No stated return", "needs": "no stated return on file"}
    row |= {"name": rate["name"], "rate": rate["rate"], **({"scheme": rate["scheme"]} if rate.get("scheme") else {})}
    if "needs" in rate:
        return {**row, "state": "not_assessed", "short": rate["short"], "needs": rate["needs"]}
    return {**row, "state": "assessed", **held(vehicle, rate["rate"], amount, months, borne, treatment=_treatment(rate), inflation=inflation)}


async def _planning_figures(session: AsyncSession, firm: Firm) -> tuple[dict, dict]:
    """Consumer price inflation and the debt class's volatility, from the planning assumptions, each named with whose it is.
    Inflation is the firm's record or its market's sourced suggestion; the volatility is the firm's record alone, because
    the platform's figure is nobody's record."""
    recorded = await assumptions.latest(session, firm.id)
    now = assumptions.figures_now(firm, recorded)
    stamp = {"version": recorded.version if recorded else None, "vintage": recorded.vintage if recorded else None}

    def read(key: str, accepted: tuple[str, ...], needs: str) -> dict:
        f = now[key]
        if f["whose"] not in accepted:
            return {"state": "not_recorded", "rate": None, "needs": needs, **stamp}
        return {"state": "on_file", "rate": round(float(f["value"]) * 100, 4), "whose": f["whose"], "source": f["source"], **stamp}

    return (read("inflation.cpi", ("firm", "market"), "Inflation is not recorded in the planning assumptions."),
            read("volatility.fixed_income", ("firm",), "The firm has recorded no volatility for debt in its planning assumptions."))


async def _options_held(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> dict:
    """The household's mutual fund holdings, managed and held elsewhere, by the option recorded on each scheme. Only a
    recorded option is read: a name that says "Growth" is not one."""
    people = {p.id: p.full_name for p in (await session.execute(select(Person).where(
        Person.firm_id == firm.id, Person.household_id == household_id))).scalars().all()}
    entities = {e.id: e.name for e in (await session.execute(select(LegalEntity).where(
        LegalEntity.firm_id == firm.id, LegalEntity.household_id == household_id))).scalars().all()}
    instruments = list((await session.execute(select(Instrument).where(Instrument.firm_id == firm.id)
                                              .order_by(Instrument.symbol))).scalars().all())
    by_id = {i.id: i for i in instruments}
    standing = await scheme_facts.standing(session, firm_id=firm.id)
    found: list[tuple[Instrument, str, str, str]] = []
    managed = (await session.execute(
        select(Holding.instrument_id, Account.name, Mandate.person_id, Mandate.entity_id)
        .join(Account, Holding.account_id == Account.id).join(Mandate, Account.mandate_id == Mandate.id)
        .where(Mandate.firm_id == firm.id, Holding.quantity > 0,
               Mandate.person_id.in_(list(people)) | Mandate.entity_id.in_(list(entities)))
        .order_by(Account.name, Holding.instrument_id))).all()
    for instrument_id, account, person_id, entity_id in managed:
        if instrument_id in by_id:
            found.append((by_id[instrument_id], people.get(person_id) or entities.get(entity_id) or "Not stated", "managed", account))
    lines = (await session.execute(select(HeldAwayHolding).where(
        HeldAwayHolding.firm_id == firm.id, HeldAwayHolding.household_id == household_id, HeldAwayHolding.status == "current")
        .order_by(HeldAwayHolding.institution, HeldAwayHolding.instrument_name))).scalars().all()
    unmatched = 0
    for line in lines:
        if (line.attributes or {}).get("savings_kind") in consolidation.NOT_CONSOLIDATED:
            continue
        inst = consolidation._instrument({"instruments": instruments}, line)
        if inst is None:
            unmatched += 1
            continue
        found.append((inst, people.get(line.person_id) or entities.get(line.entity_id) or "Joint or not stated", "held_away", line.institution))
    out: dict = {"idcw": [], "growth": 0, "not_recorded": [], "unmatched_elsewhere": unmatched}
    for inst, owner, where, account in found:
        if not (scheme_facts.is_scheme(inst) or (inst.values_tags or {}).get("fund_plan")):
            continue
        facts = standing.get(inst.id)
        option = facts.option if facts else None
        row = {"symbol": inst.symbol, "name": inst.name, "owner": owner, "where": where, "account": account}
        if option == "idcw":
            source = facts.sources["option"]
            out["idcw"].append({**row, "document": source.document, "as_of": source.as_of.isoformat()})
        elif option == "growth":
            out["growth"] += 1
        else:
            out["not_recorded"].append(row)
    return out


def _surcharge(income: float | None, regime: str) -> float:
    if income is None:
        return 0.0
    for upper, rate in law_figures.bands("in_surcharge_old" if regime == "old" else "in_surcharge_new"):
        if float(income) <= upper:
            return rate
    return 0.0


async def _taxpayers(session: AsyncSession, firm: Firm, household_id: uuid.UUID, today: date) -> list[dict]:
    """The household's adults with a tax profile or an account of their own, and its entities with either."""
    owners = {x for row in (await session.execute(select(Mandate.person_id, Mandate.entity_id).join(Account, Account.mandate_id == Mandate.id)
                                                  .where(Mandate.firm_id == firm.id))).all() for x in row if x}
    out = []
    people = (await session.execute(select(Person).where(Person.firm_id == firm.id, Person.household_id == household_id,
                                                         Person.deceased_on.is_(None)).order_by(Person.full_name))).scalars().all()
    for p in people:
        born = p.date_of_birth
        if born is not None and today.year - born.year - ((today.month, today.day) < (born.month, born.day)) < ADULT:
            continue
        tax = (p.profile or {}).get("tax") or {}
        if tax or p.id in owners:
            out.append({"id": str(p.id), "name": p.full_name, "kind": "individual", "tax": tax})
    entities = (await session.execute(select(LegalEntity).where(LegalEntity.firm_id == firm.id, LegalEntity.household_id == household_id)
                                      .order_by(LegalEntity.name))).scalars().all()
    for e in entities:
        tax = (e.governance or {}).get("tax") or {}
        if tax or e.id in owners:
            out.append({"id": str(e.id), "name": e.name, "kind": str(e.entity_type), "tax": tax})
    return out


async def comparison(session: AsyncSession, firm: Firm, *, household_id: uuid.UUID | None = None, amount=None, months=None) -> dict:
    """The stated returns and, for a household, what each leaves after tax for each taxpayer."""
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat()}
    value = DEFAULT_AMOUNT if amount in (None, "") else _number(amount, "the amount in rupees")
    if not 0 < value <= AMOUNT_MAX:
        raise AfterTaxError("The amount is a positive sum in rupees.")
    period = DEFAULT_MONTHS if months in (None, "") else _number(months, "the months held")
    if period != int(period) or not 1 <= period <= MONTHS_MAX:
        raise AfterTaxError(f"The period is a whole number of months from 1 to {MONTHS_MAX}.")
    period = int(period)
    rates = await _rate_views(session, firm.id)
    inflation, volatility = await _planning_figures(session, firm)
    cpi = None if inflation["rate"] is None else inflation["rate"] / 100
    out = {"inflation": inflation, "debt_volatility": volatility, "options": None,
           "applies": True, "as_of": today.isoformat(), "amount": round(value, 2), "months": period,
           "amount_assumed": amount in (None, ""), "months_assumed": months in (None, ""), "rates": rates,
           "figures": law_figures.cited(list(FIGURES), today), "assumptions": ASSUMPTIONS, "not_modelled": NOT_MODELLED, "note": NOTE,
           "household_id": None, "household": None, "taxpayers": []}
    if household_id is None:
        return await counsel_review.annotate(session, firm, out)
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm.id:
        raise AfterTaxError("Household not found.")
    market = markets.of_household(firm, household.values)
    if market is None or market.code != "IN":
        raise AfterTaxError("This comparison is for a household taxed in India.")
    on_file = {r["vehicle"]: r for r in rates if r["state"] == "on_file"}
    from app.aurea_core import bonds

    household_bonds = await bonds.held_bonds(session, firm, household.id)
    rows = []
    for t in await _taxpayers(session, firm, household.id, today):
        tax = t.pop("tax")
        base = {**t, "income_on_file": tax.get("annual_income")}
        slab = tax.get("marginal_rate")
        if t["kind"] not in ("individual", "huf"):
            rows.append({**base, "state": "not_assessed", "needs": "A trust's rate of tax is not modelled."})
            continue
        if slab in (None, ""):
            rows.append({**base, "state": "not_assessed", "needs": "The slab rate, recorded on the tax profile from a document."})
            continue
        regime = tax.get("regime") or "new"
        surcharge = _surcharge(tax.get("annual_income"), regime)
        borne = effective_rates(float(slab), surcharge)
        rows.append({**base, "state": "assessed", "slab_rate": float(slab), "surcharge_rate": surcharge, "regime": regime,
                     "regime_assumed": not tax.get("regime"), "surcharge_assessed": tax.get("annual_income") is not None,
                     "held": [_held_row(k, label, on_file.get(k), value, period, borne, cpi) for k, label in VEHICLES.items()],
                     "bonds": [bond_line(b, value, period, borne, cpi) for b in household_bonds if b["person_id"] in (None, uuid.UUID(t["id"]))],
                     "plans": [{"vehicle": k, "label": VEHICLES[k], "name": on_file[k]["name"], "rate": on_file[k]["rate"],
                                "growth": held(k, on_file[k]["rate"], value, period, borne, treatment=_treatment(on_file[k]), inflation=cpi),
                                "income": income_plan(on_file[k]["rate"], value, period, borne, inflation=cpi)}
                               for k in FUNDS if k in on_file and "needs" not in on_file[k]]})
    out |= {"household_id": str(household.id), "household": household.name, "taxpayers": rows,
            "options": await _options_held(session, firm, household.id)}
    return await counsel_review.annotate(session, firm, out)
