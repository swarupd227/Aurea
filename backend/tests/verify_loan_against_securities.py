"""Prove the loan against securities (B-547, L200-6 section 8).

A loan is recorded against its pledge from the lender's sanction letter: the lender, the amount sanctioned, what is drawn and when, the lender's advance rate,
the rate and whether it floats, the lender's margin call level, the day and the document. Nothing is assumed: the advance rate is required and the call level,
when none is recorded, leaves the distance to a call "not assessed". The collateral is the units still under lien at that lender, at their real latest price,
and a line with no real price leaves everything worked from it "not assessed". Headroom is the lower of the sanction and the drawing power, less what is drawn;
the fall to a call is arithmetic on the recorded call level. What is drawn is the household's debt, counted once in net worth. A borrow-or-sell comparison
lays out the sale (gain, tax estimate, the 12-month clock) beside the interest to wait, and advises nothing. Whether the platform earns on the loan is recorded
from a document and shown to the client, who reads their own loans through a tool that reads and changes nothing. A loan is added and never edited; a fresh
letter replaces and a closure ends it. Every write is a tool behind a Confirm card.

Builds a small Indian firm on a throwaway SQLite database (no network).

    python -m tests.verify_loan_against_securities
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import anchor_map, balance_sheet, firm_time, pledges, securities_loans as sl, tax_india
from app.api import canvas, licences as licences_api
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.balance_sheet import BalanceItem
from app.models.enums import MarketType, UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, Price, TaxLot
from app.models.securities_loan import SecuritiesLoan
from app.models.tenant import Firm

PASS, FAIL = [], []
R = UserRole
LENDER = "Demo Lender (invented)"
ROOT = Path(__file__).resolve().parents[2]


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


def near(label: str, got, want, tol: float = 0.01) -> None:
    ok = got is not None and abs(got - want) <= tol
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str | None = None) -> None:
    try:
        await coro
    except (sl.LoanError, ExecutorError, ValueError) as e:
        ok = contains is None or contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:130]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            zero = {"fee_bps": 0, "fee_minimum": 0}
            india = Firm(id=uuid.uuid4(), name="Ganga", slug="ganga", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                         settings={"timezone": "Asia/Kolkata", "demonstration": True, "licences": ["investment_adviser"], "execution": zero})
            nz = Firm(id=uuid.uuid4(), name="Tui", slug="tui", jurisdiction="NZ", regulator="FMA", base_currency="NZD", settings={"execution": zero})
            s.add_all([india, nz])
            await s.flush()
            today = firm_time.today(india)
            hh = Household(id=uuid.uuid4(), firm_id=india.id, name="The Rao Family", values={})
            other_hh = Household(id=uuid.uuid4(), firm_id=india.id, name="The Nair Family", values={})
            nz_hh = Household(id=uuid.uuid4(), firm_id=nz.id, name="The Tane Family", values={})
            s.add_all([hh, other_hh, nz_hh])
            await s.flush()
            mia = Person(id=uuid.uuid4(), firm_id=india.id, household_id=hh.id, full_name="Mia Rao", profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 3_000_000}})
            ravi = Person(id=uuid.uuid4(), firm_id=india.id, household_id=other_hh.id, full_name="Ravi Nair", profile={})
            s.add_all([mia, ravi])
            await s.flush()
            users = {}
            for key, role, f, person in (("ann", R.ADVISER, india, None), ("para", R.PARAPLANNER, india, None), ("cora", R.COMPLIANCE, india, None), ("ops", R.OPERATIONS, india, None),
                                         ("cli", R.CLIENT, india, mia), ("cli2", R.CLIENT, india, ravi), ("nann", R.ADVISER, nz, None)):
                users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x", role=role, is_active=True,
                                  person_id=person.id if person else None)
                s.add(users[key])
            await s.flush()

            def ex(key):
                u = users[key]
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            fund = Instrument(id=uuid.uuid4(), firm_id=india.id, symbol="FUNDX", name="An equity fund (demonstration)", asset_class="equity", market_type=MarketType.PUBLIC,
                              currency="INR", values_tags={"tax_class": "equity_fund"})
            other_fund = Instrument(id=uuid.uuid4(), firm_id=india.id, symbol="FUNDY", name="A second equity fund (demonstration)", asset_class="equity",
                                    market_type=MarketType.PUBLIC, currency="INR", values_tags={"tax_class": "equity_fund"})
            s.add_all([fund, other_fund])
            await s.flush()
            price = Price(firm_id=india.id, instrument_id=fund.id, as_of=today, close=100, currency="INR", source="yahoo", is_real=True)
            s.add(price)
            s.add(Price(firm_id=india.id, instrument_id=other_fund.id, as_of=today, close=50, currency="INR", source="synthetic", is_real=False))
            mandate = Mandate(id=uuid.uuid4(), firm_id=india.id, person_id=mia.id, name="Mia advisory", mandate_type="advisory", suitability={"capacity_for_loss": "high"},
                              constraints={"service_track": "investment_adviser"})
            s.add(mandate)
            await s.flush()
            account = Account(id=uuid.uuid4(), firm_id=india.id, mandate_id=mandate.id, name="Mia demat", currency="INR", custodian="CDSL", cash_balance=0)
            s.add(account)
            await s.flush()
            holding = Holding(id=uuid.uuid4(), firm_id=india.id, account_id=account.id, instrument_id=fund.id, quantity=1000, market_value=100_000, cost_basis=68_000)
            s.add(holding)
            await s.flush()
            long_days, short_days = 800, 200
            s.add_all([TaxLot(firm_id=india.id, holding_id=holding.id, quantity=600, cost_per_unit=60, acquired_on=today - timedelta(days=long_days)),
                       TaxLot(firm_id=india.id, holding_id=holding.id, quantity=400, cost_per_unit=80, acquired_on=today - timedelta(days=short_days))])
            held_other = Holding(id=uuid.uuid4(), firm_id=india.id, account_id=account.id, instrument_id=other_fund.id, quantity=100, market_value=5_000, cost_basis=4_000)
            s.add(held_other)
            await s.flush()
            s.add(TaxLot(firm_id=india.id, holding_id=held_other.id, quantity=100, cost_per_unit=40, acquired_on=today - timedelta(days=800)))
            await s.flush()
            terms = dict(household_id=hh.id, lender=LENDER, sanctioned_amount=30_000, advance_rate=50, interest_rate=10, rate_type="floating", sanctioned_on=today - timedelta(days=30),
                         document="Sanction letter, filed", drawn_amount=20_000, drawn_on=today - timedelta(days=3), margin_call_ltv=80)

            print("\n=== The tools and who holds them ===")
            for key in ("record_securities_loan", "close_securities_loan"):
                check(f"{key} stops for a Confirm", TOOLS[key].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
                check(f"{key} is held by adviser, paraplanner and operations", {r.value for r in TOOLS[key].roles_required}, {"adviser", "paraplanner", "operations"})
            for key in ("read_securities_loans", "compare_borrow_or_sell"):
                check(f"{key} changes nothing and no client holds it", (TOOLS[key].change_state, R.CLIENT in TOOLS[key].roles_required), (ToolChangeState.NO, False))
            check("a client holds the one read of their own loans, and it changes nothing and takes no id",
                  ("read_my_securities_loans" in CLIENT_TOOLS, TOOLS["read_my_securities_loans"].change_state, [i.name for i in TOOLS["read_my_securities_loans"].inputs]),
                  (True, ToolChangeState.NO, []))
            check("a client's tools still hold no state-changing tool", [k for k in CLIENT_TOOLS if TOOLS[k].change_state != ToolChangeState.NO], [])
            check("the advance rate is a required input of the record tool", next(i.required for i in TOOLS["record_securities_loan"].inputs if i.name == "advance_rate"), True)
            check("a balance-sheet debt kind exists for it", "loan_against_securities" in balance_sheet.LIABILITY_KINDS, True)
            check("the RBI margins stay unread in the anchor map",
                  any("margin" in u.topic.lower() for a in anchor_map.ANCHORS if a.key == "loans_against_securities" for u in a.unread), True)

            print("\n=== Refusals, before anything is written ===")
            n0 = (await s.execute(select(func.count()).select_from(SecuritiesLoan))).scalar_one()

            async def prep(role=R.ADVISER, firm=india, **kw):
                return await sl.prepare_loan(s, firm, role, **{**terms, **kw})

            await refused("no advance rate is refused: none is assumed", prep(advance_rate=None), "advance rate")
            await refused("an advance rate over 100 is refused", prep(advance_rate=120), "not above")
            await refused("no sanction day is refused", prep(sanctioned_on=None), "sanctioned")
            await refused("a sanction dated ahead is refused", prep(sanctioned_on=today + timedelta(days=2)), "ahead")
            await refused("no document is refused", prep(document=""), "filed")
            await refused("no lender is refused", prep(lender=""), "lender")
            await refused("a call level below the advance rate is refused", prep(margin_call_ltv=40), "below the advance rate")
            await refused("more drawn than sanctioned is refused", prep(drawn_amount=31_000), "sanctioned")
            await refused("a drawn figure with no day is refused", prep(drawn_on=None), "day")
            await refused("a rate over the ceiling is refused", prep(interest_rate=90), "not above")
            await refused("a rate that neither fixed nor floating is refused", prep(rate_type="variable"), "fixed or floating")
            await refused("'the platform earns' with no document is refused", prep(platform_earns="yes", earning_note="A share of the interest"), "filed")
            await refused("'the platform earns' with no account of what is refused", prep(platform_earns="yes", earning_document="Distribution agreement, filed"), "what the platform earns")
            await refused("an earning document with no yes or no is refused", prep(earning_document="Distribution agreement, filed"), "yes or no")
            await refused("compliance does not record one", prep(role=R.COMPLIANCE), "records a loan")
            await refused("a client does not record one", prep(role=R.CLIENT), "records a loan")
            await refused("a firm outside India is refused", prep(firm=nz, household_id=nz_hh.id), "Indian firm")
            await refused("a borrower from another household is refused", prep(person_id=ravi.id), "not in this household")
            check("a refusal writes nothing", (await s.execute(select(func.count()).select_from(SecuritiesLoan))).scalar_one(), n0)

            print("\n=== A loan with no pledge on file: the collateral is not assessed, and nothing stands in for it ===")
            await sl.record_loan(s, india, R.ADVISER, by="ann@t.test", **{**terms, "platform_earns": "yes", "earning_note": "A share of the interest", "earning_document": "Distribution agreement, filed"})
            v = (await sl.overview(s, india, household_id=hh.id))["loans"][0]
            check("no pledge to this lender: no collateral value, no headroom, and it says why",
                  (v["collateral_value"], v["headroom"], v["fall_to_call_pct"], any("no pledge" in m for m in v["not_assessed"])), (None, None, None, True))
            loan_id = v["id"]

            print("\n=== Headroom and the fall to a call, from the recorded terms and a real price ===")
            await pledges.record(s, india, R.ADVISER, by="ann@t.test", account_id=account.id, instrument="FUNDX", lender=LENDER.upper() + " ", units=500, marked_on=today - timedelta(days=30),
                                 document="Lender's lien confirmation, filed")
            v = (await sl.overview(s, india, household_id=hh.id))["loans"][0]
            check("the lender's name matches the pledge's however it is cased or spaced: 500 units, Rs 50,000", (v["collateral"]["lines"][0]["units"], v["collateral_value"]), (500.0, 50_000.0))
            check("drawing power is 50% of the value, the limit the lower of that and the sanction", (v["drawing_power"], v["limit"]), (25_000.0, 25_000.0))
            check("headroom is the limit less what is drawn: Rs 5,000, no shortfall", (v["headroom"], v["shortfall"]), (5_000.0, 0.0))
            near("loan-to-value now is 40%", v["ltv_now"], 40.0)
            check("a call at 80% comes when the units are worth Rs 25,000: a fall of 50%", (v["call_at_value"], v["fall_to_call_pct"], v["at_call"]), (25_000.0, 50.0, False))
            near("the units fall 20% before the drawing power equals what is drawn", v["fall_to_drawing_power_pct"], 20.0)
            check("nothing is not assessed", v["not_assessed"], [])
            check("the platform earns on it, as a document states, and says what", (v["platform"]["earns"], v["platform"]["what"], v["platform"]["recorded"]), ("yes", "A share of the interest", True))
            check("the units stay in the book: the pledge changes what may be sold and nothing else", float(holding.quantity), 1000.0)

            print("\n=== Net worth counts the debt once ===")
            sheet = await balance_sheet.for_household(s, hh.id, firm_id=india.id)
            check("what is drawn is a liability of Rs 20,000, once, and the basis is assets and debts", (sheet["liabilities"]["total"], sheet["basis"]), (20_000.0, "assets_and_liabilities"))
            check("the debt line is the loan's kind", [i["kind"] for i in sheet["items"] if i["side"] == "liability"], ["loan_against_securities"])

            print("\n=== A fresh statement, a call level not recorded, and a price that is not real ===")
            await sl.record_loan(s, india, R.ADVISER, by="ann@t.test", **{**terms, "replaces_id": loan_id, "drawn_amount": 22_000, "drawn_on": today - timedelta(days=1)})
            v = (await sl.overview(s, india, household_id=hh.id))["loans"][0]
            check("a fresh statement replaces: one loan stands, both rows stay", (len((await sl.overview(s, india, household_id=hh.id))["loans"]),
                  (await s.execute(select(func.count()).select_from(SecuritiesLoan).where(SecuritiesLoan.household_id == hh.id))).scalar_one()), (1, 2))
            check("the headroom follows the new figure: Rs 3,000", v["headroom"], 3_000.0)
            check("what the statement does not restate carries over: the platform's earnings record and the call level",
                  (v["platform"]["earns"], v["margin_call_ltv"]), ("yes", 80.0))
            sheet = await balance_sheet.for_household(s, hh.id, firm_id=india.id)
            check("net worth still counts the debt once, at the new figure", [i["amount"] for i in sheet["items"] if i["kind"] == "loan_against_securities"], [22_000.0])
            check("the earlier debt line is ended, not edited", (await s.execute(select(func.count()).select_from(BalanceItem).where(
                BalanceItem.household_id == hh.id, BalanceItem.kind == "loan_against_securities", BalanceItem.status == "ended"))).scalar_one(), 1)
            loan_id = v["id"]
            await pledges.record(s, india, R.ADVISER, by="ann@t.test", account_id=account.id, instrument="FUNDX", lender="No Call Lender", units=100, marked_on=today - timedelta(days=10),
                                 document="Lender's lien confirmation, filed")
            nocall = await sl.record_loan(s, india, R.ADVISER, by="ann@t.test", household_id=hh.id, lender="No Call Lender", sanctioned_amount=8_000, advance_rate=50, interest_rate=9,
                                          sanctioned_on=today - timedelta(days=10), document="Sanction letter, filed", drawn_amount=1_000, drawn_on=today)
            nc = next(x for x in nocall["loans"] if x["lender"] == "No Call Lender")
            check("with no call level recorded the distance to a call is not assessed, and says so",
                  (nc["fall_to_call_pct"], nc["call_at_value"], any("call level" in m for m in nc["not_assessed"]), nc["headroom"]), (None, None, True, 4_000.0))
            check("and the platform's earnings are not recorded, which is not no", (nc["platform"]["recorded"], nc["platform"]["earns"]), (False, None))
            await sl.close_loan(s, india, R.ADVISER, by="ann@t.test", loan_id=nc["id"], reason="Repaid in full", document="Lender's closure letter, filed")
            price.is_real, price.source = False, "synthetic"
            await s.flush()
            v = (await sl.overview(s, india, household_id=hh.id))["loans"][0]
            check("a synthetic price: the collateral, headroom and ltv are not assessed", (v["collateral_value"], v["headroom"], v["ltv_now"], any("real price" in m for m in v["not_assessed"])),
                  (None, None, None, True))
            price.is_real, price.source = True, "yahoo"
            await s.flush()
            at_call = await sl.record_loan(s, india, R.ADVISER, by="ann@t.test", **{**terms, "replaces_id": loan_id, "margin_call_ltv": 80, "drawn_amount": 30_000, "drawn_on": today})
            v = next(x for x in at_call["loans"] if x["lender"] == LENDER)
            check("drawn over the drawing power is a shortfall of Rs 5,000, with no headroom", (v["headroom"], v["shortfall"]), (0.0, 5_000.0))
            check("at Rs 30,000 drawn and a call at 80% the units would have to be worth Rs 37,500: they are, with a fall of 25%", (v["call_at_value"], v["fall_to_call_pct"], v["at_call"]), (37_500.0, 25.0, False))
            await sl.record_loan(s, india, R.ADVISER, by="ann@t.test", **{**terms, "replaces_id": v["id"], "advance_rate": 50, "margin_call_ltv": 50, "drawn_amount": 26_000, "drawn_on": today})
            v = next(x for x in (await sl.overview(s, india, household_id=hh.id))["loans"] if x["lender"] == LENDER)
            check("past the call level the loan says so and the fall is nil", (v["at_call"], v["fall_to_call_pct"]), (True, 0.0))
            loan_id = v["id"]
            await refused("a second loan from the same lender sanctioned the same day is refused as a duplicate", prep(), "already on file")
            await refused("replacing a loan that was replaced is refused", prep(replaces_id=uuid.uuid4()), "not on file")

            print("\n=== Borrow or sell, on the 12-month clock ===")
            await sl.record_loan(s, india, R.ADVISER, by="ann@t.test", **{**terms, "replaces_id": loan_id, "margin_call_ltv": 80, "drawn_amount": 20_000, "drawn_on": today})
            loan_id = next(x for x in (await sl.overview(s, india, household_id=hh.id))["loans"] if x["lender"] == LENDER)["id"]
            c = await sl.compare(s, india, R.ADVISER, loan_id=loan_id, account_id=account.id, instrument="FUNDX", amount=30_000)
            check("Rs 30,000 is 300 units, all out of the long-term lot: nothing to wait for", (c["units_to_sell"], c["clock"]["short_term_units"], c["wait"]), (300.0, 0.0, None))
            near("their gain is 300 x (100 - 60) = Rs 12,000 long-term, inside the exemption: no tax", c["sell_now"]["gains"][tax_india.LT_EQUITY], 12_000.0)
            check("so the tax estimate is nil", c["sell_now"]["tax"]["amount"], 0.0)
            c = await sl.compare(s, india, R.ADVISER, loan_id=loan_id, account_id=account.id, instrument="FUNDX", amount=70_000)
            turns = tax_india.long_term_from("equity_fund", today - timedelta(days=short_days))
            check("Rs 70,000 is 700 units: 600 long-term and 100 still short-term", (c["units_to_sell"], c["clock"]["short_term_units"]), (700.0, 100.0))
            check("they are all long-term from the day the 12-month clock runs out", (c["clock"]["all_long_term_on"], c["clock"]["wait_days"]), (turns.isoformat(), (turns - today).days))
            near("the short-term gain is 100 x (100 - 80) = Rs 2,000", c["sell_now"]["gains"][tax_india.ST_EQUITY], 2_000.0)
            near("sold today it is taxed at the short-term rate and cess", c["sell_now"]["tax"]["amount"], round(2_000 * tax_india.RATE_ST_EQUITY * (1 + tax_india.CESS), 2))
            check("sold on that day the same units are long-term and inside the exemption", (c["wait"]["gains"][tax_india.ST_EQUITY], c["wait"]["tax"]["amount"]), (0.0, 0.0))
            near("the interest to wait is the amount at the loan's recorded rate for those days", c["wait"]["interest_to_wait"], round(70_000 * 0.10 * (turns - today).days / 365, 2))
            check("the tax saved and the net of interest sit side by side, nothing recommended",
                  (c["wait"]["tax_saved"], round(c["wait"]["net_of_interest"], 2), "advised" in c["note"].lower() and "not advised" not in c["note"].lower()),
                  (round(2_000 * tax_india.RATE_ST_EQUITY * (1 + tax_india.CESS), 2), round(c["wait"]["tax_saved"] - c["wait"]["interest_to_wait"], 2), False))
            check("it says the pledged units must be released by the lender, and what is not modelled", (bool(c["pledged_note"]), len(c["not_modelled"]) > 0), (True, True))
            check("the borrowing side names the headroom and whether it covers the amount", (c["borrow"]["headroom"], c["borrow"]["covers"]), (5_000.0, False))
            big = await sl.compare(s, india, R.ADVISER, loan_id=loan_id, account_id=account.id, instrument="FUNDX", amount=500_000)
            check("an amount beyond what is held is not worked out", (big.get("sell_now"), bool(big["not_assessed"])), (None, True))
            nop = await sl.compare(s, india, R.ADVISER, loan_id=loan_id, account_id=account.id, instrument="FUNDY", amount=1_000)
            check("a holding with no real price is not assessed", (nop["price"], nop.get("sell_now"), bool(nop["not_assessed"])), (None, None, True))
            await refused("a client does not run the comparison", sl.compare(s, india, R.CLIENT, loan_id=loan_id, account_id=account.id, instrument="FUNDX", amount=1_000), "adviser")
            await refused("a loan that is not on file is refused", sl.compare(s, india, R.ADVISER, loan_id=uuid.uuid4(), account_id=account.id, instrument="FUNDX", amount=1_000), "not on file")
            viaxc = await ex("ann").execute("compare_borrow_or_sell", {"loan_id": loan_id, "account_id": str(account.id), "instrument": "FUNDX", "amount": 70_000})
            check("the tool returns the same comparison and says it is not advice", ("not advised on" in viaxc["message"], viaxc["wait"]["interest_to_wait"] == c["wait"]["interest_to_wait"]), (True, True))

            print("\n=== The Confirm cards ===")
            n1 = (await s.execute(select(func.count()).select_from(SecuritiesLoan))).scalar_one()
            card = await ex("ann").preview_change("record_securities_loan", {**{k: str(v) if isinstance(v, uuid.UUID) else (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in terms.items()},
                                                                              "lender": "Second Lender (invented)", "platform_earns": "no", "earning_document": "Lender's fee letter, filed"})
            rows = {r["label"]: r["value"] for r in card["rows"]}
            check("the card shows the lender's own terms and whether the platform earns", (rows["Lender"], rows["Advance rate (the lender's)"], rows["Platform earns on it"]), ("Second Lender (invented)", "50%", "No"))
            check("the card names its effect and writes nothing", ("net worth" in rows["Effect"], (await s.execute(select(func.count()).select_from(SecuritiesLoan))).scalar_one()), (True, n1))
            await refused("a card for a loan with no advance rate is refused before it is shown", ex("ann").preview_change("record_securities_loan", {"household_id": str(hh.id), "lender": "X Bank",
                          "sanctioned_amount": 1000, "interest_rate": 9, "sanctioned_on": today.isoformat(), "document": "Letter, filed"}), "advance rate")
            await refused("compliance's card is refused: not its to record", ex("cora").preview_change("record_securities_loan", {k: (str(v) if isinstance(v, uuid.UUID) else (v.isoformat() if hasattr(v, "isoformat") else v)) for k, v in terms.items()}), "records a loan")
            confirm = await ex("para").execute("record_securities_loan", {**{k: str(v) if isinstance(v, uuid.UUID) else (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in terms.items()},
                                                                         "lender": "Second Lender (invented)", "platform_earns": "no", "earning_document": "Lender's fee letter, filed"})
            second = next(x for x in confirm["loans"] if x["lender"] == "Second Lender (invented)")
            check("confirming records it: the platform does not earn, with no pledge to value yet", (second["platform"]["earns"], second["collateral_value"]), ("no", None))
            await refused("a client's role cannot run the record tool", ex("cli").execute("record_securities_loan", {**{k: str(v) if isinstance(v, uuid.UUID) else (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in terms.items()}}), None)
            events = (await s.execute(select(LedgerEntry.event_type).where(LedgerEntry.firm_id == india.id))).scalars().all()
            check("each record is on the ledger", events.count("securities_loan_recorded") >= 5, True)

            print("\n=== The client reads their own loans, and the platform's earnings with them ===")
            mine = await ex("cli").execute("read_my_securities_loans", {})
            first = next(x for x in mine["loans"] if x["lender"] == LENDER)
            check("the client sees the terms, the value of the units, the headroom and the fall to a call",
                  (first["sanctioned_amount"], first["advance_rate"], first["collateral_value"], first["headroom"], first["fall_to_call_pct"]), (30_000.0, 50.0, 50_000.0, 5_000.0, 50.0))
            check("and whether the platform earns on each loan", {x["lender"]: x["platform"]["earns"] for x in mine["loans"]}, {LENDER: "yes", "Second Lender (invented)": "no"})
            check("each is said in words", sorted(x["platform"]["label"] for x in mine["loans"]), ["The platform does not earn on this loan", "The platform earns on this loan"])
            check("not who recorded it, not its documents", [k for k in first if k in ("recorded_by", "document", "earning_document", "id_of_recorder")], [])
            check("their own household only: the other family's loan is not there", {x["lender"] for x in mine["loans"]}, {LENDER, "Second Lender (invented)"})
            await sl.record_loan(s, india, R.ADVISER, by="ann@t.test", household_id=other_hh.id, lender="Nair's Lender", sanctioned_amount=5_000, advance_rate=40, interest_rate=11,
                                 sanctioned_on=today, document="Sanction letter, filed")
            theirs = await ex("cli2").execute("read_my_securities_loans", {})
            check("a second client reads their own and not Mia's", [x["lender"] for x in theirs["loans"]], ["Nair's Lender"])
            check("the platform's silence is 'not recorded' in words, which is not no", [x["platform"]["label"] for x in theirs["loans"]], ["Not recorded whether the platform earns on this loan"])
            check("the same read for Mia still shows only hers", len((await ex("cli").execute("read_my_securities_loans", {}))["loans"]), 2)
            check("a client's net worth carries the debt too", sorted(i["name"] for i in (await ex("cli").execute("read_my_net_worth", {}))["items"] if i["kind"] == "loan_against_securities"),
                  [sl.debt_label(LENDER), sl.debt_label("Second Lender (invented)")])
            await refused("a staff role cannot use a client's read", ex("ann").execute("read_my_securities_loans", {}), None)
            check("the canvas route reads the same for a client", canvas.canvas_securities_loans.__name__, "canvas_securities_loans")
            check("the staff routes are the same module's: read, record and close", sorted(r.path for r in licences_api.router.routes if "securities-loans" in getattr(r, "path", "")),
                  ["/api/licences/securities-loans", "/api/licences/securities-loans", "/api/licences/securities-loans/close"])
            staff = await ex("ann").execute("read_securities_loans", {"household_id": str(hh.id)})
            check("staff read the loans with who recorded them and the documents", all("document" in x and "recorded_by" in x for x in staff["loans"]), True)
            non = await sl.for_household_client(s, nz, nz_hh.id)
            check("a firm outside India has none, and says it does not apply", (non["applies"], non["loans"]), (False, []))

            print("\n=== Closing a loan ===")
            await refused("closing needs a reason", sl.prepare_close(s, india, R.ADVISER, loan_id=second["id"], reason="", document="Lender's closure letter, filed"), "why")
            await refused("closing needs the lender's paper", sl.prepare_close(s, india, R.ADVISER, loan_id=second["id"], reason="Repaid in full", document=""), "filed")
            await refused("compliance does not close one", sl.prepare_close(s, india, R.COMPLIANCE, loan_id=second["id"], reason="Repaid in full", document="Lender's closure letter, filed"), "records a loan")
            card = await ex("ann").preview_change("close_securities_loan", {"loan_id": second["id"], "reason": "Repaid in full", "document": "Lender's closure letter, filed"})
            check("its card names the lender and that the pledge is released separately", (next(r["value"] for r in card["rows"] if r["label"] == "Lender"), "released separately" in next(r["value"] for r in card["rows"] if r["label"] == "Effect")),
                  ("Second Lender (invented)", True))
            await ex("ops").execute("close_securities_loan", {"loan_id": second["id"], "reason": "Repaid in full", "document": "Lender's closure letter, filed"})
            after = await sl.overview(s, india, household_id=hh.id)
            check("the closed loan no longer stands, and its closure is on file", ([x["lender"] for x in after["loans"]], [x["lender"] for x in after["closed"]]), ([LENDER], ["No Call Lender", "Second Lender (invented)"]))
            await refused("a closed loan cannot be closed again", sl.prepare_close(s, india, R.ADVISER, loan_id=second["id"], reason="Again", document="Lender's closure letter, filed"), "not on file")
            await sl.close_loan(s, india, R.ADVISER, by="ann@t.test", loan_id=loan_id, reason="Repaid in full", document="Lender's closure letter, filed")
            sheet = await balance_sheet.for_household(s, hh.id, firm_id=india.id)
            check("closing ends its debt line: nothing is owed on file", [i for i in sheet["items"] if i["kind"] == "loan_against_securities"], [])
            check("the pledge stays until the lender's release letter: units still under lien",
                  await pledges.pledged_units(s, india.id, account.id, fund.id), 600.0)
            check("every loan row stays: added and never edited", (await s.execute(select(func.count()).select_from(SecuritiesLoan).where(SecuritiesLoan.household_id == hh.id))).scalar_one() >= 8, True)

            print("\n=== The screens ===")
            renderer = (ROOT / "frontend" / "app" / "workspace" / "components" / "artifacts" / "ArtifactRenderer.tsx").read_text(encoding="utf-8")
            panes = (ROOT / "frontend" / "lib" / "paneViews.ts").read_text(encoding="utf-8")
            for key in ("read_securities_loans", "compare_borrow_or_sell", "record_securities_loan", "close_securities_loan", "read_my_securities_loans"):
                check(f"{key} draws a card and opens a page", (f'case "{key}":' in renderer, f'case "{key}":' in panes), (True, True))
            canvas_view = (ROOT / "frontend" / "components" / "views" / "CanvasView.tsx").read_text(encoding="utf-8")
            check("the client's Canvas shows their loans", "canvas-securities-loans" in canvas_view, True)
            licences_view = (ROOT / "frontend" / "components" / "views" / "LicencesView.tsx").read_text(encoding="utf-8")
            check("the staff page shows the loans", "securities-loans" in licences_view, True)
            payload_src = (ROOT / "backend" / "app" / "aurea_core" / "licences.py").read_text(encoding="utf-8")
            check("the licences payload carries the loans", '"securities_loans"' in payload_src, True)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
