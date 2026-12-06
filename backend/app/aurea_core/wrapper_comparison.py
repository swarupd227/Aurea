"""A hedged or alternative strategy in three wrappers, after the tax each wrapper's rule gives (B-534, L200-6 section 4 and R16).

The same strategy can be held as a Specialised Investment Fund (SIF), a Category III AIF or an advisory-implemented hedge (the
client's own shares with a derivative hedge in the client's own account). This lays the three on **one yearly return the
adviser states**, at one taxpayer's own rates, with the rule and its source beside each wrapper. It is the L200-6 comparison file
for a hedged-strategy recommendation, and it shows what tax does to the same return. It never says which wrapper "wins": no
return here is a forecast, and a wrapper that earns more or less than the stated return is not modelled.

**Nothing is invented.**

  the return    a yearly return before tax, stated by the adviser for the comparison and labelled "stated by the adviser, not a
                forecast". It is the adviser's assumption, as `india_after_tax` takes a rate a person read from a document; no
                market figure or assumption set stands in for it. Without one, nothing is worked.
  SIF           taxed as a mutual fund by its orientation (`in_sif_tax_rule`, assumed). The orientation is the tax class recorded
                on the strategy's shelf product from its document, else the class the adviser states from the strategy's own
                document; equity-oriented as equity (the short-term rate within twelve months, the long-term beyond), a
                specified fund at slab on the gain. Any other class, or none, is not assessed: no name or category says it.
  Category III  taxed at the fund (`in_aif_cat3_tax_rule`, assumed). The fund's own rate is read from its tax statement and stated
                by the adviser; none stated is not assessed. What the investor owes on redemption is not assessed here: its
                character was seen at secondary level only and is for counsel.
  advisory      the stated return is split by the share the adviser says comes from the derivative leg. That leg is business
  hedge         income at slab (`in_derivative_income_rule`, assumed) and the rest is an equity gain in the client's own hands.
                No share stated is not assessed.

The rules are `law_figures` rows, assumed and unreviewed until counsel records an opinion, and each reads with that mark. The
tax is the taxpayer's own (`india_after_tax.effective_rates`): a person or HUF with a slab rate on file; without one, not
assessed. Costs from `program_costs` stand beside each wrapper and are **not deducted**: the stated return is the adviser's, and
whether it is before or after cost is theirs to say.

A recorded comparison is kept with the program-selection version in force, added and never edited (`wrapper_comparison`). It is
the adviser's file, not the client's: no client route or tool reads it. Every figure is an estimate for a qualified person to check.
"""
from __future__ import annotations

import copy
import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import counsel_review, firm_time, india_after_tax as ia, law_figures, markets, program_costs, program_selection as ps
from app.core.db import utcnow
from app.models.graph import Household
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from app.models.wrapper_comparison import WrapperComparison
from app.provenance import ledger

RECORDERS = ps.RECORDERS
READERS = ps.READERS
REFUSED_ROLE = "A wrapper comparison is recorded by an adviser or paraplanner."
REFUSED_READER = "The wrapper comparison is read by advisers, paraplanners, the portfolio team, compliance and branch leaders."
NOT_INDIA = "The wrapper comparison is kept for an Indian firm."
WRAPPERS = {"sif": "Specialised Investment Fund", "aif_3": "Category III AIF", "advisory_hedge": "Advisory-implemented hedge"}
STATED = "stated by the adviser, not a forecast"
RULE_KEYS = {"sif": "in_sif_tax_rule", "aif_3": "in_aif_cat3_tax_rule", "advisory_hedge": "in_derivative_income_rule"}
FRAME = ("in_sif_framework_rule", "in_sif_strategy_terms_rule")
FIGURES = (*RULE_KEYS.values(), *FRAME, "in_aif_pass_through_rule", "in_cg_equity_st_rate", "in_cg_equity_lt_rate", "in_cg_equity_months", "in_cess")
SIF_CLASSES = {"equity_fund": "Equity-oriented", "specified_fund": "Specified (debt) fund"}
TERM_KEYS = ("household_id", "rate_percent", "document", "amount", "months", "sif_symbol", "sif_tax_class", "aif_fund_tax_percent",
             "hedge_derivative_share_percent")
