"""Prove exchange, settlement and fund holidays are recorded from the circular and respected (B-468, India L200-4).

  - none recorded: business days are weekdays, and every reading says so; a market other than India's is as it was
  - operations or compliance records a calendar's list for a year from a named, dated circular, on a Confirm card that writes nothing
    and names what moves; a bad line, a wrong year or a missing circular refuses the whole list; added and never edited, a later
    circular replaces or changes it with a reason, and a list with every day taken off is no list
  - a recorded holiday moves a share's settlement day (exchange and settlement lists) and not on the fund list; a fund holiday moves a
    fund order's settlement day, the NAV day (the rule, a record, "if sent now" and its card), SIP and STP run days into the next month
    where they must, with no month read as never tried; an exchange holiday moves a SEBI working-day due day and no filed record
  - another firm is unaffected; no client holds a tool; no holiday is seeded

Every holiday here is invented for the check and is no exchange's. Builds small firms on a throwaway SQLite database on a fixed
firm calendar, with no network.

    python -m tests.verify_market_holidays
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import (blotter, compliance_calendar, error_register, firm_time, market_holidays as mh, markets, mf_orders,
                            nav_day, sip as sip_core, sip_failures, stp, stp_holds, txn_register)
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.compliance_calendar import ComplianceFiling
from app.models.enums import MarketType, UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.market_holiday import MarketHoliday
from app.models.portfolio import Holding, Instrument, Price, TaxLot, Transaction
from app.models.sip import Sip
from app.models.stp import Stp
from app.models.tenant import Firm
from app.models.trading import Order

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
R, D = UserRole, date
PASS, FAIL = [], []
NOW = {"day": D(2027, 6, 14)}          # a Monday
_real_today = firm_time.today
firm_time.today = lambda firm, now=None: _real_today(firm, now) if now is not None else NOW["day"]


def stamp(day: date, hour: int = 6) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)


for module in (blotter, mh, nav_day, sip_core):
    module.utcnow = lambda: stamp(NOW["day"])


def ist(day: date, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=timezone.utc) - timedelta(hours=5, minutes=30)


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def says(label: str, said, *contains: str) -> None:
    ok = all(c.lower() in str(said or "").lower() for c in contains)
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: {str(said)[:260]}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, mh.HolidayError) as e:
        says(label, e, contains)
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def pure_checks() -> None:
    print("\n=== None recorded means weekdays, said ===")
    bare = mh.build({})
    check("a Friday's next business day is Monday", bare.fund.next_open(D(2027, 6, 18), inclusive=False), D(2027, 6, 21))
    says("it says no list is recorded", bare.fund.said(D(2027, 6, 16)), "weekdays only", "no fund holiday list is recorded for 2027")
    says("both share lists are named", bare.settlement.said(D(2027, 6, 16)), "no exchange holiday or settlement holiday list", "2027")
    check("and the chip", bare.fund.chip(D(2027, 6, 16)), "no holiday list recorded: weekdays")
    check("outside India holidays stay not modelled", mh.WEEKDAYS.said(D(2027, 6, 16)), "weekdays only, holidays not modelled")
    part = mh.build({("exchange", 2027): [{"day": "2027-12-31", "name": "Test day", "circular": "c"}]})
    says("a part-recorded reading names what is missing", part.settlement.said(D(2027, 12, 30), D(2028, 1, 3)),
         "less the recorded exchange holidays", "no exchange holiday list is recorded for 2028",
         "no settlement holiday list is recorded for 2027 and 2028")
    check("a year with no list is weekdays", part.exchange.add_open(D(2027, 12, 30), 1), D(2028, 1, 3))
    emptied = mh.build({("fund", 2027): []})
    check("a list with every day taken off is no list", (emptied.fund.complete(D(2027, 6, 1)), emptied.fund.chip(D(2027, 6, 1))),
          (False, "no holiday list recorded: weekdays"))
    check("a trade settles T+1 over the days a calendar is handed",
          blotter.settlement_date(D(2027, 12, 30), markets.for_firm(Firm(jurisdiction="IN")), part.settlement), D(2028, 1, 3))


async def main() -> int:
    pure_checks()
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            def firm_of(name: str, jurisdiction: str = "IN", currency: str = "INR") -> Firm:
                return Firm(id=uuid.uuid4(), name=name, slug=name.lower(), jurisdiction=jurisdiction, base_currency=currency,
                            regulator="SEBI" if jurisdiction == "IN" else "FMA", created_at=stamp(D(2027, 1, 4)),
                            settings={"timezone": "Asia/Kolkata", "demonstration": True, "execution": {"fee_bps": 0, "fee_minimum": 0},
                                      "licences": ["investment_adviser", "pms_discretionary"]})

            india, other, nz = firm_of("Ganga"), firm_of("Other"), firm_of("Tui", "NZ", "NZD")
            s.add_all([india, other, nz])
            await s.flush()
            users = {}
            for key, role, f in (("ops", R.OPERATIONS, india), ("cora", R.COMPLIANCE, india), ("ann", R.ADVISER, india),
                                 ("adm", R.ADMIN, india), ("cli", R.CLIENT, india), ("oops", R.OPERATIONS, other),
                                 ("nops", R.OPERATIONS, nz)):
                users[key] = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t.test", full_name=key.title(), hashed_password="x",
                                  role=role, is_active=True)
                s.add(users[key])
            await s.flush()

            def ex(key) -> ToolExecutors:
                u = users[key]
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def card(key, inputs) -> dict:
                return {r["label"]: r["value"] for r in (await ex(key).preview_change("record_market_holidays", inputs))["rows"]}

            async def count(model, *where) -> int:
                return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()

            async def book(f: Firm) -> dict:
                fund_tags = {"tax_class": "specified_fund", "amfi_code": "100001", "fund_plan": "direct", "amc": "Kaveri Mutual Fund",
                             "amfi_category": "Open Ended Schemes(Debt Scheme - Liquid Fund)"}
                liq = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol="LIQ", name="Liquid Fund", asset_class="fixed_income",
                                 market_type=MarketType.PUBLIC, currency=f.base_currency, values_tags=fund_tags)
                eq = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol="EQ", name="Equity Fund", asset_class="equity",
                                market_type=MarketType.PUBLIC, currency=f.base_currency,
                                values_tags={**fund_tags, "tax_class": "equity_fund", "amfi_code": "100002", "amfi_category": None})
                share = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol="SHARE", name="A Share", asset_class="equity",
                                   market_type=MarketType.PUBLIC, currency=f.base_currency, values_tags={"tax_class": "listed_equity"})
                s.add_all([liq, eq, share])
                await s.flush()
                h = Household(id=uuid.uuid4(), firm_id=f.id, name="The Rao Family", values={})
                s.add(h)
                await s.flush()
                p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name="Rao",
                           profile={"tax": {"regime": "new", "marginal_rate": 0.30, "annual_income": 6_000_000}})
                s.add(p)
                await s.flush()
                m = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=p.id, name="Rao managed", mandate_type="advisory",
                            suitability={"capacity_for_loss": "high"}, constraints={"service_track": "pms_discretionary"})
                s.add(m)
                await s.flush()
                a = Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=m.id, name="Rao folio", currency=f.base_currency,
                            custodian="CAMS", cash_balance=10_000_000)
                s.add(a)
                await s.flush()
                holding = Holding(id=uuid.uuid4(), firm_id=f.id, account_id=a.id, instrument_id=liq.id, quantity=1000,
                                  market_value=1_000_000, cost_basis=900_000)
                s.add(holding)
                await s.flush()
                s.add(TaxLot(firm_id=f.id, holding_id=holding.id, quantity=1000, cost_per_unit=900, acquired_on=D(2026, 6, 1)))
                orders = {}
                for key, inst, day in (("share", share, D(2027, 6, 15)), ("fund", eq, D(2027, 6, 15))):
                    o = Order(firm_id=f.id, account_id=a.id, instrument_id=inst.id, mandate_id=m.id, side="buy", status="filled",
                              settlement_status="settled", quantity=10, filled_quantity=10, avg_fill_price=100,
                              reason="A purchase for the check", created_at=stamp(day))
                    s.add(o)
                    orders[key] = o
                await s.flush()
                return {"liq": liq, "eq": eq, "share": share, "mandate": m, "account": a, "orders": orders, "household": h}

            mine, theirs, kiwi = await book(india), await book(other), await book(nz)
            async def settles(f: Firm, b: dict, key: str) -> dict:
                got = await blotter.for_firm(s, f.id, days=400)
                return next(t for t in got["trades"] if t["id"] == str(b["orders"][key].id))

            NOW["day"] = D(2027, 6, 16)
            record_terms = dict(order_id=mine["orders"]["fund"].id, rail="bse_star_mf", rta="cams", cutoff_rule="standard",
                                order_on=D(2027, 6, 15), order_time="15:30", funds_realised_on=D(2027, 6, 15),
                                nav_date_reported=D(2027, 6, 16), document="Rail confirmation, filed")
            await mf_orders.record(s, india, R.OPERATIONS, by="ops", **record_terms)
            await mf_orders.record(s, other, R.OPERATIONS, by="ops", **{**record_terms, "order_id": theirs["orders"]["fund"].id})
            before_share, before_fund = await settles(india, mine, "share"), await settles(india, mine, "fund")
            check("before: a Tuesday trade settles Wednesday, share and fund",
                  (before_share["settles_on"], before_fund["settles_on"], before_share["holidays"]), ("2027-06-16", "2027-06-16", []))
            says("and says no list is recorded", before_share["settle_basis"], "weekdays only", "no exchange holiday or settlement holiday list")
            ov = await mf_orders.overview(s, india)
            check("before: the record matches the rule", (ov["orders"][0]["state"], ov["orders"][0]["expected_nav_date"]),
                  ("matches", "2027-06-16"))
            says("the NAV clock says weekdays", ov["if_sent_now"]["calendar"]["said"], "no fund holiday list is recorded for 2027")

            # -- SIP, STP and filing before any list --------------------------------------------------------------------
            NOW["day"] = D(2027, 5, 3)
            sips = {}
            for key, f, b in (("mine", india, mine), ("theirs", other, theirs)):
                sips[key] = await sip_core.record(s, f, b["account"].id, by="test", instrument="EQ", amount=5000, day_of_month=16,
                                                  starts_on=D(2027, 6, 1), ends_on=None, evidence_ref="Signed registration, filed")
            month_end = await sip_core.record(s, india, mine["account"].id, by="test", instrument="EQ", amount=1000, day_of_month=28,
                                              starts_on=D(2027, 5, 3), ends_on=None, evidence_ref="Signed registration, filed")
            transfer = await stp.record(s, india, mine["account"].id, by="test", source="LIQ", target="EQ", amount=5000, day_of_month=16,
                                        starts_on=D(2027, 6, 1), ends_on=None, evidence_ref="Signed STP form, filed")
            weekend_stp = await stp.record(s, india, mine["account"].id, by="test", source="LIQ", target="EQ", amount=1000,
                                           day_of_month=22, starts_on=D(2027, 5, 3), ends_on=D(2027, 5, 22),
                                           evidence_ref="Signed STP form, filed")

            async def price(f: Firm, inst: Instrument, on: date) -> None:
                if not (await s.execute(select(Price.id).where(Price.instrument_id == inst.id, Price.as_of == on))).first():
                    s.add(Price(firm_id=f.id, instrument_id=inst.id, as_of=on, close=1000 if inst.symbol == "LIQ" else 50,
                                currency="INR", source="amfi", is_real=True))
                    await s.flush()

            async def run(module, f: Firm, b: dict, on: date) -> dict:
                for inst in (b["liq"], b["eq"]):
                    await price(f, inst, on - timedelta(days=1))
                return await module.run_due(s, f, today=on)

            print("\n=== An STP waits for a business day, as a SIP does ===")
            check("22 May 2027 is a Saturday: no transfer", await run(stp, india, mine, D(2027, 5, 22)), {"transferred": 0, "missed": 0})
            check("it goes on Monday, past its end date, for the month it was due", await run(stp, india, mine, D(2027, 5, 24)),
                  {"transferred": 1, "missed": 0})
            check("with the day it was due", [(h["month"], h["on"], h["due_on"]) for h in weekend_stp.history], [("2027-05", "2027-05-24", "2027-05-22")])

            print("\n=== Who may record, and what is refused ===")
            exchange = {"calendar": "exchange", "year": 2027, "days": "2027-06-16, Test exchange day\n2027-07-07 Another test day\n2027-08-14, A Saturday",
                        "document": "Test exchange circular 12 of 2027, operations drive", "circular_on": "2027-05-01"}
            NOW["day"] = D(2027, 6, 14)
            check("operations and compliance record; the adviser reads", [r for r in ("ops", "cora", "ann", "adm", "cli")
                  if "record_market_holidays" in tools_for_role(users[r].role)], ["ops", "cora"])
            check("no client holds either tool", [k for k in ("read_market_holidays", "record_market_holidays")
                  if k in CLIENT_TOOLS or k in tools_for_role(R.CLIENT)], [])
            check("the write stops for a Confirm", (TOOLS["record_market_holidays"].change_state, TOOLS["read_market_holidays"].change_state),
                  (ToolChangeState.PAUSE_FOR_CONFIRMATION, ToolChangeState.NO))
            await refused("an adviser is refused at the module", mh.record(s, india, R.ADVISER, by="x", **exchange), "operations or compliance")
            await refused("and at the card", card("ann", exchange), "operations or compliance")
            await refused("a firm outside India", ex("nops").record_market_holidays(exchange), "indian firm")
            for label, change, why in (
                    ("a calendar off the list", {"calendar": "bank"}, "which calendar"),
                    ("a line that is no date", {"days": "2027-06-16, Test\nDiwali"}, "nothing was read"),
                    ("a date that does not exist", {"days": "2027-02-30, Test"}, "nothing was read"),
                    ("a day of another year", {"days": "2028-01-26, Test"}, "covers one year"),
                    ("a day twice", {"days": "2027-06-16, A\n2027-06-16, B"}, "twice"),
                    ("no days", {"days": ""}, "days of the list"),
                    ("no circular", {"document": ""}, "circular"),
                    ("no circular date", {"circular_on": ""}, "circular's date"),
                    ("a circular dated ahead", {"circular_on": "2027-07-01"}, "dated ahead"),
                    ("a year far ahead", {"year": 2035}, "between"),
                    ("a change with nothing on file", {"change": True}, "nothing to change"),
                    ("days taken off a whole list", {"withdraw": "2027-06-16"}, "as a change")):
                await refused(label, ex("ops").preview_change("record_market_holidays", {**exchange, **change}), why)
            check("nothing was written by any refusal", await count(MarketHoliday), 0)

            print("\n=== The Confirm card names the days and what moves, and writes nothing ===")
            ledger_before = await count(LedgerEntry)
            shown = await card("ops", exchange)
            says("the calendar, the year and the days", f"{shown['Calendar']} {shown['Year']} {shown['Days']}", "Exchange trading holidays",
                 "2027", "Test exchange day", "Another test day")
            says("the circular and its date", f"{shown['Circular']} {shown['Circular dated']}", "circular 12", "May 2027")
            says("a weekend day moves nothing", shown.get("On a weekend"), "1 of the days")
            says("what moves: the share's settlement and the filing due day", shown.get("Moves"), "Settlement day", "buy SHARE", "17 June",
                 "Filing due", "2027-06", "12 July")
            check("no fund order moves on the exchange list", "buy EQ" in shown.get("Moves", ""), False)
            check("the card writes nothing", (await count(MarketHoliday), await count(LedgerEntry)), (0, ledger_before))

            print("\n=== An exchange holiday moves a share's settlement and a working-day due day ===")
            filing_before = {(i["obligation"], i["period"]): i for i in (await compliance_calendar.overview(s, india))["items"]}
            check("before: June's monthly report is due on the 7th working day", filing_before[("pms_monthly_report", "2027-05")]["due_on"], "2027-06-09")
            made = await ex("ops").record_market_holidays(exchange)
            says("the answer says what happened", made["message"], "3 day(s)", "read differently", "No order, filing or instalment record was rewritten")
            share, fund = await settles(india, mine, "share"), await settles(india, mine, "fund")
            check("the share settles a day later, the fund order does not", (share["settles_on"], fund["settles_on"]), ("2027-06-17", "2027-06-16"))
            check("with the holiday passed over", share["holidays"], [{"day": "2027-06-16", "name": "Test exchange day"}])
            says("and the settlement list still missing is said", share["settle_basis"], "recorded exchange holidays", "no settlement holiday list")
            check("another Indian firm is unaffected", (await settles(other, theirs, "share"))["settles_on"], "2027-06-16")
            check("and a New Zealand firm", ((await settles(nz, kiwi, "share"))["settles_on"], (await settles(nz, kiwi, "share"))["settle_basis"]),
                  ("2027-06-17", "weekdays only, holidays not modelled"))
            NOW["day"] = D(2027, 6, 16)
            check("on the holiday the share is not yet settled", (await settles(india, mine, "share"))["settlement"], "unsettled")
            chips = await txn_register._order_chips(s, india, {mine["orders"]["share"].id}, {}, R.OPERATIONS)
            check("the transaction register reads the same", chips[mine["orders"]["share"].id]["settlement"], "unsettled")
            NOW["day"] = D(2027, 7, 1)
            june = next(i for i in (await compliance_calendar.overview(s, india))["items"]
                        if (i["obligation"], i["period"]) == ("pms_monthly_report", "2027-06"))
            check("June's report is due a day later", june["due_on"], "2027-07-12")
            says("the basis says what working days rest on", june["due_basis"], "recorded exchange holidays", "assumed")
            filed = await compliance_calendar.prepare_filing(s, india, obligation="pms_monthly_report", period="2027-06", filed_on=None,
                                                             reference="Portal acknowledgement 1")
            check("the filing card reads the same day", filed["due_on"], D(2027, 7, 12))
            theirs_due = next(i for i in (await compliance_calendar.overview(s, other))["items"]
                              if (i["obligation"], i["period"]) == ("pms_monthly_report", "2027-06"))
            check("the other firm's stays", theirs_due["due_on"], "2027-07-09")
            says("and says no list is recorded", theirs_due["due_basis"], "no exchange holiday list is recorded")
            NOW["day"] = D(2027, 6, 14)

            print("\n=== A settlement holiday moves the share again ===")
            await ex("cora").record_market_holidays({"calendar": "clearing", "year": 2027, "days": "2027-06-17, Test bank day",
                                                     "document": "Test clearing circular 3 of 2027", "circular_on": "2027-05-02"})
            share = await settles(india, mine, "share")
            check("settles after both", (share["settles_on"], [h["name"] for h in share["holidays"]]),
                  ("2027-06-18", ["Test exchange day", "Test bank day"]))
            says("both lists are named", share["settle_basis"], "exchange holidays and settlement holidays")
            check("the fund order still does not move", (await settles(india, mine, "fund"))["settles_on"], "2027-06-16")

            print("\n=== A fund holiday moves the NAV day ===")
            sent = [{"symbol": "EQ", "side": "sell"}]
            rows = dict(await nav_day.card_rows(s, india, sent, at=ist(D(2027, 6, 15), "15:10")))
            says("before: after Tuesday's cut-off, Wednesday", rows[nav_day.LABEL], "16 June")
            says("the card says no fund list is recorded", rows["Worked at"], "no fund holiday list is recorded for 2027")
            fund_list = {"calendar": "fund", "year": 2027, "days": "2027-06-16, Test fund day\n2027-05-28, Month end day\n2027-05-31, Month end day two",
                         "document": "Test fund house circular 7 of 2027", "circular_on": "2027-04-30"}
            shown = await card("ops", fund_list)
            says("the card names the NAV day, the fund settlement and the SIP and STP that move", shown.get("Moves"),
                 "NAV day by the rule", "17 June", "buy EQ", "SIP runs", "STP runs")
            await ex("ops").record_market_holidays(fund_list)
            rows = dict(await nav_day.card_rows(s, india, sent, at=ist(D(2027, 6, 15), "15:10")))
            says("after: Thursday, naming the holiday passed over", rows[nav_day.LABEL], "17 June", "passing over", "Test fund day")
            says("the card says what it rests on", rows["Worked at"], "recorded fund holidays")
            rows = dict(await nav_day.card_rows(s, india, sent, at=ist(D(2027, 6, 16), "10:00")))
            says("sent on the holiday, in cut-off hours: not a business day", rows[nav_day.LABEL], "17 June", "not a business day")
            clock = await nav_day.clock(s, india, at=ist(D(2027, 6, 15), "15:10"))
            check("if sent now moves too", {r["nav_day"] for r in clock["rows"] if r["rule"] == "standard"}, {"2027-06-17"})
            check("the fund order's settlement day moves", (await settles(india, mine, "fund"))["settles_on"], "2027-06-17")
            NOW["day"] = D(2027, 6, 18)
            ov = await mf_orders.overview(s, india)
            got = ov["orders"][0]
            check("the record now differs from the rule: reported, not repaired",
                  (got["state"], got["expected_nav_date"], got["nav_date"]), ("differs", "2027-06-17", "2027-06-16"))
            says("the basis names the holiday", " ".join(got["basis"]), "Recorded fund holiday passed over", "Test fund day")
            check("and no holiday is claimed as not modelled when it is recorded", "recorded fund holidays" in ov["calendar"]["said"], True)
            _, found = await error_register._nav_check(s, india, mine["orders"]["fund"])
            check("the error register reads the same", found["expected"], "2027-06-17")
            check("the blotter shows the same NAV state", (await settles(india, mine, "fund"))["mf"]["nav_state"], "differs")
            check("the other firm's record still matches", (await mf_orders.overview(s, other))["orders"][0]["state"], "matches")
            realised = mf_orders.nav_date_for(side="buy", rule="standard", order_on=D(2027, 6, 14), order_time="10:00",
                                              funds_realised_on=D(2027, 6, 16), today=D(2027, 6, 18),
                                              calendar=(await mh.standing(s, india)).fund)
            check("money realised on a fund holiday takes the next business day", realised["nav_date"], D(2027, 6, 17))

            print("\n=== SIP and STP run days ===")
            check("28 May and 31 May are holidays: nothing on the 28th", await run(sip_core, india, mine, D(2027, 5, 28)), {"bought": 0, "missed": 0})
            check("nor on the 31st", await run(sip_core, india, mine, D(2027, 5, 31)), {"bought": 0, "missed": 0})
            NOW["day"] = D(2027, 5, 31)
            seen = next(r for r in (await sip_core.for_firm(s, india))["sips"] if r["id"] == str(month_end.id))
            check("the list shows the day it is due and the day it runs", (seen["next_instalment"], seen["next_runs_on"],
                  [h["name"] for h in seen["next_waits_for"]]), ("2027-05-28", "2027-06-01", ["Month end day", "Month end day two"]))
            check("a month waiting out a holiday is not read as never tried",
                  [f for f in await sip_failures.find(s, india) if f["sip_id"] == str(month_end.id)], [])
            check("it is bought on 1 June, into the next month", await run(sip_core, india, mine, D(2027, 6, 1)), {"bought": 1, "missed": 0})
            entry = month_end.history[-1]
            check("for May, with what it waited for", (entry["month"], entry["due_on"], entry["on"], [h["day"] for h in entry["holidays"]]),
                  ("2027-05", "2027-05-28", "2027-06-01", ["2027-05-28", "2027-05-31"]))
            NOW["day"] = D(2027, 6, 14)
            seen = next(r for r in (await sip_core.for_firm(s, india))["sips"] if r["id"] == str(sips["mine"].id))
            check("16 June: the SIP shows it runs on the 17th", (seen["next_instalment"], seen["next_runs_on"]), ("2027-06-16", "2027-06-17"))
            seen = next(r for r in (await stp.for_firm(s, india))["stps"] if r["id"] == str(transfer.id))
            check("and so does the STP", (seen["next_transfer"], seen["next_runs_on"]), ("2027-06-16", "2027-06-17"))
            check("nothing bought on the fund holiday", await run(sip_core, india, mine, D(2027, 6, 16)), {"bought": 0, "missed": 0})
            check("nothing transferred on it", await run(stp, india, mine, D(2027, 6, 16)), {"transferred": 0, "missed": 0})
            check("the other firm buys that day", await run(sip_core, other, theirs, D(2027, 6, 16)), {"bought": 1, "missed": 0})
            NOW["day"] = D(2027, 6, 17)
            held = await stp_holds.running(s, firm_id=india.id, account_ids=[mine["account"].id], today=D(2027, 6, 17))
            check("the waiting transfer still draws from its holding", held[(mine["account"].id, mine["liq"].id)][0]["next"], "2027-06-16")
            check("a day later is not yet a miss", [f["kind"] for f in await sip_failures.find(s, india) if f["month"] == "2027-06"], [])
            check("the SIP buys on the 17th", await run(sip_core, india, mine, D(2027, 6, 17)), {"bought": 1, "missed": 0})
            check("the STP transfers on the 17th", await run(stp, india, mine, D(2027, 6, 17)), {"transferred": 1, "missed": 0})
            check("both say the day they were due", (sips["mine"].history[-1]["due_on"], transfer.history[-1]["due_on"]), ("2027-06-16", "2027-06-16"))
            check("once", (await run(sip_core, india, mine, D(2027, 6, 18)), await run(stp, india, mine, D(2027, 6, 18))),
                  ({"bought": 0, "missed": 0}, {"transferred": 0, "missed": 0}))
            NOW["day"] = D(2027, 6, 14)
            shown = {r["label"]: r["value"] for r in (await ToolExecutors(s, users["ann"].id, R.ADVISER, india.id).preview_change(
                "record_sip", {"account_id": str(mine["account"].id), "instrument": "EQ", "amount": 2000, "day_of_month": 16,
                               "starts_on": "2027-06-14", "evidence_ref": "Signed registration, filed"}))["rows"]}
            says("a new SIP's card names the day its first instalment runs", shown.get("First one runs"), "17 June", "recorded fund holidays")
            says("and the rule", shown.get("Then"), "recorded fund holiday waits")

            print("\n=== Added and never edited ===")
            await refused("the same list again", ex("ops").record_market_holidays({**exchange, "reason": "Sent twice"}), "already recorded")
            revised = {**exchange, "days": "2027-06-16, Test exchange day", "document": "Test exchange circular 19 of 2027", "circular_on": "2027-06-10"}
            await refused("a replacement says why", ex("ops").record_market_holidays(revised), "say why")
            add = {"calendar": "exchange", "year": 2027, "change": True, "days": "2027-09-01, An added test day", "withdraw": "2027-07-07",
                   "document": "Test exchange circular 20 of 2027", "circular_on": "2027-06-11", "reason": "A later circular moves a day"}
            await refused("adding a day already there", ex("ops").record_market_holidays({**add, "days": "2027-06-16, X"}), "already on the list")
            await refused("taking off a day not there", ex("ops").record_market_holidays({**add, "withdraw": "2027-07-08"}), "not on the list")
            shown = await card("ops", add)
            says("the card names what is added, taken off and what moves back", f"{shown['Adds']} | {shown['Takes off']} | {shown['Moves']}",
                 "An added test day", "7 July", "Filing due", "9 July")
            await ex("ops").record_market_holidays(add)
            rows_ = (await s.execute(select(MarketHoliday).where(MarketHoliday.firm_id == india.id, MarketHoliday.calendar == "exchange")
                                     .order_by(MarketHoliday.version))).scalars().all()
            check("both versions stay, the first as it was", [(r.version, r.kind, len(r.days)) for r in rows_], [(1, "list", 3), (2, "change", 3)])
            check("each day keeps the circular it came from", {e["day"]: e["circular"].split()[3] for e in rows_[-1].days},
                  {"2027-06-16": "12", "2027-08-14": "12", "2027-09-01": "20"})
            check("each record is on the ledger", await count(LedgerEntry, LedgerEntry.firm_id == india.id,
                  LedgerEntry.event_type == "market_holidays_recorded"), 4)
            NOW["day"] = D(2027, 7, 1)
            check("the due day moves back", next(i for i in (await compliance_calendar.overview(s, india))["items"]
                  if (i["obligation"], i["period"]) == ("pms_monthly_report", "2027-06"))["due_on"], "2027-07-09")
            NOW["day"] = D(2027, 6, 14)
            await ex("ops").record_market_holidays({"calendar": "clearing", "year": 2027, "change": True, "withdraw": "2027-06-17",
                                                    "document": "Test clearing circular 4 of 2027", "circular_on": "2027-06-12",
                                                    "reason": "Recorded against the wrong calendar"})
            check("with every day taken off, the share settles on the exchange list alone", (await settles(india, mine, "share"))["settles_on"], "2027-06-17")
            says("and no settlement list is claimed", (await settles(india, mine, "share"))["settle_basis"], "no settlement holiday list")

            print("\n=== Reading ===")
            read = await ex("ann").read_market_holidays({})
            says("the read names what is on file and what is not", read["message"], "circular 20", "settlement holidays 2027", "2028", "weekdays")
            check("by calendar, with coverage", [(c["calendar"], [(x["year"], x["recorded"]) for x in c["coverage"]]) for c in read["calendars"]],
                  [("exchange", [(2027, True), (2028, False)]), ("clearing", [(2027, False), (2028, False)]),
                   ("fund", [(2027, True), (2028, False)])])
            check("the next recorded holiday", read["upcoming"][0]["day"], "2027-06-16")
            check("an adviser cannot record from the page's reading", read["can_record"], False)
            empty = await ex("oops").read_market_holidays({})
            says("another firm sees none of it", empty["message"], "No holiday list is recorded", "weekdays")
            check("and holds no list", [c["years"] for c in empty["calendars"]], [[], [], []])
            outside = await ex("nops").read_market_holidays({})
            check("outside India it does not apply", (outside["applies"], "not modelled" in outside["message"]), (False, True))
            from app.api import prices

            check("the page's route reads only", [(r.path, sorted(r.methods)) for r in prices.router.routes if "holiday" in r.path],
                  [("/api/prices/holidays", ["GET"])])
            seeds = Path(__file__).resolve().parents[1] / "seed"
            check("no seed records a holiday", [p.name for p in seeds.glob("*.py")
                  if "MarketHoliday(" in p.read_text(encoding="utf-8") or "market_holidays.record(" in p.read_text(encoding="utf-8")], [])
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
