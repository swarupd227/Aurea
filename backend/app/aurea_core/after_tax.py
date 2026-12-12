"""After-tax results for a household, and what an asset location move is worth in tax (B-585, the 2035 outlook).

The measure that matters is what a client keeps. US only, as an estimate for a qualified person to check, over the last
twelve months (or the window given):

  - the tax the household's taxable accounts gave rise to in the window, from the book: each sale's lots (as settlement
    relieved them) split into short- and long-term by how long each lot was held, and the dividends and distributions
    recorded; gains and losses netted as the law nets them, a net loss worth at most the yearly limit against other income;
  - read at the household's own rates from its standing return (B-183): the ordinary rate is the return's marginal rate,
    long-term gains at the rate its taxable income falls in (IRC §1(h)), and the net investment income tax where its AGI is
    over the line. With no return on file the tax is not assessed, never worked from a guess;
  - dividends are taxed at the long-term rate if qualified and the ordinary rate if not, and which they are is not on file,
    so the tax is a range from all qualified to all ordinary, never a midpoint;
  - the return before tax is the household's time-weighted return over the window (performance.py); after tax it is that
    less the tax as a share of what was held. Sheltered accounts (IRAs, Roth, 529, HSA) pay nothing within the window, and
    tax due when money leaves them is not counted, and it says so.

An asset location move (agents/asset_location.py, B-187) that takes income out of a taxable account is worth, a year, the
income that position paid in the window at the ordinary rate: real income at the household's rate, else not assessed.
Nothing here changes a holding, a lot or an order.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import law_figures

SHELTERED = frozenset({"traditional_ira", "roth_ira", "sep_ira", "simple_ira", "employer_rollover", "inherited_ira", "plan_529", "hsa", "daf"})
INCOME = ("dividend", "distribution")
DAYS = 365
NOT_MODELLED = ["state_tax", "tax_due_when_money_leaves_a_sheltered_account", "interest_on_cash", "wash_sale_disallowed_losses",
                "loss_carryforward_from_earlier_years_beyond_the_return", "foreign_tax_credit", "amt"]
DECIDES = "nothing: an estimate for a qualified person to check"


def _key(filing: str) -> str | None:
    return {"married_filing_jointly": "mfj", "single": "single"}.get(filing)


def rates_from(ret: dict | None, today: date) -> dict | None:
    """The household's rates from its standing return: the ordinary rate, the long-term rate for its taxable income and the
    net investment income tax if its AGI is over the line. None with no return, or one whose figures are missing."""
    if not ret or ret.get("marginal_rate") is None or ret.get("taxable_income") is None:
        return None
    k = _key(ret["filing_status"])
    if k is None:
        return None
    bands = law_figures.bands(f"us_ltcg_{k}", today)
    ltcg = next(r for top, r in bands if float(ret["taxable_income"]) < top)
    agi = float(ret.get("agi") or ret["taxable_income"])
    niit = law_figures.value("us_niit_rate") if agi > law_figures.value(f"us_niit_line_{k}") else 0.0
    return {"ordinary": float(ret["marginal_rate"]), "long_term": ltcg, "niit": niit, "return_year": ret["tax_year"],
            "filing_status": ret["filing_status"], "document": ret.get("document")}


def tax_on(st: float, lt: float, dividends: float, rates: dict) -> dict:
    """The tax on a window's short- and long-term gains and its dividends, as the law nets them. Pure."""
    net = st + lt
    limit = law_figures.value("us_capital_loss_limit")
    if st >= 0 and lt >= 0:
        gains_tax = st * (rates["ordinary"] + rates["niit"]) + lt * (rates["long_term"] + rates["niit"])
        carried = 0.0
    elif net >= 0:
        # One side lost: the loss nets the other side first, and what is left is taxed as that side.
        gains_tax = net * ((rates["ordinary"] if st > 0 else rates["long_term"]) + rates["niit"])
        carried = 0.0
    else:
        used = min(-net, limit)
        gains_tax = -used * rates["ordinary"]          # a deduction against other income is worth the ordinary rate
        carried = -net - used
    low = dividends * (rates["long_term"] + rates["niit"])
    high = dividends * (rates["ordinary"] + rates["niit"])
    return {"gains_tax": round(gains_tax, 2), "dividend_tax_low": round(low, 2), "dividend_tax_high": round(high, 2),
            "tax_low": round(gains_tax + low, 2), "tax_high": round(gains_tax + high, 2), "loss_carried_forward": round(carried, 2)}


