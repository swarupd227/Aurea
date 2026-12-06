"""A loan against securities, recorded against its pledge, with its headroom, the fall that reaches a call and the borrow-or-sell sums (B-547,
L200-6 section 8).

`pledges.py` holds which units a lender has a lien on and says nothing of the loan. This holds the loan as its sanction letter states it, added and
never edited (a fresh letter or statement is a second row naming the one it replaces; repayment in full is a `closed` row), beside the pledge it is
secured on:

  the terms      lender, the amount sanctioned, what is drawn and the day it was true, the lender's advance rate, the rate and whether it floats, the
                 loan-to-value at which the lender may call for margin, the sanction day and the document. The advance rate and the call level are
                 the LENDER'S, read off its letter by a person: nothing here assumes one, no RBI margin is read (the anchor map says so), and a loan
                 with no call level recorded has no distance to a call, it is "not assessed".
  the collateral the units still under lien at the same lender's name in the household's accounts, at their real latest price. A pledged line with
                 no real price makes the collateral, and everything worked from it, "not assessed": a synthetic price never stands in.
  headroom       the lower of the sanctioned amount and (advance rate x collateral value), less what is drawn. Negative is a shortfall.
  to a call      the uniform fall in the pledged units' value after which the loan-to-value reaches the recorded call level, at today's prices and
                 what is drawn. It is arithmetic on recorded terms and not a forecast, and a lender may call on its own terms and notice.
  borrow or sell for an amount a household needs, from one holding: the gain and the tax estimate if the units were sold today, the first day the
                 units sold are all long-term (the 12-month clock; `tax_india.long_term_from`), the tax estimate if sold that day at today's price, and
                 the interest the loan would cost to wait, side by side. Laid out, not advised on: which to take is the client's and the adviser's.
  the platform   whether the platform earns on the loan, yes or no, with what and the document it is stated in. Not recorded reads "not recorded"
                 and means nothing else. It is shown to the client with the rest of the loan.

The loan is also the household's debt: recording what is drawn writes (or replaces) a `loan_against_securities` line in the balance sheet, so net
worth counts it once; the pledged units stay in the book at their full value, as `pledges.py` says. Nothing here calls a margin, moves cash, sells or
pledges a unit, or recommends borrowing; no loan on file does not mean there is none.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import balance_sheet, firm_time, markets, pledges, tax_india
from app.core.db import utcnow
from app.core.security import UserRole
from app.models.balance_sheet import BalanceItem
from app.models.graph import Account, Household, Mandate, Person
from app.models.portfolio import Holding, Instrument, TaxLot
from app.models.securities_loan import SecuritiesLoan
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = pledges.RECORDERS
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE, UserRole.OPERATIONS, UserRole.BRANCH_LEADER,
                     UserRole.ADMIN})
DEBT_KIND = "loan_against_securities"
RATE_MAX = 60.0
NOT_MODELLED = ["Surcharge, and a slab rate on a short-term gain on anything but equity", "Losses set against these gains, and losses brought forward",
                "Tax on interest saved by a deduction", "The price moving between today and the day the units turn long-term",
                "A lender's own notice period, its right to change terms, or a call at a level its letter does not state",
                "The cost of the loan beyond the rate: processing fees and charges"]
NOTE = ("What a person recorded from the lender's sanction letter and statement. The advance rate and the margin trigger are the lender's; nothing is "
        "assumed. A fall to a call is arithmetic at today's prices, not a forecast, and the lender may call on its own terms.")


class LoanError(ValueError):
    """This cannot be recorded or worked out, with the reason."""


def applies(firm: Firm | None) -> bool:
    return pledges.applies(firm)


# ── What a person may record ─────────────────────────────────────────────────

def _number(value, label: str, *, above: float | None = None, low: float | None = None, high: float | None = None) -> float:
    try:
        n = float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        raise LoanError(f"Give {label} as a number, as the document states it.") from None
    if n != n or n in (float("inf"), float("-inf")):
        raise LoanError(f"Give {label} as a number, as the document states it.")
    if above is not None and n <= above:
        raise LoanError(f"{label.capitalize()} is more than {above:g}.")
    if low is not None and n < low:
        raise LoanError(f"{label.capitalize()} is not below {low:g}.")
    if high is not None and n > high:
        raise LoanError(f"{label.capitalize()} is not above {high:g}.")
    return n


def _day(value, label: str, today: date) -> date:
    try:
        d = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    except ValueError:
        raise LoanError(f"Give {label} as YYYY-MM-DD.") from None
    if d > today:
        raise LoanError(f"{label.capitalize()} cannot be ahead of today.")
    return d


def _uuid(value, label: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise LoanError(f"Give {label} from the client's page.") from None


def _same_lender(a: str, b: str) -> bool:
    key = lambda s: " ".join((s or "").lower().split())  # noqa: E731
    return key(a) == key(b)


def _check_role(firm: Firm, role) -> None:
    if not applies(firm):
        raise LoanError("A loan against securities is recorded for an Indian firm.")
    if role not in RECORDERS:
        raise LoanError("An adviser, paraplanner or operations records a loan, from the lender's sanction letter.")


async def _rows(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID | None = None) -> list[SecuritiesLoan]:
    stmt = select(SecuritiesLoan).where(SecuritiesLoan.firm_id == firm_id)
    if household_id is not None:
        stmt = stmt.where(SecuritiesLoan.household_id == household_id)
    return list((await session.execute(stmt.order_by(SecuritiesLoan.created_at, SecuritiesLoan.id))).scalars().all())


def standing(rows: list[SecuritiesLoan]) -> list[SecuritiesLoan]:
    """The loans that stand: not replaced by a later row and not closed."""
    gone = {r.supersedes_id for r in rows if r.supersedes_id}
    return [r for r in rows if r.kind == "loan" and r.id not in gone]


async def prepare_loan(session: AsyncSession, firm: Firm, role, *, household_id, lender=None, sanctioned_amount=None, advance_rate=None, interest_rate=None,
                       sanctioned_on=None, document=None, drawn_amount=None, drawn_on=None, margin_call_ltv=None, rate_type=None, person_id=None,
                       platform_earns=None, earning_note=None, earning_document=None, replaces_id=None) -> dict:
    """Every check recording makes, with nothing written. The advance rate comes from the lender's letter and is required: none is assumed."""
    _check_role(firm, role)
    household = await session.get(Household, _uuid(household_id, "the household"))
    if household is None or household.firm_id != firm.id:
        raise LoanError("Household not found.")
    today = firm_time.today(firm)
    person = None
    if person_id not in (None, ""):
        person = await session.get(Person, _uuid(person_id, "the borrower"))
        if person is None or person.household_id != household.id:
            raise LoanError("That person is not in this household.")
    name = (lender or "").strip()
    if len(name) < 2:
        raise LoanError("Name the lender, as its sanction letter does.")
    sanctioned = _number(sanctioned_amount, "the amount sanctioned", above=0)
    advance = _number(advance_rate, "the lender's advance rate, a percentage of the collateral's value", above=0, high=100)
    rate = _number(interest_rate, "the interest rate, a percentage a year", low=0, high=RATE_MAX)
    when = _day(sanctioned_on, "the sanction day", today) if sanctioned_on not in (None, "") else None
    if when is None:
        raise LoanError("Give the day the loan was sanctioned, from its letter.")
    source = (document or "").strip()
    if len(source) < 5:
        raise LoanError("Say where the sanction letter is filed. A figure with no source cannot be taken to a client.")
    replacing = None
    rows = await _rows(session, firm.id, household.id)
    live = standing(rows)
    if replaces_id not in (None, ""):
        rid = _uuid(replaces_id, "the loan to replace")
        replacing = next((r for r in live if r.id == rid), None)
        if replacing is None:
            raise LoanError("The loan to replace is not on file for this household, or it has already been replaced or closed.")
    else:
        twin = next((r for r in live if _same_lender(r.lender, name) and r.sanctioned_on == when), None)
        if twin is not None:
            raise LoanError(f"A loan from {twin.lender} sanctioned that day is already on file. Replace it with the new letter or statement.")
    # A fresh statement is not a new loan: what it does not restate carries over from the one it replaces, and the card says so.
    carried: list[str] = []
    if replacing is not None:
        if rate_type in (None, "") and replacing.rate_type:
            rate_type = replacing.rate_type
            carried.append("rate type")
        if margin_call_ltv in (None, "") and replacing.margin_call_ltv is not None:
            margin_call_ltv = float(replacing.margin_call_ltv)
            carried.append("margin call level")
        if platform_earns in (None, "") and replacing.platform_earns:
            platform_earns, earning_note, earning_document = replacing.platform_earns, replacing.earning_note, replacing.earning_document
            carried.append("whether the platform earns")
    kind_of_rate = (str(rate_type).strip().lower() if rate_type not in (None, "") else None)
    if kind_of_rate not in (None, "fixed", "floating"):
        raise LoanError("The rate is fixed or floating, as the letter says.")
    call = None
    if margin_call_ltv not in (None, ""):
        call = _number(margin_call_ltv, "the loan-to-value at which the lender may call for margin, a percentage", above=0, high=100)
        if call + 1e-9 < advance:
            raise LoanError(f"A call level of {call:g}% is below the advance rate of {advance:g}%, so the lender would call on the first draw. "
                            "Check both against the letter.")
    drawn = drawn_day = None
    if drawn_amount not in (None, ""):
        drawn = _number(drawn_amount, "the amount drawn", low=0)
        if drawn > sanctioned + 1e-9:
            raise LoanError(f"{drawn:,.0f} drawn is more than the {sanctioned:,.0f} sanctioned.")
        if drawn_on in (None, ""):
            raise LoanError("Give the day the drawn figure was true, from the lender's statement.")
        drawn_day = _day(drawn_on, "the day the drawn figure was true", today)
    elif drawn_on not in (None, ""):
        raise LoanError("A day is given with no amount drawn.")
    earns = (str(platform_earns).strip().lower() if platform_earns not in (None, "") else None)
    if earns is not None:
        if earns in ("true", "y"):
            earns = "yes"
        elif earns in ("false", "n"):
            earns = "no"
        if earns not in ("yes", "no"):
            raise LoanError("Whether the platform earns on the loan is yes or no, as a document states it.")
        if len((earning_document or "").strip()) < 5:
            raise LoanError("Say where the document that states whether the platform earns on this loan is filed.")
        if earns == "yes" and len((earning_note or "").strip()) < 3:
            raise LoanError("Say what the platform earns, as that document states it: a fee, a share of the interest, a referral.")
    elif earning_note or earning_document:
        raise LoanError("Say whether the platform earns on the loan, yes or no, with that document.")
    return {"household": household, "person": person, "lender": name, "sanctioned_amount": sanctioned, "advance_rate": advance, "interest_rate": rate,
            "rate_type": kind_of_rate, "margin_call_ltv": call, "sanctioned_on": when, "document": source[:300], "drawn_amount": drawn, "drawn_on": drawn_day,
            "platform_earns": earns, "earning_note": (earning_note or "").strip()[:300] or None, "earning_document": (earning_document or "").strip()[:300] or None,
            "replacing": replacing, "carried": carried, "today": today}