AIF_TAX_MAX = 100.0
NOT_MODELLED = [
    "That the wrappers earn the same return: the stated return is one number held the same for all three",
    "Any difference in risk, liquidity, minimum ticket or lock-in between them",
    "Tax the investor owes on a Category III redemption or distribution (its character is for counsel)",
    "Tax deducted at source, advance tax and when tax is paid",
    "Securities transaction tax, brokerage, margin and the cost of rolling a hedge",
    "Audit and filing for business income, and a loss on the derivative leg",
    "The yearly equity exemption, the surcharge band moving and the section 87A rebate",
    "A hedge's basis risk, or the hedge failing to hedge",
    "The cost of each wrapper, which stands beside the figures and is not taken off them",
]
ASSUMPTIONS = [
    "The stated return is the same every year and compounds yearly, before tax",
    "A SIF or a hedged equity leg is sold, and taxed, at the end of the period",
    "A Category III fund pays its tax each year at the rate stated, out of the return",
    "The derivative leg's share of the gain is the adviser's statement and stays the same",
    "After inflation, a year: (1 + the return after tax) / (1 + inflation) - 1, with inflation the same every year",
]
NOTE = "Figures laid out for a qualified person to check. Nothing here ranks the wrappers or recommends one."


class WrapperError(ValueError):
    """A comparison that cannot be worked or recorded, with the reason."""


def applies(firm: Firm | None) -> bool:
    return ia.applies(firm)


# ── What the adviser stated ──────────────────────────────────────────────────

def _number(value: Any, label: str, *, most: float, least: float = 0.0) -> float | None:
    if value in (None, ""):
        return None
    try:
        n = ia._number(value, label)
    except ia.AfterTaxError as exc:
        raise WrapperError(str(exc)) from None
    if not least <= n <= most:
        raise WrapperError(f"{label[:1].upper()}{label[1:]} is from {least:g} to {most:g}.")
    return n


def _sif_class(value: Any) -> str | None:
    if value in (None, ""):
        return None
    said = str(value).strip().lower().replace(" ", "_").replace("-", "_")
    said = {"equity": "equity_fund", "equity_oriented": "equity_fund", "specified": "specified_fund", "debt": "specified_fund"}.get(said, said)
    if said not in SIF_CLASSES:
        raise WrapperError(f"The strategy's tax class is one of {', '.join(SIF_CLASSES)}, as its document states. Any other is left out: it is not assessed.")
    return said


async def _household(session: AsyncSession, firm: Firm, household_id: Any) -> Household:
    try:
        hid = household_id if isinstance(household_id, uuid.UUID) else uuid.UUID(str(household_id))
    except (TypeError, ValueError):
        raise WrapperError("household_id must be an id from a read tool.") from None
    household = await session.get(Household, hid)
    if household is None or household.firm_id != firm.id:
        raise WrapperError("That household is not in this firm.")
    market = markets.of_household(firm, household.values)
    if market is None or market.code != "IN":
        raise WrapperError("This comparison is for a household taxed in India.")
    return household


