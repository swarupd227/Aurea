"""AIF commitments read against a household's illiquidity budget, and each fund's tax statement as recorded (B-447,
India L200-3 sections 4 and 8).

**The budget** is what the client accepted, recorded by their adviser from a named document: an amount in rupees, or a
share of financial assets. Added and never edited; a change is the next version. No budget on file is "not assessed", and
no default, usual share or model figure stands in for one.

**The commitments** are those on file from contribution agreements (`india_agreements`), with what each fund has called
and been paid. The whole commitment counts, called or not, because the uncalled part is still owed on notice. A share is
read against financial assets as `asset_mix` counts them today. Only AIF commitments are counted: other money the
household cannot draw at will is named as not counted. A budget passed is shown and blocks nothing.

**Each fund's memorandum terms** (drawdown, gate, valuation, tenure) come from `manager_diligence`, matched on the fund's
name exactly.

**A fund tax statement** is what the statement to one investor states for one tax year: tax the fund says it paid, tax it
deducted and income by head. Nothing is worked out from it, it reaches no tax figure elsewhere, and the rule shown beside
it (`in_aif_pass_through_rule`, `in_aif_cat3_tax_rule`) is assumed and unreviewed until counsel records an opinion.

    for_household(session, household_id, firm_id=..., role=...)   one household's budget, commitments and statements
    for_firm(session, firm_id, role=...)                          every household with a commitment or a budget
    after_commitment(session, firm, household_id, amount)         how a further commitment would read (writes nothing)
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import asset_mix, firm_time, law_figures, manager_diligence, markets
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.graph import Household
from app.models.illiquidity import FundTaxStatement, LiquidityBudget
from app.models.india_agreements import AifCommitment, AifDrawdown, AifPayment
from app.models.tenant import Firm
from app.provenance import ledger

BUDGET_RECORDERS = frozenset({UserRole.ADVISER})
STATEMENT_RECORDERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS, UserRole.COMPLIANCE})
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE, UserRole.OPERATIONS,
                     UserRole.BRANCH_LEADER, UserRole.ADMIN})
REFUSED_READ = "A household's illiquidity budget and fund statements are read by advisers, paraplanners, the portfolio team, operations, compliance and branch leaders."
NOT_INDIA = "The AIF illiquidity budget and fund tax statements are kept for an Indian firm."

CATEGORIES = manager_diligence.CATEGORIES
TAX_RULE = {"aif_1": "in_aif_pass_through_rule", "aif_2": "in_aif_pass_through_rule", "aif_3": "in_aif_cat3_tax_rule"}
INCOME_HEADS = {"long_term_gain": "Long-term capital gain", "short_term_gain": "Short-term capital gain", "dividend": "Dividend",
                "interest": "Interest", "business_income": "Business income", "exempt": "Exempt income", "other": "Other income"}
WITHIN, OVER, NOT_ASSESSED = "within", "over", "not_assessed"
STATE_LABELS = {WITHIN: "Within budget", OVER: "Over budget", NOT_ASSESSED: "Not assessed"}
NO_BUDGET = "No illiquidity budget on file: not assessed"
NOTE = ("Commitments on file against the budget the client accepted. A budget passed blocks nothing. Not on file does not mean "
        "no commitment was made or no budget agreed.")
TAX_NOTE = ("As the fund's statement states it. Nothing is worked out from it, and the tax reading is unreviewed until counsel "
            "records an opinion.")
NOT_COUNTED = [
    "Money the household cannot draw at will other than AIF commitments on file: unlisted shares, property, locked-in deposits and schemes",
    "A fund's distributions, redemptions or recallable amounts: a commitment on file is counted whole",
    "When further calls will come: no drawdown is forecast",
]


class IlliquidityError(ValueError):
    """This cannot be recorded or read, with the reason."""


def applies(firm: Firm | None) -> bool:
    return manager_diligence.applies(firm)


def _money(x) -> str:
    return markets.money(float(x), "INR")


def _pct(share: float) -> str:
    return f"{share * 100:.2f}".rstrip("0").rstrip(".") + "%"


def _uuid(value, what: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError):
        raise IlliquidityError(f"Give the {what}'s id, from a read tool.")


def _words(value, low: int, high: int, what: str, *, required: bool = True) -> str | None:
    said = " ".join(str(value or "").split())
    if not said and not required:
        return None
    if not low <= len(said) <= high:
        raise IlliquidityError(f"Give {what}, in {low} to {high} characters.")
    return said


def _day(value, what: str, today: date) -> date:
    if value in (None, ""):
        raise IlliquidityError(f"Give {what}, YYYY-MM-DD.")
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise IlliquidityError(f"Give {what} as YYYY-MM-DD.")
    if day > today:
        raise IlliquidityError(f"{what[0].upper()}{what[1:]} cannot be in the future.")
    return day


def _number(value, what: str, low: float, high: float) -> float:
    try:
        n = round(float(str(value).replace(",", "").replace("%", "").strip()), 4)
    except (TypeError, ValueError):
        raise IlliquidityError(f"{what} is a number, as the document states it.")
    if not low <= n <= high:
        raise IlliquidityError(f"{what} must be between {low:,.0f} and {high:,.0f}.")
    return n


async def _household(session: AsyncSession, firm: Firm, household_id) -> Household:
    h = await session.get(Household, _uuid(household_id, "household"))
    if h is None or h.firm_id != firm.id:
        raise IlliquidityError("That household is not in this firm.")
    return h


# -- Reading ----------------------------------------------------------------------------------------------------------

async def budgets(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> list[LiquidityBudget]:
    return list((await session.execute(select(LiquidityBudget).where(
        LiquidityBudget.firm_id == firm_id, LiquidityBudget.household_id == household_id).order_by(LiquidityBudget.version))).scalars().all())


async def _commitments(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID, today: date) -> list[dict]:
    rows = (await session.execute(select(AifCommitment).where(
        AifCommitment.firm_id == firm_id, AifCommitment.household_id == household_id)
        .order_by(AifCommitment.committed_on, AifCommitment.created_at, AifCommitment.id))).scalars().all()
    ids = [c.id for c in rows]
    draws: dict[uuid.UUID, list[AifDrawdown]] = {}
    paid: dict[uuid.UUID, float] = {}
    if ids:
        calls = (await session.execute(select(AifDrawdown).where(AifDrawdown.commitment_id.in_(ids)))).scalars().all()
        for d in calls:
            draws.setdefault(d.commitment_id, []).append(d)
        if calls:
            for p in (await session.execute(select(AifPayment).where(AifPayment.drawdown_id.in_([d.id for d in calls])))).scalars().all():
                paid[p.drawdown_id] = paid.get(p.drawdown_id, 0.0) + float(p.amount)
    out = []
    for c in rows:
        mine = draws.get(c.id, [])
        called = sum(float(d.amount) for d in mine)
        unpaid = [(d, round(float(d.amount) - paid.get(d.id, 0.0), 2)) for d in mine]
        out.append({
            "commitment_id": str(c.id), "investor": c.investor_name, "fund": c.fund_name, "category": c.category,
            "category_label": CATEGORIES.get(c.category, c.category), "commitment": round(float(c.commitment), 2),
            "committed_on": c.committed_on.isoformat(), "document": c.document, "called": round(called, 2),
            "paid": round(sum(paid.get(d.id, 0.0) for d in mine), 2), "uncalled": round(float(c.commitment) - called, 2),
            "unpaid": round(sum(max(left, 0.0) for _, left in unpaid), 2),
            "overdue": sum(1 for d, left in unpaid if left > 0 and d.due_on < today),
            "demonstration": str(c.recorded_by).startswith("seed:")})
    return out


def _statement_view(row: FundTaxStatement) -> dict:
    return {"id": str(row.id), "commitment_id": str(row.commitment_id), "tax_year": row.tax_year, "statement": row.statement,
            "issued_on": row.issued_on.isoformat(),
            "tax_paid_by_fund": None if row.tax_paid_by_fund is None else float(row.tax_paid_by_fund),
            "tax_deducted": None if row.tax_deducted is None else float(row.tax_deducted),
            "income": [{**i, "label": INCOME_HEADS.get(i["head"], i["head"])} for i in row.income or []],
            "document": row.document, "note": row.note, "recorded_by": row.recorded_by,
            "demonstration": str(row.recorded_by).startswith("seed:")}


async def statements(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> list[FundTaxStatement]:
    return list((await session.execute(select(FundTaxStatement).where(
        FundTaxStatement.firm_id == firm_id, FundTaxStatement.household_id == household_id)
        .order_by(FundTaxStatement.tax_year, FundTaxStatement.issued_on, FundTaxStatement.seq))).scalars().all())


def _standing_statements(rows: list[FundTaxStatement]) -> dict[uuid.UUID, list[dict]]:
    """For each commitment, the statement that stands for each year, the latest year first, with how many it stands over."""
    held: dict[tuple, list[FundTaxStatement]] = {}
    for r in rows:
        held.setdefault((r.commitment_id, r.tax_year), []).append(r)
    out: dict[uuid.UUID, list[dict]] = {}
    for (cid, _), mine in sorted(held.items(), key=lambda kv: kv[0][1], reverse=True):
        out.setdefault(cid, []).append({**_statement_view(mine[-1]), "earlier": len(mine) - 1})
    return out


async def _limit(session: AsyncSession, firm: Firm, household_id: uuid.UUID, amount: float | None, share: float | None) -> dict:
    """The budget as rupees today: the amount stated, or the share read against financial assets on file."""
    if amount is not None:
        return {"limit": round(amount, 2), "financial_assets": None, "synthetic": False, "reason": None}
    mix = await asset_mix.for_household(session, household_id, firm_id=firm.id)
    financial = mix["totals"]["financial"] if mix else 0
    if not financial or financial <= 0:
        return {"limit": None, "financial_assets": None, "synthetic": False,
                "reason": "No financial assets on file to read the share against: not assessed"}
    return {"limit": round(financial * share, 2), "financial_assets": round(financial, 2), "synthetic": bool(mix["synthetic"]),
            "reason": None}


def _against(committed: float, limit: dict) -> dict:
    if limit["limit"] is None:
        return {"state": NOT_ASSESSED, "headroom": None, "over_by": None, "reason": limit["reason"]}
    gap = round(limit["limit"] - committed, 2)
    over = gap < -0.5
    return {"state": OVER if over else WITHIN, "headroom": None if over else max(gap, 0.0), "over_by": -gap if over else None,
            "reason": None}


async def _position(session: AsyncSession, firm: Firm, household: Household, row: LiquidityBudget | None, committed: float) -> dict:
    if row is None:
        return {"on_file": False, "state": NOT_ASSESSED, "state_label": STATE_LABELS[NOT_ASSESSED], "reason": NO_BUDGET,
                "limit": None, "headroom": None, "over_by": None}
    amount = None if row.amount is None else float(row.amount)
    share = None if row.share is None else float(row.share)
    limit = await _limit(session, firm, household.id, amount, share)
    against = _against(committed, limit)
    return {"on_file": True, "version": row.version, "amount": amount, "share": share,
            "stated": _money(amount) if amount is not None else f"{_pct(share)} of financial assets",
            "accepted_on": row.accepted_on.isoformat(), "document": row.document, "note": row.note, "recorded_by": row.recorded_by,
            "demonstration": str(row.recorded_by).startswith("seed:"), "limit": limit["limit"],
            "financial_assets": limit["financial_assets"], "synthetic": limit["synthetic"], **against,
            "state_label": STATE_LABELS[against["state"]]}


def _totals(commitments: list[dict]) -> dict:
    return {k: round(sum(c[k] for c in commitments), 2) for k in ("commitment", "called", "paid", "uncalled", "unpaid")} | {
        "count": len(commitments), "overdue": sum(c["overdue"] for c in commitments)}


def _may_read(role) -> None:
    if role not in READERS:
        raise IlliquidityError(REFUSED_READ)


async def for_household(session: AsyncSession, household_id, *, firm_id: uuid.UUID, role) -> dict:
    _may_read(role)
    firm = await session.get(Firm, firm_id)
    household = await _household(session, firm, household_id)
    today = firm_time.today(firm)
    base = {"household_id": str(household.id), "household": household.name, "as_of": today.isoformat(),
            "can_record_budget": role in BUDGET_RECORDERS, "can_record_statement": role in STATEMENT_RECORDERS}
    if not applies(firm):
        return {**base, "applies": False, "commitments": [], "message": NOT_INDIA}
    commitments = await _commitments(session, firm.id, household.id, today)
    rows = await budgets(session, firm.id, household.id)
    filed = _standing_statements(await statements(session, firm.id, household.id))
    keys: list[str] = []
    for c in commitments:
        c["memorandum"] = await manager_diligence.aif_terms(session, firm_id=firm.id, fund_name=c["fund"])
        c["tax_statements"] = filed.get(uuid.UUID(c["commitment_id"]), [])
        rule = TAX_RULE.get(c["category"])
        c["tax_rule"] = rule
        if rule and rule not in keys:
            keys.append(rule)
    totals = _totals(commitments)
    now = rows[-1] if rows else None
    return {
        **base, "applies": True, "totals": totals, "commitments": commitments,
        "budget": await _position(session, firm, household, now, totals["commitment"]),
        "history": [{"version": r.version, "accepted_on": r.accepted_on.isoformat(), "document": r.document, "recorded_by": r.recorded_by,
                     "stated": _money(r.amount) if r.amount is not None else f"{_pct(float(r.share))} of financial assets"}
                    for r in reversed(rows)],
        "law": law_figures.cited(keys, today), "note": NOTE, "tax_note": TAX_NOTE, "not_counted": NOT_COUNTED,
    }


async def for_firm(session: AsyncSession, firm_id: uuid.UUID, *, role) -> dict:
    """Every household with an AIF commitment or a budget on file: those over first, then those with no budget."""
    _may_read(role)
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    base = {"household_id": None, "as_of": today.isoformat(), "can_record_budget": role in BUDGET_RECORDERS}
    if not applies(firm):
        return {**base, "applies": False, "households": [], "message": NOT_INDIA}
    named = set((await session.execute(select(AifCommitment.household_id).where(AifCommitment.firm_id == firm.id))).scalars().all())
    named |= set((await session.execute(select(LiquidityBudget.household_id).where(LiquidityBudget.firm_id == firm.id))).scalars().all())
    homes = (await session.execute(select(Household).where(Household.firm_id == firm.id, Household.left_on.is_(None))
                                   .order_by(Household.name))).scalars().all()
    rows = []
    for h in homes:
        if h.id not in named:
            continue
        commitments = await _commitments(session, firm.id, h.id, today)
        on_file = await budgets(session, firm.id, h.id)
        totals = _totals(commitments)
        rows.append({"household_id": str(h.id), "household": h.name, "totals": totals,
                     "budget": await _position(session, firm, h, on_file[-1] if on_file else None, totals["commitment"])})
    order = {OVER: 0, NOT_ASSESSED: 1, WITHIN: 2}
    rows.sort(key=lambda r: (order[r["budget"]["state"]], r["household"]))
    return {**base, "applies": True, "households": rows,
            "counts": {"households": len(rows), "over": sum(1 for r in rows if r["budget"]["state"] == OVER),
                       "no_budget": sum(1 for r in rows if not r["budget"]["on_file"]),
                       "within": sum(1 for r in rows if r["budget"]["state"] == WITHIN)},
            "note": NOTE, "not_counted": NOT_COUNTED}


async def after_commitment(session: AsyncSession, firm: Firm, household_id: uuid.UUID, amount: float = 0.0) -> str:
    """How the household's commitments read against its budget with `amount` more, in one line. Writes nothing."""
    household = await session.get(Household, household_id)
    commitments = await _commitments(session, firm.id, household_id, firm_time.today(firm))
    committed = round(_totals(commitments)["commitment"] + amount, 2)
    rows = await budgets(session, firm.id, household_id)
    p = await _position(session, firm, household, rows[-1] if rows else None, committed)
    if not p["on_file"]:
        return f"{NO_BUDGET}. {_money(committed)} committed to funds on file"
    if p["state"] == NOT_ASSESSED:
        return p["reason"]
    said = f"{_money(committed)} committed of {_money(p['limit'])}"
    if p["state"] == OVER:
        return f"Over budget by {_money(p['over_by'])}: {said}. Nothing is blocked"
    return f"Within budget: {said}, {_money(p['headroom'])} left"