async def _book(session: AsyncSession, firm_id: uuid.UUID, account_ids: list[uuid.UUID], since: date) -> dict:
    """The window's sales split by term, the dividends, and each position's income, from the transactions."""
    from app.models.portfolio import Instrument, Transaction

    st = lt = dividends = 0.0
    sales, by_position = 0, defaultdict(float)
    if not account_ids:
        return {"short_term": 0.0, "long_term": 0.0, "dividends": 0.0, "sales": 0, "by_position": {}, "unlotted": 0}
    unlotted = 0
    rows = (await session.execute(select(Transaction, Instrument.symbol).join(Instrument, Instrument.id == Transaction.instrument_id, isouter=True)
                                  .where(Transaction.firm_id == firm_id, Transaction.account_id.in_(account_ids), Transaction.trade_date > since))).all()
    for t, symbol in rows:
        kind = str(t.txn_type)
        if kind == "sell":
            lots = (t.lineage or {}).get("lots") or []
            if not lots:
                unlotted += 1
                continue
            sales += 1
            qty = sum(float(x["quantity"]) for x in lots) or 1.0
            fee = float((t.lineage or {}).get("fees") or 0.0)
            for lot in lots:
                share = float(lot["quantity"]) / qty
                gain = float(lot["quantity"]) * float(t.price) - float(lot["cost"]) - fee * share
                held = (t.trade_date - date.fromisoformat(lot["acquired_on"])).days
                if held > 365:
                    lt += gain
                else:
                    st += gain
        elif kind in INCOME:
            dividends += float(t.amount or 0)
            by_position[(str(t.account_id), symbol)] += float(t.amount or 0)
    return {"short_term": round(st, 2), "long_term": round(lt, 2), "dividends": round(dividends, 2), "sales": sales,
            "by_position": dict(by_position), "unlotted": unlotted}