async def _debt_item(session: AsyncSession, household_id: uuid.UUID, label: str, person_id) -> BalanceItem | None:
    return (await session.execute(select(BalanceItem).where(
        BalanceItem.household_id == household_id, BalanceItem.status == "current", BalanceItem.kind == DEBT_KIND, BalanceItem.name == label,
        BalanceItem.person_id == person_id if person_id else BalanceItem.person_id.is_(None)))).scalars().first()


def debt_label(lender: str) -> str:
    return f"{lender} - loan against securities"[:120]


async def record_loan(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_loan(session, firm, role, **terms)
    row = SecuritiesLoan(created_at=utcnow(), firm_id=firm.id, household_id=p["household"].id, person_id=p["person"].id if p["person"] else None, kind="loan",
                         supersedes_id=p["replacing"].id if p["replacing"] else None, lender=p["lender"], sanctioned_amount=p["sanctioned_amount"],
                         drawn_amount=p["drawn_amount"], drawn_on=p["drawn_on"], advance_rate=p["advance_rate"], interest_rate=p["interest_rate"],
                         rate_type=p["rate_type"], margin_call_ltv=p["margin_call_ltv"], sanctioned_on=p["sanctioned_on"], source_document=p["document"],
                         platform_earns=p["platform_earns"], earning_note=p["earning_note"], earning_document=p["earning_document"], recorded_by=by)
    session.add(row)
    await session.flush()
    # What is drawn is the household's debt, counted once in net worth. With none recorded, no debt line is written: no debt on file is not none.
    debt = None
    if p["drawn_amount"]:
        label = debt_label(p["lender"])
        old = await _debt_item(session, p["household"].id, label, row.person_id)
        fields = dict(kind=DEBT_KIND, name=label, amount=p["drawn_amount"], as_of=p["drawn_on"], source_document=f"Loan statement: {p['document']}",
                      person_id=row.person_id, interest_rate=p["interest_rate"] / 100, replaces_id=old.id if old else None)
        debt = (await balance_sheet.record_item(session, p["household"].id, firm_id=firm.id, by=by, **fields))["item_id"]
    elif p["replacing"] is not None:
        old = await _debt_item(session, p["household"].id, debt_label(p["replacing"].lender), p["replacing"].person_id)
        if old is not None:
            await balance_sheet.end_item(session, old.id, firm_id=firm.id, reason="A later letter records nothing drawn", by=by)
    await ledger.append_entry(session, firm_id=firm.id, event_type="securities_loan_recorded", actor=by, content={
        "loan_id": str(row.id), "household_id": str(p["household"].id), "lender": row.lender, "sanctioned_amount": float(row.sanctioned_amount),
        "drawn_amount": float(row.drawn_amount) if row.drawn_amount is not None else None, "advance_rate": float(row.advance_rate),
        "interest_rate": float(row.interest_rate), "margin_call_ltv": float(row.margin_call_ltv) if row.margin_call_ltv is not None else None,
        "platform_earns": row.platform_earns, "document": row.source_document, "replaces": str(row.supersedes_id) if row.supersedes_id else None,
        "debt_item": debt})
    out = await overview(session, firm, household_id=p["household"].id)
    out["recorded_id"] = str(row.id)
    return out


async def prepare_close(session: AsyncSession, firm: Firm, role, *, loan_id, reason=None, document=None) -> dict:
    _check_role(firm, role)
    live = {r.id: r for r in standing(await _rows(session, firm.id))}
    loan = live.get(_uuid(loan_id, "the loan"))
    if loan is None:
        raise LoanError("That loan is not on file, or it has already been replaced or closed.")
    if len((reason or "").strip()) < 3:
        raise LoanError("Say why it no longer stands: repaid, or closed by the lender.")
    if len((document or "").strip()) < 5:
        raise LoanError("Say where the lender's closure or repayment confirmation is filed.")
    return {"loan": loan, "household": await session.get(Household, loan.household_id), "reason": reason.strip()[:255], "document": document.strip()[:300],
            "today": firm_time.today(firm)}


async def close_loan(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_close(session, firm, role, **terms)
    loan = p["loan"]
    row = SecuritiesLoan(created_at=utcnow(), firm_id=firm.id, household_id=loan.household_id, person_id=loan.person_id, kind="closed", supersedes_id=loan.id,
                         lender=loan.lender, sanctioned_amount=loan.sanctioned_amount, advance_rate=loan.advance_rate, interest_rate=loan.interest_rate,
                         sanctioned_on=loan.sanctioned_on, source_document=p["document"], reason=p["reason"], recorded_by=by)
    session.add(row)
    await session.flush()
    old = await _debt_item(session, loan.household_id, debt_label(loan.lender), loan.person_id)
    if old is not None:
        await balance_sheet.end_item(session, old.id, firm_id=firm.id, reason=p["reason"], by=by)
    await ledger.append_entry(session, firm_id=firm.id, event_type="securities_loan_closed", actor=by, content={
        "loan_id": str(loan.id), "household_id": str(loan.household_id), "lender": loan.lender, "reason": p["reason"], "document": p["document"]})
    return await overview(session, firm, household_id=loan.household_id)


# ── What the loan and its collateral give ─────────────────────────────────────

async def _collateral(session: AsyncSession, firm: Firm, loan: SecuritiesLoan, accounts: list[uuid.UUID]) -> dict:
    """The units under lien at this lender, valued at real latest prices. One line with no real price and the value is not assessed."""
    from app.aurea_core.pricing import price_basis
    from app.aurea_core.valuation import latest_prices

    rows = pledges.outstanding(await pledges._rows(session, firm.id, accounts))
    mine = [(r, left) for r, left in rows if left > 1e-9 and _same_lender(r.lender, loan.lender)]
    if not mine:
        return {"lines": [], "value": None, "unpriced": 0, "priced_on": None, "pledged": False}
    instruments = {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.id.in_({r.instrument_id for r, _ in mine})))).scalars().all()}
    prices = await latest_prices(session, firm.id)
    merged: dict[uuid.UUID, dict] = {}
    for r, left in mine:
        line = merged.setdefault(r.instrument_id, {"instrument_id": str(r.instrument_id), "symbol": instruments[r.instrument_id].symbol if r.instrument_id in instruments else None,
                                                   "name": instruments[r.instrument_id].name if r.instrument_id in instruments else None, "units": 0.0})
        line["units"] = round(line["units"] + left, 6)
    value, unpriced, days = 0.0, 0, []
    for iid, line in merged.items():
        row = prices.get(iid)
        if row is None or price_basis(row.source, row.is_real) == "synthetic" or float(row.close) <= 0:
            line.update(price=None, value=None, priced_on=None)
            unpriced += 1
            continue
        line.update(price=float(row.close), value=round(line["units"] * float(row.close), 2), priced_on=row.as_of.isoformat())
        value += line["value"]
        days.append(row.as_of)
    return {"lines": list(merged.values()), "value": None if unpriced else round(value, 2), "unpriced": unpriced,
            "priced_on": min(days).isoformat() if days and not unpriced else None, "pledged": True}


