"""Prove net of fees and realised tax beside the return (B-508).

With no fee, net equals gross. A fee taken from cash is counted once and net matches a hand-worked figure; a credit, a
repayment, a reimbursement and a rebill come off it, each once; a Portfolio Manager's performance fee counts; GST is
inside the fee and said; a bill not taken and a fee outside the window are listed and not counted. Realised gains, the
exemption used and a tax estimate are read per taxpayer for one tax year and never netted across a family; what cannot be
worked out is not assessed. Every figure is invented and every expected one worked by hand.

Runs against throwaway SQLite databases.

    python -m tests.verify_net_returns
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import uuid
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import core as core_api
from app.aurea_core import billing_run, firm_time, gain_budget, net_returns, performance, return_measures, tax_documents
from app.core.db import Base, utcnow
from app.llm.executors import ExecutorError
from app.models.billing import BillingRun, Invoice
from app.models.enums import UserRole
from app.models.fee_terms import FeeRefund, FeeRepayment
from app.models.identity import User
from app.models.portfolio import Transaction
from app.models.return_policy import ReturnPolicy
from app.models.tenant import Firm
from tests.verify_returns import D0, D1, D2, FAIL, PASS, Book, check, refused, two_buys, two_year_closes


def xirr_after(fee: float) -> float:
    """10000 at D0, 10000 plus the fee at D1, 23100 at D2, two years of 365 days: 10000x^2 + (10000+fee)x = 23100."""
    b = 10000 + fee
    return (-b + (b * b + 4 * 10000 * 23100) ** 0.5) / 20000 - 1


def twrr_after(fee: float) -> float:
    """The month to D1 starts at 10000 and earns nothing, so the fee is that month's return; the rest rises 15.5%."""
    return round((1 - fee / 10000) * 1.155 - 1, 4)


async def family(s, slug: str):
    b = await Book.new(s, slug)
    home = await b.household("Rao")
    account = await b.account("Rao", home)
    inst = await b.instrument("BOOK", two_year_closes())
    await two_buys(b, account, inst)
    return b, home, account, inst


async def bill(s, b, home, account, *, fee=200.0, tax=None, on=D1, taken=True, number="INV-1") -> Invoice:
    run = BillingRun(firm_id=b.firm.id, as_of=on, status="issued", summary={})
    s.add(run)
    await s.flush()
    total = fee + (tax or 0)
    inv = Invoice(firm_id=b.firm.id, run_id=run.id, household_id=home.id, mandate_id=account.mandate_id, mandate_name="Rao",
                  invoice_number=number, period_start=on - timedelta(days=90), period_end=on, amount=D(str(fee)), currency="INR",
                  tax_amount=None if tax is None else D(str(tax)), tax_rate=None if tax is None else D("0.18"),
                  status="debited" if taken else "issued", debit_status="posted" if taken else "no_authority", issued_at=utcnow(),
                  debit_detail={"accounts": [{"account_id": str(account.id), "amount": total}]} if taken else {})
    s.add(inv)
    if taken:
        s.add(Transaction(firm_id=b.firm.id, account_id=account.id, txn_type="fee", quantity=0, price=0, amount=D(str(total)),
                          trade_date=on, lineage={"invoice_id": "", "invoice_number": number,
                                                  **({"fee": fee, "tax": tax} if tax is not None else {})}))
    await s.flush()
    if taken:
        row = (await s.execute(select(Transaction).where(Transaction.account_id == account.id, Transaction.txn_type == "fee",
                                                         Transaction.amount == D(str(total)), Transaction.trade_date == on))
               ).scalars().all()[-1]
        row.lineage = {**row.lineage, "invoice_id": str(inv.id)}
        await s.flush()
    return inv


async def costs(s, b, home, **kw) -> dict:
    return await net_returns.after_costs(s, home.id, firm_id=b.firm.id, **kw)


def net(view: dict) -> tuple:
    r = view["returns"]["net"]
    return r["money"]["value"], r["time"]["value"]


def inside(view: dict) -> dict:
    return next((t for t in view["fees"]["totals"] if t["in_window"]), {})


GROSS = (0.10, round(1.155 ** 0.5 - 1, 6))
NET_200 = (round(xirr_after(200), 6), round((1 + twrr_after(200)) ** 0.5 - 1, 6))


