"""Prove B-510: fee terms are changed, ended and refunded (L200-5 defect E17).

  1. Terms are recorded from the signed document and change only when a second person confirms them.
  2. A change inside a quarter bills both parts, once: no day twice, none missed, each on its own value.
  3. Ended terms have their last parts billed, the last whole arrears period included.
  4. A client who is leaving is billed nothing in advance; their final part is worked on the book as it stood.
  5. A bill that runs past the last day is credited in full and billed again pro rata, the unexpired figure exact. What was
     taken stands against the new bill; the rest is a refund, recorded as repaid from evidence, with its days.
  6. A back-dated change reaches the periods behind it, and charges no day twice.
  7. The gates still hold: a draft of ended terms, a price that cannot be relied on, an adviser family's cap.
  8. Every write is a tool behind a Confirm card; roles and firm are checked; a client holds none.

Every figure is invented and worked by hand beside its check. Runs against a throwaway SQLite database.

    python -m tests.verify_fee_terms
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import billing, billing_run, billing_views, client_view, exits, fee_terms, firm_time
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.billing import FeeArrangement, Invoice
from app.models.consent_registry import ConsentRecord
from app.models.enums import UserRole
from app.models.fee_terms import FeeRefund, FeeRepayment, FeeTermsChange
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.onboarding import FeeSchedule
from app.models.portfolio import Holding, Instrument, Price, Transaction
from app.models.tenant import Firm

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
DOC = "Signed supplement to the agreement, filed in the client folder"
WHY = "The client signed new terms"
WRITES = ("change_fee_terms", "end_fee_terms", "decide_fee_terms", "rebill_ended_fee", "record_fee_repayment")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (fee_terms.FeeTermsError, ExecutorError, billing_run.BillingError) as exc:
        ok = contains.lower() in str(exc).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(exc)[:100]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def section(title: str, fn) -> None:
    print(f"\n=== {title} ===")
    try:
        await fn()
    except Exception as exc:  # noqa: BLE001 - reported as a failure with what raised
        import traceback

        traceback.print_exc()
        FAIL.append(title)
        print(f"  FAIL  {title}: {type(exc).__name__}: {str(exc)[:400]}")


def cents(value) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def quarter_start(d: date) -> date:
    return date(d.year, (d.month - 1) // 3 * 3 + 1, 1)


class Book:
    """A firm outside India. A mandate holds 99,000 units and 10,000 cash: at 10 a unit, 1,000,000."""

    def __init__(self, s):
        self.s = s

    async def open(self, slug="terms"):
        s = self.s
        self.firm = Firm(id=uuid.uuid4(), name=slug, slug=slug, base_currency="NZD", jurisdiction="NZ", settings={})
        s.add(self.firm)
        await s.flush()
        self.today = firm_time.today(self.firm)
        self.cq = quarter_start(self.today)                                  # this quarter
        self.pq = quarter_start(self.cq - timedelta(days=1))                 # the one before
        self.cq_days = (quarter_start(self.cq + timedelta(days=95)) - self.cq).days
        self.pq_days = (self.cq - self.pq).days
        self.one = FeeSchedule(id=uuid.uuid4(), firm_id=self.firm.id, code="ONE", name="One per cent", fee_type="flat_bps",
                               flat_bps=100, currency="NZD")
        self.two = FeeSchedule(id=uuid.uuid4(), firm_id=self.firm.id, code="TWO", name="Two per cent", fee_type="flat_bps",
                               flat_bps=200, currency="NZD")
        s.add_all([self.one, self.two])
        self.users = {}
        for key, role in (("ops", UserRole.OPERATIONS), ("ops2", UserRole.OPERATIONS), ("adviser", UserRole.ADVISER),
                          ("leader", UserRole.BRANCH_LEADER), ("compliance", UserRole.COMPLIANCE), ("admin", UserRole.ADMIN),
                          ("client", UserRole.CLIENT)):
            u = User(id=uuid.uuid4(), firm_id=self.firm.id, email=f"{key}@{slug}", full_name=key.title(), hashed_password="x", role=role)
            s.add(u)
            self.users[key] = u
        await s.flush()
        return self

    async def instrument(self, symbol, prices=None):
        """Prices as (day, close, real)."""
        inst = Instrument(id=uuid.uuid4(), firm_id=self.firm.id, symbol=symbol, name=symbol, asset_class="equity")
        self.s.add(inst)
        await self.s.flush()
        for day, close, real in (prices if prices is not None else [(self.today - timedelta(days=3), 10, True)]):
            self.s.add(Price(firm_id=self.firm.id, instrument_id=inst.id, as_of=day, close=close, currency="NZD",
                             source="test" if real else "synthetic", is_real=real))
        await self.s.flush()
        return inst

    async def mandate(self, name, inst, *, method="arrears", since=date(2020, 1, 1), market_value=990_000, consent=True):
        s = self.s
        home = Household(id=uuid.uuid4(), firm_id=self.firm.id, name=f"{name} household")
        s.add(home)
        await s.flush()
        p = Person(id=uuid.uuid4(), firm_id=self.firm.id, household_id=home.id, full_name=name)
        s.add(p)
        await s.flush()
        m = Mandate(id=uuid.uuid4(), firm_id=self.firm.id, person_id=p.id, name=name, mandate_type="advisory", is_active=True)
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=self.firm.id, mandate_id=m.id, name=f"{name} account", currency="NZD", cash_balance=Decimal("10000"))
        s.add(a)
        await s.flush()
        s.add(Holding(id=uuid.uuid4(), firm_id=self.firm.id, account_id=a.id, instrument_id=inst.id, quantity=Decimal("99000"),
                      market_value=Decimal(str(market_value)), cost_basis=Decimal("0")))
        await billing.activate_arrangement(
            s, firm_id=self.firm.id, mandate=m, fee_schedule_id=self.one.id, billing_method=method, billing_frequency="quarterly",
            householding=False, effective_from=since, set_by="maker@x", set_at=NOW, confirmed_by="checker@x", confirmed_at=NOW)
        if consent:
            s.add(ConsentRecord(firm_id=self.firm.id, household_id=home.id, kind="fee_debit", status="granted", given_by=name,
                                given_on=self.today - timedelta(days=400), method="signed_form", evidence="Signed authority on file",
                                recorded_by="ops@terms"))
        await s.flush()
        return m, a, home

    def tools(self, who="ops"):
        u = self.users[who]
        return ToolExecutors(self.s, u.id, u.role, self.firm.id)

    async def record(self, kind, mandate, who="adviser", **terms):
        u = self.users[who]
        terms = {"document": DOC, "reason": WHY, **terms}
        return await fee_terms.record(self.s, self.firm.id, u.role, kind=kind, by=u.email, mandate_id=mandate.id, **terms)

    async def confirm(self, change, who="leader"):
        u = self.users[who]
        return await fee_terms.decide(self.s, self.firm.id, u.role, by=u.email, change_id=change.id, decision="confirm")

    async def run(self, as_of=None, *, approve=True, **kwargs):
        run = await billing_run.propose_run(self.s, self.firm.id, as_of=as_of)
        if run is not None and approve:
            await billing_run.approve_run(self.s, run, approved_by="ops@terms", **kwargs)
        return run

    async def bills(self, mandate) -> list[Invoice]:
        return list((await self.s.execute(select(Invoice).where(Invoice.mandate_id == mandate.id, Invoice.status != "void")
                                          .order_by(Invoice.period_start, Invoice.created_at, Invoice.amount))).scalars().all())

    async def entries(self, mandate, as_of=None) -> list[dict]:
        pv = await billing.preview(self.s, self.firm.id, as_of=as_of)
        return [e for e in pv["arrangements"] if e["mandate_id"] == str(mandate.id)]

    async def cash(self, account) -> float:
        await self.s.refresh(account)
        return float(account.cash_balance)


@asynccontextmanager
async def fresh():
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            yield s
    finally:
        await db.dispose()


def span(row) -> tuple:
    calc = row.calculation if isinstance(row, Invoice) else row
    return calc.get("covered_from"), calc.get("covered_to")


# ── 0. The arithmetic ─────────────────────────────────────────────────────────

async def arithmetic() -> None:
    q = (date(2026, 10, 1), date(2026, 12, 31))                              # 92 days
    p = fee_terms.pro_rata(2500, q, date(2026, 10, 31))                      # 2500 x 31/92 = 842.39
    check("31 of 92 days ran", (p["days"], p["days_run"], p["earned"], p["unexpired"]), (92, 31, Decimal("842.39"), Decimal("1657.61")))
    p = fee_terms.pro_rata(1000.01, q, date(2026, 11, 15))                   # half of 100001 cents rounds up on what ran
    check("the two parts always add to the bill", (p["earned"], p["unexpired"], p["earned"] + p["unexpired"]),
          (Decimal("500.01"), Decimal("500.00"), Decimal("1000.01")))
    p = fee_terms.pro_rata(2500, q, date(2026, 9, 30))
    check("ended before the first day billed: all of it is unexpired", (p["days_run"], p["unexpired"]), (0, Decimal("2500.00")))
    check("an old part-period bill covers the last days of its period",
          billing.covered_days(*q, {"period_fraction": 46 / 92}), (date(2026, 11, 16), date(2026, 12, 31)))
    check("days are covered across two bills with no gap, not with one",
          (billing.all_billed(q, [(date(2026, 11, 16), q[1]), (q[0], date(2026, 11, 15))]),
           billing.all_billed(q, [(date(2026, 11, 17), q[1]), (q[0], date(2026, 11, 15))])), (True, False))


# ── 1 and 2. Recording, the second person, and a change inside a quarter ───────

async def change_mid_quarter() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        day = b.pq + timedelta(days=45)
        inst = await b.instrument("AAA", [(day - timedelta(days=1), 10, True), (b.today - timedelta(days=3), 12, True)])
        m, a, home = await b.mandate("Changer", inst, since=b.pq, market_value=1_188_000)
        base = {"mandate_id": m.id, "effective_on": day.isoformat(), "document": DOC, "reason": WHY, "fee_schedule": "TWO"}
        adviser = b.users["adviser"]

        async def prepare(**over):
            return await fee_terms.prepare_change(s, b.firm.id, over.pop("role", adviser.role), **{**base, **over})

        await refused("the day is never assumed", prepare(effective_on=None), "not assumed")
        await refused("nor a future one taken", prepare(effective_on=(b.today + timedelta(days=1)).isoformat()), "from the day they take effect")
        await refused("a start before the running terms", prepare(effective_on=b.pq.isoformat()), "after the running ones")
        await refused("no signed document", prepare(document=" "), "signed document")
        await refused("no reason", prepare(reason=""), "why the terms change")
        await refused("nothing differs", prepare(fee_schedule="ONE"), "nothing differs")
        await refused("a schedule not in the library", prepare(fee_schedule="NINE"), "library")
        await refused("compliance records no terms", prepare(role=UserRole.COMPLIANCE), "recorded by")
        await refused("nor does an administrator", prepare(role=UserRole.ADMIN), "recorded by")
        await refused("nor a client", prepare(role=UserRole.CLIENT), "recorded by")

        card = await b.tools("adviser").preview_change("change_fee_terms", {**base, "mandate_id": str(m.id)})
        rows = {r["label"]: r["value"] for r in card["rows"]}
        check("the Confirm card names both terms and the second person",
              ("One per cent" in rows["Running terms"], "Two per cent" in rows["New terms"], "second person" in rows["Effect"]), (True, True, True))
        check("and writes nothing", (await s.execute(select(FeeTermsChange))).scalars().all(), [])
        before = [(e["amount"], e["arrangement_id"]) for e in await b.entries(m)]
        out = await b.tools("ops").execute("change_fee_terms", {**base, "mandate_id": str(m.id)})
        change = (await s.execute(select(FeeTermsChange))).scalar_one()
        check("recorded, waiting", (change.status, len(out["waiting"]), change.recorded_by), ("waiting", 1, "ops@terms"))
        check("nothing changes before a second person", [(e["amount"], e["arrangement_id"]) for e in await b.entries(m)], before)
        await refused("one change waits at a time", prepare(), "already waiting")

        await refused("the maker may not confirm", b.confirm(change, "ops"), "second person")
        await refused("an adviser may not confirm", b.confirm(change, "adviser"), "operations or a branch leader")
        await refused("compliance may not confirm", b.confirm(change, "compliance"), "operations or a branch leader")
        await refused("nor an administrator", b.confirm(change, "admin"), "operations or a branch leader")
        await refused("the maker's card is refused too",
                      b.tools("ops").preview_change("decide_fee_terms", {"change_id": str(change.id), "decision": "confirm"}), "second person")
        await refused("declining takes a reason", b.tools("compliance").execute(
            "decide_fee_terms", {"change_id": str(change.id), "decision": "decline"}), "why it is declined")
        card = await b.tools("ops2").preview_change("decide_fee_terms", {"change_id": str(change.id), "decision": "confirm"})
        check("the second person's card names the maker", next(r["value"] for r in card["rows"] if r["label"] == "Recorded by"), "ops@terms")
        await b.tools("ops2").execute("decide_fee_terms", {"change_id": str(change.id), "decision": "confirm"})
        await refused("decided once", b.confirm(change), "already confirmed")

        old, new = (await s.execute(select(FeeArrangement).where(FeeArrangement.mandate_id == m.id)
                                    .order_by(FeeArrangement.effective_from))).scalars().all()
        check("the old terms end the day before, from the document", (old.status, old.ended_on, old.end_document), ("ended", day - timedelta(days=1), DOC))
        check("the new ones carry both people", (new.status, new.effective_from, new.set_by, new.confirmed_by, new.replaces_id),
              ("active", day, "ops@terms", "ops2@terms", old.id))
        check("and the mandate reads the new schedule", m.fee_schedule_id, b.two.id)

        parts = sorted(await b.entries(m), key=lambda e: e["covered_from"])
        check("both parts are due", [span(e) for e in parts],
              [(b.pq.isoformat(), (day - timedelta(days=1)).isoformat()), (day.isoformat(), (b.cq - timedelta(days=1)).isoformat())])
        # Old: 99,000 x 10 on its last day + 10,000 = 1,000,000 at 1%, 45 days. New: 1,198,000 today at 2%, the rest.
        old_fee = cents(1_000_000 * 0.01 / 4 * 45 / b.pq_days)
        new_fee = cents(1_198_000 * 0.02 / 4 * (b.pq_days - 45) / b.pq_days)
        check("each part on its own terms and value", [e["amount"] for e in parts], [old_fee, new_fee])
        check("the old part is valued as the book stood on its last day", (parts[0]["valuation"]["basis"], parts[0]["valuation"]["basis_date"]),
              ("as_at", (day - timedelta(days=1)).isoformat()))
        await b.run()
        bills = await b.bills(m)
        check("both billed and taken, on a price as old as that day", [(i.status, float(i.amount)) for i in sorted(bills, key=lambda i: span(i)[0])],
              [("debited", old_fee), ("debited", new_fee)])
        check("the cash fell by both", await b.cash(a), cents(10_000 - old_fee - new_fee))
        check("a second run bills neither again", await billing_run.propose_run(s, b.firm.id), None)
        check("and the last part drops out of the preview", [e["final_part"] for e in await b.entries(m)], [False])

        twin = Invoice(firm_id=b.firm.id, run_id=bills[0].run_id, kind="invoice", status="draft", arrangement_id=new.id, mandate_id=m.id,
                       household_id=home.id, mandate_name=m.name, period_start=b.pq, period_end=b.cq - timedelta(days=1), amount=1,
                       currency="NZD", calculation={"covered_from": b.pq.isoformat(), "covered_to": b.pq.isoformat()}, checks=[])
        s.add(twin)
        await s.flush()
        from app.aurea_core.billing_reconcile import reconcile_invoice

        found = {c["code"] for c in await reconcile_invoice(s, twin)}
        check("a day already billed under the old terms is not billed under the new", "duplicate_period" in found, True)
        check("billing reads the fee terms", (await billing_views.overview(s, b.firm.id))["fee_terms"],
              {"waiting": 0, "to_rebill": 0, "refunds_outstanding": 0})


async def declined() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        m, _, _ = await b.mandate("Declined", await b.instrument("AAA"))
        change = await b.record("change", m, effective_on=b.today.isoformat(), billing_frequency="monthly")
        u = b.users["compliance"]
        await fee_terms.decide(s, b.firm.id, u.role, by=u.email, change_id=change.id, decision="decline", note="Not the signed copy")
        arrangements = (await s.execute(select(FeeArrangement).where(FeeArrangement.mandate_id == m.id))).scalars().all()
        check("compliance declines, and the terms stand", [(x.status, x.billing_frequency) for x in arrangements], [("active", "quarterly")])
        change = await b.record("end", m, who="ops", last_day=b.today.isoformat())
        u = b.users["ops"]
        await fee_terms.decide(s, b.firm.id, u.role, by=u.email, change_id=change.id, decision="decline", note="Recorded in error")
        check("the recorder may withdraw", change.status, "declined")
        other = await Book(s).open("other")
        change = await b.record("end", m, last_day=b.today.isoformat())
        await refused("another firm reads no change", other.confirm(change), "not this firm's")
        await refused("nor records against the mandate", other.record("end", m, last_day=other.today.isoformat()), "not in this firm")


# ── 3. The last arrears periods of ended terms ────────────────────────────────

async def closed_still_running() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        m, _, _ = await b.mandate("ClosedRunning", await b.instrument("AAA"))
        m.is_active = False
        await s.flush()
        pv = await billing.preview(s, b.firm.id)
        check("a closed mandate whose terms still run is named, not silently dropped",
              (pv["arrangements"], [x["mandate_name"] for x in pv["not_billed"]]), ([], ["ClosedRunning"]))
        await b.confirm(await b.record("end", m, last_day=b.today.isoformat()))
        check("ending its terms bills the days they ran", [e["final_part"] for e in (await billing.preview(s, b.firm.id))["arrangements"]],
              [True, True])


async def ended_arrears() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        last = max(b.cq, b.today - timedelta(days=10))
        days = sorted({b.cq - timedelta(days=1), last, b.today - timedelta(days=3)})
        m, a, _ = await b.mandate("Ender", await b.instrument("AAA", [(d, 10, True) for d in days]))
        change = await b.record("end", m, last_day=last.isoformat())
        await b.confirm(change)
        parts = sorted(await b.entries(m), key=lambda e: e["covered_from"])
        check("the unbilled whole period and the last part are both due", [span(e) for e in parts],
              [(b.pq.isoformat(), (b.cq - timedelta(days=1)).isoformat()), (b.cq.isoformat(), last.isoformat())])
        n = (last - b.cq).days + 1
        check("1,000,000 at 1%: a quarter, then the days run", [e["amount"] for e in parts], [2500.0, cents(2500 * n / b.cq_days)])
        view = await fee_terms.view(s, b.firm.id)
        check("read before billing as last parts not drafted", [r["state"] for r in view["final_parts"]], ["not drafted"] * 2)
        listed = (await billing.preview(s, b.firm.id))["no_agreement"]
        check("the mandate reads as having ended terms", [u["terms_ended_on"] for u in listed], [last.isoformat()])
        m.is_active = False                                        # an exit closed: the last part is still billed
        await s.flush()
        await b.run()
        check("billed though the mandate is closed", [i.status for i in await b.bills(m)], ["debited", "debited"])
        check("and only once", (await billing_run.propose_run(s, b.firm.id), await b.entries(m)), (None, []))
        check("nothing is left unbilled", (await fee_terms.view(s, b.firm.id))["final_parts"], [])


# ── 4. A client who is leaving ────────────────────────────────────────────────

async def leaving() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        last = max(b.cq, b.today - timedelta(days=5))
        days = sorted({b.cq - timedelta(days=1), last, b.today - timedelta(days=3)})
        inst = await b.instrument("AAA", [(d, 10, True) for d in days])
        m, a, home = await b.mandate("Leaver", inst, method="advance")
        late, _, other = await b.mandate("LeaverLate", inst)
        for h in (home, other):
            await exits.start_departure(s, h.id, firm_id=b.firm.id, by="adviser@terms", notice_date=b.today,
                                        reason="Moving firm", source_document="Letter of notice")
        pv = await billing.preview(s, b.firm.id)
        check("nothing is billed in advance to a leaving client",
              ([e for e in pv["arrangements"] if e["mandate_id"] == str(m.id)], [x["mandate_name"] for x in pv["not_billed"]]), ([], ["Leaver"]))
        warned = next(e for e in pv["arrangements"] if e["mandate_id"] == str(late.id))
        check("an arrears bill says the terms still run", "client_leaving" in [c["code"] for c in warned["checks"] if c["severity"] == "warn"], True)
        shown = (await exits.for_household(s, home.id, firm_id=b.firm.id))["exits"][0]["checks"]
        check("the departure shows fee terms still running", shown["fee_terms_running"], 1)
        await refused("a leaving client's terms are ended, not changed", b.record("change", m, effective_on=b.today.isoformat(),
                                                                                 billing_frequency="monthly"), "ended, not changed")
        await b.confirm(await b.record("end", m, last_day=last.isoformat()))
        # The custodian moves everything out after the last day: the part is worked on the book as it stood.
        holding = (await s.execute(select(Holding).where(Holding.account_id == a.id))).scalar_one()
        if last < b.today:
            s.add(Transaction(firm_id=b.firm.id, account_id=a.id, instrument_id=inst.id, txn_type="transfer_out", quantity=99000,
                              price=10, amount=990000, trade_date=b.today))
            holding.quantity, holding.market_value = 0, 0
            await s.flush()
        m.is_active = False
        await s.flush()
        part = (await b.entries(m))[0]
        n = (last - b.cq).days + 1
        check("the days the terms ran, on the value of the last of them",
              (span(part), part["billable_value"], part["amount"], part["final_part"]),
              ((b.cq.isoformat(), last.isoformat()), 1_000_000.0, cents(2500 * n / b.cq_days), True))
        await b.run()
        check("billed through a run", [(i.status, span(i)[1]) for i in await b.bills(m)], [("debited", last.isoformat())])
        shown = (await exits.for_household(s, home.id, firm_id=b.firm.id))["exits"][0]["checks"]
        check("the departure shows none running, billed to the last day", (shown["fee_terms_running"], shown["billed_through"]), (0, last.isoformat()))


# ── 5. The unexpired advance, credited, billed again and repaid ───────────────

async def refund() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        inst = await b.instrument("AAA")
        m, a, home = await b.mandate("Advance", inst, method="advance")
        await b.run()
        original = (await b.bills(m))[0]
        check("the quarter is billed in advance and taken", (original.status, float(original.amount), await b.cash(a)), ("debited", 2500.0, 7500.0))
        await refused("running terms are not billed again", b.tools().execute("rebill_ended_fee", {"invoice_id": str(original.id)}), "have not been ended")
        last = max(b.cq, b.today - timedelta(days=10))
        n, days = (last - b.cq).days + 1, b.cq_days
        earned = cents(Decimal(2500) * n / days)
        owed = cents(Decimal("2500") - Decimal(str(earned)))
        inputs = {"mandate_id": str(m.id), "last_day": last.isoformat(), "document": DOC, "reason": WHY}
        card = await b.tools("adviser").preview_change("end_fee_terms", inputs)
        row = next(r["value"] for r in card["rows"] if r["label"].startswith("Runs past the last day"))
        check("the card states the unexpired figure before anything is recorded", f"{owed:,.2f}" in row, True)
        await b.confirm(await b.record("end", m, last_day=last.isoformat()))
        view = await fee_terms.view(s, b.firm.id, household_id=home.id)
        u = view["unexpired"][0]
        check("the unexpired advance, exactly", (u["days"], u["days_run"], u["charged"], u["earned"], u["unexpired"], u["taken"]),
              (days, n, 2500.0, earned, owed, True))
        check("the run drafts nothing over days already billed", await billing_run.propose_run(s, b.firm.id), None)
        await refused("an adviser may not credit and bill again", fee_terms.rebill(
            s, b.firm.id, UserRole.ADVISER, by="adviser@terms", invoice_id=original.id), "operations or a branch leader")
        await refused("nor an administrator", fee_terms.rebill(s, b.firm.id, UserRole.ADMIN, by="admin@terms", invoice_id=original.id),
                      "operations or a branch leader")
        card = await b.tools().preview_change("rebill_ended_fee", {"invoice_id": str(original.id)})
        rows = {r["label"]: r["value"] for r in card["rows"]}
        check("the rebill card: credited in full, billed again, to be repaid",
              ("2,500.00" in rows["Credited in full"], f"{earned:,.2f}" in rows["Billed again"], f"{owed:,.2f}" in rows["To be repaid"]), (True, True, True))
        check("and writes nothing", len(await b.bills(m)), 1)
        done = await b.tools().execute("rebill_ended_fee", {"invoice_id": str(original.id)})
        bills = {(i.kind, i.status): i for i in await b.bills(m)}
        again, note = bills[("invoice", "debited")], bills[("credit_note", "issued")]
        await s.refresh(original)
        check("the original is offset, never edited", (original.status, float(original.amount), original.debit_status), ("credited", 2500.0, "posted"))
        check("a credit note for all of it", (float(note.amount), note.credit_of_id), (-2500.0, original.id))
        check("the days that ran, billed again", (float(again.amount), span(again), again.calculation["pro_rata_of"]),
              (earned, (b.cq.isoformat(), last.isoformat()), original.invoice_number))
        check("what was taken stands against it: no cash moves yet", (await b.cash(a), again.debit_detail["accounts"][0]["amount"]), (7500.0, earned))
        r = done["refunds"][0]
        check("the refund and its days, with no time limit",
              (r["due"], r["outstanding"], r["state"], r["days"], "due_by" in r), (owed, owed, "outstanding", (b.today - last).days, False))
        check("the client is billed what ran", (await client_view.billing(s, b.firm, home.id))["billed_ytd"], earned)
        check("not listed as taken without a check", (await billing_views.overview(s, b.firm.id))["exceptions"]["taken_without_gate"], [])
        await refused("billed again once", b.tools().execute("rebill_ended_fee", {"invoice_id": str(original.id)}), "not billed again")
        await refused("nor the new one", b.tools().execute("rebill_ended_fee", {"invoice_id": str(again.id)}), "no day after")
        check("and no run bills the days again", await billing_run.propose_run(s, b.firm.id), None)

        base = {"refund_id": r["refund_id"], "amount": 100, "repaid_on": b.today.isoformat(), "method": "to_account", "account_id": str(a.id),
                "evidence": "Custodian statement showing the credit"}
        ops = b.tools()
        await refused("no more than is owed", ops.execute("record_fee_repayment", {**base, "amount": owed + 1}), "more than")
        await refused("from evidence", ops.execute("record_fee_repayment", {**base, "evidence": ""}), "what shows")
        await refused("once it has happened", ops.execute("record_fee_repayment", {**base, "repaid_on": (b.today + timedelta(days=1)).isoformat()}),
                      "once it has happened")
        await refused("not before it was taken", ops.execute("record_fee_repayment", {**base, "repaid_on": (b.today - timedelta(days=500)).isoformat()}),
                      "cannot have been repaid before")
        await refused("the day is never assumed", ops.execute("record_fee_repayment", {**base, "repaid_on": None}), "from the evidence. It is not assumed")
        await refused("an account only where it went back", ops.execute("record_fee_repayment", {**base, "method": "cheque"}), "only where")
        stranger = (await b.mandate("Stranger", inst))[1]
        await refused("not another client's account", ops.execute("record_fee_repayment", {**base, "account_id": str(stranger.id)}), "this mandate's accounts")
        await refused("an adviser records no repayment", fee_terms.prepare_repayment(s, b.firm.id, UserRole.ADVISER, **base), "operations or a branch leader")
        card = await ops.preview_change("record_fee_repayment", base)
        check("the card says what the book will do, and writes nothing",
              ("rises by" in next(r["value"] for r in card["rows"] if r["label"] == "Book"), await b.cash(a),
               (await s.execute(select(FeeRepayment))).scalars().all()), (True, 7500.0, []))
        await ops.execute("record_fee_repayment", base)
        credit = (await s.execute(select(Transaction).where(Transaction.account_id == a.id, Transaction.txn_type == "fee_credit"))).scalars().all()
        check("back into the account: its own entry, the cash up", (await b.cash(a), [float(t.amount) for t in credit]), (7600.0, [100.0]))
        out = await ops.execute("record_fee_repayment", {**base, "amount": cents(owed - 100), "method": "bank_transfer", "account_id": None,
                                                          "evidence": "Bank advice for the transfer"})
        r = out["refunds"][0]
        check("paid to the client: repaid, and no cash entry", (r["state"], r["outstanding"], r["days"], await b.cash(a)),
              ("repaid", 0.0, (b.today - last).days, 7600.0))
        await refused("repaid once", ops.execute("record_fee_repayment", base), "repaid in full")
        await billing_run.credit_invoice(s, again, reason="Waived", by="ops@terms")
        check("crediting the new bill later returns what stood against it", await b.cash(a), cents(7600 + earned))


async def unpaid_advance() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        m, a, _ = await b.mandate("NoAuthority", await b.instrument("AAA"), method="advance", consent=False)
        await b.run()
        original = (await b.bills(m))[0]
        last = b.cq
        await b.confirm(await b.record("end", m, last_day=last.isoformat()))
        out = await b.tools().execute("rebill_ended_fee", {"invoice_id": str(original.id)})
        again = next(i for i in await b.bills(m) if i.kind == "invoice" and i.status == "issued")
        check("never taken: nothing to repay", (out["refunds"], (await s.execute(select(FeeRefund))).scalars().all()), ([], []))
        check("the new bill answers to the same consent", (again.debit_status, await b.cash(a), float(again.amount)),
              ("no_authority", 10000.0, cents(2500 * 1 / b.cq_days)))


# ── 6. A back-dated change on an advance fee ──────────────────────────────────

async def back_dated() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        m, a, _ = await b.mandate("Backdated", await b.instrument("AAA", [(b.pq, 10, True), (b.today - timedelta(days=3), 10, True)]),
                                  method="advance", since=b.pq)
        await b.run(b.pq)
        a.cash_balance = Decimal("10000")            # topped up, so each bill is on 1,000,000
        await b.s.flush()
        await b.run()
        check("two quarters billed in advance", [float(i.amount) for i in await b.bills(m)], [2500.0, 2500.0])
        day = b.pq + timedelta(days=45)
        await b.confirm(await b.record("change", m, effective_on=day.isoformat(), fee_schedule="TWO"))
        view = await fee_terms.view(s, b.firm.id)
        kept = cents(Decimal(2500) * 45 / b.pq_days)
        check("both bills run past the old terms", [(u["days_run"], u["earned"]) for u in view["unexpired"]], [(45, kept), (0, 0.0)])
        check("and no run bills those days under the new terms yet", await billing_run.propose_run(s, b.firm.id), None)
        for u in view["unexpired"]:
            await b.tools().execute("rebill_ended_fee", {"invoice_id": u["invoice_id"]})
        a.cash_balance = Decimal("10000")
        await b.s.flush()
        await b.run()
        standing = sorted((i for i in await b.bills(m) if i.kind == "invoice" and i.status == "debited"), key=lambda i: span(i)[0] or "")
        new_pq = cents(1_000_000 * 0.02 / 4 * (b.pq_days - 45) / b.pq_days)
        check("each day billed once: old, the new terms' part, then the new quarter",
              [float(i.amount) for i in standing], [kept, new_pq, 5000.0])
        windows = [billing.covered_days(i.period_start, i.period_end, i.calculation) for i in standing]
        check("with no gap and no overlap", all(windows[i][1] + timedelta(days=1) == windows[i + 1][0] for i in range(len(windows) - 1)), True)
        check("the refunds are the old terms' unexpired fees", sorted(r["due"] for r in (await fee_terms.view(s, b.firm.id))["refunds"]),
              sorted([cents(Decimal(2500) - Decimal(str(kept))), 2500.0]))
        check("a further run bills nothing", await billing_run.propose_run(s, b.firm.id), None)


# ── 7. The gates ──────────────────────────────────────────────────────────────

async def gates() -> None:
    async with fresh() as s:
        b = await Book(s).open()
        m, a, _ = await b.mandate("Drafted", await b.instrument("AAA", [(b.cq - timedelta(days=1), 10, True), (b.today - timedelta(days=3), 10, True)]),
                                  method="advance")
        run = await b.run(approve=False)
        await b.confirm(await b.record("end", m, last_day=b.cq.isoformat()))
        review = {c["code"] for c in (await billing_views.run_view(s, run, with_invoices=True))["invoices"][0]["checks"]}
        check("a run drafted before the end shows why before approval", "agreement_ended" in review, True)
        await billing_run.approve_run(s, run, approved_by="ops@terms")
        check("and is held, with nothing taken", ([i.status for i in await b.bills(m)], await b.cash(a)), (["held"], 10000.0))
        await b.run()
        check("the next run bills the last part in its place", [(i.status, span(i)) for i in await b.bills(m)],
              [("debited", (b.cq.isoformat(), b.cq.isoformat()))])

    async with fresh() as s:
        b = await Book(s).open()
        last = b.pq + timedelta(days=30)
        none, none_a, _ = await b.mandate("NoPriceThen", await b.instrument("LATE", [(b.today - timedelta(days=3), 10, True)]), since=b.pq)
        syn, _, _ = await b.mandate("SyntheticThen", await b.instrument("SYN", [(last, 10, False), (b.today - timedelta(days=3), 10, True)]), since=b.pq)
        old, _, _ = await b.mandate("OldThen", await b.instrument("OLD", [(last - timedelta(days=60), 10, True), (b.today - timedelta(days=3), 10, True)]),
                                    since=b.pq)
        for m in (none, syn, old):
            await b.confirm(await b.record("end", m, last_day=last.isoformat()))
        run = await b.run(approve=False)
        await billing_run.approve_run(s, run, approved_by="ops@terms", acknowledge=["synthetic_price", "unpriced_holdings"],
                                      reason="Checked against the manager's statement")
        held = (await b.bills(none))[0]
        check("no price by the last day: not assessed, and no acceptance clears it",
              (held.status, [c["code"] for c in held.checks if c["severity"] == "block"]), ("held", ["final_value_not_assessed"]))
        accepted = (await b.bills(syn))[0]
        check("a synthetic price then holds it until a person accepts it with a reason",
              (accepted.status, [o["code"] for o in accepted.overrides]), ("debited", ["synthetic_price"]))
        stale = (await b.bills(old))[0]
        check("a price stale on the last day holds it",
              (stale.status, [c["code"] for c in stale.checks if c["severity"] == "block"]), ("held", ["stale_valuation"]))


async def india() -> None:
    """An adviser family's cap reads one yearly charge for a mandate whose terms changed inside the year."""
    from app.aurea_core import pre_advice
    from seed import india_demo

    async with fresh() as s:
        await india_demo.build(s, quotes=None)
        await s.flush()
        firm = (await s.execute(select(Firm).where(Firm.slug == india_demo.SLUG))).scalar_one()
        today = firm_time.today(firm)
        for p in (await s.execute(select(Price).where(Price.firm_id == firm.id))).scalars().all():
            p.is_real, p.source = True, "test"
        home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == "The D'Souza Household"))).scalar_one()
        m = (await pre_advice.adviser_mandates(s, firm, home.id))[0]
        schedules = []
        for amount in (90_000, 80_000):
            sch = FeeSchedule(firm_id=firm.id, code=f"T-{amount}", name=f"Fixed {amount}", fee_type="flat_fee", flat_fee=amount, currency="INR")
            s.add(sch)
            schedules.append(sch)
        await s.flush()
        await billing.activate_arrangement(
            s, firm_id=firm.id, mandate=m, fee_schedule_id=schedules[0].id, billing_method="advance", billing_frequency="annually",
            householding=False, effective_from=date(today.year, 1, 1), set_by="maker@x", set_at=NOW, confirmed_by="checker@x", confirmed_at=NOW)
        day = max(date(today.year, 1, 2), today - timedelta(days=30))
        row = await fee_terms.record(s, firm.id, UserRole.ADVISER, kind="change", by="maker@x", mandate_id=m.id, effective_on=day,
                                     fee_schedule="T-80000", document=DOC, reason=WHY)
        await fee_terms.decide(s, firm.id, UserRole.OPERATIONS, by="checker@x", change_id=row.id, decision="confirm")
        parts = [e for e in (await billing.preview(s, firm.id))["arrangements"] if e["mandate_id"] == str(m.id)]
        view = parts[0]["fee_cap"]
        others = [e for e in (await billing.preview(s, firm.id))["arrangements"]
                  if e["household_id"] == str(home.id) and e["mandate_id"] != str(m.id)]
        want = round(80_000 + sum(e["amount"] * e["periods_per_year"] / e["period_fraction"] for e in others), 2)
        check("two parts of one mandate", [e["final_part"] for e in sorted(parts, key=lambda e: e["covered_from"])], [True, False])
        check("the yearly charge reads the running terms once", view["yearly_charge"], want)
        check("so a family within the cap is not held over it",
              [c["code"] for e in parts for c in e["checks"] if c["code"] == "sebi_fee_cap"], [] if want <= view["cap"] else ["sebi_fee_cap"] * 2)
        m.is_active = False
        for a in (await s.execute(select(FeeArrangement).where(FeeArrangement.mandate_id == m.id, FeeArrangement.status == "active"))).scalars().all():
            a.status, a.ended_on, a.end_document, a.end_reason = "ended", today, DOC, WHY
        await s.flush()
        closed = [e for e in (await billing.preview(s, firm.id))["arrangements"] if e["mandate_id"] == str(m.id)]
        check("a closed mandate's last part still reads the family's cap", bool(closed) and all(e.get("fee_cap") for e in closed), True)