def reading(loan: SecuritiesLoan, collateral: dict) -> dict:
    """Headroom and the fall to a call from the recorded terms and the collateral's real value. Every figure the terms or prices cannot give is
    named in `not_assessed`, never filled in."""
    value = collateral["value"]
    drawn = float(loan.drawn_amount) if loan.drawn_amount is not None else None
    advance = float(loan.advance_rate)
    call = float(loan.margin_call_ltv) if loan.margin_call_ltv is not None else None
    sanctioned = float(loan.sanctioned_amount)
    out: dict = {"collateral_value": value, "drawing_power": None, "limit": None, "headroom": None, "shortfall": None, "ltv_now": None,
                 "call_at_value": None, "fall_to_call_pct": None, "fall_to_call_amount": None, "at_call": None, "fall_to_drawing_power_pct": None}
    missing: list[str] = []
    if not collateral["pledged"]:
        missing.append("no pledge to this lender is on file, so there is no collateral to value")
    elif value is None:
        missing.append("a pledged line has no real price")
    else:
        out["drawing_power"] = round(advance / 100 * value, 2)
        out["limit"] = round(min(out["drawing_power"], sanctioned), 2)
    if drawn is None:
        missing.append("what is drawn is not recorded")
    if out["limit"] is not None and drawn is not None:
        gap = round(out["limit"] - drawn, 2)
        out["headroom"], out["shortfall"] = max(gap, 0.0), max(-gap, 0.0)
    if value and drawn is not None:
        out["ltv_now"] = round(drawn / value * 100, 4)
        if drawn > 0:
            at_limit = drawn / (advance / 100)
            out["fall_to_drawing_power_pct"] = round(max(1 - at_limit / value, 0.0) * 100, 4)
    if call is None:
        missing.append("the lender's margin call level is not recorded")
    elif value and drawn is not None:
        if drawn <= 0:
            out["at_call"] = False
        else:
            at = drawn / (call / 100)
            out["call_at_value"] = round(at, 2)
            out["at_call"] = at >= value
            out["fall_to_call_pct"] = round(max(1 - at / value, 0.0) * 100, 4)
            out["fall_to_call_amount"] = round(max(value - at, 0.0), 2)
    out["not_assessed"] = missing
    return out