async def _strategy(session: AsyncSession, firm_id: uuid.UUID, symbol: Any, stated_class: str | None) -> dict:
    """The SIF strategy, and where its tax class comes from. The class recorded on its shelf product stands over one the adviser says."""
    named = " ".join(str(symbol or "").split())
    inst = None
    if named:
        rows = (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all()
        hits = [i for i in rows if i.symbol.upper() == named.upper()] or [i for i in rows if i.name.lower() == named.lower()]
        if len(hits) > 1:
            raise WrapperError(f"'{named}' names more than one product: give its symbol.")
        if not hits:
            raise WrapperError(f"No product on this firm's shelf is called {named}: record it first, or leave the strategy unnamed and state its tax class.")
        inst = hits[0]
    tags = (inst.values_tags or {}) if inst else {}
    recorded = tags.get("tax_class")
    if recorded:
        return {"symbol": inst.symbol, "name": inst.name, "tax_class": recorded, "from": "recorded",
                "document": tags.get("tax_class_document"), "differs": bool(stated_class and stated_class != recorded)}
    if stated_class:
        return {"symbol": inst.symbol if inst else None, "name": inst.name if inst else None, "tax_class": stated_class, "from": "stated",
                "document": None, "differs": False}
    return {"symbol": inst.symbol if inst else None, "name": inst.name if inst else None, "tax_class": None, "from": None, "document": None,
            "differs": False}


# ── The arithmetic ───────────────────────────────────────────────────────────

def _worked(amount: float, months: int, before: float, tax: float, inflation: float | None, basis: str, **more) -> dict:
    return {**ia._result(amount, months, before, before - tax, inflation), "basis": basis, **more}


def _sif(rate: float, amount: float, months: int, borne: dict, inflation, strategy: dict) -> dict:
    klass = strategy["tax_class"]
    if klass not in ia.BY_TAX_CLASS:
        if klass:
            return {"state": "not_assessed", "short": "Tax class not worked",
                    "needs": f"The strategy is recorded as {klass}; only an equity-oriented or a specified fund is worked."}
        return {"state": "not_assessed", "short": "Tax class not on file",
                "needs": "No tax class is recorded for the strategy and none was stated: the research team records it from the strategy's document, or the adviser states it from there."}
    worked = ia.held("equity_fund", rate, amount, months, borne, treatment=ia.BY_TAX_CLASS[klass], inflation=inflation)
    return {"state": "assessed", **worked, "tax_class": klass, "tax_class_label": SIF_CLASSES[klass],
            "class_from": strategy["from"], "class_document": strategy["document"]}


def _aif3(rate: float, amount: float, months: int, fund_tax: float | None, inflation) -> dict:
    if fund_tax is None:
        return {"state": "not_assessed", "short": "Fund's tax rate not stated",
                "needs": "The rate the fund pays is read from its tax statement or placement memorandum and stated by the adviser."}
    years = months / 12
    before = amount * (1 + rate / 100) ** years
    after = amount * (1 + rate / 100 * (1 - fund_tax / 100)) ** years
    return {"state": "assessed", **ia._result(amount, months, before, after, inflation),
            "basis": "Tax paid by the fund each year, at the rate stated", "rate_borne": round(fund_tax / 100, 6), "fund_tax_percent": fund_tax,
            "investor_level": "not_assessed",
            "investor_level_said": "What the investor owes on redemption or distribution is not assessed: it needs counsel."}


def _hedge(rate: float, amount: float, months: int, borne: dict, inflation, share: float | None) -> dict:
    if share is None:
        return {"state": "not_assessed", "short": "Derivative share not stated",
                "needs": "The share of the return that comes from the derivative leg is the adviser's statement from the strategy's design."}
    years = months / 12
    before = amount * (1 + rate / 100) ** years
    gain = before - amount
    leg = gain * share / 100
    long_term = months > int(law_figures.value("in_cg_equity_months"))
    equity_rate = borne["equity_long" if long_term else "equity_short"]
    tax = (gain - leg) * equity_rate + leg * borne["slab"]
    return {"state": "assessed", **_worked(amount, months, before, tax, inflation,
                                           f"{'Long' if long_term else 'Short'}-term equity gain, and the derivative leg at slab"),
            "derivative_share_percent": share, "equity_rate_borne": round(equity_rate, 6), "derivative_rate_borne": round(borne["slab"], 6),
            "rate_borne": round(tax / gain, 6) if gain else 0.0}


def _rule(key: str, today: date) -> dict:
    f = law_figures.get(key, today).view(today)
    return {k: f[k] for k in ("key", "label", "source", "as_of", "status")}


# ── The reading ──────────────────────────────────────────────────────────────

async def _costs(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID, amount: float) -> list[dict]:
    """The yearly cost of each wrapper's program as program_costs reads it, beside the figures and never taken off them."""
    try:
        view = await program_costs.compare(session, firm_id, household_id=household_id, amount=amount)
    except program_costs.CostError as exc:
        return [{"wrapper": k, "state": "not_assessed", "said": str(exc)} for k in WRAPPERS]
    out = []
    for key, label in (("sif", "sif"), ("aif_3", "aif_3"), ("advisory_hedge", "direct")):
        mine = [s for s in view.get("stacks", []) if (s["program"] == label and s["key"] != "regular") or (label == "direct" and s["key"] == "direct")]
        if not mine:
            out.append({"wrapper": key, "state": "not_assessed", "said": "No cost document is on file for it."})
            continue
        for s in mine:
            if s["total"] is None:
                out.append({"wrapper": key, "state": "not_assessed", "title": s["title"], "provider": s["provider"],
                            "said": "; ".join(s["missing"][:2]) or "A line has nothing on file."})
            else:
                out.append({"wrapper": key, "state": "on_file", "title": s["title"], "provider": s["provider"], "total": s["total"],
                            "total_pct": s["total_pct"], "before_performance_fee": bool(s["total_note"])})
    return out


async def _kept(session: AsyncSession, household_id: uuid.UUID) -> list[WrapperComparison]:
    return list((await session.execute(select(WrapperComparison).where(WrapperComparison.household_id == household_id)
                                       .order_by(WrapperComparison.version.desc()))).scalars().all())


def kept_view(row: WrapperComparison) -> dict:
    return {"id": str(row.id), "version": row.version, "selection_version": row.selection_version, "recorded_on": row.recorded_on.isoformat(),
            "rate": row.rate, "amount": row.amount, "months": row.months, "document": row.document, "recorded_by": row.recorded_by,
            "comparison": copy.deepcopy(row.comparison)}    # a reader marks its own copy, never the record


async def comparison(session: AsyncSession, firm_id: uuid.UUID, *, household_id: Any = None, rate_percent: Any = None, document: Any = None,
                     amount: Any = None, months: Any = None, sif_symbol: Any = None, sif_tax_class: Any = None,
                     aif_fund_tax_percent: Any = None, hedge_derivative_share_percent: Any = None) -> dict:
    """The three wrappers on one stated return for one household's taxpayers, and the comparisons already kept. Writes nothing."""
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "message": NOT_INDIA}
    household = await _household(session, firm, household_id)
    rate = _number(rate_percent, "the yearly return before tax, in percent", most=ia.RATE_MAX)
    value = ia.DEFAULT_AMOUNT if amount in (None, "") else _number(amount, "the amount in rupees", most=ia.AMOUNT_MAX, least=1.0)
    period = ia.DEFAULT_MONTHS if months in (None, "") else _number(months, "the months held", most=ia.MONTHS_MAX, least=1.0)
    if period != int(period):
        raise WrapperError(f"The period is a whole number of months from 1 to {ia.MONTHS_MAX}.")
    period = int(period)
    fund_tax = _number(aif_fund_tax_percent, "the fund's tax rate, in percent", most=AIF_TAX_MAX)
    share = _number(hedge_derivative_share_percent, "the derivative leg's share of the return, in percent", most=100.0)
    strategy = await _strategy(session, firm_id, sif_symbol, _sif_class(sif_tax_class))
    inflation, _ = await ia._planning_figures(session, firm)
    cpi = None if inflation["rate"] is None else inflation["rate"] / 100
    kept = await _kept(session, household.id)
    held = await ps.current(session, household.id, firm_id=firm_id)
    out: dict[str, Any] = {
        "applies": True, "as_of": today.isoformat(), "household_id": str(household.id), "household": household.name,
        "stated": None if rate is None else {"rate": rate, "label": STATED, "document": str(document).strip()[:300] if document else None},
        "amount": round(value, 2), "months": period, "amount_assumed": amount in (None, ""), "months_assumed": months in (None, ""),
        "inflation": inflation, "wrappers": [{"key": k, "label": v, "rule": _rule(RULE_KEYS[k], today)} for k, v in WRAPPERS.items()],
        "strategy": strategy, "terms": {"aif_fund_tax_percent": fund_tax, "hedge_derivative_share_percent": share},
        "selection": {"version": held["version"], "id": held["id"], "decided_on": held["decided_on"]} if held else None,
        "taxpayers": [], "costs": [], "recorded": [kept_view(r) for r in kept[:10]], "can_record": False,
        "figures": law_figures.cited(list(FIGURES), today), "assumptions": ASSUMPTIONS, "not_modelled": NOT_MODELLED, "note": NOTE,
        "frame": [_rule(k, today) for k in FRAME],
    }
    if rate is None:
        out["message"] = ("State the yearly return before tax to compare on: it is the adviser's own assumption, not a forecast. "
                          f"{len(kept)} comparison{'s' if len(kept) != 1 else ''} on file for {household.name}.")
        return await counsel_review.annotate(session, firm, out)
    rows = []
    for t in await ia._taxpayers(session, firm, household.id, today):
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
        surcharge = ia._surcharge(tax.get("annual_income"), regime)
        borne = ia.effective_rates(float(slab), surcharge)
        rows.append({**base, "state": "assessed", "slab_rate": float(slab), "surcharge_rate": surcharge, "regime": regime,
                     "regime_assumed": not tax.get("regime"), "surcharge_assessed": tax.get("annual_income") is not None,
                     "wrappers": {"sif": _sif(rate, value, period, borne, cpi, strategy),
                                  "aif_3": _aif3(rate, value, period, fund_tax, cpi),
                                  "advisory_hedge": _hedge(rate, value, period, borne, cpi, share)}})
    out["taxpayers"] = rows
    out["costs"] = await _costs(session, firm_id, household.id, value)
    out["before_tax_value"] = round(value * (1 + rate / 100) ** (period / 12), 2)
    out["message"] = (f"{household.name}: {len([r for r in rows if r['state'] == 'assessed'])} of {len(rows)} taxpayers assessed on a return of {rate:g}% a year, "
                      f"{STATED}. Each wrapper is taxed by its own rule and a wrapper with a fact missing reads not assessed. Costs stand beside the figures "
                      "and are not taken off. Nothing here ranks the wrappers or recommends one.")
    return await counsel_review.annotate(session, firm, out)