# -- Recording --------------------------------------------------------------------------------------------------------

async def prepare_budget(session: AsyncSession, firm: Firm, role, *, household_id=None, amount=None, share_pct=None, document=None,
                         accepted_on=None, note=None) -> dict:
    """Everything recording would refuse, refused without writing, and how the commitments on file would read."""
    if not applies(firm):
        raise IlliquidityError(NOT_INDIA)
    if role not in BUDGET_RECORDERS:
        raise IlliquidityError("A household's illiquidity budget is recorded by an adviser, from the document the client accepted.")
    household = await _household(session, firm, household_id)
    if household.left_on is not None:
        raise IlliquidityError(f"{household.name} has left the firm; a new budget is not recorded for them.")
    stated = [v not in (None, "") for v in (amount, share_pct)]
    if sum(stated) != 1:
        raise IlliquidityError("Give the budget as the document states it: an amount in rupees, or a share of financial assets "
                               "(share_pct), one of the two. Nothing is assumed.")
    money = _number(amount, "The amount", 0, 1e13) if stated[0] else None
    pct = _number(share_pct, "The share", 0, 100) if stated[1] else None
    share = None if pct is None else round(pct / 100, 5)
    today = firm_time.today(firm)
    day = _day(accepted_on, "the day the client accepted it", today)
    shown = _words(document, 5, 300, "the document that states it and where it is filed")
    said = _words(note, 5, 600, "the note", required=False)
    rows = await budgets(session, firm.id, household.id)
    before = rows[-1] if rows else None
    if before is not None:
        if day < before.accepted_on:
            raise IlliquidityError(f"Version {before.version} was accepted on {before.accepted_on.isoformat()}; a new one is not accepted before it.")
        same = (None if before.amount is None else float(before.amount), None if before.share is None else float(before.share))
        if same == (money, share) and before.accepted_on == day and before.document == shown:
            raise IlliquidityError("That budget is already on file.")
    commitments = await _commitments(session, firm.id, household.id, today)
    committed = _totals(commitments)["commitment"]
    limit = await _limit(session, firm, household.id, money, share)
    return {"household": household, "amount": money, "share": share, "stated": _money(money) if money is not None else
            f"{_pct(share)} of financial assets", "accepted_on": day, "document": shown, "note": said, "before": before,
            "version": (before.version + 1) if before else 1, "committed": committed, "commitments": len(commitments),
            "limit": limit, "against": _against(committed, limit)}