def _loan_view(loan: SecuritiesLoan, collateral: dict, names: dict, today: date) -> dict:
    earns = loan.platform_earns
    return {"id": str(loan.id), "household_id": str(loan.household_id), "borrower": names.get(loan.person_id), "person_id": str(loan.person_id) if loan.person_id else None,
            "lender": loan.lender, "sanctioned_amount": float(loan.sanctioned_amount), "drawn_amount": float(loan.drawn_amount) if loan.drawn_amount is not None else None,
            "drawn_on": loan.drawn_on.isoformat() if loan.drawn_on else None, "advance_rate": float(loan.advance_rate), "interest_rate": float(loan.interest_rate),
            "rate_type": loan.rate_type, "margin_call_ltv": float(loan.margin_call_ltv) if loan.margin_call_ltv is not None else None,
            "sanctioned_on": loan.sanctioned_on.isoformat(), "document": loan.source_document, "recorded_by": loan.recorded_by,
            "platform": {"recorded": earns is not None, "earns": earns, "what": loan.earning_note, "document": loan.earning_document,
                         "label": ("The platform earns on this loan" if earns == "yes" else "The platform does not earn on this loan" if earns == "no"
                                   else "Not recorded whether the platform earns on this loan")},
            "collateral": collateral, **reading(loan, collateral), "replaces": str(loan.supersedes_id) if loan.supersedes_id else None}


