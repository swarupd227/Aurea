"""Prove XIRR and TWRR are both given, labelled, and only where they stand (B-507).

A dated-flow book matches an XIRR worked by hand beside its TWRR; a window under a year is not annualised and not called
XIRR; a month sold out of keeps its money in the money-weighted return; the firm's return policy suppresses a young or
small return and is recorded once, with a reason, by compliance or research; a goal has a figure only where accounts or a
recorded share name it; each held scheme's CAGR or absolute return stands beside the household's own return in it, on real
NAVs only; and nothing is given on a part history. Every expected figure is worked by hand.

Runs against throwaway SQLite databases.

    python -m tests.verify_returns
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import core as core_api
from app.aurea_core import firm_time, performance, return_measures
from app.aurea_core.analytics import portfolio as analytics_portfolio
from app.aurea_core.graph import household_brain
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import MarketType, UserRole
from app.models.graph import Account, Goal, Household, Mandate, Person
from app.models.household_policy import GoalPortfolio, HouseholdPolicy
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TaxLot, Transaction
from app.models.price_history import PriceHistoryPoint, PriceImport
from app.models.return_policy import ReturnPolicy
from app.models.sip import Sip
from app.models.tenant import Firm
from app.models.governance import LedgerEntry

PASS, FAIL = [], []


def check(label: str, got, want, tol: float = 0.00005) -> None:
    if isinstance(want, float) and got is not None:
        ok = abs(float(got) - want) < tol
    else:
        ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except ExecutorError as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:100]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def when(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)


def month_ends(first: date, last: date) -> list[date]:
    """Every month-end from `first`'s month, with `last` standing for its own month."""
    out, d = [], first
    while (d.year, d.month) < (last.year, last.month):
        out.append((d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1))
        d = out[-1] + timedelta(days=1)
    return [*out, last]


class Book:
    def __init__(self, s, firm: Firm):
        self.s, self.firm = s, firm

    @classmethod
    async def new(cls, s, slug: str) -> "Book":
        firm = Firm(id=uuid.uuid4(), name=slug, slug=slug, jurisdiction="IN", base_currency="INR")
        s.add(firm)
        await s.flush()
        return cls(s, firm)

    async def household(self, name: str) -> Household:
        home = Household(id=uuid.uuid4(), firm_id=self.firm.id, name=f"{name} family")
        self.s.add(home)
        await self.s.flush()
        return home

    async def account(self, name: str, home: Household, model: ModelPortfolio | None = None) -> Account:
        person = Person(id=uuid.uuid4(), firm_id=self.firm.id, household_id=home.id, full_name=name)
        self.s.add(person)
        await self.s.flush()
        mandate = Mandate(id=uuid.uuid4(), firm_id=self.firm.id, person_id=person.id, name=name, mandate_type="advisory",
                          suitability={}, constraints={}, model_portfolio_id=model.id if model else None)
        self.s.add(mandate)
        await self.s.flush()
        account = Account(id=uuid.uuid4(), firm_id=self.firm.id, mandate_id=mandate.id, name=name, currency="INR",
                          cash_balance=D(0), custodian="Custody Co")
        self.s.add(account)
        await self.s.flush()
        return account

    async def instrument(self, symbol: str, closes=(), *, source: str = "yahoo", real: bool = True,
                         scheme: bool = False) -> Instrument:
        inst = Instrument(id=uuid.uuid4(), firm_id=self.firm.id, symbol=symbol, name=f"{symbol} name", asset_class="equity",
                          market_type=MarketType.PUBLIC, currency="INR",
                          values_tags={"amfi_code": str(abs(hash(symbol)) % 10**6), "fund_plan": "direct"} if scheme else {})
        self.s.add(inst)
        await self.s.flush()
        for day, close in closes:
            await self.price(inst, day, close, source=source, real=real)
        return inst

    async def price(self, inst: Instrument, day: date, close, *, source: str = "yahoo", real: bool = True) -> None:
        self.s.add(Price(firm_id=self.firm.id, instrument_id=inst.id, as_of=day, close=D(str(close)), currency="INR",
                         source=source, is_real=real, created_at=when(day), updated_at=when(day)))
        await self.s.flush()

    async def hold(self, account: Account, inst: Instrument, qty, value, lots=()) -> Holding:
        h = Holding(id=uuid.uuid4(), firm_id=self.firm.id, account_id=account.id, instrument_id=inst.id, quantity=D(str(qty)),
                    market_value=D(str(value)), cost_basis=D(str(value)))
        self.s.add(h)
        await self.s.flush()
        for acquired, units, cost in lots:
            self.s.add(TaxLot(firm_id=self.firm.id, holding_id=h.id, quantity=D(str(units)), cost_per_unit=D(str(cost)),
                              acquired_on=acquired))
        await self.s.flush()
        return h

    async def txn(self, account: Account, inst: Instrument, kind: str, qty, amount, day: date, **lineage) -> None:
        self.s.add(Transaction(firm_id=self.firm.id, account_id=account.id, instrument_id=inst.id, txn_type=kind,
                               quantity=D(str(qty)), price=D(str(round(amount / qty, 6) if qty else 0)),
                               amount=D(str(amount)), trade_date=day, lineage=lineage))
        await self.s.flush()

    async def user(self, role: UserRole) -> ToolExecutors:
        user = User(id=uuid.uuid4(), firm_id=self.firm.id, email=f"{role.value}@{self.firm.slug}", full_name=role.value,
                    role=role, hashed_password="x")
        self.s.add(user)
        await self.s.flush()
        return ToolExecutors(self.s, user.id, role, self.firm.id)

    async def perf(self, *accounts: Account, **kw) -> dict:
        return await performance.performance_for_accounts(self.s, [a.id for a in accounts], firm_id=self.firm.id,
                                                          with_flows=True, **kw)

    async def view(self, home: Household) -> dict:
        return await return_measures.household_view(self.s, home.id, firm_id=self.firm.id)


