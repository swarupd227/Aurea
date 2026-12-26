"""Prove the reconciliation of an Indian statement file (B-470): one file covers many folios and demats, matched on the folio or
demat a person recorded and on the ISIN, never on a symbol or a name. A bad line is listed and not repaired. Two folios of one
scheme are kept apart. A file speaks only for what it states or has stated, so what it cannot speak to is "not comparable" and
never a break. A newer statement of a folio replaces it, an older one is refused, and a custodian statement and a file never
clear each other. The Indian causes come from what a person recorded. A line outside the book's accounts is offered as held
elsewhere and recorded by nobody. Tolerances are the administrator's, with a reason. Nothing here writes a holding, cash, a lot,
a trade or an order, a break keeps its id, and an error can still be opened from it.

Runs against throwaway SQLite databases. Prices, folios, files and documents are invented for the test.

    python -m tests.verify_statement_files
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import reconciliation as route
from app.aurea_core import error_register as er, firm_time, reconciliation as rc, statement_files as sf
from app.core.db import Base, utcnow
from app.core.security import UserRole as R
from app.core.tools import TOOLS, ToolChangeState, tools_for_role, validate_tool_call
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.corporate_actions import CorporateAction, CorporateActionEntitlement
from app.models.enums import OrderSide, OrderStatus
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.held_away import HeldAwayHolding
from app.models.identity import AuditEvent, User
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.reconciliation import CustodyStatement, ReconBreak
from app.models.statement_files import FeedExpectation, StatementFile, StatementReference
from app.models.tenant import Firm
from app.models.trading import Execution, Order
from seed import ai_governance_backfill

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
READ = "read_statement_files"
WRITES = ("import_statement_file", "record_statement_reference", "record_feed_expected", "set_recon_tolerances")
NAMES = (READ, *WRITES)
D = Decimal


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, rc.ReconciliationError, er.ErrorRegisterError) as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:120]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def isin(n: int, prefix: str = "INF") -> str:
    """An invented ISIN of the right shape."""
    return f"{prefix}{n:08d}{n % 10}"


async def count(s, model) -> int:
    return (await s.execute(select(func.count()).select_from(model))).scalar_one()


async def the_book(s) -> tuple:
    """Everything a reconciliation must never write, as it stands."""
    out = []
    for model, fields in ((Order, ("status", "settlement_status", "quantity", "filled_quantity")), (Execution, ("quantity", "price")),
                          (Holding, ("quantity", "market_value", "cost_basis")), (TaxLot, ("quantity",)),
                          (Transaction, ("quantity", "amount", "trade_date")), (Account, ("cash_balance", "account_number")),
                          (Instrument, ("symbol", "values_tags")), (HeldAwayHolding, ("value", "status"))):
        rows = (await s.execute(select(model).order_by(model.id))).scalars().all()
        out.append((model.__name__, [(str(r.id), *(str(getattr(r, f)) for f in fields)) for r in rows]))
    return tuple(out)


async def user(s, firm, name: str, role) -> User:
    u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{name}@{firm.slug}.test", full_name=name.title(), role=role, hashed_password="x")
    s.add(u)
    await s.flush()
    return u


class Ground:
    """One Indian firm, its people, accounts and instruments, on a session of its own."""

    async def build(self, s) -> "Ground":
        self.s = s
        self.firm = Firm(id=uuid.uuid4(), name="Demo", slug="demo", base_currency="INR", jurisdiction="IN",
                         settings={"licences": ["investment_adviser"]})
        s.add(self.firm)
        await s.flush()
        self.ops = await user(s, self.firm, "ops", R.OPERATIONS)
        self.admin = await user(s, self.firm, "admin", R.ADMIN)
        self.home = Household(id=uuid.uuid4(), firm_id=self.firm.id, name="Demo household")
        s.add(self.home)
        await s.flush()
        self.person = Person(id=uuid.uuid4(), firm_id=self.firm.id, household_id=self.home.id, full_name="Demo person")
        s.add(self.person)
        await s.flush()
        self.mandate = Mandate(id=uuid.uuid4(), firm_id=self.firm.id, person_id=self.person.id, name="Demo mandate",
                               mandate_type="advisory", suitability={}, constraints={})
        s.add(self.mandate)
        await s.flush()
        self.today = firm_time.today(self.firm)
        self.struck = self.today - timedelta(days=2)
        return self

    async def account(self, name, number=None, cash=1000) -> Account:
        a = Account(id=uuid.uuid4(), firm_id=self.firm.id, mandate_id=self.mandate.id, name=name, account_number=number,
                    currency="INR", cash_balance=cash)
        self.s.add(a)
        await self.s.flush()
        return a

    async def instrument(self, symbol, code=None, fund=True, firm=None) -> Instrument:
        tags = ({"isin": code} if code else {}) | ({"amfi_code": symbol, "fund_plan": "direct"} if fund else {})
        i = Instrument(id=uuid.uuid4(), firm_id=(firm or self.firm).id, symbol=symbol, name=f"{symbol} name", asset_class="equity",
                       currency="INR", values_tags=tags)
        self.s.add(i)
        await self.s.flush()
        return i

    async def hold(self, account, instrument, quantity) -> Holding:
        h = Holding(firm_id=self.firm.id, account_id=account.id, instrument_id=instrument.id, quantity=quantity,
                    market_value=0, cost_basis=0)
        self.s.add(h)
        await self.s.flush()
        return h

    async def bought(self, account, instrument, quantity, on: date, side="buy") -> Order:
        """A booked order: the order, its trade and the holding it left."""
        o = Order(firm_id=self.firm.id, account_id=account.id, instrument_id=instrument.id, mandate_id=self.mandate.id,
                  side=OrderSide(side), status=OrderStatus.FILLED, quantity=quantity, filled_quantity=quantity, avg_fill_price=10,
                  history=[], lineage={}, created_at=utcnow() - timedelta(days=(self.today - on).days))
        self.s.add(o)
        await self.s.flush()
        h = (await self.s.execute(select(Holding).where(Holding.account_id == account.id,
                                                       Holding.instrument_id == instrument.id))).scalar_one_or_none()
        signed = D(str(quantity)) * (1 if side == "buy" else -1)
        if h is None:
            await self.hold(account, instrument, signed)
        else:
            h.quantity = D(str(h.quantity)) + signed
        self.s.add(Transaction(firm_id=self.firm.id, account_id=account.id, instrument_id=instrument.id, txn_type=side,
                               quantity=quantity, price=10, amount=D(str(quantity)) * 10, trade_date=on,
                               lineage={"order_id": str(o.id), "fees": 0}))
        await self.s.flush()
        return o

    async def load(self, lines, *, kind="cas", source="cams_kfintech", on=None, document="Consolidated statement, test file",
                   header="account,isin,units", role=R.OPERATIONS):
        return await sf.import_file(self.s, self.firm, role, by="ops", source_kind=kind, source=source, as_of=on or self.struck,
                                    source_document=document, lines="\n".join([header, *lines]))

    async def link(self, reference, account, kind="folio", document="Account statement showing the number, test file"):
        return await sf.record_reference(self.s, self.firm, R.OPERATIONS, by="ops", reference=reference, kind=kind,
                                         account_id=account.id, document=document)

    async def breaks(self, account=None, *statuses) -> list[ReconBreak]:
        q = select(ReconBreak).where(ReconBreak.firm_id == self.firm.id)
        if account is not None:
            q = q.where(ReconBreak.account_id == account.id)
        rows = (await self.s.execute(q)).scalars().all()
        return [b for b in rows if str(b.status) in (statuses or ("open", "explained", "escalated", "dismissed"))]

    async def statements(self, account, status="current") -> list[CustodyStatement]:
        return sorted((await self.s.execute(select(CustodyStatement).where(
            CustodyStatement.account_id == account.id, CustodyStatement.status == status))).scalars().all(),
            key=lambda x: (x.reference or "", x.as_of))

    async def row(self, account) -> dict:
        got = await rc.overview(self.s, self.firm.id)
        return next(r for r in got["accounts"] if r["account_id"] == str(account.id))


def nc(account_view: dict) -> list[tuple]:
    return [(n["symbol"], n["reason"]) for n in account_view["not_comparable"]]


def covered(result: dict, account) -> dict:
    return next(a for a in result["file"]["accounts"] if a["account_id"] == str(account.id))


async def session_for(fn) -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            await fn(s)
    finally:
        await db.dispose()


# -- Reading a file -------------------------------------------------------------------------------------

async def reading(s) -> None:
    g = await Ground().build(s)
    a = await g.account("Folio account")
    fund = await g.instrument("OUR-SYMBOL", isin(1))
    await g.hold(a, fund, 100)
    await g.link("F-001", a)

    print("\n=== A bad line is listed, never repaired ===")
    lines = [f"F-001,{isin(1)},100,,", "F-002,INF00BAD,5,,", f"F-003,{isin(2)},,,", f",{isin(3)},5,,", f"F-004,{isin(4)},-3,,",
             f"F-005,{isin(5)},7,{(g.struck - timedelta(days=1)).isoformat()},", f"F-006,{isin(6)},1,,", f"F-006,{isin(6)},2,,",
             f"F-007,IN0020230085,10,{g.struck.isoformat()},"]
    good, bad = sf.read_lines("\n".join(["account,isin,units,date,value", *lines]), g.struck)
    check("the readable lines, with their rows", [(x["row"], x["reference"]) for x in good], [(2, "F-001"), (10, "F-007")])
    check("each refused row is listed once", [x["row"] for x in bad], [3, 4, 5, 6, 7, 8, 9])
    why = {x["row"]: x["reason"] for x in bad}
    check("a bad ISIN says so, with its folio", ("is not an ISIN" in why[3], bad[0]["account"], bad[0]["isin"]), (True, "F-002", "INF00BAD"))
    check("no units, no folio, a negative and another date are each named",
          ["units" in why[4], "account" in why[5], "negative" in why[6], "dated" in why[7]], [True, True, True, True])
    check("one scheme twice in one folio: both rows refused", ["twice" in why[8], "twice" in why[9]], [True, True])
    check("a government security's ISIN is read", good[1]["isin"], "IN0020230085")
    two, _ = sf.read_lines(f"folio_number,isin,units\n Fo 1 ,{isin(1)},1\nfo2,{isin(1)},2", g.struck)
    check("one scheme in two folios is two lines, the numbers read without spaces or case", [(x["reference"], x["units"]) for x in two],
          [("FO1", 1.0), ("FO2", 2.0)])

    print("\n=== What is refused whole ===")
    await refused("a header without units", g.load([f"F-001,{isin(1)}"], header="account,isin"), "missing units")
    await refused("no line that can be read", g.load(["F-001,NOPE,1"]), "no line could be read")
    await refused("no lines at all", sf.import_file(s, g.firm, R.OPERATIONS, by="x", source_kind="cas", source="nsdl", as_of=g.struck,
                                                    source_document="A file", lines=""), "lines")
    await refused("no source document", g.load([f"F-001,{isin(1)},1"], document=""), "which document")
    await refused("a date to come", g.load([f"F-001,{isin(1)},1"], on=g.today + timedelta(days=1)), "future")
    await refused("a kind it does not know", g.load([f"F-001,{isin(1)},1"], kind="broker"), "the file is one of")
    await refused("a registrar file from a depository", g.load([f"F-001,{isin(1)},1"], kind="registrar", source="nsdl"), "cams, kfintech")
    for role in (R.ADVISER, R.COMPLIANCE, R.ADMIN, R.CLIENT, R.BRANCH_LEADER):
        await refused(f"the module refuses {role.value} loading", g.load([f"F-001,{isin(1)},1"], role=role), "operations")
    nz = Firm(id=uuid.uuid4(), name="NZ", slug="nz", base_currency="NZD", jurisdiction="NZ")
    s.add(nz)
    await s.flush()
    await refused("a firm outside India", sf.import_file(s, nz, R.OPERATIONS, by="x", source_kind="cas", source="nsdl", as_of=g.struck,
                                                         source_document="A file", lines="account,isin,units\nX,Y,1"), "indian firm")
    check("and nothing was kept", (await count(s, StatementFile), await count(s, CustodyStatement)), (0, 0))

    print("\n=== Matched on the ISIN where the symbols differ ===")
    r = await g.load([f"f-001,{isin(1)},100,SOMETHING-ELSE,A name no instrument has,INFY"], header="account,isin,units,symbol,name,holder")
    check("matched, though symbol and name differ", (covered(r, a)["matched"], covered(r, a)["compared"], len(await g.breaks())), (1, 1, 0))
    st = (await g.statements(a))[0]
    check("the statement is the file's, per folio, with the instrument's symbol",
          (st.source_kind, st.reference, st.custodian, st.positions),
          ("cas", "F-001", "CAMS / KFintech CAS", [{"symbol": "OUR-SYMBOL", "isin": isin(1), "quantity": 100.0}]))
    check("a line whose symbol matches and ISIN does not is not matched",
          [(b.kind, b.symbol) for b in await (g.load([f"F-001,{isin(1)},100,", f"F-001,{isin(9)},5,OUR-SYMBOL"],
                                                      header="account,isin,units,symbol")) and None or await g.breaks()],
          [("unmapped_security", isin(9))])
    await g.instrument("TWIN-A", isin(9))
    await g.instrument("TWIN-B", isin(9))
    await sf.recheck(s, g.firm)
    check("an ISIN two instruments carry stays unmapped", [(b.kind, b.symbol) for b in await g.breaks()], [("unmapped_security", isin(9))])


# -- Folios, demats and what a file speaks to -------------------------------------------------------------

async def apart(s) -> None:
    g = await Ground().build(s)
    one, two, three = await g.account("First"), await g.account("Second"), await g.account("Both folios")
    scheme = await g.instrument("SCHEME", isin(11))
    other = await g.instrument("OTHER", isin(12))
    for a, q in ((one, 50), (two, 30), (three, 100)):
        await g.hold(a, scheme, q)
    await g.link("A/1", one)
    await g.link("A/2", two)
    await g.link("A/3", three)
    await g.link("A/4", three)

    print("\n=== Two folios of one scheme are kept apart ===")
    r = await g.load([f"A/1,{isin(11)},60", f"A/2,{isin(11)},20", f"A/3,{isin(11)},60", f"A/4,{isin(11)},40"])
    found = {b.account_id: (float(b.book_value), float(b.custodian_value), float(b.difference)) for b in await g.breaks()}
    check("two accounts, opposite differences, never netted", found, {one.id: (50.0, 60.0, 10.0), two.id: (30.0, 20.0, -10.0)})
    check("each folio has its own statement", [x.reference for x in await g.statements(three)], ["A/3", "A/4"])
    check("one account's two folios add to what it holds", (covered(r, three)["matched"], covered(r, three)["compared"]), (1, 1))
    ids = {b.account_id: b.id for b in await g.breaks()}
    later = g.struck + timedelta(days=1)
    r = await g.load([f"A/3,{isin(11)},55"], on=later)
    check("one folio newer than the other: not comparable, not a break",
          (nc(covered(r, three)), await g.breaks(three)), ([("SCHEME", "dates_differ")], []))
    check("only that folio's statement was superseded",
          [(x.reference, x.as_of) for x in await g.statements(three)], [("A/3", later), ("A/4", g.struck)])
    check("the account reads partly compared, not reconciled", (await g.row(three))["state"], "partial")
    r = await g.load([f"A/4,{isin(11)},40"], on=later)
    b = (await g.breaks(three))[0]
    check("both on one date: compared again, each folio's units shown",
          (float(b.difference), [(x["reference"], x["units"]) for x in b.evidence["references"]]), (-5.0, [("A/3", 55.0), ("A/4", 40.0)]))

    print("\n=== A newer statement replaces, an older one is refused ===")
    await refused("an older file for the same folios", g.load([f"A/3,{isin(11)},55"], on=g.struck), "newer statement is already on file")
    r = await g.load([f"A/3,{isin(11)},1", f"A/1,{isin(11)},60"], on=g.struck)
    check("in a mixed file the older folio is listed and not compared",
          [(x["reference"], x["state"]) for x in r["file"]["references"]], [("A/1", "compared"), ("A/3", "older")])
    check("and its newer statement stands", [(x.reference, x.as_of) for x in await g.statements(three)], [("A/3", later), ("A/4", later)])
    check("the same date again replaces it, and the break keeps its id", {x.account_id: x.id for x in await g.breaks(one)},
          {one.id: ids[one.id]})
    r = await g.load([f"A/1,{isin(11)},50"], on=later)
    old = await s.get(ReconBreak, ids[one.id])
    check("a later file that agrees clears it", (str(old.status), old.history[-1]["event"]), ("cleared", "cleared"))
    check("the other account's break is untouched", [x.id for x in await g.breaks(two)], [ids[two.id]])

    print("\n=== A folio that stops listing a scheme says nil; a line it could not be read says nothing ===")
    day = later + timedelta(days=0)
    r = await g.load([f"A/2,{isin(12)},0", "A/2,BROKEN,20"], on=day)
    check("an unread line leaves the scheme not comparable", ("SCHEME", "line_unread") in nc(covered(r, two)), True)
    check("and clears nothing", [x.id for x in await g.breaks(two)], [ids[two.id]])
    r = await g.load([f"A/2,{isin(12)},0"], on=day)
    b = (await g.breaks(two))[0]
    check("read in full without it: the folio holds none", (b.kind, float(b.custodian_value), b.id), ("missing_at_custodian", 0.0, ids[two.id]))

    print("\n=== A file speaks only for what it states or has stated ===")
    mixed = await g.account("Mixed")
    share = await g.instrument("SHARE", isin(13, "INE"), fund=False)
    unnamed = await g.instrument("NO-ISIN", None, fund=False)
    unheard = await g.instrument("OTHER-HOUSE", isin(14))
    for i, q in ((scheme, 10), (share, 40), (unnamed, 5), (unheard, 3)):
        await g.hold(mixed, i, q)
    await g.link("A/9", mixed)
    r = await g.load([f"A/9,{isin(11)},10"], kind="registrar", source="cams", on=day)
    check("a registrar file raises no break on shares or another folio's fund", await g.breaks(mixed), [])
    check("and names each as not comparable", sorted(nc(covered(r, mixed))),
          [("NO-ISIN", "no_isin"), ("OTHER-HOUSE", "in_no_statement"), ("SHARE", "in_no_statement")])
    await g.link("IN30000012345678", mixed, "demat")
    check("a linked demat with no statement leaves its shares waiting for it",
          ("SHARE", "statement_missing") in nc((await sf.compare_account(s, g.firm, mixed)) | {}), True)
    r = await g.load([f"IN30000012345678,{isin(13, 'INE')},40"], kind="depository", source="nsdl", on=day)
    check("the demat's statement compares the share; the folio's fund is still the folio's",
          (await g.breaks(mixed), sorted(nc(covered(r, mixed)))),
          ([], [("NO-ISIN", "no_isin"), ("OTHER-HOUSE", "in_no_statement")]))
    r = await g.load([f"IN30000012345678,{isin(12)},0"], kind="depository", source="nsdl", on=day)
    check("a demat statement without the share: missing at the depository",
          [(x.instrument_id == share.id, x.kind) for x in await g.breaks(mixed)], [(True, "missing_at_custodian")])
    await g.link("IN30000099999999", mixed, "demat")
    r = await g.load([f"IN30000012345678,{isin(13, 'INE')},40"], kind="depository", source="nsdl", on=day)
    check("with a second demat unheard from, the share is not comparable and its break waits",
          (("SHARE", "statement_missing") in nc(covered(r, mixed)), len(await g.breaks(mixed))), (True, 1))

    print("\n=== A split since the statement's date is not comparable, as before ===")
    split = await g.account("Split")
    parts = await g.instrument("SPLIT-ME", isin(15))
    await g.hold(split, parts, 200)
    await g.link("A/10", split)
    action = CorporateAction(firm_id=g.firm.id, instrument_id=parts.id, action_type="split", ex_date=g.today, details={"ratio": 2})
    s.add(action)
    await s.flush()
    s.add(CorporateActionEntitlement(firm_id=g.firm.id, corporate_action_id=action.id, account_id=split.id, shares_entitled=100,
                                     status="posted", posted_at=utcnow()))
    await s.flush()
    r = await g.load([f"A/10,{isin(15)},100"], on=day)
    check("reported, never guessed", (nc(covered(r, split)), await g.breaks(split)), ([("SPLIT-ME", "split_since")], []))
    # B-622: the same at the hour it used to fail. Half past midnight in India on the day after the file's day is 19:00 UTC on
    # the file's day, so a UTC date called the split "not since". The instant is fixed, so no hour of the day hides it.
    edge = await g.account("Split after midnight")
    halves = await g.instrument("SPLIT-EDGE", isin(17))
    await g.hold(edge, halves, 200)
    await g.link("A/17", edge)
    action = CorporateAction(firm_id=g.firm.id, instrument_id=halves.id, action_type="split", ex_date=day, details={"ratio": 2})
    s.add(action)
    await s.flush()
    after_midnight = datetime.combine(day + timedelta(days=1), time(0, 30), tzinfo=firm_time.zone(g.firm)).astimezone(timezone.utc)
    s.add(CorporateActionEntitlement(firm_id=g.firm.id, corporate_action_id=action.id, account_id=edge.id, shares_entitled=100,
                                     status="posted", posted_at=after_midnight))
    await s.flush()
    r = await g.load([f"A/17,{isin(17)},100"], on=day)
    check("posted half past midnight in India, the day after the file's day: UTC still says the file's day",
          (after_midnight.date() == day, firm_time.today(g.firm, after_midnight) > day), (True, True))
    check("and it is reported, never guessed, whatever the hour", (nc(covered(r, edge)), await g.breaks(edge)),
          ([("SPLIT-EDGE", "split_since")], []))

    print("\n=== The book is rolled back to the file's date ===")
    rolled = await g.account("Rolled back")
    f = await g.instrument("LATE-BUY", isin(16))
    await g.hold(rolled, f, 10)
    await g.bought(rolled, f, 7, g.today)
    await g.link("A/11", rolled)
    r = await g.load([f"A/11,{isin(16)},10"], on=day)
    check("a purchase after the file's date is not held against it", (covered(r, rolled)["matched"], await g.breaks(rolled)), (1, []))


async def custodian_apart(s) -> None:
    g = await Ground().build(s)
    a = await g.account("Both kinds")
    f = await g.instrument("FUND", isin(21))
    await g.hold(a, f, 100)
    await g.link("B/1", a)

    print("\n=== A custodian statement and a file never replace or clear each other ===")
    await rc.import_statement(s, g.firm.id, account_id=a.id, as_of=g.struck, positions=[{"symbol": "FUND", "quantity": 90}],
                              source_document="Custodian statement, test file", imported_by="ops")
    typed = (await g.breaks(a))[0]
    await g.load([f"B/1,{isin(21)},100"], on=g.today)
    check("a newer file that agrees leaves the custodian's break and statement",
          (str(typed.status), [(x.source_kind, x.status) for x in await g.statements(a)]),
          ("open", [(None, "current"), ("cas", "current")]))
    await g.load([f"B/1,{isin(21)},80"], on=g.today)
    both = await g.breaks(a)
    check("each source has its own break", sorted((x.evidence.get("source") or "custodian", float(x.difference)) for x in both),
          [("custodian", -10.0), ("statement_file", -20.0)])
    await rc.import_statement(s, g.firm.id, account_id=a.id, as_of=g.today, positions=[{"symbol": "FUND", "quantity": 100}],
                              source_document="Later custodian statement, test file", imported_by="ops")
    check("the later custodian statement clears its own break and not the file's",
          [(x.evidence.get("source"), str(x.status)) for x in await g.breaks(a)], [("statement_file", "open")])
    check("and supersedes only the custodian statement", sorted(str(x.source_kind) for x in await g.statements(a)), ["None", "cas"])
    await refused("an older custodian statement is refused as before",
                  rc.import_statement(s, g.firm.id, account_id=a.id, as_of=g.struck, positions=[{"symbol": "FUND", "quantity": 1}],
                                      source_document="Old statement", imported_by="ops"), "newer than")
    row = await g.row(a)
    check("the account lists both sources", sorted(x["kind"] for x in row["sources"]), ["cas", "custodian"])
    again = await rc.recheck(s, g.firm.id)
    check("a recheck reads both and changes nothing", (again, [float(x.difference) for x in await g.breaks(a)]),
          ({"statements": 2, "cleared": 0, "opened": 0}, [-20.0]))
    check("seeing the same statements again is not seeing the break again", (await g.breaks(a))[0].times_seen, 1)


# -- Which account a folio is ------------------------------------------------------------------------------

async def matching(s) -> None:
    g = await Ground().build(s)
    numbered = await g.account("By number", number="in30 0000 1111")
    ordered = await g.account("By order record")
    wrong = await g.account("Wrong one")
    x, y = await g.account("Same number A", number="DUP-1"), await g.account("Same number B", number="DUP-1")
    f = await g.instrument("FUND", isin(31))
    for a in (numbered, wrong):
        await g.hold(a, f, 10)
    o = await g.bought(ordered, f, 10, g.struck - timedelta(days=20))
    from app.aurea_core import mf_orders

    await mf_orders.record(s, g.firm, R.OPERATIONS, by="ops", order_id=o.id, rail="bse_star_mf", rta="cams", cutoff_rule="standard",
                           order_on=g.struck - timedelta(days=20), order_time="10:00", funds_realised_on=g.struck - timedelta(days=20),
                           nav_date_reported=g.struck - timedelta(days=20), folio="ORD / 77", document="Rail confirmation, test file")
    away = HeldAwayHolding(firm_id=g.firm.id, household_id=g.home.id, person_id=g.person.id, institution="Elsewhere",
                           account_label="out-2", isin=isin(31), instrument_name="Fund", asset_class="equity", value=500,
                           currency="INR", value_on=g.struck, source_document="Statement", recorded_by="x", status="current")
    s.add(away)
    await s.flush()

    print("\n=== Which account a folio or demat is ===")
    before = await the_book(s)
    r = await g.load([f"IN3000001111,{isin(31)},10,100", f"ORD/77,{isin(31)},10,100", f"DUP-1,{isin(31)},1,100",
                      f"OUT-1,{isin(31)},4,400", f"OUT-2,{isin(31)},5,500", f"OUT-3,{isin(99)},6,"], header="account,isin,units,value")
    refs = {x["reference"]: (x["state"], x["account"], x["matched_by"]) for x in r["file"]["references"]}
    check("the account's own number", refs["IN3000001111"], ("compared", "By number", "account number"))
    check("a mutual fund order record naming the folio", refs["ORD/77"], ("compared", "By order record", "mutual fund order record"))
    check("two accounts with one number: matched to neither", (refs["DUP-1"][0], refs["DUP-1"][1]), ("outside", None))
    check("an unknown folio is outside the book's accounts", refs["OUT-1"], ("outside", None, None))
    check("and no break rests on it", await g.breaks(), [])
    offers = {x["reference"]: x["held_away"] for x in r["file"]["outside"]}
    check("each outside line is offered, on file, or needs a value",
          offers, {"DUP-1": "offer", "OUT-1": "offer", "OUT-2": "on_file", "OUT-3": "needs_value"})
    check("nothing was recorded as held elsewhere, and the book is as it was", await the_book(s) == before, True)

    print("\n=== A person links one, and corrects it ===")
    await refused("a link needs its document", g.link("OUT-1", wrong, document=""), "which document")
    await refused("a folio or a demat", g.link("OUT-1", wrong, kind="bank"), "folio or a demat")
    await refused("an account of this firm", sf.record_reference(s, g.firm, R.OPERATIONS, by="x", reference="OUT-1", kind="folio",
                                                                 account_id=uuid.uuid4(), document="A statement"), "not in this firm")
    got = await g.link("OUT-1", wrong)
    b = (await g.breaks(wrong))[0]
    check("the loaded file is compared with the account at once", (float(b.book_value), float(b.custodian_value)), (10.0, 4.0))
    await refused("the same link twice", g.link("out-1", wrong), "already recorded")
    right = await g.account("Right one")
    await g.hold(right, f, 4)
    got = await g.link("OUT-1", right, document="Corrected: the registrar's letter, test file")
    old = await s.get(ReconBreak, b.id)
    check("moved: the wrong account's break is taken back, by the person, with the document",
          (got["linked"]["moved_from"], got["cleared_by_correction"], str(old.status), old.history[-1]["event"], old.resolved_by),
          ("Wrong one", 1, "cleared", "link_corrected", "ops"))
    check("its statement no longer stands there",
          (await g.statements(wrong), [x.reference for x in await g.statements(right)]), ([], ["OUT-1"]))
    check("and the right account agrees", (await g.breaks(right), (await g.row(right))["state"]), ([], "reconciled"))
    check("both links are kept", await count(s, StatementReference), 2)
    got = await g.link("DUP-1", y)
    check("a recorded link settles what two records disagreed on", [x.reference for x in await g.statements(y)], ["DUP-1"])


# -- The Indian causes ---------------------------------------------------------------------------------------

async def causes(s) -> None:
    from app.aurea_core import mf_orders

    g = await Ground().build(s)
    accounts = {n: await g.account(n) for n in ("nav", "due", "late", "window", "plain", "sale")}
    funds = {n: await g.instrument(n.upper(), isin(40 + i)) for i, n in enumerate(accounts)}
    orders = {}
    for n, a in accounts.items():
        await g.hold(a, funds[n], 100)
        await g.link(f"C/{n}", a)
    long_ago = g.struck - timedelta(days=9)
    orders["nav"] = await g.bought(accounts["nav"], funds["nav"], 7, g.struck)
    orders["due"] = await g.bought(accounts["due"], funds["due"], 8, long_ago)
    orders["late"] = await g.bought(accounts["late"], funds["late"], 9, long_ago)
    orders["window"] = await g.bought(accounts["window"], funds["window"], 6, g.struck - timedelta(days=1))
    orders["plain"] = await g.bought(accounts["plain"], funds["plain"], 5, long_ago)
    orders["sale"] = await g.bought(accounts["sale"], funds["sale"], 4, long_ago, side="sell")
    after = g.struck + timedelta(days=1)
    await mf_orders.record(s, g.firm, R.OPERATIONS, by="ops", order_id=orders["nav"].id, rail="bse_star_mf", rta="cams",
                           cutoff_rule="standard", order_on=g.struck, order_time="10:00", funds_realised_on=after,
                           nav_date_reported=after, document="Rail confirmation, test file")

    async def expect(order, on):
        return await sf.record_expectation(s, g.firm, R.OPERATIONS, by="ops", order_reference=str(order.id), expected_on=on,
                                           document="Registrar's note, test file")

    await expect(orders["due"], g.today + timedelta(days=1))
    await expect(orders["late"], g.struck - timedelta(days=1))
    before = await the_book(s)
    lines = [f"C/{n},{funds[n].values_tags['isin']},{u}" for n, u in
             (("nav", 100), ("due", 100), ("late", 100), ("window", 100), ("plain", 100), ("sale", 100))]
    await g.load(lines)

    async def of(name) -> ReconBreak:
        return (await g.breaks(accounts[name]))[0]

    print("\n=== Causes from what a person recorded ===")
    nav = await of("nav")
    check("a NAV day after the file's date", (nav.cause, nav.next_step, nav.evidence["nav_date"], nav.evidence["net_quantity"]),
          ("nav_date_difference", "wait_for_next_statement", after.isoformat(), 7.0))
    due = await of("due")
    check("units expected on a later day: not yet in the feed", (due.cause, due.evidence["expected_on"]),
          ("not_yet_in_feed", (g.today + timedelta(days=1)).isoformat()))
    late = await of("late")
    check("the day passed: overdue, to investigate", (late.cause, late.next_step), ("feed_overdue", "investigate"))
    check("a recent trade with nothing recorded is settlement timing", (await of("window")).cause, "settlement_timing")
    check("an old trade with no expected day is unexplained: no day is assumed", (await of("plain")).cause, "unexplained")
    check("a sale with nothing recorded too", (await of("sale")).cause, "unexplained")
    sale_id = (await of("sale")).id
    got = await expect(orders["sale"], g.today)
    sale = await of("sale")
    check("recording the day gives the standing break its cause, under the same id",
          (sale.id, sale.cause, float(sale.difference), sale.history[-1]["event"], str(sale.status)),
          (sale_id, "not_yet_in_feed", 4.0, "cause_changed", "open"))
    check("and returns it", [x["cause"] for x in got["breaks_rows"]], ["not_yet_in_feed"])
    check("loading the file and recording the days wrote nothing on the book", await the_book(s) == before, True)
    odd = await g.account("odd")
    f = await g.instrument("ODD", isin(60))
    await g.link("C/odd", odd)
    o = await g.bought(odd, f, 10, long_ago)
    await expect(o, g.today + timedelta(days=1))
    await g.load([f"C/odd,{isin(60)},3"])
    check("a cause is offered only when it accounts for the difference exactly", (await of_account(g, odd)).cause, "unexplained")
    await refused("an expected day before the trade", expect(o, long_ago - timedelta(days=1)), "cannot be expected before")
    await refused("an expected day needs its document", sf.record_expectation(
        s, g.firm, R.OPERATIONS, by="x", order_reference=str(o.id), expected_on=g.today, document=""), "which document")
    await refused("an order that is not here", sf.record_expectation(
        s, g.firm, R.OPERATIONS, by="x", order_reference=str(uuid.uuid4()), expected_on=g.today, document="A note"), "not found")
    await refused("the same day twice", expect(o, g.today + timedelta(days=1)), "already recorded")
    await refused("an adviser records none", sf.record_expectation(
        s, g.firm, R.ADVISER, by="x", order_reference=str(o.id), expected_on=g.today, document="A note"), "operations")

    print("\n=== What the agent is asked to decide ===")
    queue = await rc.needs_attention(s, g.firm.id)
    reasons = {x["account"]: (x["reason"], x["action"]) for x in queue["items"]}
    waiting = set(queue["waiting"])
    check("timing, a NAV day and a day still to come are left waiting",
          [str((await of(n)).id) in waiting for n in ("nav", "due", "window", "sale")], [True, True, True, True])
    check("a passed day is escalated; so is what nothing explains", (reasons["late"], reasons["plain"]),
          (("feed_not_arrived", "escalated"), ("unexplained", "escalated")))
    later = await rc.needs_attention(s, g.firm.id, today=g.today + timedelta(days=3))
    check("once the expected day passes with no later file, it is raised",
          next(x["reason"] for x in later["items"] if x["account"] == "due"), "feed_not_arrived")
    from app.agents import reconciliation as agent

    check("the agent has words for every reason", set(rc.REASONS) <= set(agent.REASON_WORDS), True)
    snapshot = await the_book(s)
    await rc.recheck(s, g.firm.id)
    check("a recheck writes nothing on the book", await the_book(s) == snapshot, True)

    print("\n=== The error register opens one from a file break ===")
    plain = await of("plain")
    held = (str(plain.status), float(plain.difference), len(plain.history))
    got = await er.record_error(s, g.firm, R.OPERATIONS, by="ops", error_class="wrong_folio",
                                summary="Units shown short on the file, for the test.", break_reference=str(plain.id))
    e = next(x for x in got["errors"] if x["reference"] == got["recorded"])
    check("by the break's id, and it resolves nothing",
          (e["source"]["kind"], e["source"]["open"], (str(plain.status), float(plain.difference), len(plain.history))),
          ("recon_break", True, held))
    await g.load(lines, on=g.struck, document="The same file again, test file")
    check("the same break stands under the same id after the file is loaded again", (await of("plain")).id, plain.id)


async def of_account(g, account) -> ReconBreak:
    return (await g.breaks(account))[0]


# -- Tolerances, tools, cards and the pages ------------------------------------------------------------------

async def tools(s) -> None:
    g = await Ground().build(s)
    a = await g.account("Account")
    f = await g.instrument("FUND", isin(71))
    await g.hold(a, f, D("100.004"))
    users = {role: await user(s, g.firm, f"u-{role.value}", role)
             for role in (R.OPERATIONS, R.PORTFOLIO_TEAM, R.ADMIN, R.COMPLIANCE, R.BRANCH_LEADER, R.ADVISER, R.CLIENT)}
    other = Firm(id=uuid.uuid4(), name="Other", slug="other", base_currency="INR", jurisdiction="IN",
                 settings={"licences": ["investment_adviser"]})
    s.add(other)
    await s.flush()
    theirs = await user(s, other, "ops", R.OPERATIONS)

    def ex(role, firm=g.firm, u=None):
        return ToolExecutors(s, (u or users[role]).id, role, firm.id)

    ops, admin = ex(R.OPERATIONS), ex(R.ADMIN)

    async def card(executor, tool, inputs) -> dict:
        return {r["label"]: r["value"] for r in (await executor.preview_change(tool, inputs))["rows"]}

    print("\n=== Who holds the tools ===")
    check("reading changes nothing; each write stops for a Confirm", [TOOLS[n].change_state for n in NAMES],
          [ToolChangeState.NO] + [ToolChangeState.PAUSE_FOR_CONFIRMATION] * 4)
    check("a client holds none", [n for n in NAMES if n in tools_for_role(R.CLIENT)], [])
    check("an adviser holds none", [n for n in NAMES if n in tools_for_role(R.ADVISER)], [])
    check("operations and the portfolio team load, link and record",
          [sorted(r.value for r in TOOLS[n].roles_required) for n in WRITES[:3]], [["operations", "portfolio_team"]] * 3)
    check("the administrator alone sets tolerances", [r.value for r in TOOLS["set_recon_tolerances"].roles_required], ["admin"])
    check("readers are the reconciliation's", TOOLS[READ].roles_required, TOOLS["read_reconciliation"].roles_required)
    check("compliance may not load", validate_tool_call(R.COMPLIANCE, "import_statement_file", {})[0], False)
    dependency = route.StaffDep.dependency
    try:
        await dependency(user=User(role=R.CLIENT))
        check("the route refuses a client", "let in", "403")
    except HTTPException as e:
        check("the route refuses a client", str(e.status_code), "403")

    print("\n=== The Confirm cards name what would happen and write nothing ===")
    got = await ops.read_statement_files({})
    check("no file is not agreement", (got["file"], "does not mean" in got["message"]), (None, True))
    load = {"source_kind": "cas", "source": "cams_kfintech", "as_of": g.struck.isoformat(), "source_document": "CAS, test file",
            "lines": f"account,isin,units,value\nT/1,{isin(71)},100,1000\nT/2,{isin(71)},5,50\nT/3,BAD,1,1"}
    link = {"reference": "T/1", "kind": "folio", "account_id": str(a.id), "document": "Account statement, test file"}
    shown = await card(ops, "record_statement_reference", link)
    check("the link card", (shown["Folio"], shown["Account"], shown["Client"], shown["Book"]), ("T/1", "Account", "Demo household", "Unchanged"))
    await ops.record_statement_reference(link)
    shown = await card(ops, "import_statement_file", load)
    check("the file card names what is compared, outside and refused",
          ("T/1 → Account (recorded link)" in shown["Compared with the book"], "T/2" in shown["Outside the book's accounts"],
           "row 4" in shown["Rows refused"], shown["Book"]), (True, True, True, "Unchanged: differences open breaks"))
    check("showing it writes nothing", (await count(s, StatementFile), await count(s, CustodyStatement)), (0, 0))
    await refused("a bad file is refused at the card", ops.preview_change("import_statement_file", {**load, "source_document": ""}), "which document")
    for role in (R.ADVISER, R.ADMIN, R.CLIENT):
        await refused(f"the executor refuses {role.value} loading", ex(role).import_statement_file(load), "operations")
    await refused("another firm's account cannot be linked",
                  ex(R.OPERATIONS, other, theirs).preview_change("record_statement_reference", link), "not in this firm")
    done = await ops.import_statement_file(load)
    b = (await g.breaks(a))[0]
    check("loaded: one break within the standing tolerance's reach", (float(b.difference), "Nothing in the book changed" in done["message"]),
          (-0.004, True))
    got = await ex(R.COMPLIANCE).read_statement_files({})
    check("compliance reads it", (got["file"]["lines_read"], len(got["breaks_rows"]), got["file"]["refused"][0]["row"]), (2, 1, 4))
    check("another firm sees none of it", (await ex(R.OPERATIONS, other, theirs).read_statement_files({}))["files"], [])
    await refused("nor by the file's id", ex(R.OPERATIONS, other, theirs).read_statement_files({"file_id": got["file"]["id"]}), "not found")
    check("the break reads in the reconciliation, with its folio",
          [(x["source"], x["references"][0]["reference"]) for x in (await ops.read_reconciliation({}))["breaks"]], [("statement_file", "T/1")])
    check("the route gives the same file", (await route.files(file_id=None, user=users[R.OPERATIONS], firm=g.firm, db=s))["file"]["id"],
          got["file"]["id"])

    print("\n=== Tolerances are recorded with a reason ===")
    terms = {"units": "0.01", "paise": 50, "reason": "Registrar files round units to two decimals."}
    for role in (R.OPERATIONS, R.PORTFOLIO_TEAM, R.COMPLIANCE):
        await refused(f"{role.value} does not set them", ex(role).set_recon_tolerances(terms), "administrator")
    await refused("a reason is needed", admin.set_recon_tolerances({"units": "0.01"}), "reason")
    await refused("a figure is needed", admin.set_recon_tolerances({"reason": "No figure given at all."}), "give the unit tolerance")
    await refused("a whole unit is not a tolerance", admin.set_recon_tolerances({**terms, "units": 1}), "fraction of a unit")
    await refused("nor a negative one", admin.set_recon_tolerances({**terms, "units": -0.1}), "fraction of a unit")
    await refused("paise are whole", admin.set_recon_tolerances({**terms, "paise": 0.5}), "whole number of paise")
    await refused("and not an amount", admin.set_recon_tolerances({**terms, "paise": 100000}), "10,000")
    shown = await card(admin, "set_recon_tolerances", terms)
    check("the card shows before and after", (shown["Units"], shown["Cash, paise"]), ("0.0001 → 0.01", "1 → 50"))
    check("showing it writes nothing", (g.firm.settings or {}).get("reconciliation"), None)
    await admin.set_recon_tolerances(terms)
    log = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "reconciliation.tolerances_set"))).scalars().one()
    check("on the audit log with the reason", (log.actor_email, log.detail["reason"], log.detail["after"]),
          (users[R.ADMIN].email, terms["reason"], {"units": "0.01", "cash": "0.50"}))
    from app.aurea_core import platform_admin
    try:        # B-490: the firm profile and its settings tool cannot write the tolerances around the reason
        platform_admin.prepare_firm(g.firm, settings={"reconciliation": {"unit_tolerance": "5", "cash_tolerance": "5000"}})
        said = None
    except platform_admin.AdminError as exc:
        said = str(exc)
    check("the generic settings route refuses them", said, "reconciliation are set through their own controls, not here.")
    await rc.recheck(s, g.firm.id)
    check("a statement already loaded keeps its tolerance, so nothing reported is cleared by the change",
          [float(x.difference) for x in await g.breaks(a)], [-0.004])
    await ops.import_statement_file({**load, "source_document": "The next CAS, test file"})
    check("a file loaded after is compared within it", await g.breaks(a), [])
    await rc.import_statement(s, g.firm.id, account_id=a.id, as_of=g.today, positions=[{"symbol": "FUND", "quantity": "100.004"}],
                              cash_balance="999.60", source_document="Custodian statement, test file", imported_by="ops")
    check("and a custodian statement's cash within the paise recorded", await g.breaks(a), [])

    print("\n=== Ledger, the conversation, the pane and the inventory ===")
    events = sorted({x.event_type for x in (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == g.firm.id))).scalars().all()})
    check("loads and links are on the ledger", [e for e in events if e.startswith(("statement_", "feed_"))],
          ["statement_file_loaded", "statement_reference_linked"])
    check("the pane opens for operations", (await ops.open_view({"view": "reconciliation"}))["view"], "/studio/reconciliation")
    await ai_governance_backfill.seed_firm(s, g.firm)
    check("the five tools are on the AI inventory", {k for k, *_ in ai_governance_backfill._TOOLS} >= set(NAMES), True)


# -- The demonstration ---------------------------------------------------------------------------------------

async def demonstration(s) -> None:
    from app.aurea_core import mf_orders
    from seed import india_demo, india_statement_files

    firm = await india_demo.build(s, quotes=None)
    await s.flush()

    async def add() -> tuple[int, list[str]]:
        skipped: list[str] = []
        return await india_statement_files.add(s, firm, skipped), skipped

    print("\n=== The demonstration file ===")
    n, skipped = await add()
    check("no real NAV on file: skipped, nothing invented",
          (n, "real NAV" in skipped[0], await count(s, StatementFile)), (0, True, 0))
    today = firm_time.today(firm)
    funds = {i.symbol: i for i in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
    for symbol in (india_statement_files.HDFC, india_statement_files.UTI, india_statement_files.PPFAS):
        s.add(Price(firm_id=firm.id, instrument_id=funds[symbol].id, as_of=today, close=80, currency="INR", source="test", is_real=True))
    await s.flush()
    orders_before = await count(s, Order)
    n, skipped = await add()
    check("added once", (n, skipped, await count(s, StatementFile), await count(s, Order) - orders_before), (6, [], 1, 5))
    got = await sf.overview(s, firm)
    f = got["file"]
    check("labelled a demonstration, struck within the week",
          ("Demonstration" in f["document"], f["age_days"] <= 7, f["refused"]), (True, True, []))
    rows = {b["symbol"]: b for b in got["breaks_rows"]}
    check("the two timing breaks, from the records", sorted((k, v["cause"]) for k, v in rows.items()),
          [(india_statement_files.PPFAS, "not_yet_in_feed"), (india_statement_files.UTI, "nav_date_difference")])
    account = f["accounts"][0]
    check("one fund agrees; the shares are not comparable, none a break",
          (account["matched"], account["compared"], {x["reason"] for x in account["not_comparable"]}), (1, 3, {"no_isin"}))
    check("one line outside the book, offered", [(x["reference"], x["held_away"]) for x in f["outside"]],
          [(india_statement_files.OUTSIDE, "offer")])
    queue = await rc.needs_attention(s, firm.id)
    check("both are timing the agent leaves waiting", (queue["items"], len(queue["waiting"])), ([], 2))
    nav = await mf_orders.overview(s, firm)
    mine = [x for x in nav["orders"] if (x["folio"] or "").startswith("DEMO-RCN")]
    check("its NAV-day records agree with the cut-off rule", {x["state"] for x in mine}, {"matches"})
    cash = (await s.execute(select(Account.cash_balance).join(Holding, Holding.account_id == Account.id).where(
        Holding.instrument_id == funds[india_statement_files.UTI].id))).scalars().first()
    check("the cash paid for what it bought", float(cash) < 200_000, True)
    snapshot = (await the_book(s), await count(s, StatementFile), await count(s, FeedExpectation), await count(s, ReconBreak))
    check("a second run adds nothing", await add(), (0, []))
    check("and changes nothing", (await the_book(s), await count(s, StatementFile), await count(s, FeedExpectation),
                                  await count(s, ReconBreak)) == snapshot, True)


async def demonstration_leaves(s) -> None:
    from seed import india_statement_files as seeded

    g = await Ground().build(s)
    g.firm.settings = {**g.firm.settings, "demonstration": True}
    g.person.full_name = seeded.HOLDER
    account = await g.account("Their account", cash=200_000)
    funds = [await g.instrument(symbol, isin(80 + n)) for n, symbol in enumerate((seeded.HDFC, seeded.UTI, seeded.PPFAS))]
    for f in funds:
        s.add(Price(firm_id=g.firm.id, instrument_id=f.id, as_of=g.today, close=80, currency="INR", source="test", is_real=True))
    await s.flush()

    async def add() -> tuple[int, str]:
        skipped: list[str] = []
        return await seeded.add(s, g.firm, skipped), " ".join(skipped)

    print("\n=== The demonstration step leaves a person's records alone ===")
    held = await g.hold(account, funds[0], 5)
    n, why = await add()
    check("an account already holding one of the funds is left", (n, "already holds" in why, await count(s, Order)), (0, True, 0))
    await s.delete(held)
    await s.flush()
    await rc.import_statement(s, g.firm.id, account_id=account.id, as_of=g.today, positions=[], cash_balance=200_000,
                              source_document="A person's statement, test file", imported_by="a person")
    before = (await the_book(s), await count(s, CustodyStatement))
    n, why = await add()
    check("an account a person has reconciled is left alone",
          (n, "already has a statement" in why, (await the_book(s), await count(s, CustodyStatement)) == before), (0, True, True))
    g.firm.settings = {"licences": ["investment_adviser"]}
    check("a firm that is not the demonstration is never written to", await add(), (0, ""))


def screens() -> None:
    print("\n=== Wired to the conversation and the page ===")
    front = ROOT / "frontend"
    renderer = (front / "app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (front / "lib/paneViews.ts").read_text(encoding="utf-8")
    check("each tool has its card and its pane", [(f'case "{n}":' in renderer, f'case "{n}":' in panes) for n in NAMES], [(True, True)] * 5)
    view = (front / "components/views/ReconciliationView.tsx").read_text(encoding="utf-8")
    check("the Reconciliation view carries the files", "<StatementFilesPanel" in view, True)
    card = (front / "app/workspace/components/artifacts/ReconciliationCard.tsx").read_text(encoding="utf-8")
    check("each cause has its chip", [f"{c}:" in card for c in ("nav_date_difference", "not_yet_in_feed", "feed_overdue", "partial")], [True] * 4)
    backfill = (ROOT / "backend/seed/india_demo_backfill.py").read_text(encoding="utf-8")
    check("the backfill runs the step", "india_statement_files.add(s, firm, statement_skipped)" in backfill, True)
    boot = (ROOT / "backend/app/db_bootstrap.py").read_text(encoding="utf-8")
    check("an existing database gains the columns",
          [f"ALTER TABLE custody_statement ADD COLUMN IF NOT EXISTS {c} " in boot for c in ("source_kind", "reference", "file_id")], [True] * 3)


async def main() -> int:
    for part in (reading, apart, custodian_apart, matching, causes, tools, demonstration, demonstration_leaves):
        await session_for(part)
    screens()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