async def _names(session: AsyncSession, rows: list[SecuritiesLoan]) -> dict:
    ids = {r.person_id for r in rows if r.person_id}
    if not ids:
        return {}
    return {p.id: p.full_name for p in (await session.execute(select(Person).where(Person.id.in_(ids)))).scalars().all()}


async def overview(session: AsyncSession, firm: Firm, *, household_id: uuid.UUID | None = None) -> dict:
    """The loans that stand, with their collateral and what it gives. Written by nobody here: a read."""
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "loans": []}
    from app.aurea_core.performance import household_account_ids

    rows = await _rows(session, firm.id, household_id)
    live = standing(rows)
    names = await _names(session, live)
    accounts: dict[uuid.UUID, list[uuid.UUID]] = {}
    loans = []
    for loan in live:
        if loan.household_id not in accounts:
            accounts[loan.household_id] = await household_account_ids(session, loan.household_id, firm_id=firm.id) or []
        loans.append(_loan_view(loan, await _collateral(session, firm, loan, accounts[loan.household_id]), names, today))
    households = {h.id: h.name for h in (await session.execute(select(Household).where(Household.id.in_({r.household_id for r in live} or [uuid.uuid4()])))).scalars().all()}
    for v in loans:
        v["household"] = households.get(uuid.UUID(v["household_id"]))
    loans.sort(key=lambda v: (v["household"] or "", v["lender"]))
    closed = [{"id": str(r.id), "lender": r.lender, "closed_on": r.created_at.date().isoformat() if r.created_at else None, "reason": r.reason, "document": r.source_document,
               "household_id": str(r.household_id)} for r in rows if r.kind == "closed"]
    return {"applies": True, "as_of": today.isoformat(), "loans": loans, "closed": closed, "earning": sum(1 for v in loans if v["platform"]["earns"] == "yes"),
            "earning_not_recorded": sum(1 for v in loans if not v["platform"]["recorded"]), "note": NOTE, "not_modelled": NOT_MODELLED}