# ── Recording ────────────────────────────────────────────────────────────────

async def prepare(session: AsyncSession, firm_id: uuid.UUID, *, role: str | None, **terms) -> dict:
    """Everything recording would refuse, refused without writing."""
    if role is None or str(role) not in RECORDERS:
        raise WrapperError(REFUSED_ROLE)
    firm = await session.get(Firm, firm_id)
    if not applies(firm):
        raise WrapperError(NOT_INDIA)
    if terms.get("rate_percent") in (None, ""):
        raise WrapperError("State the yearly return before tax the comparison is worked on: it is the adviser's own assumption.")
    source = str(terms.get("document") or "").strip()
    if len(source) < 5:
        raise WrapperError("Say what the stated return and the terms come from: the note, the factsheet or the placement memorandum.")
    view = await comparison(session, firm_id, **{k: terms.get(k) for k in TERM_KEYS})
    assessed = [r for r in view["taxpayers"] if r["state"] == "assessed"]
    if not assessed:
        raise WrapperError("No taxpayer in the household has a slab rate on file, so nothing is worked: record it on the tax profile from a document first.")
    view["document"] = source[:300]
    prior = (await _kept(session, uuid.UUID(view["household_id"])))[:1]
    return {"view": view, "firm": firm, "document": source[:300], "household_id": uuid.UUID(view["household_id"]),
            "version": (prior[0].version if prior else 0) + 1, "today": firm_time.today(firm)}