async def no_fee(Session) -> None:
    async with Session() as s:
        print("\n=== With no fee, net equals gross ===")
        b, home, account, _ = await family(s, "nofee")
        v = await costs(s, b, home)
        r = v["returns"]
        check("gross is the hand-worked pair", (r["gross"]["money"]["value"], r["gross"]["time"]["value"]), GROSS)
        check("net is the same", net(v), GROSS)
        check("no points between them", (r["drag"]["money"], r["drag"]["time"], r["fee_count"], v["fees"]["lines"]), (0.0, 0.0, 0, []))
        check("labelled net of fees", (r["net"]["money"]["label"], r["net"]["time"]["label"]),
              ("XIRR, a year, net of fees", "TWRR, a year, net of fees"))
        other = await Book.new(s, "other")
        check("another firm reads nothing", await net_returns.after_costs(s, home.id, firm_id=other.firm.id), None)
        empty = await b.household("Empty")
        x = (await costs(s, b, empty))["returns"]["net"]
        check("nothing measured: net not assessed", (x["money"]["status"], x["time"]["status"]), ("not_assessed", "not_assessed"))


async def taken_once(Session) -> None:
    async with Session() as s:
        print("\n=== A fee taken from cash, once, with the GST inside it ===")
        b, home, account, _ = await family(s, "once")
        await bill(s, b, home, account, fee=169.49, tax=30.51)
        v = await costs(s, b, home)
        check("net XIRR and TWRR match the hand-worked figures", net(v), NET_200)
        check("the points between", (v["returns"]["drag"]["money"], v["returns"]["drag"]["time"]),
              (round(GROSS[0] - NET_200[0], 6), round(GROSS[1] - NET_200[1], 6)))
        t = inside(v)
        check("one fee, its tax inside and said", (t["count"], t["net"], t["gst"], v["fees"]["gst_included"]), (1, 200.0, 30.51, True))
        check("the rate is not called reviewed", "not reviewed" in v["fees"]["gst_note"], True)

        # Billed and not taken, and a fee after the window: listed, not counted.
        await bill(s, b, home, account, fee=500, on=D2, taken=False, number="INV-2")
        await bill(s, b, home, account, fee=70, on=D2 + timedelta(days=40), number="INV-3")
        v = await costs(s, b, home)
        check("neither moves the net figure", net(v), NET_200)
        check("the unpaid bill is listed", v["fees"]["billed_not_taken"], [{"currency": "INR", "amount": 500.0, "bills": 1}])
        check("the later fee is outside the window", [(t["net"], t["count"]) for t in v["fees"]["totals"] if not t["in_window"]], [(70.0, 1)])

    async with Session() as s:
        print("\n=== A credit note puts it back: counted at nothing ===")
        b, home, account, _ = await family(s, "credit")
        inv = await bill(s, b, home, account)
        await billing_run.credit_invoice(s, inv, reason="Raised in error", by="ops")
        v = await costs(s, b, home)
        check("net equals gross again", net(v), GROSS)
        line = v["fees"]["lines"][0]
        check("one line: taken, returned, nothing left", (len(v["fees"]["lines"]), line["taken"], line["returned"], line["net"]),
              (1, 200.0, 200.0, 0.0))