# Two years, 365 days each: 31 Dec 2022, 31 Dec 2023, 30 Dec 2024.
D0, D1, D2 = date(2022, 12, 31), date(2023, 12, 31), date(2024, 12, 30)


def two_year_closes(first=100, last=115.5):
    """Flat at `first` up to the second purchase, `last` at the end."""
    days = month_ends(D0, D2)
    return [(d, first if d <= D1 else last) for d in days]


async def two_buys(b: Book, account: Account, inst: Instrument, *, sip: bool = False) -> None:
    """100 units bought on D0 and 100 on D1, 10,000 each; worth 23,100 on D2."""
    await b.txn(account, inst, "buy", 100, 10000, D0)
    await b.txn(account, inst, "buy", 100, 10000, D1, **({"order_id": "sip-order-1"} if sip else {}))
    await b.hold(account, inst, 200, 23100, lots=[(D0, 100, 100), (D1, 100, 100)])


# -- XIRR and TWRR -------------------------------------------------------------------------------------------------------

async def hand_worked(Session) -> None:
    print("\n=== Pure measures, worked by hand ===")
    flows = [(D0, -1000.0), (D1, -1000.0), (D2, 2310.0)]
    # 1000x^2 + 1000x = 2310, x = 1.1
    check("XIRR of 1000, then 1000, worth 2310 after two years of 365 days", return_measures.money_weighted(flows, 730), 0.10)
    check("the same under a year is the window's own return, not a year's rate",
          return_measures.money_weighted([(D0, -1000.0), (D0 + timedelta(days=181), 1050.0)], 181), 0.05)
    check("from 365 days a figure is a year's rate", (return_measures.annualises(364), return_measures.annualises(365)), (False, True))
    check("what each is called", (return_measures.labels(730), return_measures.labels(181)),
          (("XIRR, a year", "TWRR, a year", "CAGR, a year"),
           ("Absolute return, money-weighted (not annualised)", "TWRR (not annualised)", "Absolute return")))
    check("a sharp short window still prices", return_measures.money_weighted([(D0, -100.0), (D0 + timedelta(days=20), 140.0)], 20), 0.4)
    # B-630: a window chaining to a total loss or worse is not a figure, and says why, rather than raising.
    check("a loss beyond all of it is no figure", (return_measures.over_window(-1.2, 400), return_measures.over_window(-1.0, 100)), (None, None))
    lost = return_measures.window_figure("TWRR, a year", -1.2, 400)
    check("  and the figure says why", (lost["status"], lost["reasons"]), (return_measures.NOT_ASSESSED, [return_measures.BELOW_TOTAL_LOSS]))
    check("  an ordinary loss still annualises", return_measures.over_window(-0.19, 730), 0.9 ** 1 - 1.0)

    async with Session() as s:
        b = await Book.new(s, "twoyears")
        home = await b.household("Rao")
        account = await b.account("Rao", home)
        inst = await b.instrument("BOOK", two_year_closes())
        await two_buys(b, account, inst, sip=True)
        s.add(Sip(firm_id=b.firm.id, account_id=account.id, instrument_id=inst.id, amount=D(10000), day_of_month=5,
                  starts_on=D0, evidence_ref="registration", recorded_by="x",
                  history=[{"month": "2023-12", "status": "bought", "order_id": "sip-order-1"}]))
        await s.flush()

        print("\n=== The household: XIRR beside TWRR, with the gap ===")
        r = await performance.household_performance(s, home.id, firm_id=b.firm.id)
        x = r["returns"]
        check("the window", (x["from"], x["to"], x["days"], x["annualised"]), (D0.isoformat(), D2.isoformat(), 730, True))
        check("XIRR, labelled, matches the hand-worked 10%", (x["money"]["label"], x["money"]["status"], x["money"]["value"]),
              ("XIRR, a year", "assessed", 0.10))
        # 15.5% over two years: sqrt(1.155) - 1
        check("TWRR, labelled, is the path of the holding", (x["time"]["label"], x["time"]["value"]), ("TWRR, a year", round(1.155 ** 0.5 - 1, 6)))
        check("the gap is the timing: money arrived before the rise", x["gap"], 0.10 - (1.155 ** 0.5 - 1))
        m = x["moved"]
        check("the dated money", (m["opening_value"], m["money_in"], m["money_out"], m["closing_value"], m["purchases"], m["added_share"]),
              (10000.0, 10000.0, 0.0, 23100.0, 1, 0.5))
        check("the SIP instalment among them, from its own order and counted once", (m["sip_instalments"], m["sip_amount"]), (1, 10000.0))
        check("the engine's own figures are unchanged", (r["twr"], r["mwr"]["annualised"]), (0.155, 0.1))
        check("the engine returns no dated amounts unless asked", "flows" in r, False)
        check("with no policy recorded nothing is suppressed", (r["suppressed"], r["return_policy"]), ([], None))

        print("\n=== A pro-rata part of an account: the same rate on that share of the money ===")
        half = await b.perf(account, shares={account.id: 0.5})
        check("half the money", (half["start_value"], half["end_value"]), (5000.0, 11550.0))
        check("at the same rate", (half["twr"], half["mwr"]["annualised"]), (0.155, 0.1))

    async with Session() as s:
        print("\n=== Under a year: not annualised ===")
        b = await Book.new(s, "young")
        home = await b.household("Iyer")
        account = await b.account("Iyer", home)
        days = month_ends(date(2024, 3, 31), date(2024, 9, 29))          # 182 days; 30 June is half way
        mid = date(2024, 6, 30)
        inst = await b.instrument("HALF", [(d, 107.625 if d == days[-1] else 100) for d in days])
        await b.txn(account, inst, "buy", 100, 10000, mid)
        await b.hold(account, inst, 200, 21525, lots=[(date(2020, 1, 1), 100, 50), (mid, 100, 100)])
        x = (await performance.household_performance(s, home.id, firm_id=b.firm.id))["returns"]
        # 10000y^2 + 10000y = 21525, y = 1.05, so 10.25% over the window
        check("the money-weighted figure is the window's own", (x["days"], x["annualised"], x["money"]["value"]), (182, False, 0.1025))
        check("it is not called XIRR", x["money"]["label"], "Absolute return, money-weighted (not annualised)")
        check("TWRR is not annualised either", (x["time"]["label"], x["time"]["value"]), ("TWRR (not annualised)", 0.0762))

    async with Session() as s:
        print("\n=== A month sold out of keeps its money in the money-weighted return ===")
        b = await Book.new(s, "soldout")
        home = await b.household("Nair")
        account = await b.account("Nair", home)
        m = [date(2024, 1, 31), date(2024, 2, 29), date(2024, 3, 31), date(2024, 4, 30), date(2024, 5, 31)]
        inst = await b.instrument("EXIT", list(zip(m, (100, 100, 120, 100, 110))))
        sold, back = date(2024, 3, 2), date(2024, 4, 15)
        await b.txn(account, inst, "sell", 100, 12000, sold)
        await b.txn(account, inst, "buy", 100, 10000, back)
        await b.hold(account, inst, 100, 11000, lots=[(back, 100, 100)])
        r = await b.perf(account)
        check("the month sold out of measures nothing", r["disclosures"]["periods_skipped"] >= 1, True)
        check("its sale is still among the dated amounts", [f["amount"] for f in r["flows"] if f["on"] == sold.isoformat()], [12000.0])
        hand = performance._irr([(m[0], -10000.0), (sold, 12000.0), (back, -10000.0), (m[-1], 11000.0)])
        check("and the money-weighted return prices every one", r["mwr"]["annualised"], round(hand, 4), 0.0002)
        check("which is a gain, not the loss a dropped sale would read as", r["mwr"]["period"] > 0, True)