def for_client(view: dict) -> dict:
    """A loan as its borrower reads it: the terms, what the units are worth, the headroom, the fall to a call and whether the platform earns on it. Not who
    recorded it, not its documents, and not the collateral's lines by name."""
    keys = ("id", "lender", "borrower", "sanctioned_amount", "drawn_amount", "drawn_on", "advance_rate", "interest_rate", "rate_type", "margin_call_ltv",
            "sanctioned_on", "collateral_value", "drawing_power", "headroom", "shortfall", "ltv_now", "fall_to_call_pct", "at_call", "not_assessed")
    out = []
    for v in view.get("loans", []):
        row = {k: v.get(k) for k in keys}
        row["collateral"] = [{"symbol": c["symbol"], "name": c["name"], "units": c["units"], "value": c.get("value"), "priced_on": c.get("priced_on")}
                             for c in v["collateral"]["lines"]]
        row["platform"] = {"recorded": v["platform"]["recorded"], "earns": v["platform"]["earns"], "what": v["platform"]["what"], "label": v["platform"]["label"]}
        out.append(row)
    return {"applies": view.get("applies", False), "as_of": view.get("as_of"), "loans": out}


async def for_household_client(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> dict:
    return for_client(await overview(session, firm, household_id=household_id))


# ── Borrow or sell ────────────────────────────────────────────────────────────

def _estimate(gains: dict, exempt_left: float | None) -> dict:
    """The tax on a sale's gains at the statutory rates, before surcharge and before any loss is set off. Equity long-term gain takes the exemption
    still left where it is known, and none where it is not. A short-term gain that is not equity is slab-taxed and needs a rate nobody here has."""
    st_eq = max(gains.get(tax_india.ST_EQUITY, 0.0), 0.0)
    lt_eq = max(gains.get(tax_india.LT_EQUITY, 0.0) - (exempt_left or 0.0), 0.0)
    lt_other = max(gains.get(tax_india.LT_OTHER, 0.0), 0.0)
    slab = max(gains.get(tax_india.ST_SLAB, 0.0), 0.0)
    amount = (st_eq * tax_india.RATE_ST_EQUITY + lt_eq * tax_india.RATE_LT + lt_other * tax_india.RATE_LT) * (1 + tax_india.CESS)
    return {"amount": round(amount, 2), "slab_gain_not_assessed": round(slab, 2) if slab > 0 else None, "exemption_applied": round(exempt_left or 0.0, 2)}


async def compare(session: AsyncSession, firm: Firm, role, *, loan_id, account_id, instrument, amount) -> dict:
    """Raising `amount` from one holding two ways, laid out side by side. Writes nothing and advises nothing."""
    from app.aurea_core import gain_budget, orders as order_engine
    from app.aurea_core.valuation import latest_prices
    from app.aurea_core.pricing import price_basis
    from app.conduit.execution import lot_method_for_firm

    if not applies(firm):
        raise LoanError("A loan against securities is read for an Indian firm.")
    if role not in READERS:
        raise LoanError("A client's own loan is read from their page; the comparison is the adviser's.")
    today = firm_time.today(firm)
    need = _number(amount, "the amount to raise", above=0)
    loan = next((r for r in standing(await _rows(session, firm.id)) if r.id == _uuid(loan_id, "the loan")), None)
    if loan is None:
        raise LoanError("That loan is not on file, or it has already been replaced or closed.")
    account = await session.get(Account, _uuid(account_id, "the account"))
    if account is None or account.firm_id != firm.id:
        raise LoanError("Account not found.")
    from app.aurea_core.performance import household_account_ids

    if account.id not in (await household_account_ids(session, loan.household_id, firm_id=firm.id) or []):
        raise LoanError("That account is not in the loan's household.")
    ref = (instrument or "").strip()
    inst = (await session.execute(select(Instrument).where(Instrument.firm_id == firm.id, Instrument.symbol == ref.upper()))).scalars().first() if ref else None
    if inst is None:
        raise LoanError(f"No instrument {ref!r} on file at this firm.")
    holding = (await session.execute(select(Holding).where(Holding.account_id == account.id, Holding.instrument_id == inst.id))).scalar_one_or_none()
    held = float(holding.quantity) if holding else 0.0
    row = (await latest_prices(session, firm.id)).get(inst.id)
    price = float(row.close) if row is not None and price_basis(row.source, row.is_real) != "synthetic" and float(row.close) > 0 else None
    out: dict = {"applies": True, "as_of": today.isoformat(), "loan_id": str(loan.id), "lender": loan.lender, "account": account.name, "symbol": inst.symbol,
                 "amount": need, "rate": float(loan.interest_rate), "rate_type": loan.rate_type, "units_held": held, "price": price,
                 "priced_on": row.as_of.isoformat() if price else None, "not_modelled": NOT_MODELLED, "not_assessed": []}
    if price is None:
        out["not_assessed"].append("no real price for this instrument, so the units to sell and their gain are not worked out")
        return out
    units = round(need / price, 6)
    out["units_to_sell"] = units
    pledged = await pledges.pledged_units(session, firm.id, account.id, inst.id)
    out["pledged_units"] = pledged
    if units > held + 1e-9:
        out["not_assessed"].append(f"{held:g} units are held and {units:g} would be needed")
        return out
    out["pledged_note"] = (f"{pledged:g} of these units are under lien; the lender must release any that are sold." if pledged > 0 else None)
    lots = list((await session.execute(select(TaxLot).join(Holding, Holding.id == TaxLot.holding_id).where(
        Holding.firm_id == firm.id, Holding.account_id == account.id, Holding.instrument_id == inst.id))).scalars().all())
    klass = tax_india.tax_class_of(inst)
    from decimal import Decimal

    try:
        consumed = order_engine._relieve(lots, Decimal(str(units)), lot_method_for_firm(firm))[0]
    except order_engine.SettlementError:
        out["not_assessed"].append("the tax lots do not cover these units, so the gain and the clock are not worked out")
        return out
    order = [{"side": "sell", "account_id": str(account.id), "instrument_id": str(inst.id), "quantity": units, "est_price": price}]
    gains_now, missing = await gain_budget.order_gains(session, firm, order, today=today)
    if missing:
        out["not_assessed"].append("the gain could not be worked out from the lots")
        return out
    turns = [(tax_india.long_term_from(klass, lot.acquired_on), float(q)) for lot, q, _ in consumed]
    never = any(day is None for day, _ in turns)
    short = [(day, q) for day, q in turns if day is None or day > today]
    exempt_left = None
    mandate = await session.get(Mandate, account.mandate_id) if account.mandate_id else None
    if mandate is not None and (mandate.person_id or mandate.entity_id):
        try:
            view = await gain_budget.position(session, firm, person_id=mandate.person_id, entity_id=mandate.entity_id)
            exempt_left = (view.get("exemption") or {}).get("left")
        except Exception:     # a taxpayer the budget cannot read: the exemption is then not applied
            exempt_left = None
    out["clock"] = {"short_term_units": round(sum(q for _, q in short), 6), "all_long_term_on": None, "wait_days": 0, "never_long_term": never,
                    "lots": [{"units": round(q, 6), "acquired_on": lot.acquired_on.isoformat(), "long_term_from": day.isoformat() if day else None}
                             for (lot, q, _), (day, _) in zip(consumed, turns)]}
    sell_now = {"gains": gains_now, "tax": _estimate(gains_now, exempt_left)}
    out["sell_now"] = sell_now
    out["exemption_left"] = exempt_left
    if never or not short:
        out["wait"] = None
        out["not_assessed"].append("every lot is already long-term, so there is no clock to wait on" if not short and not never
                                   else "a lot of this class never turns long-term, so waiting changes nothing")
    else:
        last = max(day for day, _ in short if day)
        wait_days = (last - today).days
        gains_later, _ = await gain_budget.order_gains(session, firm, order, today=last)
        tax_later = _estimate(gains_later, exempt_left)
        interest = round(need * float(loan.interest_rate) / 100 * wait_days / 365, 2)
        out["clock"].update(all_long_term_on=last.isoformat(), wait_days=wait_days)
        saved = round(sell_now["tax"]["amount"] - tax_later["amount"], 2)
        out["wait"] = {"sell_on": last.isoformat(), "gains": gains_later, "tax": tax_later, "tax_saved": saved, "interest_to_wait": interest,
                       "net_of_interest": round(saved - interest, 2),
                       "basis": "Borrowing the whole amount until that day at the loan's recorded rate, then selling at today's price. The price is held flat."}
    headroom = None
    collateral = await _collateral(session, firm, loan, await household_account_ids(session, loan.household_id, firm_id=firm.id) or [])
    view = reading(loan, collateral)
    headroom = view["headroom"]
    out["borrow"] = {"headroom": headroom, "covers": None if headroom is None else headroom + 1e-9 >= need,
                     "headroom_not_assessed": headroom is None}
    out["note"] = "Laid out, not advised on. Which to take is the client's and their adviser's; both have costs this does not model."
    return out