async def record(session: AsyncSession, firm_id: uuid.UUID, *, recorded_by: str, role: str | None, **terms) -> dict:
    """Add the household's next comparison, kept with the selection version in force. Edits nothing, places nothing, sends nothing."""
    ready = await prepare(session, firm_id, role=role, **terms)
    view = ready["view"]
    shown = {k: v for k, v in view.items() if k not in ("recorded", "can_record")}
    selection = view["selection"]
    row = WrapperComparison(created_at=utcnow(), firm_id=firm_id, household_id=ready["household_id"], version=ready["version"],
                            selection_id=uuid.UUID(selection["id"]) if selection else None,
                            selection_version=selection["version"] if selection else None, recorded_on=ready["today"],
                            rate=view["stated"]["rate"], amount=view["amount"], months=view["months"], document=ready["document"],
                            comparison=shown, recorded_by=recorded_by[:200], recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="wrapper_comparison_recorded", actor=recorded_by, content={
        "comparison_id": str(row.id), "household_id": str(row.household_id), "version": row.version,
        "selection_version": row.selection_version, "stated_rate": row.rate, "label": STATED, "months": row.months,
        "document": row.document, "assessed": {k: sum(1 for r in view["taxpayers"] if r["state"] == "assessed" and r["wrappers"][k]["state"] == "assessed")
                                               for k in WRAPPERS}})
    return kept_view(row)