async def record_budget(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> LiquidityBudget:
    ready = await prepare_budget(session, firm, role, **terms)
    row = LiquidityBudget(
        created_at=utcnow(), firm_id=firm.id, household_id=ready["household"].id, version=ready["version"], amount=ready["amount"],
        share=ready["share"], accepted_on=ready["accepted_on"], document=ready["document"], note=ready["note"], recorded_by=by[:200],
        recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="liquidity_budget_recorded", actor=by, content={
        "household_id": str(row.household_id), "version": row.version, "amount": ready["amount"], "share": ready["share"],
        "accepted_on": row.accepted_on.isoformat(), "document": row.document, "note": row.note})
    return row


def _tax_year(value, today: date) -> tuple[str, date]:
    text = str(value or "").strip()
    try:
        start = int(text[:4])
        ok = len(text) == 7 and text[4] == "-" and int(text[5:]) == (start + 1) % 100 and 2000 <= start <= 2200
    except ValueError:
        ok = False
    if not ok:
        raise IlliquidityError("The tax year is written like 2025-26.")
    month, day = markets.MARKETS["IN"].tax_year_starts
    began = date(start, month, day)
    if began > today:
        raise IlliquidityError(f"{text} has not begun.")
    return text, began


def parse_income(value) -> list[dict]:
    import json

    if value in (None, "", []):
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise IlliquidityError("Give the income as a list, each with its head and amount.")
    items = [value] if isinstance(value, dict) else list(value)
    out: dict[str, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            raise IlliquidityError("Give the income as a list, each with its head and amount.")
        head = str(item.get("head") or "").strip().lower().replace("-", "_").replace(" ", "_")
        if head not in INCOME_HEADS:
            raise IlliquidityError(f"A head is one of {', '.join(INCOME_HEADS)}.")
        if head in out:
            raise IlliquidityError(f"{INCOME_HEADS[head]} is given twice: give the statement's total for it.")
        if item.get("amount") in (None, ""):
            raise IlliquidityError(f"Give the amount the statement states for {INCOME_HEADS[head].lower()} (a loss as a negative figure).")
        out[head] = {"head": head, "amount": round(_number(item["amount"], "An income amount", -1e13, 1e13), 2)}
    return [out[h] for h in INCOME_HEADS if h in out]


async def prepare_statement(session: AsyncSession, firm: Firm, role, *, commitment_id=None, tax_year=None, statement=None,
                            issued_on=None, document=None, tax_paid_by_fund=None, tax_deducted=None, income=None, note=None) -> dict:
    if not applies(firm):
        raise IlliquidityError(NOT_INDIA)
    if role not in STATEMENT_RECORDERS:
        raise IlliquidityError("A fund's tax statement is recorded by an adviser, a paraplanner, operations or compliance, from the statement.")
    commitment = await session.get(AifCommitment, _uuid(commitment_id, "commitment"))
    if commitment is None or commitment.firm_id != firm.id:
        raise IlliquidityError("No such fund commitment at this firm.")
    today = firm_time.today(firm)
    year, began = _tax_year(tax_year, today)
    named = _words(statement, 3, 160, "the statement's name, as it is headed")
    issued = _day(issued_on, "the statement's date", today)
    if issued < began:
        raise IlliquidityError(f"A statement for {year} cannot be dated before the year began.")
    shown = _words(document, 5, 300, "where the statement is filed")
    paid = None if tax_paid_by_fund in (None, "") else round(_number(tax_paid_by_fund, "The tax the fund paid", 0, 1e13), 2)
    deducted = None if tax_deducted in (None, "") else round(_number(tax_deducted, "The tax deducted", 0, 1e13), 2)
    heads = parse_income(income)
    if paid is None and deducted is None and not heads:
        raise IlliquidityError("Give at least one figure the statement states: tax paid by the fund, tax deducted, or income by head.")
    said = _words(note, 5, 600, "the note", required=False)
    mine = [r for r in await statements(session, firm.id, commitment.household_id) if r.commitment_id == commitment.id and r.tax_year == year]
    before = mine[-1] if mine else None
    if before is not None:
        if issued < before.issued_on:
            raise IlliquidityError(f"A statement of {before.issued_on.isoformat()} for {year} is on file: a later one stands over it, "
                                   "never an earlier.")
        same = (None if before.tax_paid_by_fund is None else float(before.tax_paid_by_fund),
                None if before.tax_deducted is None else float(before.tax_deducted), before.income or [])
        if issued == before.issued_on and same == (paid, deducted, heads):
            raise IlliquidityError("That statement is already on file.")
    household = await session.get(Household, commitment.household_id)
    return {"commitment": commitment, "household": household, "tax_year": year, "statement": named, "issued_on": issued,
            "document": shown, "tax_paid_by_fund": paid, "tax_deducted": deducted, "income": heads, "note": said, "before": before,
            "seq": (before.seq + 1) if before else 1, "rule": law_figures.get(TAX_RULE[commitment.category], today)}


async def record_statement(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> FundTaxStatement:
    ready = await prepare_statement(session, firm, role, **terms)
    c = ready["commitment"]
    row = FundTaxStatement(
        created_at=utcnow(), firm_id=firm.id, household_id=c.household_id, commitment_id=c.id, tax_year=ready["tax_year"],
        statement=ready["statement"], issued_on=ready["issued_on"], tax_paid_by_fund=ready["tax_paid_by_fund"],
        tax_deducted=ready["tax_deducted"], income=ready["income"], document=ready["document"], note=ready["note"], seq=ready["seq"],
        recorded_by=by[:200], recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="fund_tax_statement_recorded", actor=by, content={
        "household_id": str(row.household_id), "fund": c.fund_name, "investor": c.investor_name, "tax_year": row.tax_year,
        "tax_paid_by_fund": ready["tax_paid_by_fund"], "tax_deducted": ready["tax_deducted"], "income": ready["income"],
        "issued_on": row.issued_on.isoformat(), "document": row.document})
    return row
