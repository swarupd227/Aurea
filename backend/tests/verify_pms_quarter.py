"""Prove B-500: the PMS quarter is the whole quarter (L200-5 E1, E10 and the PMS half of E13).

Month-end periods as the performance engine really makes them: each opens on the close of the month before. The book's quarter
opens on the close of the month end before it and closes on the quarter's end, or it is not assessed; a falling first month
lowers the performance fee; the unit-value return needs both ends and is the only figure a client's report may state; a
synthetic price leaves no estimate to confirm, a price held flat needs the person's reason, and a fee line worked on the old
basis is listed for a person and never edited or debited.

Runs against a throwaway SQLite database.

    python -m tests.verify_pms_quarter
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import billing, firm_time, performance, pms, pms_ledger
from app.core.db import Base, utcnow
from app.core.security import UserRole
from app.llm.executors import ToolExecutors
from app.models.billing import BillingRun, Invoice
from app.models.consent_registry import ConsentRecord
from app.models.enums import AssetClass, MandateType, MarketType
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_polish import PmsFeeLine
from app.models.india_rem_d import PmsFeeDebit, PmsUnitValue
from app.models.onboarding import FeeSchedule
from app.models.portfolio import Holding, Instrument, Price, Transaction
from app.models.tenant import Firm

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str, exc=(pms.PmsError,)) -> None:
    try:
        await coro
    except exc as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


TERMS = dict(strategy="Growth Strategy", kind="discretionary", signed_on="2025-01-10", document="Signed agreement, Annexure A",
             initial_corpus=12_000_000, segregated=True, benchmarks=["Nifty 50 TRI"], fee_type="hybrid", fixed_rate=0.01,
             performance_rate=0.2, hurdle_rate=0.0, high_water_mark=False, operating_expense_rate=0.004)
UNITS = 10_000.0


def month_end(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def back(d: date, months: int) -> date:
    """The month end `months` months before the month d falls in."""
    first = d.replace(day=1)
    for _ in range(months):
        first = (first - timedelta(days=1)).replace(day=1)
    return month_end(first)


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="IN", slug="in", base_currency="INR", jurisdiction="IN",
                        settings={"licences": ["pms_discretionary"], "timezone": "Asia/Kolkata"})
            s.add(firm)
            await s.flush()
            today = firm_time.today(firm)
            q_start, q_end, label = pms.last_quarter(today)
            june = q_start - timedelta(days=1)                       # the month end before the quarter
            m1, m2, m3 = month_end(q_start), month_end(month_end(q_start) + timedelta(days=1)), q_end
            ends = [back(june, 2), back(june, 1), june, m1, m2, m3]

            users = {r: User(id=uuid.uuid4(), firm_id=firm.id, email=f"{r.value}@in", full_name=r.value, role=r, hashed_password="x")
                     for r in (UserRole.PORTFOLIO_TEAM, UserRole.OPERATIONS, UserRole.COMPLIANCE)}
            s.add_all(users.values())
            schedule = FeeSchedule(firm_id=firm.id, code="PMS-100", name="PMS 1%", fee_type="flat_bps", flat_bps=100, currency="INR")
            s.add(schedule)
            await s.flush()

            n = 0

            async def client(closes: dict[date, float], *, source: str = "yahoo", real: bool = True, dated=None, written=None,
                             arrangement: bool = True, **terms):
                """A PMS client holding 100,000 units of one instrument with these month-end closes."""
                nonlocal n
                n += 1
                hh = Household(id=uuid.uuid4(), firm_id=firm.id, name=f"Household {n}")
                s.add(hh)
                await s.flush()
                person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=hh.id, full_name=f"Client {n}")
                s.add(person)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name=f"Client {n} - PMS",
                            mandate_type=MandateType.DISCRETIONARY, constraints={"service_track": "pms_discretionary"})
                s.add(m)
                await s.flush()
                acc = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"Client {n} demat", custodian="CDSL", currency="INR",
                              cash_balance=5_000_000)
                inst = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=f"EQ{n}", name=f"Equity {n}", asset_class=AssetClass.EQUITY,
                                  market_type=MarketType.PUBLIC, currency="INR")
                s.add_all([acc, inst])
                await s.flush()
                for day, close in closes.items():
                    row = Price(firm_id=firm.id, instrument_id=inst.id, as_of=(dated or (lambda d: d))(day), close=close, currency="INR",
                                source=source, is_real=real)
                    if written is not None:
                        row.created_at = written(day)
                    s.add(row)
                holding = Holding(firm_id=firm.id, account_id=acc.id, instrument_id=inst.id, quantity=100_000,
                                  market_value=100_000 * closes[max(closes)])
                s.add(holding)
                await s.flush()
                await pms.record(s, firm, by="pm@in", mandate_id=m.id, **{**TERMS, **terms})
                if arrangement:
                    await billing.activate_arrangement(s, firm_id=firm.id, mandate=m, fee_schedule_id=schedule.id, billing_method="arrears",
                                                       billing_frequency="quarterly", householding=False, effective_from=back(june, 6),
                                                       set_by="x", set_at=utcnow(), confirmed_by="y", confirmed_at=utcnow())
                return m, acc, inst, person

            async def entry(m):
                pv = await billing.preview(s, firm.id, as_of=today)
                return next(e for e in pv["arrangements"] if e["mandate_id"] == str(m.id))

            def closes(*values) -> dict[date, float]:
                return dict(zip(ends, values))

            print(f"\n=== E1: {label}, {q_start} to {q_end}, on real month-end periods ===")
            # April, May, June flat at 100; the quarter's first month +10%, then +10% and +10%.
            up, up_acc, _, _ = await client(closes(100, 100, 100, 110, 121, 133.1))
            perf = await performance.performance_for_accounts(s, [up_acc.id], firm_id=firm.id)
            first = next(p for p in perf["periods"] if p["end"] == m1.isoformat())
            check("the engine's first month of the quarter opens on the month end before it", first["start"], june.isoformat())
            report = await pms.client_report(s, firm, up.id)
            check("the report covers three months", report["months"], 3)
            check("it opens on the value at the month end before the quarter", report["opening_value"], 10_000_000.0)
            check("its return includes the first month: 33.1%", report["return"], 0.331)
            check("it closes on the quarter's end", report["closing_value"], 13_310_000.0)
            perf_fee = (await entry(up))["pms_fee"]["performance"]
            check("the fee estimate covers the three months", (perf_fee["months"], perf_fee["period_return"]), (3, 0.331))
            check("on the value that opened the quarter: 20% of 33.1% of Rs 1 crore", perf_fee["estimate"], 662_000.0)

            print("\n=== E1: a falling first month lowers the fee ===")
            flat, _, _, _ = await client(closes(100, 100, 100, 100, 110, 121))
            fall, _, _, _ = await client(closes(100, 100, 100, 80, 88, 96.8))
            flat_fee = (await entry(flat))["pms_fee"]["performance"]["estimate"]
            fall_fee = (await entry(fall))["pms_fee"]["performance"]["estimate"]
            print(f"        a flat first month: {flat_fee}; a first month down 20%: {fall_fee}")
            check("a first month down 20% gives a lower fee than a flat one", fall_fee < flat_fee, True)
            check("and no fee, the quarter being down 3.2%", fall_fee, 0.0)

            print("\n=== E1: a value missing at the quarter's end is not assessed ===")
            short, _, _, _ = await client({d: v for d, v in closes(100, 100, 100, 110, 121, 133.1).items() if d != m3})
            report = await pms.client_report(s, firm, short.id)
            check("no return, opening value or flows from two months of three",
                  (report["return"], report["opening_value"], report["closing_value"], report["net_flow"], report["income"]), (None,) * 5)
            check("and it says why", any(q_end.isoformat() in x for x in report["not_assessed"]), True)
            perf_fee = (await entry(short))["pms_fee"]["performance"]
            check("no fee estimate either, with the reason", (perf_fee["estimate"], q_end.isoformat() in (perf_fee.get("reason") or "")), (None, True))
            late, _, _, _ = await client({d: v for d, v in closes(100, 100, 100, 110, 121, 133.1).items() if d > june})
            check("nor from a history that starts inside the quarter", ((await pms.client_report(s, firm, late.id))["return"],
                  (await entry(late))["pms_fee"]["performance"]["estimate"]), (None, None))
            mid, _, _, _ = await client({(d if d != m3 else m3 - timedelta(days=12)): v for d, v in closes(100, 100, 100, 110, 121, 133.1).items()})
            check("a last price twelve days before the quarter's end does not close it", (await pms.client_report(s, firm, mid.id))["return"], None)
            weekend, _, _, _ = await client({d - timedelta(days=2): v for d, v in closes(100, 100, 100, 110, 121, 133.1).items()})
            report = await pms.client_report(s, firm, weekend.id)
            check("closes two days before each month end (a weekend) are the month's", (report["return"], report["months"]), (0.331, 3))

            print("\n=== A monthly history bar is dated the first and carries the month's close ===")
            after = lambda d: datetime.combine(month_end(d) + timedelta(days=3), datetime.min.time(), tzinfo=timezone.utc)  # noqa: E731
            bars, _, _, _ = await client(closes(100, 100, 100, 110, 121, 133.1), source="yahoo_history", dated=lambda d: d.replace(day=1), written=after)
            report = await pms.client_report(s, firm, bars.id)
            check("bars fetched after their month ended measure the quarter", (report["return"], report["months"], report["opening_value"]),
                  (0.331, 3, 10_000_000.0))
            during = lambda d: datetime.combine(d.replace(day=10) if d == m3 else month_end(d) + timedelta(days=3), datetime.min.time(),  # noqa: E731
                                                tzinfo=timezone.utc)
            part, _, _, _ = await client(closes(100, 100, 100, 110, 121, 133.1), source="yahoo_history", dated=lambda d: d.replace(day=1), written=during)
            check("a bar fetched inside the last month is a part month: not assessed", (await pms.client_report(s, firm, part.id))["return"], None)

            print("\n=== E10: the unit-value return needs both ends ===")

            async def unit(m, day, nav):
                await pms_ledger.record_unit_value(s, firm, UserRole.PORTFOLIO_TEAM, by="pm@in", mandate_id=m.id, as_of=day, nav_per_unit=nav,
                                                   units=UNITS, document="The manager's statement, filed")

            async def letter():
                await pms_ledger.record_verification(s, firm, UserRole.COMPLIANCE, by="compliance@in", strategy="Growth Strategy", verifier="A verifier",
                                                     period_start=q_start, period_end=q_end, letter_date=today, scope="The strategy's returns",
                                                     document="The verifier's letter, filed")

            await letter()
            await unit(up, june, 100)
            await unit(up, m1, 90)
            report = await pms.client_report(s, firm, up.id)
            check("one month of unit values and a letter is not publishable", (report["publishable"], report["unit_twrr"]["return"]), (False, None))
            check("and says the quarter's end is missing", "closes" in (report["unit_twrr"]["reason"] or ""), True)
            check("the headline is then the book's figure, named as such", (report["return"], report["return_basis"]), (0.331, "book"))
            view = (await pms_ledger.ledger_view(s, firm, mandate_id=up.id))["clients"][0]["quarter"]
            check("the ledger's quarter reads not assessed too", view["return"], None)
            await unit(up, m3, 125)
            report = await pms.client_report(s, firm, up.id)
            check("with both ends and a letter it is publishable", (report["publishable"], report["not_publishable_because"]), (True, None))
            check("and the return shown is the unit figure, as what it is", (report["return"], report["return_basis"], report["book_return"]),
                  (0.25, "unit_values", 0.331))
            ex = ToolExecutors(s, users[UserRole.COMPLIANCE].id, UserRole.COMPLIANCE, firm.id)
            said = (await ex.read_pms_report({"mandate_id": str(up.id)}))["message"]
            check("the tool states the unit figure and that it may be stated", ("25.00%" in said, "may be stated" in said, "33.10" in said), (True, True, False))
            await unit(flat, m1, 90)
            await unit(flat, m3, 125)
            report = await pms.client_report(s, firm, flat.id)
            check("no value before the quarter: values inside it are a part quarter", (report["publishable"], report["unit_twrr"]["return"]), (False, None))
            await unit(flat, back(june, 1), 100)
            report = await pms.client_report(s, firm, flat.id)
            check("a value a month before that does not open the quarter", report["unit_twrr"]["return"], None)
            values = await pms_ledger.series(s, firm.id, flat.id)
            fee = pms_ledger.fee(await pms.standing(s, firm.id, flat.id), values, q_start, q_end)
            check("nor is it the ledger fee's opening value", (fee["estimate"], "opens" in fee["reason"]), (None, True))
            await unit(flat, june - timedelta(days=2), 100)
            fee = pms_ledger.fee(await pms.standing(s, firm.id, flat.id), await pms_ledger.series(s, firm.id, flat.id), q_start, q_end)
            check("a value two days before the month end does", (fee["exact"], fee["opening_nav"], fee["estimate"]), (True, 100.0, 50_000.0))
            hurdle = await pms.record(s, firm, by="pm@in", mandate_id=flat.id, **{**TERMS, "hurdle_rate": 0.10})
            fee = pms_ledger.fee(await pms.standing(s, firm.id, flat.id), await pms_ledger.series(s, firm.id, flat.id), q_start, q_end)
            days = (q_end - q_start).days + 1
            check("the hurdle runs for every day of the quarter", (fee["hurdle_for_period"], bool(hurdle)), (round(0.10 * days / 365, 4), True))

            print("\n=== A period that has not ended has no performance fee ===")
            running = await pms.work_fee(s, firm, await pms.standing(s, firm.id, up.id), up.id, date(today.year, today.month, 1),
                                         month_end(today))
            check("not assessed, and why", (running["estimate"], "not ended" in running["reason"]), (None, True))

            print("\n=== E13: price flags on the estimate and the report ===")
            fake, _, fake_inst, _ = await client(closes(100, 100, 100, 110, 121, 133.1), source="synthetic", real=False)
            e = await entry(fake)
            perf_fee = e["pms_fee"]["performance"]
            check("a synthetic price is named on the estimate, which cannot be confirmed",
                  (perf_fee["synthetic_price_symbols"], perf_fee["confirmable"]), ([fake_inst.symbol], False))
            check("the bill's preview warns", [c["severity"] for c in e["checks"] if c["code"] == "pms_performance_synthetic"], ["warn"])
            await refused("nothing is confirmed on a synthetic price", pms.prepare_fee_line(s, firm, mandate_id=fake.id), "synthetic")
            await refused("a reason does not change that", pms.prepare_fee_line(s, firm, mandate_id=fake.id, note="I have checked these prices"), "synthetic")
            report = await pms.client_report(s, firm, fake.id)
            check("the report names it", (report["prices"]["synthetic"] == perf_fee["synthetic_price_symbols"], report["price_source"]), (True, "synthetic"))
            check("a report on market prices says so", ((await pms.client_report(s, firm, up.id))["price_source"],), ("market",))
            marked, _, marked_inst, _ = await client(closes(100, 100, 100, 110, 121, 133.1), high_water_mark=True)
            old_row = (await s.execute(select(Price).where(Price.instrument_id == marked_inst.id, Price.as_of == ends[0]))).scalar_one()
            old_row.source, old_row.is_real = "synthetic", False
            await s.flush()
            check("with a high-water mark a synthetic price before the quarter feeds the mark, so it holds too",
                  (await entry(marked))["pms_fee"]["performance"]["confirmable"], False)

            held, held_acc, _, _ = await client(closes(100, 100, 100, 110, 121, 133.1))
            loose = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="UNQUOTED", name="Unquoted", asset_class=AssetClass.EQUITY,
                               market_type=MarketType.PUBLIC, currency="INR")
            s.add(loose)
            await s.flush()
            s.add(Holding(firm_id=firm.id, account_id=held_acc.id, instrument_id=loose.id, quantity=10, market_value=500_000))
            await s.flush()
            perf_fee = (await entry(held))["pms_fee"]["performance"]
            check("a holding with no price history is named as held flat", (perf_fee["flat_price_symbols"], perf_fee["confirmable"]), (["UNQUOTED"], True))
            await refused("confirming it needs the person's reason", pms.prepare_fee_line(s, firm, mandate_id=held.id), "reason")
            p = await pms.prepare_fee_line(s, firm, mandate_id=held.id, note="The holding's value is on the custodian statement")
            check("with one it may be carried, the flat price in its working", p["working"]["flat_price_symbols"], ["UNQUOTED"])
            check("the report names it", (await pms.client_report(s, firm, held.id))["prices"]["held_flat"], ["UNQUOTED"])
            card = await ToolExecutors(s, users[UserRole.PORTFOLIO_TEAM].id, UserRole.PORTFOLIO_TEAM, firm.id).preview_change(
                "confirm_pms_fee_line", {"mandate_id": str(held.id), "note": "The holding's value is on the custodian statement"})
            rows = {r["label"]: r["value"] for r in card["rows"]}
            check("the card shows it and the reason", ("UNQUOTED" in rows.get("Held at a flat price", ""), "custodian statement" in rows.get("Your reason", "")),
                  (True, True))

            print("\n=== Lines worked on the old basis: listed, never edited, never debited ===")
            old_amount = 900_000.0
            old = PmsFeeLine(firm_id=firm.id, mandate_id=fall.id, period_start=q_start, period_end=q_end, amount=old_amount, currency="INR",
                             working={"estimate": old_amount, "months": 2, "basis": "An estimate on securities only"}, confirmed_by="pm@in",
                             created_at=utcnow() - timedelta(days=20))
            old_open = PmsFeeLine(firm_id=firm.id, mandate_id=up.id, period_start=q_start, period_end=q_end, amount=420_000, currency="INR",
                                  working={"estimate": 420_000, "months": 2}, confirmed_by="pm@in", created_at=utcnow() - timedelta(days=20))
            s.add_all([old, old_open])
            await s.flush()
            s.add(PmsFeeDebit(created_at=utcnow(), firm_id=firm.id, fee_line_id=old.id, mandate_id=fall.id, amount=old_amount, currency="INR",
                              status="posted", detail={}, debited_by="ops@in"))
            await s.flush()
            lines = {l["id"]: l for l in await pms_ledger.open_lines(s, firm)}
            a, b = lines[str(old.id)], lines[str(old_open.id)]
            check("the debited one is listed for a person, with what the whole period gives and the difference",
                  (a["old_basis"], a["debited"], a["recheck"]["amount"], a["difference"], a["needs_credit"]), (True, True, 0.0, old_amount, True))
            check("the one not debited is listed too, with the ledger's figure for it", (b["old_basis"], b["debited"], b["recheck"]["basis"], b["needs_credit"]),
                  (True, False, "unit ledger", False))
            check("listing edits nothing", (float(old.amount), float(old_open.amount), old.working.get("months")), (old_amount, 420_000.0, 2))
            read = await ToolExecutors(s, users[UserRole.OPERATIONS].id, UserRole.OPERATIONS, firm.id).read_pms_ledger({})
            check("the conversation's reading counts them", (read["old_basis"], "2 fee line(s)" in read["message"]), ({"lines": 2, "debited": 1, "to_credit": 1}, True))
            inv_run = BillingRun(firm_id=firm.id, as_of=today, status="issued")
            s.add(inv_run)
            await s.flush()
            for i, m in enumerate((up, fall)):
                s.add(Invoice(firm_id=firm.id, run_id=inv_run.id, kind="invoice", invoice_number=f"INV-Q-{i}", mandate_id=m.id, mandate_name=m.name,
                              period_start=q_start, period_end=q_end, amount=10_000, currency="INR", status="issued"))
            person = (await s.execute(select(Person).where(Person.id == up.person_id))).scalar_one()
            for kind in ("fee_debit", "e_delivery"):
                s.add(ConsentRecord(firm_id=firm.id, household_id=person.household_id, kind=kind, status="granted", given_by=person.full_name,
                                    given_on=today - timedelta(days=30), method="e_signature", evidence="Signed form, filed", recorded_by="test"))
            await s.flush()
            cash = float(up_acc.cash_balance)
            await refused("an old-basis line is not debited, whatever else passes",
                          pms_ledger.debit_fee_line(s, firm, UserRole.OPERATIONS, by="ops@in", fee_line_id=old_open.id), "before the whole period",
                          (pms_ledger.LedgerError,))
            await s.refresh(up_acc)
            check("no cash moved", float(up_acc.cash_balance), cash)
            await refused("a period already debited takes no new line", pms.prepare_fee_line(s, firm, mandate_id=fall.id), "already been debited")
            await refused("a new line waits for the issued bill to be credited, as before", pms.prepare_fee_line(s, firm, mandate_id=up.id), "already issued")
            await s.execute(delete(Invoice).where(Invoice.mandate_id == up.id))
            done = await pms.record_fee_line(s, firm, by="pm@in", mandate_id=up.id)
            check("an old line not debited is replaced by a new one on the whole quarter", (done["line"]["amount"], done["line"]["old_basis"]), (50_000.0, False))
            check("both stay on file", (await s.execute(select(func.count()).select_from(PmsFeeLine).where(PmsFeeLine.mandate_id == up.id))).scalar_one(), 2)
            await refused("and only once", pms.prepare_fee_line(s, firm, mandate_id=up.id), "already confirmed")
            lines = {l["id"]: l for l in await pms_ledger.open_lines(s, firm)}
            new_line = next(l for l in lines.values() if l["mandate_id"] == str(up.id) and not l["old_basis"])
            check("the old one reads replaced, the new one is on the ledger", (lines[str(old_open.id)]["replaced"], new_line["replaced"], new_line["basis"]),
                  (True, False, "unit ledger"))
            s.add(Invoice(firm_id=firm.id, run_id=inv_run.id, kind="invoice", invoice_number="INV-Q-9", mandate_id=up.id, mandate_name=up.name,
                          period_start=q_start, period_end=q_end, amount=10_000, currency="INR", status="issued"))
            await s.flush()
            # B-501: the debit reads the agreement as it stands, and one with no high-water mark breaks a stated rule.
            await refused("an agreement with no high-water mark takes no performance fee",
                          pms_ledger.debit_fee_line(s, firm, UserRole.OPERATIONS, by="ops@in", fee_line_id=new_line["id"]),
                          "high-water mark", (pms_ledger.LedgerError,))
            await pms.record(s, firm, by="pm@in", mandate_id=up.id, **{**TERMS, "high_water_mark": True,
                                                                      "document": "Amended agreement, high-water mark"})
            await s.flush()
            await pms_ledger.debit_fee_line(s, firm, UserRole.OPERATIONS, by="ops@in", fee_line_id=new_line["id"])
            await s.refresh(up_acc)
            check("the new line is debited once, for the corrected amount", round(cash - float(up_acc.cash_balance), 2), 50_000.0)
            check("one fee left the account", (await s.execute(select(func.count()).select_from(Transaction).where(
                Transaction.account_id == up_acc.id, Transaction.txn_type == "fee"))).scalar_one(), 1)
            from app.core.tools import TOOLS

            check("a client holds none of these tools", [k for k in ("read_pms_report", "read_pms_ledger", "confirm_pms_fee_line", "debit_pms_fee_line")
                                                         if UserRole.CLIENT in TOOLS[k].roles_required], [])
            other = Firm(id=uuid.uuid4(), name="O", slug="o", base_currency="INR", jurisdiction="IN",
                         settings={"licences": ["pms_discretionary"], "timezone": "Asia/Kolkata"})
            s.add(other)
            await s.flush()
            check("another firm is listed none of these lines", await pms_ledger.open_lines(s, other), [])
            await refused("nor reads the client's report", pms.client_report(s, other, up.id), "not a PMS client")
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