async def for_household(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID, days: int = DAYS) -> dict | None:
    from app.aurea_core import firm_time, markets, performance
    from app.aurea_core.graph import household_brain
    from app.models.graph import Account, Household
    from app.models.tenant import Firm

    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        return None
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    since = today - timedelta(days=days)
    head = {"household_id": str(household.id), "household": household.name, "as_of": today.isoformat(), "currency": firm.base_currency,
            "window": {"from": since.isoformat(), "to": today.isoformat(), "days": days}, "not_modelled": NOT_MODELLED, "decides": DECIDES, "estimate": True}
    market = markets.of_household(firm, household.values)
    if market is None or market.code != "US":
        return {**head, "status": "not_assessed", "reason": "After-tax results are worked for a household taxed in the US."}
    brain = await household_brain(session, household.id, firm_id=firm_id)
    ids = [uuid.UUID(a["id"]) for a in brain.get("accounts", [])]
    regs = {a.id: a.registration_type for a in (await session.execute(select(Account).where(Account.id.in_(ids)))).scalars().all()} if ids else {}
    taxable = [i for i in ids if regs.get(i) not in SHELTERED]
    sheltered = [i for i in ids if regs.get(i) in SHELTERED]
    book = await _book(session, firm_id, taxable, since)
    adults = {p["id"] for p in brain.get("persons", []) if not p.get("is_next_gen")}
    filed = sorted((r for r in (brain.get("tax_returns") or []) if adults & set(r["person_ids"])), key=lambda r: -r["tax_year"])
    rates = rates_from(filed[0] if filed else None, today)
    perf = await performance.performance_for_accounts(session, ids, firm_id=firm_id) if ids else None
    window = [p for p in ((perf or {}).get("periods") or []) if date.fromisoformat(p["end"]) > since]
    pre = None
    held = None
    if window:
        factor = 1.0
        for p in window:
            factor *= 1 + float(p["return"])
        pre = round(factor - 1.0, 4)
        held = sum((float(p["start_value"]) + float(p["end_value"])) / 2 for p in window) / len(window)
    out = {**head, "accounts": {"taxable": len(taxable), "sheltered": len(sheltered)}, "book": {k: v for k, v in book.items() if k != "by_position"},
           "before_tax": pre, "months": len(window), "average_held": round(held, 2) if held else None}
    if rates is None:
        return {**out, "status": "not_assessed", "reason": "No return with a marginal rate and taxable income is on file, so the household's rates are not known."}
    tax = tax_on(book["short_term"], book["long_term"], book["dividends"], rates)
    drag = (lambda t: round(t / held, 4) if held else None)
    out |= {"status": "assessed", "rates": rates, "tax": tax,
            "drag": {"low": drag(tax["tax_low"]), "high": drag(tax["tax_high"])},
            "after_tax": {"high": round(pre - drag(tax["tax_low"]), 4) if pre is not None and held else None,
                          "low": round(pre - drag(tax["tax_high"]), 4) if pre is not None and held else None},
            "law": law_figures.cited((f"us_ltcg_{_key(rates['filing_status'])}", "us_niit_rate", f"us_niit_line_{_key(rates['filing_status'])}",
                                      "us_capital_loss_limit"), today)}
    if len(window) < 12:
        out["assumed"] = [f"{len(window)} month(s) of returns on file, not twelve"]
    return out


async def location_savings(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID, findings: list[dict], accounts: list[dict]) -> list[dict]:
    """Each asset location finding with what it is worth a year in tax: for income taken out of a taxable account, the income
    that position paid over the last twelve months at the household's ordinary rate; otherwise not assessed, because the
    saving comes when money leaves a sheltered account, not in a year's tax."""
    from app.aurea_core import firm_time
    from app.aurea_core.graph import household_brain
    from app.models.tenant import Firm

    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    brain = await household_brain(session, household_id, firm_id=firm_id)
    adults = {p["id"] for p in (brain or {}).get("persons", []) if not p.get("is_next_gen")}
    filed = sorted((r for r in ((brain or {}).get("tax_returns") or []) if adults & set(r["person_ids"])), key=lambda r: -r["tax_year"])
    rates = rates_from(filed[0] if filed else None, today)
    names = {a.get("name"): a.get("id") for a in accounts}
    book = await _book(session, firm_id, [uuid.UUID(a["id"]) for a in accounts], today - timedelta(days=DAYS))
    out = []
    for f in findings:
        row = dict(f)
        if f.get("issue") != "tax_inefficient_in_taxable":
            row |= {"tax_saving_a_year": None, "saving_basis": "not assessed: the saving comes when money leaves a sheltered account"}
        elif rates is None:
            row |= {"tax_saving_a_year": None, "saving_basis": "not assessed: no return with a marginal rate is on file"}
        else:
            income = book["by_position"].get((str(names.get(f["account"])), f["instrument"]), 0.0)
            row |= {"tax_saving_a_year": round(income * (rates["ordinary"] + rates["niit"]), 2) if income else None,
                    "income_last_year": round(income, 2),
                    "saving_basis": (f"{income:,.0f} of income over the last twelve months at the {rates['return_year']} return's "
                                     f"{rates['ordinary'] + rates['niit']:.1%}") if income else "not assessed: no income recorded on it in the last twelve months"}
        out.append(row)
    return out
