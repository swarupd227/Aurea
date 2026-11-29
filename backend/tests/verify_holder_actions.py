"""Prove corporate actions for an Indian direct holder (B-469). A person records a notice; entitlement is the book at the
record date, so a later buyer gets nothing; an election is recorded once, from evidence, before the deadline; money goes to
the holder's bank and account cash is unchanged, while a US dividend behaves as before; split, bonus and demerger keep total
cost; rights, buyback, open offer and IDCW reinvestment post from the advice; verification raises a claim on a difference
and writes no book; one adviser task is raised per holder per event; timeliness names its misses; and the seed adds its two
demonstration events once.

Runs against a throwaway SQLite database. Prices, notices and statements are invented for the test.

    python -m tests.verify_holder_actions
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import corporate_actions as routes
from app.aurea_core import corporate_actions as engine
from app.aurea_core import firm_time, holder_actions as ha, law_figures, performance, reconciliation, tax_habits, tax_india
from app.core.db import Base, get_db, utcnow
from app.core.security import UserRole as R, get_current_user
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.corporate_actions import CorporateAction, CorporateActionEntitlement
from app.models.engagement import Task
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person, RelationshipEdge
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.tenant import Firm
from app.provenance import ledger
from seed import ai_governance_backfill, india_corporate_actions, india_demo

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
NAMES = ("record_corporate_action", "record_election", "verify_entitlement")
PROOF = "Client's emailed instruction, filed"
ADVICE = "Registrar's advice, filed"
NOTICE = "Company notice, filed"
D = Decimal


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, call, contains: str) -> None:
    try:
        await call
    except (ExecutorError, engine.CorporateActionError) as exc:
        check(label, True if contains.lower() in str(exc).lower() else str(exc), True)
    else:
        check(label, "no refusal", f"refused: {contains}")


class World:
    """One Indian firm: households with a demat account each, advised or not, plus a US household and another firm."""

    def __init__(self, s, firm):
        self.s, self.firm = s, firm
        self.today = firm_time.today(firm)
        self.users: dict[str, User] = {}
        self.accounts: dict[str, Account] = {}
        self.homes: dict[str, Household] = {}
        self.people: dict[str, Person] = {}
        self.instruments: dict[str, Instrument] = {}

    def ago(self, days: int) -> date:
        return self.today - timedelta(days=days)

    async def user(self, key: str, role: R) -> User:
        u = User(id=uuid.uuid4(), firm_id=self.firm.id, email=f"{key}-{self.firm.slug}@test", full_name=key,
                 hashed_password="x", role=role)
        self.s.add(u)
        await self.s.flush()
        self.users[key] = u
        return u

    async def client(self, key: str, adviser: str | None = None, values: dict | None = None) -> Account:
        home = Household(id=uuid.uuid4(), firm_id=self.firm.id, name=f"{key} family", values=values or {})
        self.s.add(home)
        await self.s.flush()
        person = Person(id=uuid.uuid4(), firm_id=self.firm.id, household_id=home.id, full_name=f"{key} person", kyc={},
                        profile={"tax": {"marginal_rate": 0.3}})
        self.s.add(person)
        await self.s.flush()
        mandate = Mandate(id=uuid.uuid4(), firm_id=self.firm.id, person_id=person.id, name=f"{key} mandate", mandate_type="advisory")
        self.s.add(mandate)
        await self.s.flush()
        account = Account(id=uuid.uuid4(), firm_id=self.firm.id, mandate_id=mandate.id, name=f"{key} demat", currency="INR",
                          cash_balance=D("1000"))
        self.s.add(account)
        if adviser:
            self.s.add(RelationshipEdge(firm_id=self.firm.id, kind="adviser", from_type="user",
                                        from_id=self.users[adviser].id, to_type="household", to_id=home.id))
        await self.s.flush()
        self.accounts[key], self.homes[key], self.people[key] = account, home, person
        return account

    async def instrument(self, symbol: str) -> Instrument:
        if symbol not in self.instruments:
            row = Instrument(id=uuid.uuid4(), firm_id=self.firm.id, symbol=symbol, name=f"{symbol} Ltd", asset_class="equity",
                             currency="INR")
            self.s.add(row)
            await self.s.flush()
            self.instruments[symbol] = row
        return self.instruments[symbol]

    async def hold(self, key: str, symbol: str, lots=((100, 10, 400),)) -> Holding:
        """lots: (quantity, cost per share, days ago)."""
        inst = await self.instrument(symbol)
        qty = sum(q for q, _, _ in lots)
        h = Holding(id=uuid.uuid4(), firm_id=self.firm.id, account_id=self.accounts[key].id, instrument_id=inst.id,
                    quantity=D(qty), market_value=D(qty * 20), cost_basis=D(sum(q * c for q, c, _ in lots)))
        self.s.add(h)
        await self.s.flush()
        for q, c, d in lots:
            self.s.add(TaxLot(firm_id=self.firm.id, holding_id=h.id, quantity=D(q), cost_per_unit=D(c), acquired_on=self.ago(d)))
        await self.s.flush()
        return h

    async def trade(self, key: str, symbol: str, kind: str, qty: int, days: int) -> None:
        inst = await self.instrument(symbol)
        self.s.add(Transaction(firm_id=self.firm.id, account_id=self.accounts[key].id, instrument_id=inst.id, txn_type=kind,
                               quantity=D(qty), price=D(10), amount=D(qty * 10), trade_date=self.ago(days)))
        await self.s.flush()

    async def event(self, symbol: str, kind: str, *, record: int = 20, deadline: int | None = None, payable: int | None = None,
                    compute: bool = True, **terms):
        inputs = {"symbol": symbol, "action_type": kind, "document": NOTICE, "record_date": self.ago(record).isoformat(), **terms}
        if payable is not None:
            inputs["payable_date"] = self.ago(payable).isoformat()
        if deadline is not None:
            inputs["election_deadline"] = f"{(self.today + timedelta(days=deadline)).isoformat()} 17:00"
        await self.instrument(symbol)
        row = await ha.record_notice(self.s, self.firm, R.OPERATIONS, by="ops@test", **inputs)
        if compute:
            await engine.compute_entitlements(self.s, row.id, firm_id=self.firm.id)
        return row

    async def ent(self, action, key: str) -> CorporateActionEntitlement:
        return (await self.s.execute(select(CorporateActionEntitlement).where(
            CorporateActionEntitlement.corporate_action_id == action.id,
            CorporateActionEntitlement.account_id == self.accounts[key].id))).scalar_one_or_none()

    async def holding(self, key: str, symbol: str) -> Holding | None:
        return (await self.s.execute(select(Holding).where(
            Holding.account_id == self.accounts[key].id,
            Holding.instrument_id == self.instruments[symbol].id))).scalars().first()

    async def lots(self, key: str, symbol: str) -> list[TaxLot]:
        h = await self.holding(key, symbol)
        return list((await self.s.execute(select(TaxLot).where(TaxLot.holding_id == h.id)
                                          .order_by(TaxLot.acquired_on))).scalars().all()) if h else []

    async def cost(self, key: str, *symbols: str) -> float:
        total = D(0)
        for symbol in symbols:
            total += sum((D(str(l.quantity)) * D(str(l.cost_per_unit)) for l in await self.lots(key, symbol)), D(0))
        return round(float(total), 2)

    async def cash(self, key: str) -> float:
        await self.s.refresh(self.accounts[key])
        return float(self.accounts[key].cash_balance)

    async def txns(self, key: str, kind: str) -> list[Transaction]:
        return list((await self.s.execute(select(Transaction).where(
            Transaction.account_id == self.accounts[key].id, Transaction.txn_type == kind))).scalars().all())

    async def post(self, action, key: str, **figures):
        row = await self.ent(action, key)
        return await engine.post_entitlement(self.s, row.id, firm_id=self.firm.id, actor="ops@test", **figures)

    async def elect(self, action, key: str, who: str, choice: str, quantity=None, evidence=PROOF):
        row = await self.ent(action, key)
        u = self.users[who]
        return await ha.record_election(self.s, self.firm, u.role, u.id, by=u.email, entitlement_id=row.id, choice=choice,
                                        quantity=quantity, evidence=evidence)

    async def verify(self, action, key: str, **terms):
        row = await self.ent(action, key)
        return await ha.verify(self.s, self.firm, R.OPERATIONS, by="ops@test", entitlement_id=row.id,
                               **{"document": "Bank or demat statement, filed", **terms})

    async def count(self, model) -> int:
        return (await self.s.execute(select(func.count()).select_from(model).where(model.firm_id == self.firm.id))).scalar_one()

    async def close(self, action) -> None:
        """The deadline passes."""
        action.election_deadline = utcnow()
        await self.s.flush()

    def tools(self, who: str) -> ToolExecutors:
        u = self.users[who]
        return ToolExecutors(self.s, u.id, u.role, self.firm.id)


async def world(s) -> World:
    firm = Firm(id=uuid.uuid4(), name="India", slug="in-test", jurisdiction="IN", base_currency="INR")
    s.add(firm)
    await s.flush()
    w = World(s, firm)
    for key, role in (("adviser", R.ADVISER), ("other_adviser", R.ADVISER), ("para", R.PARAPLANNER), ("ops", R.OPERATIONS),
                      ("compliance", R.COMPLIANCE), ("admin", R.ADMIN), ("client", R.CLIENT)):
        await w.user(key, role)
    await w.client("Asha", adviser="adviser")
    await w.client("Bala", adviser="other_adviser")
    await w.client("Chitra")                                   # no adviser on record
    return w


async def notices(w: World) -> None:
    print("\n=== a notice is recorded from its terms, once, and changes no book ===")
    await w.instrument("PAR")
    await w.instrument("KID")
    run = w.tools("ops")
    base = {"symbol": "PAR", "action_type": "demerger", "document": NOTICE, "record_date": w.ago(20).isoformat(),
            "new_shares": 1, "held_shares": 2, "cost_percent": 30, "resulting_symbol": "KID"}
    before = (await w.count(CorporateAction), await w.count(LedgerEntry))
    card = {r["label"]: r["value"] for r in (await run.preview_change("record_corporate_action", base))["rows"]}
    check("the card names the event and its terms", (card["Event"], card["Resulting company"], card["Cost to resulting company"]),
          ("Demerger", "KID", "30.0%"))
    check("the card writes nothing", (await w.count(CorporateAction), await w.count(LedgerEntry)), before)
    for label, change, words in (
        ("no record date", {"record_date": ""}, "record date"), ("no notice named", {"document": ""}, "notice"),
        ("a term missing", {"cost_percent": ""}, "cost_percent"), ("all the cost moving", {"cost_percent": 100}, "below 100"),
        ("the company itself", {"resulting_symbol": "PAR"}, "another instrument"),
        ("an unknown instrument", {"symbol": "NOPE"}, "no instrument"),
        ("an ex date after the record date", {"ex_date": w.ago(1).isoformat()}, "ex date"),
        ("part of a share in the ratio", {"new_shares": 1.5}, "whole number")):
        await refused(label, run.record_corporate_action({**base, **change}), words)
    rights = {"symbol": "PAR", "action_type": "rights_issue", "document": NOTICE, "record_date": w.ago(5).isoformat(),
              "new_shares": 1, "held_shares": 4, "price": 50}
    await refused("an election event needs its closing time", run.record_corporate_action(rights), "closing day and time")
    await refused("a date alone is not a deadline", run.record_corporate_action(
        {**rights, "election_deadline": w.today.isoformat()}), "YYYY-MM-DD HH:MM")
    await refused("an adviser records no notice", w.tools("adviser").record_corporate_action(base), "operations")
    out = await run.record_corporate_action(base)
    check("recorded, with its card's payload", (out["actions"][0]["action_type"], out["actions"][0]["document"]), ("demerger", NOTICE))
    check("the unreviewed cost rule travels with it", out["actions"][0]["rule"]["key"], "in_demerger_cost_rule")
    await refused("the same notice twice", run.record_corporate_action(base), "already on file")


async def entitlement_and_dividend(w: World) -> None:
    print("\n=== entitlement is the book at the record date ===")
    await w.hold("Asha", "DIV", ((100, 10, 400),))
    await w.hold("Bala", "DIV", ((50, 12, 5),))           # bought after the record date
    await w.trade("Bala", "DIV", "buy", 50, 5)
    await w.hold("Chitra", "DIV", ((1, 10, 400),))
    sold = await w.holding("Chitra", "DIV")
    sold.quantity = D(0)                                  # held 30 at the record date, sold since
    await w.trade("Chitra", "DIV", "sell", 30, 3)
    action = await w.event("DIV", "cash_dividend", record=10, payable=2, cash_per_share=150, compute=False)
    prepared = await engine.prepare_compute(w.s, action.id, firm_id=w.firm.id)
    check("the preview counts the holders at the record date", (prepared["holders"], prepared["new"]), (2, 2))
    await engine.compute_entitlements(w.s, action.id, firm_id=w.firm.id)
    check("a buyer after the record date gets nothing", await w.ent(action, "Bala"), None)
    check("one who sold after it is still entitled", float((await w.ent(action, "Chitra")).shares_entitled), 30.0)
    check("and a holder gets what was held", float((await w.ent(action, "Asha")).shares_entitled), 100.0)
    await w.hold("Bala", "EXD", ((20, 10, 400),))
    await w.hold("Asha", "EXD", ((7, 10, 2),))
    await w.trade("Asha", "EXD", "buy", 7, 10)             # on the ex date: no entitlement
    ex = await w.event("EXD", "cash_dividend", record=10, cash_per_share=1, ex_date=w.ago(10).isoformat())
    check("a trade on the ex date carries none", (await w.ent(ex, "Asha"), float((await w.ent(ex, "Bala")).shares_entitled)), (None, 20.0))
    soon = await w.event("EXD", "cash_dividend", record=-5, cash_per_share=1, compute=False)
    await refused("not before the record date", engine.compute_entitlements(w.s, soon.id, firm_id=w.firm.id), "has not arrived")
    undated = await engine.create_action(w.s, firm_id=w.firm.id, instrument_id=w.instruments["EXD"].id,
                                         action_type="cash_dividend", details={"cash_per_share": 1})
    await refused("nor with no record date", engine.compute_entitlements(w.s, undated.id, firm_id=w.firm.id), "no record date")

    print("\n=== an Indian dividend is income paid to the bank; account cash is unchanged ===")
    row = await w.ent(action, "Asha")
    post = {"entitlement_id": str(row.id), "tax_deducted": 1500}
    card = {r["label"]: r["value"] for r in (await w.tools("ops").preview_change("post_corporate_action_entitlement", post))["rows"]}
    check("the card says where the money goes", ("bank" in card["Paid to"], card["Tax deducted"] != "Not stated"), (True, True))
    check("and writes nothing", (row.posted_at, len(await w.txns("Asha", "dividend"))), (None, 0))
    await refused("tax above the money", w.post(action, "Asha", tax_deducted=20000), "more than the money")
    await refused("a share figure on a dividend", w.post(action, "Asha", share_amount=3), "takes no share figure")
    await refused("a day after today", w.post(action, "Asha", effective_on=(w.today + timedelta(days=2)).isoformat()), "after today")
    out = await w.tools("ops").post_corporate_action_entitlement(post)
    check("posted through the tool", (out["status"], out["cash_amount"], out["tax_deducted"]), ("posted", 15000.0, 1500.0))
    check("account cash is unchanged", await w.cash("Asha"), 1000.0)
    [txn] = await w.txns("Asha", "dividend")
    check("the income is on the book as paid to the bank",
          (float(txn.amount), txn.lineage["paid_to"], txn.lineage["tax_deducted"]), (15000.0, "bank", 1500.0))
    check("it has no cash effect", reconciliation.cash_effect(txn), D(0))
    book = await reconciliation.book_as_of(w.s, w.accounts["Asha"], w.ago(3))
    check("rolling the book back over it leaves cash as it was", (float(book["cash"]), book["cash_comparable"]), (1000.0, True))
    await refused("posted once", w.post(action, "Asha"), "exactly once")
    await w.post(action, "Chitra")
    check("tax not stated is not nil", ((await w.ent(action, "Chitra")).tax_deducted, await w.cash("Chitra")), (None, 1000.0))

    income = await tax_habits.dividends(w.s, w.firm, w.people["Asha"], w.today)
    payer = next(p for p in income["payers"] if p["symbol"] == "DIV")
    check("the dividend reading uses the tax stated", (payer["tds"], payer["tds_basis"], income["tds"]), (1500.0, "as_stated", 1500.0))

    ahead = await w.event("DIV", "cash_dividend", record=1, payable=-4, cash_per_share=1)
    view = (await engine.read(w.s, firm_id=w.firm.id, corporate_action_id=ahead.id))[0]
    check("one not yet paid is not offered for posting", {(e["postable"], e["post_block"]) for e in view["entitlements"]},
          {(False, "not paid yet")})

    print("\n=== verification compares the statement and changes no book ===")
    before = (await w.cash("Asha"), await w.count(Transaction))
    await refused("it needs the money shown", w.verify(action, "Asha"), "cash_received")
    await refused("and a statement named", w.verify(action, "Asha", cash_received=13500, document=""), "statement")
    claimed = await w.verify(action, "Asha", cash_received=13000)
    check("a shortfall raises a claim", (claimed.status, "short by" in claimed.claim_detail, claimed.verified_at), ("claim_raised", True, None))
    card = {r["label"]: r["value"] for r in (await w.tools("ops").preview_change(
        "verify_entitlement", {"entitlement_id": str(claimed.id), "cash_received": 13500, "document": ADVICE}))["rows"]}
    check("the card shows the outcome before it is recorded", (card["Outcome"], claimed.status), ("Verified", "claim_raised"))
    done = await w.verify(action, "Asha", cash_received=13500)
    check("a later statement verifies it", (done.status, done.verified_at is not None, done.verified_by), ("verified", True, "ops@test"))
    await refused("verified is final", w.verify(action, "Asha", cash_received=1), "'verified'")
    await refused("less than gross with no tax on record asks for it", w.verify(action, "Chitra", cash_received=4000), "state the tax")
    row = await w.verify(action, "Chitra", cash_received=4050, tax_deducted=450)
    check("with it stated the figures agree", (row.status, float(row.tax_deducted)), ("verified", 450.0))
    check("no cash or trade was written by verifying", (await w.cash("Asha"), await w.count(Transaction)), before)
    await refused("an unposted one is not verified", w.verify(ex, "Bala", cash_received=1), "only a posted")
    await refused("an adviser does not verify", ha.verify(w.s, w.firm, R.ADVISER, by="a", entitlement_id=done.id,
                                                          cash_received=1, document=ADVICE), "operations")


async def outside_india(w: World) -> None:
    print("\n=== a US holder's dividend is unchanged ===")
    await w.client("Dana", values={"jurisdiction": "US"})
    await w.hold("Dana", "USD1", ((10, 10, 400),))
    action = await w.event("USD1", "cash_dividend", record=10, payable=2, cash_per_share=3)
    row = await w.ent(action, "Dana")
    await refused("it takes no typed figures", w.post(action, "Dana", tax_deducted=1), "direct holder only")
    await w.post(action, "Dana")
    check("cash is added to the account", (await w.cash("Dana"), float(row.cash_amount)), (1030.0, 30.0))
    [txn] = await w.txns("Dana", "dividend")
    check("booked as before", (reconciliation.cash_effect(txn), txn.lineage), (D("30.00"), {"corporate_action_id": str(action.id)}))

    firm = Firm(id=uuid.uuid4(), name="US", slug="us-test", jurisdiction="US", base_currency="USD")
    w.s.add(firm)
    await w.s.flush()
    us = World(w.s, firm)
    await us.client("Eli")
    await us.hold("Eli", "ABC", ((10, 10, 400),))
    inst = us.instruments["ABC"]
    plain = await engine.create_action(w.s, firm_id=firm.id, instrument_id=inst.id, action_type="cash_dividend",
                                       details={"cash_per_share": 2})
    await engine.compute_entitlements(w.s, plain.id, firm_id=firm.id)
    await us.post(plain, "Eli")
    check("a US firm's, with no record date, still computes and pays into cash", await us.cash("Eli"), 1020.0)


async def split_and_bonus(w: World) -> None:
    print("\n=== split: the lots held at the record date, at the same total cost ===")
    await w.hold("Asha", "SPL", ((60, 10, 400), (40, 20, 100), (5, 8, 2)))
    await w.trade("Asha", "SPL", "buy", 5, 2)
    split = await w.event("SPL", "split", record=10, ratio=2)
    before = await w.cost("Asha", "SPL")
    await w.post(split, "Asha")
    lots = await w.lots("Asha", "SPL")
    check("only the shares held then are split", [float(l.quantity) for l in lots], [120.0, 80.0, 5.0])
    check("total cost unchanged", (await w.cost("Asha", "SPL"), float((await w.holding("Asha", "SPL")).quantity)), (before, 205.0))
    await w.hold("Bala", "SPL", ((10, 10, 400),))
    h = await w.holding("Bala", "SPL")
    again = await w.event("SPL", "split", record=1, ratio=2)
    (await w.lots("Bala", "SPL"))[0].quantity = D(4)       # shares gone from the lots since
    h.quantity = D(4)
    await w.trade("Bala", "SPL", "sell", 6, 0)
    await refused("a position that moved since is not guessed at", w.post(again, "Bala"), "moved since")

    print("\n=== bonus: a nil-cost lot with its own date; total cost unchanged ===")
    await w.hold("Asha", "BON", ((60, 10, 400), (40, 20, 100)))
    bonus = await w.event("BON", "bonus_issue", record=20, new_shares=1, held_shares=1, allotment_date=w.ago(15).isoformat(),
                          ex_date=w.ago(20).isoformat())
    before = await w.cost("Asha", "BON")
    view = (await engine.read(w.s, firm_id=w.firm.id, corporate_action_id=bonus.id))[0]
    check("with its terms and allotment day it can post as recorded", [e["postable"] for e in view["entitlements"]], [True])
    await w.post(bonus, "Asha")
    lots = await w.lots("Asha", "BON")
    new = lots[-1]
    check("a new lot at nil cost, dated the allotment", (float(new.quantity), float(new.cost_per_unit), new.acquired_on),
          (100.0, 0.0, w.ago(15)))
    h = await w.holding("Asha", "BON")
    check("shares doubled, total cost and cash unchanged",
          (float(h.quantity), await w.cost("Asha", "BON"), float(h.cost_basis), await w.cash("Asha")), (200.0, before, 1400.0, 1000.0))
    book = await reconciliation.book_as_of(w.s, w.accounts["Asha"], w.ago(18))
    check("the book before the allotment has the old count", float(book["positions"][h.instrument_id]), 100.0)
    thirds = await w.event("BON", "bonus_issue", record=5, new_shares=1, held_shares=3)
    await refused("a fraction needs the shares credited", w.post(thirds, "Asha", effective_on=w.ago(1).isoformat()), "share_amount")
    await refused("not any number", w.post(thirds, "Asha", effective_on=w.ago(1).isoformat(), share_amount=80), "rounded")
    await refused("and an allotment day", w.post(thirds, "Asha", share_amount=66), "day the shares were allotted")
    await w.post(thirds, "Asha", effective_on=w.ago(1).isoformat(), share_amount=66)
    check("posted as the statement shows", float((await w.ent(thirds, "Asha")).share_amount), 66.0)
    claim = await w.verify(thirds, "Asha", shares_received=60)
    check("fewer shares than posted is a claim", (claim.status, float((await w.holding("Asha", "BON")).quantity)), ("claim_raised", 266.0))


async def demerger(w: World) -> None:
    print("\n=== demerger: cost by the notified share, as typed; total cost unchanged ===")
    await w.hold("Asha", "DEM", ((60, 100, 400), (40, 250, 100)))
    await w.instrument("NEWCO")
    action = await w.event("DEM", "demerger", record=20, new_shares=1, held_shares=2, cost_percent=30, resulting_symbol="NEWCO",
                           allotment_date=w.ago(10).isoformat())
    before = await w.cost("Asha", "DEM")
    card = {r["label"]: r["value"] for r in (await w.tools("ops").preview_change(
        "post_corporate_action_entitlement", {"entitlement_id": str((await w.ent(action, "Asha")).id)}))["rows"]}
    check("the card shows the split", (card["Shares credited"], "30%" in card["Cost moved"]), ("50", True))
    await w.post(action, "Asha")
    check("total cost across both is unchanged", await w.cost("Asha", "DEM", "NEWCO"), before)
    check("the notified share moved", (await w.cost("Asha", "NEWCO"), await w.cost("Asha", "DEM")),
          (round(before * 0.3, 2), round(before * 0.7, 2)))
    kids = await w.lots("Asha", "NEWCO")
    check("each new lot keeps the original lot's date, in proportion",
          [(float(l.quantity), l.acquired_on) for l in kids], [(30.0, w.ago(400)), (20.0, w.ago(100))])
    parent, child = await w.holding("Asha", "DEM"), await w.holding("Asha", "NEWCO")
    check("the parent keeps its shares; the child has its own",
          (float(parent.quantity), float(child.quantity), round(float(parent.cost_basis) + float(child.cost_basis), 2)), (100.0, 50.0, before))
    check("with no price, no value is made up", float(child.market_value), 0.0)
    check("cash unchanged", await w.cash("Asha"), 1000.0)
    bare = await w.hold("Bala", "DEM", ((10, 100, 400),))
    for lot in await w.lots("Bala", "DEM"):
        await w.s.delete(lot)
    await w.s.flush()
    await engine.compute_entitlements(w.s, action.id, firm_id=w.firm.id)
    await refused("with no lots the cost cannot be allocated", w.post(action, "Bala"), "no tax lots")
    check("and nothing moved", (float(bare.quantity), await w.holding("Bala", "NEWCO")), (10.0, None))


async def rights_and_elections(w: World) -> None:
    print("\n=== elections: from evidence, by the client's adviser or a paraplanner, once ===")
    for key in ("Asha", "Bala", "Chitra"):
        await w.hold(key, "RIG", ((100, 10, 400),))
    action = await w.event("RIG", "rights_issue", record=10, deadline=9, new_shares=1, held_shares=4, price=50)
    row = await w.ent(action, "Asha")
    ask = {"entitlement_id": str(row.id), "choice": "apply", "quantity": 10, "evidence": PROOF}
    before = await w.count(LedgerEntry)
    card = {r["label"]: r["value"] for r in (await w.tools("adviser").preview_change("record_election", ask))["rows"]}
    check("the card shows holding, rights, choice and evidence",
          (card["Held at record date"], card["Rights"], card["Choice"], card["Quantity"], card["Shown by"]), ("100", "25", "Apply", "10", PROOF))
    check("and records nothing", (row.status, await w.count(LedgerEntry)), ("pending", before))
    await refused("another adviser's client", w.tools("other_adviser").record_election(ask), "own clients")
    await refused("another adviser's card too", w.tools("other_adviser").preview_change("record_election", ask), "own clients")
    for who in ("ops", "compliance", "admin"):
        await refused(f"{who} records no election", w.tools(who).record_election(ask), "adviser or paraplanner")
    for label, change, words in (
        ("no evidence", {"evidence": ""}, "shows the client"), ("no choice", {"choice": ""}, "needs a choice"),
        ("a choice the event has not", {"choice": "tender"}, "one of"), ("no quantity", {"quantity": None}, "how many"),
        ("more than the rights", {"quantity": 26}, "25 rights"), ("a quantity on a lapse", {"choice": "lapse"}, "takes no quantity")):
        await refused(label, w.tools("adviser").record_election({**ask, **change}), words)
    await refused("nothing posts before an election", w.post(action, "Asha", share_amount=5, document=ADVICE,
                                                             effective_on=w.ago(1).isoformat()), "no election is on file")
    out = await w.tools("adviser").record_election(ask)
    check("recorded", (out["status"], float(row.elected_quantity), row.evidence_ref, row.election_made_by),
          ("elected", 10.0, PROOF, w.users["adviser"].email))
    check("the card payload holds this adviser's holder only",
          [e["client"] for e in out["actions"][0]["entitlements"]], ["Asha family"])
    await refused("recorded once", w.elect(action, "Asha", "adviser", "lapse"), "not open for election")
    await w.elect(action, "Chitra", "para", "renounce", 25)
    check("a paraplanner records for an unassigned client", (await w.ent(action, "Chitra")).status, "elected")

    print("\n=== rights: allotted from the holder's bank; renounced as proceeds ===")
    await refused("an empty post", w.post(action, "Asha"), "amounts stated")
    day = w.ago(1).isoformat()
    await refused("more than applied for", w.post(action, "Asha", share_amount=11, effective_on=day, document=ADVICE), "at most 10")
    await refused("no advice named", w.post(action, "Asha", share_amount=8, effective_on=day), "advice or statement")
    await refused("a different money figure", w.post(action, "Asha", share_amount=8, cash_amount=1, effective_on=day, document=ADVICE),
                  "notice's price")
    cost = await w.cost("Asha", "RIG")
    await w.post(action, "Asha", share_amount=8, effective_on=day, document=ADVICE)
    h = await w.holding("Asha", "RIG")
    new = (await w.lots("Asha", "RIG"))[-1]
    check("a lot at the issue price, dated the allotment", (float(new.quantity), float(new.cost_per_unit), new.acquired_on), (8.0, 50.0, w.ago(1)))
    check("shares and cost rise by what was paid; account cash does not move",
          (float(h.quantity), await w.cost("Asha", "RIG"), await w.cash("Asha")), (108.0, cost + 400.0, 1000.0))
    [txn] = await w.txns("Asha", "rights_allotment")
    check("paid from the bank", (txn.lineage["paid_from"], reconciliation.cash_effect(txn)), ("bank", D(0)))
    check("verified on the shares", (await w.verify(action, "Asha", shares_received=8)).status, "verified")
    await w.post(action, "Chitra", cash_amount=300, effective_on=day, document=ADVICE)
    [sale] = await w.txns("Chitra", "rights_renounced")
    check("renounced rights: proceeds to the bank, no tax worked out, holding unchanged",
          (float(sale.amount), sale.lineage["tax"], await w.cash("Chitra"), float((await w.holding("Chitra", "RIG")).quantity)),
          (300.0, "not_applied", 1000.0, 100.0))

    print("\n=== after the deadline no election is recorded, and none is defaulted ===")
    await w.close(action)
    late = await w.ent(action, "Bala")
    bala = {"entitlement_id": str(late.id), "choice": "apply", "quantity": 1, "evidence": PROOF}
    await refused("the tool refuses", w.tools("other_adviser").record_election(bala), "deadline to elect passed")
    await refused("so does its card", w.tools("other_adviser").preview_change("record_election", bala), "deadline to elect passed")
    await refused("and the engine", engine.elect(w.s, late.id, firm_id=w.firm.id, choice="apply", quantity=1, evidence=PROOF,
                                                 actor="x"), "deadline to elect passed")
    check("nothing was filled in", (late.election_choice, late.status), (None, "pending"))
    await w.post(action, "Bala", share_amount=0, document=ADVICE)
    check("posted as the advice shows, saying no election was on file",
          (late.status, late.election_choice, late.cost_basis_adjustment["election"], float((await w.holding("Bala", "RIG")).quantity)),
          ("posted", None, "none_on_file", 100.0))
    lapse = await w.event("RIG", "rights_issue", record=2, deadline=3, new_shares=1, held_shares=4, price=50)
    await w.elect(lapse, "Bala", "other_adviser", "lapse")
    await refused("a lapse allots nothing", w.post(lapse, "Bala", share_amount=2, document=ADVICE, effective_on=day), "nothing is allotted")
    await w.post(lapse, "Bala", share_amount=0, document=ADVICE)
    check("a lapse changes no book", (float((await w.holding("Bala", "RIG")).quantity), len(await w.txns("Bala", "rights_allotment"))), (100.0, 0))


async def tenders_and_idcw(w: World) -> None:
    print("\n=== buyback and open offer: accepted shares leave first-in first-out, money to the bank ===")
    for kind, symbol in (("buyback", "BUY"), ("open_offer", "OFR")):
        await w.hold("Asha", symbol, ((30, 10, 400), (70, 40, 100)))
        await w.hold("Bala", symbol, ((10, 10, 400),))
        extra = {"new_shares": 1, "held_shares": 5} if kind == "buyback" else {}
        action = await w.event(symbol, kind, record=10, deadline=5, price=60, **extra)
        await refused(f"{kind}: no more than held", w.elect(action, "Asha", "adviser", "tender", 101), "only 100")
        await w.elect(action, "Asha", "adviser", "tender", 50)
        await w.elect(action, "Bala", "other_adviser", "do_not_tender")
        day = w.ago(1).isoformat()
        await refused(f"{kind}: no more accepted than tendered", w.post(action, "Asha", share_amount=51, effective_on=day, document=ADVICE), "at most 50")
        await refused(f"{kind}: nothing accepted from one who did not tender",
                      w.post(action, "Bala", share_amount=1, effective_on=day, document=ADVICE), "do not tender".replace("do", "Do"))
        await w.post(action, "Asha", share_amount=40, effective_on=day, document=ADVICE, tax_deducted=0)
        lots = await w.lots("Asha", symbol)
        h = await w.holding("Asha", symbol)
        check(f"{kind}: the oldest lot goes first", [(float(l.quantity), float(l.cost_per_unit)) for l in lots], [(60.0, 40.0)])
        check(f"{kind}: shares and cost leave; account cash unchanged",
              (float(h.quantity), float(h.cost_basis), await w.cash("Asha")), (60.0, 2400.0, 1000.0))
        [txn] = await w.txns("Asha", kind)
        check(f"{kind}: the money is the bank's, the lots are kept and no gain or tax is worked",
              (float(txn.amount), txn.lineage["paid_to"], len(txn.lineage["lots"]), "realised_gain" in txn.lineage, txn.lineage["tax"]),
              (2400.0, "bank", 2, False, "not_applied"))
        book = await reconciliation.book_as_of(w.s, w.accounts["Asha"], w.ago(3))
        check(f"{kind}: the book before it has all the shares", float(book["positions"][h.instrument_id]), 100.0)
        claim = await w.verify(action, "Asha", shares_received=40, cash_received=2300)
        check(f"{kind}: less money than accepted is a claim", claim.status, "claim_raised")
        await w.post(action, "Bala", share_amount=0, document=ADVICE)
        check(f"{kind}: not tendered, nothing leaves", float((await w.holding("Bala", symbol)).quantity), 10.0)
    position = await tax_india.realised_this_year(w.s, [w.accounts["Asha"].id],
                                                  {"start": w.ago(300), "end": w.today})
    check("the capital-gains reading counts neither", sum(position.values()), 0.0)
    check("and the report says so", any("Buyback" in line for line in tax_india.NOT_MODELLED), True)

    print("\n=== IDCW reinvestment: income, and units with what was left after tax ===")
    await w.hold("Asha", "IDCW", ((1000, 10, 400),))
    action = await w.event("IDCW", "idcw_reinvestment", record=10, payable=8, cash_per_share=2)
    await refused("it needs the tax stated", w.post(action, "Asha", share_amount=150, document=ADVICE), "tax deducted")
    await refused("and the units", w.post(action, "Asha", tax_deducted=200, document=ADVICE), "units allotted")
    cost = await w.cost("Asha", "IDCW")
    await w.post(action, "Asha", share_amount=150, tax_deducted=200, document=ADVICE)
    h = await w.holding("Asha", "IDCW")
    check("units added at the amount reinvested; cash unchanged",
          (float(h.quantity), await w.cost("Asha", "IDCW"), await w.cash("Asha")), (1150.0, cost + 1800.0, 1000.0))
    [income] = [t for t in await w.txns("Asha", "dividend") if t.instrument_id == h.instrument_id]
    check("the income is on file, reinvested", (float(income.amount), income.lineage["paid_to"], reconciliation.cash_effect(income)),
          (2000.0, "reinvested", D(0)))
    check("verified on the units", (await w.verify(action, "Asha", shares_received=150)).status, "verified")


async def return_of_capital_and_legacy(w: World) -> None:
    print("\n=== return of capital to the bank; an election kept before quantities still posts ===")
    await w.hold("Asha", "ROC", ((100, 20, 400),))
    action = await w.event("ROC", "return_of_capital", record=10, payable=2, cash_per_share=5)
    await w.post(action, "Asha")
    [paid] = await w.txns("Asha", "distribution")
    check("cost falls, the money is the bank's, cash unchanged",
          (await w.cost("Asha", "ROC"), paid.lineage["paid_to"], reconciliation.cash_effect(paid), await w.cash("Asha")),
          (1500.0, "bank", D(0), 1000.0))
    await w.hold("Asha", "OLD", ((100, 10, 400),))
    old = await w.event("OLD", "rights_issue", record=10, deadline=5, new_shares=1, held_shares=4, price=50)
    row = await w.ent(old, "Asha")
    row.status, row.election_choice, row.election_made_at = "elected", "apply", utcnow()
    await w.s.flush()
    await refused("still held to the rights on the holding", w.post(old, "Asha", share_amount=26, document=ADVICE,
                                                                   effective_on=w.ago(1).isoformat()), "at most 25")
    await w.post(old, "Asha", share_amount=25, document=ADVICE, effective_on=w.ago(1).isoformat())
    check("posted", row.status, "posted")


async def measured_return(w: World) -> None:
    print("\n=== performance reads the new movements: neither a bonus nor a demerger is a gain or a loss ===")
    first = w.today.replace(day=1)
    months = [first]
    for _ in range(3):
        months.insert(0, (months[0] - timedelta(days=1)).replace(day=1))
    ex = months[2] + timedelta(days=20)                    # after that month's price, before the next
    series = {"PBON": (100, 100, 100, 50), "PDEM": (100, 100, 100, 70), "PKID": (60, 60, 60, 60)}
    for symbol, closes in series.items():
        inst = await w.instrument(symbol)
        for month, close in zip(months, closes):
            w.s.add(Price(firm_id=w.firm.id, instrument_id=inst.id, as_of=month + timedelta(days=14), close=D(close),
                          source="yahoo", is_real=True, currency="INR"))
    w.s.add(Price(firm_id=w.firm.id, instrument_id=w.instruments["PKID"].id, as_of=ex, close=D(60), source="yahoo",
                  is_real=True, currency="INR"))
    days = (w.today - ex).days
    await w.client("Perf")
    await w.hold("Perf", "PBON", ((10, 100, 400),))
    bonus = await w.event("PBON", "bonus_issue", record=days, new_shares=1, held_shares=1, ex_date=ex.isoformat(),
                          allotment_date=ex.isoformat())
    await w.post(bonus, "Perf")
    result = await performance.performance_for_accounts(w.s, [w.accounts["Perf"].id], firm_id=w.firm.id)
    check("a bonus at half the price returns nothing either way", (result["twr"], result["months"]), (0.0, 3))
    check("the old count is valued before it and the new after", (result["start_value"], result["end_value"]), (1000.0, 1000.0))
    check("it is named, and no purchase is counted twice",
          (result["disclosures"]["corporate_action_symbols"], result["disclosures"]["ledger_gap_lots"]), (["PBON"], 0))
    await w.client("Perf2")
    await w.hold("Perf2", "PDEM", ((10, 100, 400),))
    demerged = await w.event("PDEM", "demerger", record=days, new_shares=1, held_shares=2, cost_percent=30,
                             resulting_symbol="PKID", ex_date=ex.isoformat(), allotment_date=ex.isoformat())
    await w.post(demerged, "Perf2")
    result = await performance.performance_for_accounts(w.s, [w.accounts["Perf2"].id], firm_id=w.firm.id)
    check("value moving to the resulting company returns nothing either way", (result["twr"], result["end_value"]), (0.0, 1000.0))
    check("both are named, and the demerged lots are no unrecorded purchase",
          (result["disclosures"]["corporate_action_symbols"], result["disclosures"]["ledger_gap_lots"]), (["PDEM", "PKID"], 0))


async def tasks_and_timeliness(w: World) -> None:
    print("\n=== one task for the adviser per holder per event, before the deadline ===")
    async def mine():
        return list((await w.s.execute(select(Task).where(Task.firm_id == w.firm.id, Task.source == ha.TASK_SOURCE)
                                       .order_by(Task.title))).scalars().all())

    start = await ha.timeliness(w.s, w.firm)
    check("with nothing past a deadline or posted, not assessed",
          (start["elections"]["due"], start["elections"]["surfaced_rate"], start["elections"]["elected_rate"],
           start["verification"]["verified_rate"]), (0, None, None, None))
    for key in ("Asha", "Bala", "Chitra"):
        await w.hold(key, "TSK", ((40, 10, 400),))
    await w.hold("Dana", "TSK", ((40, 10, 400),))
    action = await w.event("TSK", "buyback", record=5, deadline=6, new_shares=1, held_shares=4, price=20, compute=False)
    first = await ha.sweep(w.s, w.firm)
    check("raised before entitlements are even computed: one per Indian holder", first["raised"], 3)
    check("a second run adds none", (await ha.sweep(w.s, w.firm))["raised"], 0)
    await engine.compute_entitlements(w.s, action.id, firm_id=w.firm.id)
    check("nor after computing them", (await ha.sweep(w.s, w.firm))["raised"], 0)
    tasks = await mine()
    owners = {t.household_id: t.assigned_to for t in tasks}
    check("each to the recorded adviser, none invented for the unassigned",
          (owners[w.homes["Asha"].id], owners[w.homes["Bala"].id], owners[w.homes["Chitra"].id]),
          (w.users["adviser"].id, w.users["other_adviser"].id, None))
    check("due on the closing day, titled for one holder", ({t.due_date for t in tasks}, all("TSK buyback" in t.title for t in tasks)),
          ({w.today + timedelta(days=6)}, True))
    tasks[0].status = "done"
    check("a finished task is not raised again", (await ha.sweep(w.s, w.firm))["raised"], 0)
    other = await w.event("TSK", "rights_issue", record=4, deadline=6, new_shares=1, held_shares=4, price=20)
    await w.elect(other, "Asha", "adviser", "lapse")
    check("a second event raises its own, none where the election is already in", (await ha.sweep(w.s, w.firm))["raised"], 2)
    closed = await w.event("TSK", "open_offer", record=3, deadline=6, price=20)
    await w.close(closed)
    check("none after the deadline", (await ha.sweep(w.s, w.firm))["raised"], 0)

    print("\n=== timeliness: surfaced and recorded in time, and the misses named ===")
    await w.elect(action, "Asha", "adviser", "do_not_tender")
    await w.close(action)
    measured = await ha.timeliness(w.s, w.firm)
    e = measured["elections"]
    check("six holder-events past their deadline", (e["due"], e["surfaced"], e["elected"]), (6, 3, 1))
    check("rates out of them", (e["surfaced_rate"], e["elected_rate"]), (0.5, round(1 / 6, 4)))
    missed = {(m["client"], m["event"]): m["missed"] for m in e["misses"]}
    check("told in time but nothing recorded", missed[("Bala family", "buyback")], ["No election recorded by the deadline"])
    check("neither, on the offer that closed first", len(missed[("Asha family", "open offer")]), 2)
    check("the one told and recorded is no miss", ("Asha family", "buyback") in missed, False)
    scoped = await ha.timeliness(w.s, w.firm, {str(w.homes["Asha"].id)})
    check("an adviser's reading is their own clients", {m["client"] for m in scoped["elections"]["misses"]}, {"Asha family"})
    await w.post(action, "Asha", share_amount=0, document=ADVICE)
    v = (await ha.timeliness(w.s, w.firm))["verification"]
    check("a posting waits to be verified, by name", (v["posted"], v["verified"], [x["client"] for x in v["waiting"]]), (1, 0, ["Asha family"]))
    await w.verify(action, "Asha")
    v = (await ha.timeliness(w.s, w.firm))["verification"]
    check("then counts", (v["verified"], v["verified_rate"]), (1, 1.0))


async def access(w: World) -> None:
    print("\n=== who reads and who writes ===")
    for name in NAMES:
        check(f"{name} stops for a Confirm", TOOLS[name].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
    check("a client holds none of them", [n for n in (*NAMES, "read_corporate_actions") if n in tools_for_role(R.CLIENT) or n in CLIENT_TOOLS], [])
    check("elections are the adviser's and paraplanner's", TOOLS["record_election"].roles_required, {R.ADVISER, R.PARAPLANNER})
    check("verification is the posters'", TOOLS["verify_entitlement"].roles_required,
          TOOLS["post_corporate_action_entitlement"].roles_required)
    check("advisers and paraplanners read", {R.ADVISER, R.PARAPLANNER} <= TOOLS["read_corporate_actions"].roles_required, True)
    check("no tool lets an agent elect", [k for k in TOOLS if "elect" in k and "corporate" in k], [])
    adviser = await w.tools("adviser").read_corporate_actions({})
    names = {e["client"] for a in adviser["actions"] for e in a["entitlements"]}
    check("an adviser reads their own clients only", (names, adviser["own_clients_only"]), ({"Asha family"}, True))
    check("with counts of their own", all(a["entitlement_count"] <= 1 for a in adviser["actions"]), True)
    para = await w.tools("para").read_corporate_actions({})
    check("a paraplanner reads the firm's", len({e["client"] for a in para["actions"] for e in a["entitlements"]}) > 1, True)
    check("the reading carries timeliness", para["timeliness"]["elections"]["due"] > 0, True)

    await w.hold("Asha", "API", ((40, 10, 400),))
    action = await w.event("API", "buyback", record=5, deadline=4, new_shares=1, held_shares=4, price=20)
    eid = str((await w.ent(action, "Asha")).id)
    api = FastAPI()
    api.include_router(routes.router)
    who = {"user": w.users["adviser"]}

    async def same_session():
        yield w.s

    api.dependency_overrides[get_db] = same_session
    api.dependency_overrides[get_current_user] = lambda: who["user"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://test") as http:
        async def call(user: str, method: str, path: str, body=None):
            who["user"] = w.users[user]
            r = await http.request(method, f"/api/corporate-actions{path}", json=body)
            return r.status_code, r.json()

        listed = (await call("adviser", "GET", ""))[1]
        check("the page list is scoped the same way", sum(a["entitlement_count"] for a in listed["items"])
              == sum(a["entitlement_count"] for a in (await w.tools("adviser").read_corporate_actions({}))["actions"]), True)
        check("and carries timeliness", "elections" in listed["timeliness"], True)
        rows = (await call("other_adviser", "GET", f"/{action.id}/entitlements"))[1]["items"]
        check("another adviser sees no holder of it", rows, [])
        body = {"choice": "tender", "quantity": 5, "evidence": PROOF}
        for user, want in (("ops", 403), ("compliance", 403), ("client", 403), ("other_adviser", 422)):
            check(f"route: {user} elects", (await call(user, "POST", f"/entitlements/{eid}/elect", body))[0], want)
        check("route: no evidence", (await call("adviser", "POST", f"/entitlements/{eid}/elect", {"choice": "tender", "quantity": 5}))[0], 422)
        status, out = await call("adviser", "POST", f"/entitlements/{eid}/elect", body)
        check("route: the client's adviser", (status, out["status"], out["elected_quantity"]), (200, "elected", 5.0))
        status, out = await call("ops", "POST", f"/entitlements/{eid}/post",
                                 {"share_amount": 5, "effective_on": w.ago(1).isoformat(), "document": ADVICE})
        check("route: operations posts from the advice", (status, out["status"]), (200, "posted"))

    print("\n=== another firm sees nothing, and the ledger holds ===")
    other = Firm(id=uuid.uuid4(), name="Else", slug="else-test", jurisdiction="IN", base_currency="INR")
    w.s.add(other)
    await w.s.flush()
    o = World(w.s, other)
    await o.user("ops", R.OPERATIONS)
    await o.user("para", R.PARAPLANNER)
    await refused("its paraplanner elects nothing here", o.tools("para").record_election(
        {"entitlement_id": eid, "choice": "tender", "quantity": 1, "evidence": PROOF}), "not found")
    await refused("its operations verifies nothing here", o.tools("ops").verify_entitlement(
        {"entitlement_id": eid, "cash_received": 1, "document": ADVICE}), "not found")
    await refused("its notice cannot name this firm's instrument", o.tools("ops").record_corporate_action(
        {"symbol": "API", "action_type": "split", "ratio": 2, "record_date": w.ago(1).isoformat(), "document": NOTICE}), "no instrument")
    check("and reads none", (await o.tools("ops").read_corporate_actions({}))["actions"], [])
    kinds = {e.event_type for e in (await w.s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == w.firm.id))).scalars().all()}
    check("notice, election, posting and verification are on the ledger",
          {"corporate_action_recorded", "corporate_action_elected", "corporate_action_posted", "corporate_action_verified"} <= kinds, True)
    check("the chain holds", (await ledger.verify_chain(w.s, w.firm.id))["valid"], True)

    w.firm.settings = {"foundation": {"sources": {"positions": "wealth.mcp"}}}
    await w.s.flush()
    held = await w.event("API", "split", record=0, ratio=2)
    await refused("a book another product keeps is not written to", w.post(held, "Asha"), "keeps this firm's book")
    w.firm.settings = {}


async def seeded(Session) -> None:
    print("\n=== the demonstration firm: an invented dividend and rights issue, once ===")
    async with Session() as s:
        firm = await india_demo.build(s, quotes=None)
        await s.commit()

        async def cash():
            return sorted(float(a.cash_balance) for a in (await s.execute(select(Account).where(Account.firm_id == firm.id))).scalars().all())

        async def n(model):
            return (await s.execute(select(func.count()).select_from(model).where(model.firm_id == firm.id))).scalar_one()

        before = await cash()
        skipped: list[str] = []
        check("two events added", (await india_corporate_actions.add(s, firm, skipped), skipped), (2, []))
        await s.commit()
        first = (await n(CorporateAction), await n(CorporateActionEntitlement), await n(Task), await n(Transaction), await n(LedgerEntry))
        check("a second run adds nothing", await india_corporate_actions.add(s, firm, []), 0)
        check("and writes nothing",
              (await n(CorporateAction), await n(CorporateActionEntitlement), await n(Task), await n(Transaction), await n(LedgerEntry)), first)
        actions = (await s.execute(select(CorporateAction).where(CorporateAction.firm_id == firm.id))).scalars().all()
        check("each says it is invented for the demonstration",
              ({a.source for a in actions}, all("Demonstration record" in a.details["document"] for a in actions)),
              ({india_corporate_actions.MARK}, True))
        rows = (await s.execute(select(CorporateActionEntitlement).where(CorporateActionEntitlement.firm_id == firm.id))).scalars().all()
        check("one dividend credit posted and verified, one election recorded, the rest open",
              (sum(r.status == "verified" for r in rows), sum(r.status == "elected" for r in rows), sum(r.status == "pending" for r in rows) >= 2),
              (1, 1, True))
        check("no demonstration cash moved", await cash(), before)
        waiting = (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.source == ha.TASK_SOURCE))).scalars().all()
        rights = next(a for a in actions if a.action_type == "rights_issue")
        unelected = [r for r in rows if r.corporate_action_id == rights.id and r.election_made_at is None]
        check("an adviser task for each holder still to choose", (len(waiting), all(t.assigned_to for t in waiting)), (len(unelected), True))
        view = await ha.timeliness(s, firm)
        check("its measure is worked from the records", (view["verification"]["posted"], view["verification"]["verified"], view["elections"]["due"]),
              (1, 1, 0))
        real = Firm(id=uuid.uuid4(), name="Real", slug="real", jurisdiction="IN", base_currency="INR")
        s.add(real)
        await s.flush()
        check("none on a firm that is not a demonstration", await india_corporate_actions.add(s, real, []), 0)

    async with Session() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == india_demo.SLUG))).scalar_one()
        mine = (await s.execute(select(CorporateAction).where(CorporateAction.firm_id == firm.id,
                                                              CorporateAction.action_type == "rights_issue"))).scalar_one()
        mine.source = "recorded by a person"
        await s.flush()
        check("an event a person has on file is left as it is", (await india_corporate_actions.add(s, firm, []), mine.source),
              (0, "recorded by a person"))
        await s.rollback()


def wiring() -> None:
    print("\n=== wired up ===")
    source = lambda p: (ROOT / p).read_text(encoding="utf-8")  # noqa: E731
    from seed import india_demo_backfill

    check("the backfill still loads", callable(india_demo_backfill.main), True)
    boot = source("backend/app/db_bootstrap.py")
    check("the new columns are added to a deployed table",
          all(c in boot for c in ("elected_quantity NUMERIC(24,6)", "evidence_ref VARCHAR(300)", "tax_deducted NUMERIC(20,2)",
                                  "verified_by VARCHAR(200)", "ALTER TABLE corporate_action_entitlement ADD COLUMN IF NOT EXISTS")), True)
    check("the worker raises the tasks", 'id="corporate_elections"' in source("backend/app/atlas/worker.py"), True)
    check("the backfill adds the demonstration events",
          "await india_corporate_actions.add(s, firm, action_skipped)" in source("backend/seed/india_demo_backfill.py"), True)
    renderer = source("frontend/app/workspace/components/artifacts/ArtifactRenderer.tsx")
    panes = source("frontend/lib/paneViews.ts")
    check("each tool has its card and its pane", [(f'case "{n}":' in renderer, f'case "{n}":' in panes) for n in NAMES], [(True, True)] * 3)
    inventory = {row[0] for row in ai_governance_backfill._TOOLS}
    check("each is on the AI inventory", [n for n in NAMES if n not in inventory], [])
    check("the cost rules are cited and read as assumed",
          [law_figures.get(k).source.startswith("ASSUMED") for k in ha.RULES.values()], [True] * 3)


async def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        for part in ("holders", "seed"):
            db = create_async_engine(f"sqlite+aiosqlite:///{Path(folder, part + '.db').as_posix()}")
            async with db.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            Session = async_sessionmaker(db, expire_on_commit=False)
            if part == "holders":
                async with Session() as s:
                    w = await world(s)
                    for step in (notices, entitlement_and_dividend, outside_india, split_and_bonus, demerger,
                                 rights_and_elections, tenders_and_idcw, return_of_capital_and_legacy, measured_return):
                        await step(w)
                async with Session() as s:
                    fresh = await world_named(s, "in-tasks")
                    await tasks_and_timeliness(fresh)
                    await access(fresh)
            else:
                await seeded(Session)
            await db.dispose()  # otherwise the process hangs on the open pool at exit
    wiring()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


async def world_named(s, slug: str) -> World:
    """A fresh Indian firm for the task and timeliness figures, with a US household in it."""
    firm = Firm(id=uuid.uuid4(), name="India tasks", slug=slug, jurisdiction="IN", base_currency="INR")
    s.add(firm)
    await s.flush()
    w = World(s, firm)
    for key, role in (("adviser", R.ADVISER), ("other_adviser", R.ADVISER), ("para", R.PARAPLANNER), ("ops", R.OPERATIONS),
                      ("compliance", R.COMPLIANCE), ("admin", R.ADMIN), ("client", R.CLIENT)):
        await w.user(key, role)
    await w.client("Asha", adviser="adviser")
    await w.client("Bala", adviser="other_adviser")
    await w.client("Chitra")
    await w.client("Dana", values={"jurisdiction": "US"})
    return w


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
