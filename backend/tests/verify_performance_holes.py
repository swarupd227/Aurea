"""Prove the performance engine's four holes are closed (B-505, defects E18 to E21).

A posted split writes a ledger line and the split month returns the price move, whether the earlier closes were stored
before the split or restated by the feed after it; a holding with a short or ended history is named as what limits the
window, and one sold or not yet bought limits nothing; a transfer booked with no value is listed and left out of its
month, never read as a loss or a gain; and a fresh India seed writes no invented NAV for a fund, while the backfill
removes only what it can show the old seed wrote, and only when asked. Every expected figure is worked by hand.

Runs against throwaway SQLite databases.

    python -m tests.verify_performance_holes
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import composites, corporate_actions as engine, exits, firm_time, performance, pms, reconciliation
from app.conduit import marketdata
from app.core.db import Base
from app.llm.executors import ToolExecutors
from app.models.corporate_actions import CorporateAction
from app.models.enums import MarketType, UserRole
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.pms import PmsAgreement
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.tenant import Firm

PASS, FAIL = [], []


def check(label: str, got, want, tol: float = 0.0002) -> None:
    if isinstance(want, float) and got is not None:
        ok = abs(float(got) - want) < tol
    else:
        ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


def month_days(today: date, n: int = 6) -> list[date]:
    """The 15th of each of the last `n` complete months, oldest first."""
    out, first = [], today.replace(day=1)
    for _ in range(n):
        first = (first - timedelta(days=1)).replace(day=1)
        out.insert(0, first + timedelta(days=14))
    return out


def at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)


class Book:
    """One firm with accounts, instruments with dated closes, holdings with lots."""

    def __init__(self, s, firm: Firm):
        self.s, self.firm = s, firm
        self.today = firm_time.today(firm)
        self.m = month_days(self.today)

    @classmethod
    async def new(cls, s, slug: str, jurisdiction: str = "US", currency: str = "USD") -> "Book":
        firm = Firm(id=uuid.uuid4(), name=slug, slug=slug, jurisdiction=jurisdiction, base_currency=currency)
        s.add(firm)
        await s.flush()
        return cls(s, firm)

    async def account(self, name: str, household: Household | None = None) -> Account:
        if household is None:
            household = Household(id=uuid.uuid4(), firm_id=self.firm.id, name=f"{name} family")
            self.s.add(household)
            await self.s.flush()
        person = Person(id=uuid.uuid4(), firm_id=self.firm.id, household_id=household.id, full_name=name)
        self.s.add(person)
        await self.s.flush()
        mandate = Mandate(id=uuid.uuid4(), firm_id=self.firm.id, person_id=person.id, name=name, mandate_type="advisory",
                          suitability={}, constraints={})
        self.s.add(mandate)
        await self.s.flush()
        account = Account(id=uuid.uuid4(), firm_id=self.firm.id, mandate_id=mandate.id, name=name,
                          currency=self.firm.base_currency, cash_balance=D(0), custodian="Custody Co")
        self.s.add(account)
        await self.s.flush()
        return account

    async def instrument(self, symbol: str, closes=(), *, source: str = "yahoo", real: bool = True,
                         stored: date | None = None, tags: dict | None = None) -> Instrument:
        """closes: (day, close) pairs, each stored on its own day unless `stored` says when."""
        inst = Instrument(id=uuid.uuid4(), firm_id=self.firm.id, symbol=symbol, name=symbol, asset_class="equity",
                          market_type=MarketType.PUBLIC, currency=self.firm.base_currency, values_tags=tags or {})
        self.s.add(inst)
        await self.s.flush()
        for day, close in closes:
            await self.price(inst, day, close, source=source, real=real, stored=stored)
        return inst

    async def price(self, inst: Instrument, day: date, close, *, source: str = "yahoo", real: bool = True,
                    stored: date | None = None) -> None:
        when = at(stored or day)
        self.s.add(Price(firm_id=self.firm.id, instrument_id=inst.id, as_of=day, close=D(str(close)),
                         currency=self.firm.base_currency, source=source, is_real=real, created_at=when, updated_at=when))
        await self.s.flush()

    async def monthly(self, symbol: str, closes, **kw) -> Instrument:
        """Closes on the last len(closes) month days."""
        return await self.instrument(symbol, list(zip(self.m[-len(closes):], closes)), **kw)

    async def hold(self, account: Account, inst: Instrument, qty, *, acquired: date | None = None, cost=1,
                   lot: bool = True) -> Holding:
        h = Holding(id=uuid.uuid4(), firm_id=self.firm.id, account_id=account.id, instrument_id=inst.id, quantity=D(str(qty)),
                    market_value=D(str(qty * 100)), cost_basis=D(str(qty * cost)))
        self.s.add(h)
        await self.s.flush()
        if lot and qty:
            self.s.add(TaxLot(firm_id=self.firm.id, holding_id=h.id, quantity=D(str(qty)), cost_per_unit=D(str(cost)),
                              acquired_on=acquired or self.today - timedelta(days=900)))
            await self.s.flush()
        return h

    async def txn(self, account: Account, inst: Instrument, kind: str, qty, price, day: date) -> None:
        self.s.add(Transaction(firm_id=self.firm.id, account_id=account.id, instrument_id=inst.id, txn_type=kind,
                               quantity=D(str(qty)), price=D(str(price)), amount=D(str(qty * price)), trade_date=day))
        await self.s.flush()

    async def perf(self, *accounts: Account, **kw) -> dict:
        return await performance.performance_for_accounts(self.s, [a.id for a in accounts], firm_id=self.firm.id, **kw)


async def post_split(b: Book, account: Account, inst: Instrument, ex: date, ratio) -> object:
    action = CorporateAction(id=uuid.uuid4(), firm_id=b.firm.id, instrument_id=inst.id,
                             action_type="split" if ratio > 1 else "reverse_split", status="announced", is_voluntary=False,
                             ex_date=ex, record_date=ex, details={"ratio": ratio})
    b.s.add(action)
    await b.s.flush()
    [row] = await engine.compute_entitlements(b.s, action.id, firm_id=b.firm.id)
    return await engine.post_entitlement(b.s, row.id, firm_id=b.firm.id, actor="ops@test")


# ── E18 ──────────────────────────────────────────────────────────────────────────────────────────────────────

async def splits(Session) -> None:
    async with Session() as s:
        b = await Book.new(s, "splits")
        m = b.m
        ex = m[3] + timedelta(days=10)        # after the fourth month's close, before the fifth's
        later = b.today                       # when a history fetched after the event is stored

        async def case(name: str, ratio, closes, *, source="yahoo", stored=None):
            account = await b.account(name)
            inst = await b.instrument(name)
            for day, close, when in zip(m, closes, stored or [None] * 6):
                await b.price(inst, day, close, source=source, stored=when)
            await b.hold(account, inst, 100, cost=10)
            row = await post_split(b, account, inst, ex, ratio)
            return account, inst, row

        print("\n=== E18: earlier closes stored before the split (the daily sync's own rows) ===")
        account, inst, row = await case("UNADJ", 2, (1000, 1000, 1000, 1000, 505, 505))
        r = await b.perf(account)
        check("five months measured", r["months"], 5)
        check("the split month returns the price move, +1% on 1000 becoming two of 505", r["periods"][3]["return"], 0.01)
        check("the whole window returns that and nothing else", r["twr"], 0.01)
        check("the old units are valued before it and the new after", (r["start_value"], r["end_value"]), (100000.0, 101000.0))
        check("no purchase is read out of the split", (r["disclosures"]["ledger_gap_lots"], r["periods"][3]["net_flow"]), (0, 0.0))
        check("the instrument is named", r["disclosures"].get("split_symbols"), ["UNADJ"])
        check("the money-weighted return is the same with no money moved", r["mwr"] and r["mwr"]["period"], 0.01)
        [line] = (await s.execute(select(Transaction).where(Transaction.account_id == account.id))).scalars().all()
        check("one ledger line: the units added, no money, dated the ex date",
              (line.txn_type, float(line.quantity), float(line.amount), line.trade_date, line.lineage["ratio"]),
              ("split_shares", 100.0, 0.0, ex, 2.0))
        book = await reconciliation.book_as_of(s, account, m[0])
        check("the line moves no cash, and reconciliation still compares cash", (book["cash"], book["cash_comparable"]), (D(0), True))

        print("\n=== E18: the same history fetched after the split, already restated by the feed ===")
        account, _, _ = await case("ADJ", 2, (500, 500, 500, 500, 505, 505), source="yahoo_history", stored=[later] * 6)
        r = await b.perf(account)
        check("the split month returns the price move", (r["periods"][3]["return"], r["twr"]), (0.01, 0.01))
        check("valued on the new units throughout", (r["start_value"], r["end_value"]), (100000.0, 101000.0))
        r = await b.perf(account, whole_months=True)
        check("and the same read by whole months", r["twr"], 0.01)

        print("\n=== E18: part of the history stored before, part restated after ===")
        account, _, _ = await case("MIXED", 2, (500, 500, 1000, 1000, 505, 505), source="yahoo_history",
                                   stored=[later, later, m[2], m[3], m[4], m[5]])
        r = await b.perf(account)
        check("each close is read on its own basis", [p["return"] for p in r["periods"]], [0.0, 0.0, 0.0, 0.01, 0.0])

        print("\n=== E18: a reverse split ===")
        account, _, _ = await case("REV", 0.5, (100, 100, 100, 100, 202, 202))
        r = await b.perf(account)
        check("two become one at twice the price: +1%", (r["periods"][3]["return"], r["twr"]), (0.01, 0.01))

        print("\n=== E18: a NAV is never restated, a source that may be is not guessed at ===")
        account, _, _ = await case("NAV", 2, (1000, 1000, 1000, 1000, 505, 505), source="amfi", stored=[later] * 6)
        r = await b.perf(account)
        check("an AMFI NAV stored later still stands on the units of its day", (r["twr"], r["disclosures"].get("left_out")), (0.01, None))
        account, inst, _ = await case("OTHER", 2, (500, 500, 500, 500, 505, 505), source="custodian_file", stored=[later] * 6)
        steady = await b.monthly("STEADY", (100, 100, 100, 100, 100, 110))
        await b.hold(account, steady, 10)
        r = await b.perf(account)
        check("its earlier months are left out and named", sorted({x["symbol"] for x in r["disclosures"]["left_out"]}), ["OTHER"])
        check("four months up to and over the split", len(r["disclosures"]["left_out"]), 4)
        check("the rest is measured: STEADY alone, then both after the split", [p["return"] for p in r["periods"]][:4], [0.0] * 4)
        check("no money-weighted return with a holding left out", r["mwr"], None)

        print("\n=== E18: bought in the window, then split ===")
        account = await b.account("BOUGHT")
        inst = await b.monthly("BOUGHT", (1000, 1000, 1000, 1000, 505, 505))
        bought = m[1] + timedelta(days=3)
        await b.hold(account, inst, 100, acquired=bought, cost=1000)
        await b.txn(account, inst, "buy", 100, 1000, bought)
        steady = await b.monthly("ANCHOR", (100,) * 6)
        await b.hold(account, steady, 10)
        await post_split(b, account, inst, ex, 2)
        await b.txn(account, inst, "sell", 50, 505, ex + timedelta(days=1))
        (await s.execute(select(Holding).where(Holding.account_id == account.id, Holding.instrument_id == inst.id))
         ).scalar_one().quantity = D(150)
        lot = (await s.execute(select(TaxLot).join(Holding, Holding.id == TaxLot.holding_id).where(
            Holding.account_id == account.id, Holding.instrument_id == inst.id))).scalar_one()
        lot.quantity = D(150)
        await s.flush()
        r = await b.perf(account)
        check("the buy is a flow, not a gain, and the split adds no purchase",
              (r["periods"][1]["return"], r["periods"][1]["net_flow"], r["disclosures"]["ledger_gap_lots"]), (0.0, 100000.0, 0))
        # Month 4: V 101000 (100 at 1000 + 1000) -> 150 x 505 + 1000 = 76750, sale of 25250 out on day f of the month.
        span, left = (m[4] - m[3]).days, (m[4] - (ex + timedelta(days=1))).days
        check("a sale in the new units after it", r["periods"][3]["return"], 1000.0 / (101000.0 - 25250.0 * left / span))

        print("\n=== E18: a split posted before this wrote its line is read from the posted entitlement ===")
        account, inst, row = await case("OLD", 2, (1000, 1000, 1000, 1000, 505, 505))
        for t in (await s.execute(select(Transaction).where(Transaction.account_id == account.id))).scalars().all():
            await s.delete(t)
        await s.flush()
        r = await b.perf(account)
        check("the same return", (r["twr"], r["disclosures"]["ledger_gap_lots"], r["disclosures"].get("split_symbols")),
              (0.01, 0, ["OLD"]))
        check("nothing was written to say so", len((await s.execute(select(Transaction).where(
            Transaction.account_id == account.id))).scalars().all()), 0)


async def direct_holder(Session) -> None:
    from tests import verify_holder_actions as ha_suite

    print("\n=== E18: an Indian direct holder's split, posted through the same notice ===")
    async with Session() as s:
        w = await ha_suite.world(s)
        m = month_days(w.today)
        ex = m[3] + timedelta(days=10)
        inst = await w.instrument("SPL")
        for day, close in zip(m, (1000, 1000, 1000, 1000, 505, 505)):
            s.add(Price(firm_id=w.firm.id, instrument_id=inst.id, as_of=day, close=D(close), currency="INR", source="yahoo",
                        is_real=True, created_at=at(day), updated_at=at(day)))
        await w.hold("Asha", "SPL", ((100, 500, 900),))
        action = await w.event("SPL", "split", record=(w.today - ex).days, ratio=2, ex_date=ex.isoformat())
        await w.post(action, "Asha")
        [line] = await w.txns("Asha", "split_shares")
        check("its line is dated the ex date and restates the lots held at the record date",
              (line.trade_date, float(line.quantity), line.lineage["restated_through"] < ex.isoformat(),
               reconciliation.cash_effect(line)), (ex, 100.0, True, D(0)))
        r = await performance.performance_for_accounts(s, [w.accounts["Asha"].id], firm_id=w.firm.id)
        check("the split month returns the price move", (r["twr"], r["periods"][3]["return"]), (0.01, 0.01))


# ── E20 ──────────────────────────────────────────────────────────────────────────────────────────────────────

def limits(result: dict) -> list[tuple]:
    return [(x["symbol"], x["edge"]) for x in result["disclosures"].get("window_limited_by", [])]


async def windows(Session) -> None:
    async with Session() as s:
        b = await Book.new(s, "windows")
        m = b.m

        print("\n=== E20: histories that all cover the window limit nothing ===")
        a = await b.account("Even")
        long_ = await b.monthly("LONG", (100,) * 6)
        await b.hold(a, long_, 10)
        r = await b.perf(a)
        check("nothing named", (r["months"], limits(r)), (5, []))

        print("\n=== E20: a held instrument whose history starts late ===")
        a = await b.account("Late")
        await b.hold(a, long_, 10)
        late = await b.monthly("LATE", (100, 100, 100))
        await b.hold(a, late, 10)
        r = await b.perf(a)
        check("the window starts where its history does", (r["start"], r["months"]), (m[3].isoformat(), 2))
        check("and it is named, with its first price", [(x["symbol"], x["edge"], x["first_price"], x["no_price_at"])
              for x in r["disclosures"].get("window_limited_by", [])], [("LATE", "start", m[3].isoformat(), m[2].isoformat())])

        print("\n=== E20: a held instrument whose history has ended ===")
        a = await b.account("Ended")
        await b.hold(a, long_, 10)
        ended = await b.instrument("ENDED", [(d, 100) for d in m[:4]])
        await b.hold(a, ended, 10)
        r = await b.perf(a)
        check("the window ends where its history does", (r["end"], r["months"]), (m[3].isoformat(), 3))
        check("and it is named, with its last price", [(x["symbol"], x["edge"], x["last_price"])
              for x in r["disclosures"].get("window_limited_by", [])], [("ENDED", "end", m[3].isoformat())])

        print("\n=== E20: sold, with a history that ended after the sale: it limits nothing ===")
        a = await b.account("Sold")
        steady = await b.monthly("RISING", (100, 100, 100, 100, 100, 110))
        await b.hold(a, steady, 10)
        gone = await b.instrument("GONE", [(d, 100) for d in m[:3]])
        await b.txn(a, gone, "sell", 10, 100, m[2] + timedelta(days=2))
        r = await b.perf(a)
        check("the window runs to the latest price", (r["end"], r["months"], limits(r)), (m[5].isoformat(), 5, []))
        check("and the sale is a flow out, not a loss", (r["periods"][2]["return"], r["periods"][2]["net_flow"], r["twr"]),
              (0.0, -1000.0, 0.1))

        print("\n=== E20: the longest history belongs to what was sold ===")
        a = await b.account("LongSold")
        older = [m[0] - timedelta(days=30 * i) for i in range(8, 0, -1)]
        veteran = await b.instrument("VETERAN", [(d, 100) for d in older + m[:3]])
        await b.txn(a, veteran, "sell", 10, 100, m[2] + timedelta(days=2))
        short = await b.monthly("SHORT", (100,) * 6)
        await b.hold(a, short, 10)
        r = await b.perf(a)
        check("its ended history does not end the window", r["end"], m[5].isoformat())
        check("the months before the other history began are named for it", ("SHORT", "start") in limits(r), True)

        print("\n=== E20: bought in the window, with a history that begins then ===")
        a = await b.account("NewBuy")
        await b.hold(a, long_, 10)
        fresh = await b.monthly("FRESH", (100, 100, 110))
        day = m[3] - timedelta(days=2)
        await b.hold(a, fresh, 10, acquired=day)
        await b.txn(a, fresh, "buy", 10, 100, day)
        r = await b.perf(a)
        check("the months before the purchase are measured", (r["start"], r["months"], limits(r)), (m[0].isoformat(), 5, []))
        check("the purchase is a flow and the rise a gain on both", r["periods"][4]["return"], 0.05)

        print("\n=== E20: a gap inside a history ===")
        a = await b.account("Gap")
        await b.hold(a, long_, 10)
        gappy = await b.instrument("GAPPY", [(d, 100) for i, d in enumerate(m) if i != 2])
        await b.hold(a, gappy, 10)
        r = await b.perf(a)
        check("the month-end it lacks is named", (r["months"], limits(r)), (4, [("GAPPY", "inside")]))

        print("\n=== E20: no common month-end at all ===")
        a = await b.account("Apart")
        early = await b.instrument("EARLY", [(d, 100) for d in m[:2]])
        newer = await b.instrument("NEWER", [(d, 100) for d in m[4:]])
        await b.hold(a, early, 10)
        await b.hold(a, newer, 10)
        r = await b.perf(a)
        check("no return, and both named", (r["twr"], limits(r)), (None, [("EARLY", "all"), ("NEWER", "all")]))

        print("\n=== E20: the conversation says it ===")
        user = User(id=uuid.uuid4(), firm_id=b.firm.id, email="a@w", full_name="A", role=UserRole.ADVISER, hashed_password="x")
        s.add(user)
        await s.flush()
        home = (await s.execute(select(Person.household_id).join(Mandate, Mandate.person_id == Person.id)
                                .where(Mandate.name == "Ended"))).scalar_one()
        said = (await ToolExecutors(s, user.id, user.role, b.firm.id).read_performance({"household_id": str(home)}))["message"]
        check("what limits the window is in the answer", "window ends earlier: no ENDED price" in said, True)


# ── E21 ──────────────────────────────────────────────────────────────────────────────────────────────────────

async def transfers(Session) -> None:
    async with Session() as s:
        b = await Book.new(s, "moves", "NZ", "NZD")
        m = b.m
        moved_on = m[3] - timedelta(days=5)      # between two closes: the month to the fourth close

        async def household(name: str):
            account = await b.account(name)
            inst = await b.monthly(f"{name}X", (100, 100, 100, 100, 120, 120))
            await b.price(inst, moved_on, 1, source="seed", real=False)     # nothing real on the day it moved
            other = await b.monthly(f"{name}Y", (100, 100, 100, 110, 110, 110))
            # The second holding sits in a second account of the same mandate, which nothing moves.
            kept = Account(id=uuid.uuid4(), firm_id=b.firm.id, mandate_id=account.mandate_id, name=f"{name} second",
                           currency=b.firm.base_currency, cash_balance=D(0), custodian="Custody Co")
            s.add(kept)
            await s.flush()
            await b.hold(account, inst, 100)
            await b.hold(kept, other, 100)
            home = (await s.execute(select(Person.household_id).join(Mandate, Mandate.person_id == Person.id)
                                    .where(Mandate.id == account.mandate_id))).scalar_one()
            return account, inst, home, kept

        async def leave(account, home, day, to=None):
            row = await exits.start_departure(s, home, firm_id=b.firm.id, by="ops@test", notice_date=day, reason="moving",
                                              source_document="Signed transfer instruction")
            return await exits.record_transfer(s, row.id, account.id, firm_id=b.firm.id, by="ops@test", to_party="Other Bank",
                                               transfer_date=day, source_document="Custodian confirmation", share=0.5,
                                               to_account_id=to.id if to else None)

        print("\n=== E21: half moved out on a day with no real price ===")
        account, inst, home, kept = await household("OUT")
        await leave(account, home, moved_on)
        lines = [t for t in (await s.execute(select(Transaction).where(Transaction.account_id == account.id))).scalars().all()
                 if t.instrument_id == inst.id]
        check("booked with no value, as the custodian's paper left it", [(t.txn_type, float(t.quantity), float(t.amount)) for t in lines],
              [("transfer_out", 50.0, 0.0)])
        # The synthetic row is not the month's close: the real one of the 15th follows it.
        r = await b.perf(account, kept)
        check("the month it moved is not a loss: only the other holding's +10% stands in it", r["periods"][2]["return"], 0.1)
        check("listed, with the day", [(x["symbol"], x["end"], moved_on.isoformat() in x["reason"]) for x in r["disclosures"]["left_out"]],
              [("OUTX", m[3].isoformat(), True)])
        # The month after: 50 X from 5000 to 6000 and 100 Y flat at 11000.
        check("measured again the month after, on what stayed", r["periods"][3]["return"], 1000.0 / 16000.0)
        check("no money-weighted return", r["mwr"], None)
        said = performance.window_notes(r["disclosures"])
        check("the conversation names it", any("OUTX left out of 1 month(s)" in x for x in said), True)

        print("\n=== E21: moved between two accounts measured together ===")
        source, inst, home, kept = await household("IN")
        target = await b.account("IN stays")
        await leave(source, home, moved_on, to=target)
        r = await b.perf(source, target, kept)
        check("both sides cancel: nothing left out", r["disclosures"].get("left_out"), None)
        check("the return is the price move on all of it", r["periods"][2]["return"], 0.05)
        r = await b.perf(target)
        check("the receiving side alone reads no gain from units that arrived with no value, only the later price move",
              (r["twr"], [x["symbol"] for x in r["disclosures"]["left_out"]]), (0.2, ["INX"]))

        print("\n=== E21: a PMS period and a composite do not rest on a month with a holding left out ===")
        account, inst, home, kept = await household("PMS")
        await leave(account, home, moved_on)
        agreement = PmsAgreement(firm_id=b.firm.id, mandate_id=account.mandate_id, strategy="S", kind="discretionary",
                                 signed_on=m[0], fee_type="performance", performance_rate=D("0.1"), hurdle_rate=D(0),
                                 high_water_mark=False, recorded_by="x")
        start = m[3].replace(day=1)
        end = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        # Month-end closes, so the quarter's own checks pass and only the left-out holding stands in the way.
        for symbol in ("PMSX", "PMSY"):
            held = (await s.execute(select(Instrument).where(Instrument.firm_id == b.firm.id, Instrument.symbol == symbol))).scalar_one()
            await b.price(held, start - timedelta(days=1), 100)
            await b.price(held, end, 110)
        worked = await pms.work_fee(s, b.firm, agreement, account.mandate_id, start, end)
        check("the performance fee is not assessed, naming it",
              (worked["estimate"], "PMSX" in (worked["reason"] or ""), "left out" in (worked["reason"] or "")), (None, True, True))
        series = await composites.account_return_series(s, account.id)
        check("a composite names it", series["left_out_symbols"], ["PMSX"])

        print("\n=== E21: a priced transfer is still a flow ===")
        account = await b.account("Priced")
        inst = await b.monthly("PRICED", (100,) * 6)
        await b.hold(account, inst, 50)
        await b.txn(account, inst, "transfer_out", 50, 100, moved_on)
        r = await b.perf(account)
        check("flat, nothing left out", (r["twr"], r["periods"][2]["net_flow"], r["disclosures"].get("left_out"), r["mwr"]["period"]),
              (0.0, -5000.0, None, 0.0))


# ── E19 ──────────────────────────────────────────────────────────────────────────────────────────────────────

async def seeds(Session) -> None:
    from seed import fund_nav_backfill, india_demo, run as demo_run

    print("\n=== E19: a fresh India seed writes no invented NAV for a fund ===")

    async def offline(symbol, **_kw):
        return []

    kept, marketdata.fetch_history_yahoo = marketdata.fetch_history_yahoo, offline
    try:
        async with Session() as s:
            firm = await india_demo.build(s)
            await s.commit()
            instruments = (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()
            funds = [i for i in instruments if (i.values_tags or {}).get("amfi_code")]
            check("the seed carries funds", len(funds) > 0, True)
            real = funds[0]       # one the sync reached, as a deployed firm's would be
            s.add(Price(firm_id=firm.id, instrument_id=real.id, as_of=date.today() - timedelta(days=1), close=D("89.74"),
                        currency="INR", source="amfi", is_real=True))
            await s.flush()
            await demo_run._seed_price_history(s, firm.id)
            fund_rows = (await s.execute(select(Price).where(Price.instrument_id.in_([f.id for f in funds])))).scalars().all()
            check("no fund has a price the seed made up", sorted({p.source for p in fund_rows}), ["amfi"])
            listed = (await s.execute(select(Price).where(Price.firm_id == firm.id, Price.source == "synthetic_history"))).scalars().all()
            check("a listed instrument's offline history is still written, marked", len(listed) > 0 and not any(p.is_real for p in listed), True)

            print("\n=== E19: the backfill lists by default, and removes only what it can show the seed wrote ===")
            today = demo_run.TODAY

            async def old_seed(inst, base):
                """What `_seed_price_history` wrote for a fund before this."""
                for n in range(12, 0, -1):
                    day = date(today.year, today.month, 1) - timedelta(days=30 * n)
                    s.add(Price(firm_id=firm.id, instrument_id=inst.id, as_of=day, close=round(base * (1 - 0.012 * n), 4),
                                currency="INR", source="synthetic_history", is_real=False))
                await s.flush()

            held_ids = set((await s.execute(select(Holding.instrument_id).where(Holding.firm_id == firm.id, Holding.quantity > 0))).scalars().all())
            spare = [f for f in funds[1:] if f.id not in held_ids]
            await old_seed(real, 89.74)
            stray = Price(firm_id=firm.id, instrument_id=real.id, as_of=today - timedelta(days=500), close=D("55.5"), currency="INR",
                          source="synthetic_history", is_real=False)
            s.add(stray)
            lonely = funds[1]
            await old_seed(lonely, 100.0)
            account = (await s.execute(select(Account).where(Account.firm_id == firm.id))).scalars().first()
            if lonely.id not in held_ids:
                s.add(Holding(firm_id=firm.id, account_id=account.id, instrument_id=lonely.id, quantity=D(10),
                              market_value=D(1000), cost_basis=D(1000)))
            unheld = next(f for f in spare if f.id != lonely.id)
            await old_seed(unheld, 33.3333)
            await s.commit()

            async def count(inst, source="synthetic_history"):
                return len((await s.execute(select(Price.id).where(Price.instrument_id == inst.id, Price.source == source))).all())

            before = (await s.execute(select(Price.id).where(Price.firm_id == firm.id))).all()
            holdings = sorted((str(h.id), float(h.quantity), float(h.market_value)) for h in
                              (await s.execute(select(Holding).where(Holding.firm_id == firm.id))).scalars().all())
            removed, lines = await fund_nav_backfill.run(s, firm)
            await s.commit()
            check("by default nothing changes", (removed, len((await s.execute(select(Price.id).where(Price.firm_id == firm.id))).all())),
                  (0, len(before)))
            check("each fund with marked rows is listed", sorted(x.split(": ")[1] for x in lines),
                  sorted([real.symbol, lonely.symbol, unheld.symbol]))
            removed, lines = await fund_nav_backfill.run(s, firm, remove=True)
            await s.commit()
            check("asked, it removes the seed's two paths", removed, 24)
            check("the row off the path is kept", await count(real), 1)
            check("a held fund with no real NAV keeps its rows", await count(lonely), 12)
            check("an unheld fund's are gone", await count(unheld), 0)
            check("real NAVs stay", await count(real, "amfi"), 1)
            check("a listed instrument's rows are not its business", len((await s.execute(select(Price.id).where(
                Price.firm_id == firm.id, Price.source == "synthetic_history"))).all()) > 13, True)
            check("no holding is touched", sorted((str(h.id), float(h.quantity), float(h.market_value)) for h in
                  (await s.execute(select(Holding).where(Holding.firm_id == firm.id))).scalars().all()), holdings)
            check("a second run removes nothing", (await fund_nav_backfill.run(s, firm, remove=True))[0], 0)
    finally:
        marketdata.fetch_history_yahoo = kept


async def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        for step in (splits, direct_holder, windows, transfers, seeds):
            db = create_async_engine(f"sqlite+aiosqlite:///{Path(folder, step.__name__ + '.db').as_posix()}")
            async with db.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            try:
                await step(async_sessionmaker(db, expire_on_commit=False))
            except Exception as exc:
                import traceback

                traceback.print_exc()
                FAIL.append(f"{step.__name__} raised {type(exc).__name__}")
            finally:
                await db.dispose()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