# -- Part histories ------------------------------------------------------------------------------------------------------

async def part_history(Session) -> None:
    async with Session() as s:
        print("\n=== No figure on a part history ===")
        b = await Book.new(s, "part")
        home = await b.household("Flat")
        account = await b.account("Flat", home)
        inst = await b.instrument("BOOK", two_year_closes())
        await two_buys(b, account, inst)
        dark = await b.instrument("DARK")
        await b.hold(account, dark, 10, 5000)
        r = await performance.household_performance(s, home.id, firm_id=b.firm.id)
        x = r["returns"]
        check("a holding with no price history: XIRR not assessed, and named",
              (x["money"]["status"], x["money"]["value"], "DARK" in x["money"]["reasons"][0]), ("not_assessed", None, True))
        check("no gap beside it", x["gap"], None)
        check("the engine still holds it flat and names it", (r["disclosures"]["unpriced_flat_symbols"], r["twr"] is not None), (["DARK"], True))

        other = await b.household("Calls")
        acc = await b.account("Calls", other)
        fund = await b.instrument("CALL", two_year_closes())
        await two_buys(b, acc, fund)
        await b.txn(acc, fund, "capital_call", 0, 500, date(2024, 5, 10))
        x = (await performance.household_performance(s, other.id, firm_id=b.firm.id))["returns"]
        check("a ledger line read as no money flow: not assessed, and named",
              (x["money"]["status"], x["money"]["reasons"]), ("not_assessed", ["ledger lines not read as money flows: CALL (capital call)"]))

        free = await b.household("Free")
        acc = await b.account("Free", free)
        gift = await b.instrument("GIFT", two_year_closes())
        await b.txn(acc, gift, "buy", 100, 10000, D0)
        await b.hold(acc, gift, 200, 23100, lots=[(D0, 100, 100), (D1, 100, 0)])
        x = (await performance.household_performance(s, free.id, firm_id=b.firm.id))["returns"]
        check("units with no cost on file are not a purchase for nothing", (x["money"]["status"], x["money"]["reasons"]),
              ("not_assessed", ["acquired with no cost on file: GIFT"]))

        empty = await b.household("Nothing")
        x = (await performance.household_performance(s, empty.id, firm_id=b.firm.id))["returns"]
        check("nothing measured: both not assessed", (x["money"]["status"], x["time"]["status"], x["moved"]),
              ("not_assessed", "not_assessed", None))