async def rebilled(Session) -> None:
    async with Session() as s:
        print("\n=== Terms ended: billed again, and money back from evidence, each once ===")
        b, home, account, _ = await family(s, "rebill")
        first = await bill(s, b, home, account, fee=300)
        note = await billing_run.credit_invoice(s, first, reason="Terms ended", by="ops", return_cash=False)
        again = await bill(s, b, home, account, fee=200, taken=False, number="INV-9")
        again.status, again.debit_status = "debited", "posted"
        again.debit_detail = {"accounts": [], "set_off_from": first.invoice_number}
        refund = FeeRefund(firm_id=b.firm.id, mandate_id=account.mandate_id, household_id=home.id, mandate_name="Rao",
                           invoice_id=first.id, credit_note_id=note.id, rebill_id=again.id, currency="INR", charged=300, earned=200,
                           due=100, terms_ended_on=D1, taken_on=D1, status="outstanding", raised_by="ops")
        s.add(refund)
        await s.flush()
        v = await costs(s, b, home)
        check("until it goes back the whole fee is taken", (inside(v)["net"], len(v["fees"]["lines"])), (300.0, 1))
        s.add(FeeRepayment(firm_id=b.firm.id, refund_id=refund.id, amount=60, repaid_on=D2 + timedelta(days=10), method="cheque",
                           evidence="Bank advice", recorded_by="ops", created_at=utcnow()))
        # Paid into the account: the ledger line is the record, and the repayment row beside it is not counted again.
        s.add(FeeRepayment(firm_id=b.firm.id, refund_id=refund.id, amount=40, repaid_on=D2 + timedelta(days=11), method="to_account",
                           account_id=account.id, evidence="Statement", recorded_by="ops", created_at=utcnow()))
        s.add(Transaction(firm_id=b.firm.id, account_id=account.id, txn_type="fee_credit", quantity=0, price=0, amount=40,
                          trade_date=D2 + timedelta(days=11), lineage={"invoice_id": str(first.id)}))
        await s.flush()
        v = await costs(s, b, home)
        check("what ran is what is left taken", (inside(v)["taken"], inside(v)["returned"], inside(v)["net"]), (300.0, 100.0, 200.0))
        check("and net is the net of 200", net(v), NET_200)
        check("nothing unmatched", v["fees"]["unmatched_returns"], [])
        # A credit naming the rebill follows it back to the money that covered it.
        s.add(Transaction(firm_id=b.firm.id, account_id=account.id, txn_type="fee_credit", quantity=0, price=0, amount=50,
                          trade_date=D2 + timedelta(days=12), lineage={"invoice_id": str(again.id)}))
        await s.flush()
        check("a return naming the new bill comes off the same fee", inside(await costs(s, b, home))["net"], 150.0)


async def performance_fee(Session) -> None:
    async with Session() as s:
        print("\n=== A Portfolio Manager's performance fee counts, from two accounts as one ===")
        b, home, account, _ = await family(s, "pms")
        second = await b.account("Second", home)
        line = str(uuid.uuid4())
        for acc, amount in ((account, 150), (second, 50)):
            s.add(Transaction(firm_id=b.firm.id, account_id=acc.id, txn_type="fee", quantity=0, price=0, amount=amount,
                              trade_date=D1, lineage={"pms_fee_line_id": line}))
        await s.flush()
        v = await costs(s, b, home)
        check("one fee of 200", [(x["kind"], x["net"]) for x in v["fees"]["lines"]], [("performance", 200.0)])
        check("said as performance", inside(v)["performance"], 200.0)
        check("net is the net of 200", net(v), NET_200)
        check("no tax line is claimed on it", (v["fees"]["gst_included"], v["fees"]["gst_note"]), (False, "No fee taken carries a GST line"))

        print("\n=== A suppressed return has no net figure either ===")
        s.add(ReturnPolicy(firm_id=b.firm.id, min_months=36, currency="INR", reason="young", recorded_by="x",
                           recorded_by_role="compliance"))
        await s.flush()
        r = (await costs(s, b, home))["returns"]
        check("both suppressed", (r["net"]["money"]["status"], r["net"]["time"]["status"], r["drag"]),
              ("suppressed", "suppressed", {"money": None, "time": None}))


async def sale(s, b, account, inst, *, gain: float, day: date, lots: bool = True) -> None:
    cost = 500_000.0
    line = {"lots": [{"quantity": 100, "cost": cost, "acquired_on": (day - timedelta(days=800)).isoformat()}]} if lots else {}
    s.add(Transaction(firm_id=b.firm.id, account_id=account.id, instrument_id=inst.id, txn_type="sell", quantity=100,
                      price=D(str((cost + gain) / 100)), amount=D(str(cost + gain)), trade_date=day, lineage=line))
    await s.flush()