# ── 8. The tools ──────────────────────────────────────────────────────────────

async def tools() -> None:
    check("every write stops for a Confirm card", [TOOLS[k].change_state for k in WRITES], [ToolChangeState.PAUSE_FOR_CONFIRMATION] * 5)
    check("the read does not", TOOLS["read_fee_terms"].change_state, ToolChangeState.NO)
    check("a client holds none of them", [k for k in (*WRITES, "read_fee_terms") if UserRole.CLIENT in TOOLS[k].roles_required], [])
    check("an administrator records and moves nothing", [k for k in WRITES if UserRole.ADMIN in TOOLS[k].roles_required], [])
    check("money is operations' and a branch leader's",
          [TOOLS[k].roles_required for k in ("rebill_ended_fee", "record_fee_repayment")],
          [{UserRole.OPERATIONS, UserRole.BRANCH_LEADER}] * 2)
    async with fresh() as s:
        b = await Book(s).open()
        m, _, home = await b.mandate("Read", await b.instrument("AAA"))
        out = await b.tools("compliance").execute("read_fee_terms", {})
        check("the read lists terms and the library", ([x["mandate_name"] for x in out["mandates"]], [x["code"] for x in out["schedules"]]),
              (["Read"], ["ONE", "TWO"]))
        one = await b.tools("adviser").execute("read_fee_terms", {"household_id": str(home.id)})
        check("one household's", (one["scope"], one["household_name"]), ("household", "Read household"))
        await refused("a client is refused", b.tools("client").execute("read_fee_terms", {}), "staff")


async def main() -> int:
    await section("0. The arithmetic", arithmetic)
    await section("1 and 2. A change inside a quarter, by two people", change_mid_quarter)
    await section("1. Declined, withdrawn, another firm", declined)
    await section("3. The last arrears periods of ended terms", ended_arrears)
    await section("3. A closed mandate with terms still running", closed_still_running)
    await section("4. A client who is leaving", leaving)
    await section("5. The unexpired advance, credited, billed again and repaid", refund)
    await section("5. A fee never taken", unpaid_advance)
    await section("6. A back-dated change on an advance fee", back_dated)
    await section("7. The gates still hold", gates)
    await section("7. An adviser family's cap, India", india)
    await section("8. The tools", tools)
    print("\n" + "=" * 64)
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  failed: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