# -- The return policy ---------------------------------------------------------------------------------------------------

async def policy(Session) -> None:
    async with Session() as s:
        print("\n=== The firm's return policy: recorded once, with a reason, by compliance or research ===")
        b = await Book.new(s, "policy")
        other = await Book.new(s, "elsewhere")
        model = ModelPortfolio(id=uuid.uuid4(), firm_id=b.firm.id, name="M", benchmark_symbol="NIF")
        s.add(model)
        home = await b.household("Das")
        account = await b.account("Das", home, model)
        days = month_ends(date(2024, 3, 31), date(2024, 9, 30))
        inst = await b.instrument("HALF", [(d, 105 if d == days[-1] else 100) for d in days])
        await b.instrument("NIF", [(d, 100) for d in days])
        await b.txn(account, inst, "buy", 100, 10000, days[0])
        await b.hold(account, inst, 100, 10500, lots=[(days[0], 100, 100)])

        compliance = await b.user(UserRole.COMPLIANCE)
        research = await b.user(UserRole.RESEARCH_CIO)
        adviser = await b.user(UserRole.ADVISER)
        ask = {"min_months": 12, "reason": "A shorter window misleads, by our measurement policy"}
        for name in ("read_return_policy", "record_return_policy", "read_performance"):
            check(f"{name} is a tool no client holds", UserRole.CLIENT in TOOLS[name].roles_required, False)
        check("recording stops for a Confirm", TOOLS["record_return_policy"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
        check("  held by compliance and research only", sorted(str(r.value) for r in TOOLS["record_return_policy"].roles_required),
              ["compliance", "research_cio"])

        async def rows() -> int:
            return (await s.execute(select(func.count()).select_from(ReturnPolicy))).scalar()

        card = {r["label"]: r["value"] for r in (await compliance.preview_change("record_return_policy", ask))["rows"]}
        check("the card says what stands, what it becomes and why", (card["Stands"], card["Becomes"], card["Reason"]),
              ("none recorded: nothing is suppressed", "shown from 12 month(s)", ask["reason"]))
        check("showing it writes nothing", await rows(), 0)
        for role in (UserRole.ADVISER, UserRole.PORTFOLIO_TEAM, UserRole.OPERATIONS, UserRole.ADMIN):
            who = await b.user(role) if role != UserRole.ADVISER else adviser
            await refused(f"{role.value} recording", who.record_return_policy(ask), "compliance or research")
            await refused(f"{role.value}'s card", who.preview_change("record_return_policy", ask), "compliance or research")
        await refused("no reason", compliance.preview_change("record_return_policy", {"min_months": 12, "reason": " "}), "say why")
        await refused("no figure", compliance.preview_change("record_return_policy", {"reason": ask["reason"]}), "minimum months")
        await refused("less than nothing", compliance.preview_change("record_return_policy", {**ask, "min_months": -1}), "nothing or more")
        await refused("part of a month", compliance.preview_change("record_return_policy", {**ask, "min_months": 1.5}), "whole number")
        await refused("nothing to change", compliance.preview_change("record_return_policy", {**ask, "min_months": 0}), "nothing changes")
        check("still nothing written", await rows(), 0)

        before = await performance.household_performance(s, home.id, firm_id=b.firm.id)
        check("before it, the young return is shown", (before["returns"]["money"]["value"], before["twr"]), (0.05, 0.05))
        await compliance.record_return_policy(ask)
        check("recorded once, on the ledger", (await rows(), (await s.execute(select(func.count()).select_from(LedgerEntry).where(
            LedgerEntry.event_type == "return_policy_recorded"))).scalar()), (1, 1))
        await refused("the same again", compliance.record_return_policy(ask), "nothing changes")

        print("\n=== Below the policy reads suppressed ===")
        r = await performance.household_performance(s, home.id, firm_id=b.firm.id)
        x = r["returns"]
        check("both returns suppressed, with why",
              (x["money"]["status"], x["time"]["status"], x["money"]["value"], x["time"]["value"], x["gap"], x["moved"]),
              ("suppressed", "suppressed", None, None, None, None))
        check("  the reason", x["suppressed"], ["window of 6 month(s); the return policy shows from 12"])
        check("  no other figure leaks it", (r["twr"], r["mwr"], r["periods"], r["attribution"], r["alpha"]),
              (None, None, [], [], None))
        check("  the policy is named", (r["return_policy"]["min_months"], r["return_policy"]["recorded_by"]), (12, "compliance"))
        route = await core_api.household_performance(home.id, user=User(role=UserRole.ADVISER), firm=b.firm, db=s)
        check("the page's route reads the same", (route["returns"]["money"]["status"], route["twr"]), ("suppressed", None))
        said = (await adviser.read_performance({"household_id": str(home.id)}))["message"]
        check("the conversation says suppressed and gives no figure", ("suppressed" in said, "5.00%" in said, "Alpha" in said.split("(")[0]),
              (True, False, False))
        compared = await analytics_portfolio._against_benchmarks(s, b.firm.id, [await household_brain(s, home.id, firm_id=b.firm.id)])
        check("analytics shows none either", [(c["return"], c["not_compared"]) for c in compared], [(None, "return_suppressed")])

        await asyncio.sleep(0.01)
        await research.record_return_policy({"min_months": 6, "reason": "The firm now shows a half year"})
        x = (await performance.household_performance(s, home.id, firm_id=b.firm.id))["returns"]
        check("at the months it is shown again", (x["money"]["status"], x["money"]["value"]), ("assessed", 0.05))

        await asyncio.sleep(0.01)
        await compliance.record_return_policy({"min_value": 50000, "reason": "Small accounts are not shown a rate"})
        stands = (await compliance.read_return_policy({}))
        check("a figure left out keeps what stands", (stands["policy"]["min_months"], stands["policy"]["min_value"], len(stands["history"])),
              (6, 50000.0, 3))
        x = (await performance.household_performance(s, home.id, firm_id=b.firm.id))["returns"]
        check("a value under the minimum is suppressed", (x["money"]["status"], "value of" in x["suppressed"][0]), ("suppressed", True))
        await asyncio.sleep(0.01)
        await compliance.record_return_policy({"min_value": 10000, "reason": "Lowered after review"})
        x = (await performance.household_performance(s, home.id, firm_id=b.firm.id))["returns"]
        check("at or above it is shown", x["money"]["status"], "assessed")
        firm = await s.get(Firm, b.firm.id)
        row = await return_measures.standing(s, firm_id=b.firm.id)
        check("another currency is not compared with the minimum",
              "not compared" in return_measures.suppression(row, firm, days=365, value=10**9, currencies=["USD"])[0], True)
        check("another firm has no policy", (await return_measures.policy_view(s, firm_id=other.firm.id))["policy"], None)
        check("another firm reads no household", await return_measures.household_view(s, home.id, firm_id=other.firm.id), None)


# -- Goals ---------------------------------------------------------------------------------------------------------------

async def goals(Session) -> None:
    async with Session() as s:
        print("\n=== A goal: only where accounts or a recorded share name it ===")
        b = await Book.new(s, "goals")
        home = await b.household("Shah")
        mine = await b.account("Mine", home)
        yours = await b.account("Yours", home)
        up = await b.instrument("UP", two_year_closes())
        flat = await b.instrument("EVEN", two_year_closes(100, 100))
        await two_buys(b, mine, up)
        await b.txn(yours, flat, "buy", 200, 20000, D0)
        await b.hold(yours, flat, 200, 20000, lots=[(D0, 200, 100)])

        async def goal(name: str, priority: int, **assumptions) -> Goal:
            g = Goal(id=uuid.uuid4(), firm_id=b.firm.id, household_id=home.id, name=name, kind="other", target_amount=1000,
                     priority=priority, assumptions=assumptions)
            s.add(g)
            await s.flush()
            return g

        school = await goal("School", 1, funding_share=0.9)          # the accounts assigned to it come first
        house = await goal("House", 2, funding_share=0.25)
        travel = await goal("Travel", 3)
        gold = await goal("Gold", 4)
        sipped = await goal("Sipped", 5)
        s.add(Sip(firm_id=b.firm.id, account_id=mine.id, instrument_id=up.id, amount=D(1000), day_of_month=5, starts_on=D0,
                  evidence_ref="r", recorded_by="x", history=[], goal_id=sipped.id))
        allocation = HouseholdPolicy(id=uuid.uuid4(), firm_id=b.firm.id, household_id=home.id, version=1, accepted_on=D2,
                                     document="Allocation policy", targets={}, preferred=[], recorded_by="x",
                                     recorded_by_role="adviser")
        s.add(allocation)
        await s.flush()
        for n, (g, assigned) in enumerate((
                (school, [{"key": f"account:{mine.id}", "share": 1.0, "label": "Mine"}]),
                (gold, [{"key": f"account:{yours.id}", "share": 1.0, "label": "Yours"},
                        {"key": "line:gold-1", "share": 1.0, "label": "Gold bonds held elsewhere"}]))):
            s.add(GoalPortfolio(firm_id=b.firm.id, policy_id=allocation.id, household_id=home.id, position=n, kind="goal",
                                goal_id=g.id, name=g.name, targets={}, glide=[], assigned=assigned))
        await s.flush()
        view = await b.view(home)
        by = {g["name"]: g for g in view["goals"]}
        x = by["School"]["returns"]
        check("assigned accounts: their own XIRR and TWRR, labelled",
              (by["School"]["basis"], x["money"]["label"], x["money"]["value"], x["time"]["value"], x["moved"]["closing_value"]),
              ("accounts", "XIRR, a year", 0.10, round(1.155 ** 0.5 - 1, 6), 23100.0))
        check("  which is not the household's", view["returns"]["money"]["value"] < 0.09, True)
        check("  and says whose assignment", "policy v1" in by["School"]["basis_label"], True)
        y = by["House"]["returns"]
        check("a recorded share: the household's rate on that share of its money",
              (by["House"]["basis"], y["money"]["value"] == view["returns"]["money"]["value"], y["moved"]["closing_value"]),
              ("recorded_share", True, round(0.25 * 43100, 2)))
        check("  and says it is pro rata", "25% share" in by["House"]["basis_label"], True)
        check("no mapping: not assessed", (by["Travel"]["basis"], by["Travel"]["returns"]["money"]["status"],
              by["Travel"]["returns"]["money"]["reasons"]), (None, "not_assessed", ["no account or recorded share names what funds this goal"]))
        check("a holding with no transactions assigned to it: not assessed, and named",
              (by["Gold"]["returns"]["money"]["status"], by["Gold"]["returns"]["time"]["status"],
               "Gold bonds held elsewhere" in by["Gold"]["returns"]["money"]["reasons"][0]), ("not_assessed", "not_assessed", True))
        check("a SIP naming a goal is not a mapping", by["Sipped"]["returns"]["money"]["status"], "not_assessed")
        said = (await (await b.user(UserRole.ADVISER)).read_performance({"household_id": str(home.id)}))["message"]
        check("the conversation gives each goal", ("Goal School" in said, "Goal Travel: return not assessed" in said,
              "XIRR, a year +10.00%" in said, "gap" in said), (True, True, True, True))

        s.add(ReturnPolicy(firm_id=b.firm.id, min_value=D(15000), currency="INR", reason="small", recorded_by="x",
                           recorded_by_role="compliance"))
        await s.flush()
        by = {g["name"]: g for g in (await b.view(home))["goals"]}
        check("the policy reads a goal's own value", (by["School"]["returns"]["money"]["status"], by["House"]["returns"]["money"]["status"]),
              ("assessed", "suppressed"))


# -- Held schemes --------------------------------------------------------------------------------------------------------

async def schemes(Session) -> None:
    async with Session() as s:
        print("\n=== Each held scheme: its CAGR beside the household's XIRR in it ===")
        b = await Book.new(s, "schemes")
        home = await b.household("Menon")
        account = await b.account("Menon", home)
        # NAV 100 on D0, 100 on D1, 121 on D2: CAGR 10% a year. 200 units; bought 100 on each of D0 and D1.
        grown = await b.instrument("GROW", [(D0, 100), (D1, 100), (D2, 121)], source="amfi", scheme=True)
        await b.txn(account, grown, "buy", 100, 10000, D0)
        await b.txn(account, grown, "buy", 100, 10000, D1, order_id="o-1")
        await b.hold(account, grown, 200, 24200, lots=[(D0, 100, 100), (D1, 100, 100)])
        s.add(Sip(firm_id=b.firm.id, account_id=account.id, instrument_id=grown.id, amount=D(10000), day_of_month=5, starts_on=D0,
                  evidence_ref="r", recorded_by="x", history=[{"month": "2023-12", "status": "bought", "order_id": "o-1"}]))

        # Held for 181 days: absolute.
        since = D2 - timedelta(days=181)
        short = await b.instrument("SHORT", [(since, 50), (D2, 55)], source="amfi", scheme=True)
        await b.hold(account, short, 10, 550, lots=[(since, 10, 50)])
        # Its history starts after the household bought.
        late = await b.instrument("LATE", [(D1, 20), (D2, 24)], source="amfi", scheme=True)
        await b.txn(account, late, "buy", 100, 1000, D0)
        await b.hold(account, late, 100, 2400, lots=[(D0, 100, 10)])
        # Units nothing explains.
        odd = await b.instrument("ODD", [(D0, 10), (D2, 11)], source="amfi", scheme=True)
        await b.hold(account, odd, 100, 1100, lots=[(D0, 40, 10)])
        # Only an invented NAV: never read.
        fake = await b.instrument("FAKE", [(D0, 10), (D2, 30)], source="synthetic", real=False, scheme=True)
        await b.hold(account, fake, 100, 3000, lots=[(D0, 100, 10)])
        # History from a file a person loaded, up to the feed's own NAV.
        filed = await b.instrument("FILED", [(D2, 144)], source="amfi", scheme=True)
        await b.hold(account, filed, 10, 1440, lots=[(D0, 10, 100)])
        loaded = PriceImport(id=uuid.uuid4(), firm_id=b.firm.id, channel="page", file_name="nav.csv", file_format="csv",
                             digest="0" * 64, source_note="AMFI download", loaded_by="ops", loaded_by_name="Ops",
                             loaded_by_role="operations", loaded_on=D2, counts={}, differences=[])
        s.add(loaded)
        await s.flush()
        s.add(PriceHistoryPoint(firm_id=b.firm.id, instrument_id=filed.id, import_id=loaded.id, as_of=D0, value=D(100),
                                places=2, currency="INR"))
        await b.instrument("SHARE", [(D0, 1), (D2, 2)])      # not a scheme
        await s.flush()

        view = await b.view(home)
        rows = {r["symbol"]: r for r in view["schemes"]}
        check("one row for each scheme held", sorted(rows), ["FAKE", "FILED", "GROW", "LATE", "ODD", "SHORT"])
        g = rows["GROW"]
        check("the scheme: CAGR, labelled", (g["scheme"]["label"], g["scheme"]["value"], g["from"], g["to"]),
              ("CAGR, a year", 0.10, D0.isoformat(), D2.isoformat()))
        # 10000x^2 + 10000x = 24200  ->  x = (-1 + sqrt(10.68)) / 2
        hand = (-1 + (1 + 4 * 2.42) ** 0.5) / 2 - 1
        check("the household in it: XIRR, labelled", (g["client"]["label"], g["client"]["value"]), ("XIRR, a year", round(hand, 6)))
        check("and the gap, higher because half the money skipped the flat year", g["gap"], hand - 0.10)
        check("the money behind it", (g["moved"]["money_in"], g["moved"]["purchases"], g["moved"]["closing_value"],
              g["moved"]["sip_instalments"], g["moved"]["added_share"]), (20000.0, 2, 24200.0, 1, 1.0))
        sh = rows["SHORT"]
        check("under a year: absolute, both, not annualised", (sh["scheme"]["label"], sh["scheme"]["value"], sh["client"]["label"],
              sh["client"]["value"], sh["gap"]),
              ("Absolute return", 0.10, "Absolute return, money-weighted (not annualised)", 0.10, 0.0))
        check("  an old NAV and a purchase from a tax lot are said", sh["notes"],
              [f"NAV as of {D2.isoformat()}", "purchases from tax lots, not in the ledger"])
        late_row = rows["LATE"]
        check("a history that starts after the purchase: the scheme not assessed",
              (late_row["scheme"]["status"], "history held starts" in late_row["scheme"]["reasons"][0], late_row["gap"]),
              ("not_assessed", True, None))
        check("  the household's own return stands on its dated money", (late_row["client"]["status"], late_row["client"]["value"]),
              ("assessed", round(2.4 ** 0.5 - 1, 6)))
        check("units the ledger does not explain: neither is assessed",
              (rows["ODD"]["client"]["status"], rows["ODD"]["scheme"]["status"], "60.000" in rows["ODD"]["client"]["reasons"][0]),
              ("not_assessed", "not_assessed", True))
        check("an invented NAV is never read", (rows["FAKE"]["scheme"]["status"], rows["FAKE"]["client"]["reasons"]),
              ("not_assessed", ["no real NAV is held for it"]))
        check("a loaded file's NAV is read and said", (rows["FILED"]["scheme"]["value"], "NAV from a loaded file" in rows["FILED"]["notes"]),
              (0.20, True))
        said = (await (await b.user(UserRole.ADVISER)).read_performance({"household_id": str(home.id)}))["message"]
        check("the conversation gives each scheme's", ("GROW since" in said, "CAGR, a year +10.00%" in said), (True, True))

        s.add(ReturnPolicy(firm_id=b.firm.id, min_months=12, currency="INR", reason="young", recorded_by="x",
                           recorded_by_role="compliance"))
        await s.flush()
        rows = {r["symbol"]: r for r in (await b.view(home))["schemes"]}
        check("a holding younger than the policy: the household's return suppressed, the scheme's own shown",
              (rows["SHORT"]["client"]["status"], rows["SHORT"]["scheme"]["status"], rows["SHORT"]["moved"], rows["GROW"]["client"]["status"]),
              ("suppressed", "assessed", None, "assessed"))
        other = await Book.new(s, "outside")
        check("another firm reads no scheme of these",
              await return_measures.scheme_returns(s, [account.id], firm_id=other.firm.id), [])


async def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for n, case in enumerate((hand_worked, part_history, policy, goals, schemes)):
            engine = create_async_engine(f"sqlite+aiosqlite:///{(Path(tmp) / f'{n}.db').as_posix()}")
            try:
                async with engine.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                await case(async_sessionmaker(engine, expire_on_commit=False))
            finally:
                await engine.dispose()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print(f"  FAIL  {label}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