async def per_taxpayer(Session) -> None:
    async with Session() as s:
        print("\n=== Realised tax, each taxpayer alone ===")
        b = await Book.new(s, "tax")
        today = firm_time.today(b.firm)
        year = gain_budget.year_of(today)
        home = await b.household("Mehta")
        asha = await b.account("Asha", home)
        ravi = await b.account("Ravi", home)
        inst = await b.instrument("EQ")
        from app.models.graph import Person

        people = {p.full_name: p for p in (await s.execute(select(Person).where(Person.household_id == home.id))).scalars()}
        people["Asha"].profile = {"tax": {"annual_income": 1_000_000}}
        await sale(s, b, asha, inst, gain=200_000, day=year["start"])
        await sale(s, b, ravi, inst, gain=-50_000, day=year["start"])
        tax = (await costs(s, b, home))["tax"]
        rows = {t["taxpayer"]: t for t in tax["taxpayers"]}
        check("this tax year", (tax["applies"], tax["tax_year"], tax["from"]), (True, year["label"], year["start"].isoformat()))
        check("gains by holding class", (rows["Asha"]["realised"]["lt_equity"], rows["Ravi"]["realised"]["lt_equity"]),
              (200000.0, -50000.0))
        # (200000 - 125000) x 12.5% x 1.04 cess
        check("the gain is taxed on its own, not less the other's loss",
              (rows["Asha"]["exemption"]["used"], rows["Asha"]["estimated_tax"]), (125000.0, {"amount": 9750.0, "status": "assessed"}))
        check("the loss stays with its taxpayer", (rows["Ravi"]["estimated_tax"]["amount"], rows["Ravi"]["exemption"]["used"],
                                                   rows["Ravi"]["carry_forward"]["long_term"]), (0.0, 0.0, 50000.0))
        check("there is no family total", [k for k in tax if k in ("total", "estimated_tax", "summary")], [])
        check("what is left out travels with it", "Advance tax already paid, and relief for gains arising after an instalment date"
              in tax["not_modelled"], True)

        slab = await b.instrument("DEBT")
        slab.values_tags = {"tax_class": "specified_fund"}
        await sale(s, b, asha, slab, gain=10_000, day=year["start"])
        await sale(s, b, ravi, inst, gain=0, day=year["start"], lots=False)
        rows = {t["taxpayer"]: t for t in (await costs(s, b, home))["tax"]["taxpayers"]}
        check("no slab rate: the estimate is not assessed", (rows["Asha"]["estimated_tax"], rows["Asha"]["needs"]),
              ({"amount": None, "status": "not_assessed"}, ["no slab rate on file for gains taxed at it"]))
        check("a sale with no lots: not assessed, and counted", (rows["Ravi"]["estimated_tax"]["amount"], rows["Ravi"]["sales_not_assessed"]),
              (None, 1))

        old = (await costs(s, b, home, tax_year="2024-25"))["tax"]["taxpayers"][0]
        check("a year whose rates are not held is not assessed", (old["estimated_tax"]["amount"], old["exemption"]), (None, None))

        adviser = await b.user(UserRole.ADVISER)
        said = (await adviser.read_performance({"household_id": str(home.id)}))["message"]
        check("the conversation names each taxpayer and says nothing is netted",
              ("Asha, " in said, "Ravi, " in said, "nothing is netted" in said), (True, True, True))
        await refused("a year that is not one", adviser.read_performance({"household_id": str(home.id), "tax_year": "next"}), "2026-27")
        later = f"{year['start'].year + 1}-{(year['start'].year + 2) % 100:02d}"
        await refused("a year not begun", adviser.read_performance({"household_id": str(home.id), "tax_year": later}), "not begun")
        research = await b.user(UserRole.RESEARCH_CIO)
        seen = (await research.read_performance({"household_id": str(home.id)}))["after_costs"]["tax"]
        check("research reads the return, not a taxpayer's tax", (seen["applies"], seen["taxpayers"]), (False, []))
        for role, want in ((UserRole.ADVISER, True), (UserRole.RESEARCH_CIO, False)):
            user = (await s.execute(select(User).where(User.firm_id == b.firm.id, User.role == role))).scalar_one()
            page = await core_api.household_performance(home.id, user=user, firm=b.firm, db=s)
            check(f"the page gives {role.value} the same entitlement", page["after_costs"]["tax"]["applies"], want)

        print("\n=== The tax documents card reads India by taxpayer and holding class ===")
        start = year["start"].year
        view = await tax_documents.for_household(s, home.id, firm_id=b.firm.id, tax_year=start, by_taxpayer=True)
        check("each taxpayer's classes", sorted((t["taxpayer"], t["realised"]["lt_equity"]) for t in view["by_taxpayer"]["taxpayers"]),
              [("Asha", 200000.0), ("Ravi", -50000.0)])
        plain = await tax_documents.for_household(s, home.id, firm_id=b.firm.id, tax_year=start)
        check("not unless the reader is entitled", "by_taxpayer" in plain, False)

        nz = await Book.new(s, "nz")
        nz.firm.jurisdiction, nz.firm.base_currency = "NZ", "NZD"
        h = await nz.household("Kiwi")
        await s.flush()
        check("outside India there is no tax block", (await costs(s, nz, h))["tax"]["applies"], False)


async def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for n, case in enumerate((no_fee, taken_once, rebilled, performance_fee, per_taxpayer)):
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
