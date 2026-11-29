"""Prove that no SIP dies silently (B-465), and B-456.

Covers: the first instalment is the one the registration's card shows (B-456); nothing is bought on a weekend, and an instalment whose
day falls on one waits for the Monday, into the next month where it must; no instalment is bought on a NAV older than five days; every
missed instalment carries its cause and raises one task for the household's adviser; a month nobody tried is found; a later bought
instalment or a confirmed debit closes a failure with the days counted; a bounce is what a person records from its notice, closes only
on a confirmed debit, and the first-debit queue and measures are unchanged by it; a person records what they did and may close a failure,
which is never a recovery; an ended SIP and a run-out one; a client's pause; the tools, cards and roles; firm scope; the demonstration
records, once. Nothing here retries a debit, moves money or messages a client.

Builds the Indian demonstration firm (invented prices, no network) on a throwaway SQLite database, on a fixed firm calendar.

    python -m tests.verify_sip_failures
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import (firm_time, india_money, india_reminders, india_scoreboard, new_money, planning_measures, sip as sip_core,
                            sip_failures, sip_mandates)
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.client_experience import Message
from app.models.engagement import Task
from app.models.enums import UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_money import MandateDebit
from app.models.portfolio import Instrument, Price
from app.models.sip import Sip, SipFollowUp, SipPause
from app.models.tenant import Firm
from app.models.trading import Order
from seed import india_demo, india_sip_failures

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
PASS, FAIL = [], []
ERRORS = (india_money.IndiaMoneyError, sip_mandates.MandateError, sip_core.SipError, ExecutorError)

# The firm's calendar is held still, so weekends and month ends are the ones named below whatever day this runs.
NOW = {"day": date(2027, 6, 16)}          # a Wednesday
_real_today = firm_time.today
firm_time.today = lambda firm, now=None: _real_today(firm, now) if now is not None else NOW["day"]


def stamp(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 6, tzinfo=timezone.utc)


sip_core.utcnow = lambda: stamp(NOW["day"])
sip_failures.utcnow = lambda: stamp(NOW["day"])
D = date


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str | None = None) -> None:
    try:
        await coro
    except ERRORS as e:
        ok = contains is None or contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:160]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def count(s, model, *where) -> int:
    return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = await india_demo.build(s)
            await s.commit()
            for row in (await s.execute(select(Sip))).scalars().all():
                row.created_at = stamp(NOW["day"])
            await s.flush()
            users = {u.role: u for u in (await s.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
            people = {p.full_name: p for p in (await s.execute(select(Person).where(Person.firm_id == firm.id))).scalars().all()}
            funds = {i.symbol: i for i in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
            adviser = users[UserRole.ADVISER]
            FLEXI, NIFTY = "PPFAS-FLEXI-DIRECT", "UTI-NIFTY50-DIRECT"

            async def account_of(name: str) -> Account:
                return (await s.execute(select(Account).join(Mandate, Mandate.id == Account.mandate_id)
                                        .where(Mandate.person_id == people[name].id).order_by(Account.created_at))).scalars().first()

            karthik, rajesh, subir = [await account_of(n) for n in ("Karthik Iyer", "Rajesh Sharma", "Subir Banerjee")]
            await s.execute(Price.__table__.update().values(is_real=True))

            async def price(symbol: str, on: date) -> None:
                have = (await s.execute(select(Price).where(Price.instrument_id == funds[symbol].id, Price.as_of == on))).scalars().first()
                if have is None:
                    s.add(Price(firm_id=firm.id, instrument_id=funds[symbol].id, as_of=on, close=80, currency="INR", source="test", is_real=True))
                    await s.flush()

            async def run(on: date) -> dict:
                for symbol in {i.symbol for i in funds.values() if (i.values_tags or {}).get("amfi_code")}:
                    await price(symbol, on - timedelta(days=1))
                return await sip_core.run_due(s, firm, today=on)

            async def make(account, *, day: int, recorded: date, fund: str = FLEXI, amount: int = 5000, starts: date | None = None,
                           ends: date | None = None) -> Sip:
                row = await sip_core.record(s, firm, account.id, by="test", instrument=fund, amount=amount, day_of_month=day,
                                            starts_on=starts or recorded, ends_on=ends, evidence_ref="Signed registration, filed")
                row.created_at = stamp(recorded)
                await s.flush()
                return row

            async def finish(row: Sip) -> None:
                if row.ended_on is None:
                    await sip_core.end(s, firm, row.id, by="test", reason="End of this part of the test")
                await s.flush()

            async def mine(row: Sip) -> dict:
                return {(f["month"], f["kind"]): f for f in await sip_failures.find(session=s, firm=firm) if f["sip_id"] == str(row.id)}

            async def queued(row: Sip) -> list[dict]:
                return [e for e in await india_money.queue(s, firm) if any(x["sip_id"] == str(row.id) for x in e["sips"]) and e.get("failure_key")]

            async def tasks_like(text: str) -> list[Task]:
                return (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.source == india_reminders.SOURCE,
                                                           Task.title.like(text)))).scalars().all()

            def ex(role) -> ToolExecutors:
                return ToolExecutors(s, users[role].id, role, firm.id)

            for account in (karthik, rajesh, subir):
                account.cash_balance = 50_000_000
            await s.flush()
            messages_before = await count(s, Message)

            print("\n=== The demonstration records, once, through the module's own functions ===")
            seeded = (await s.execute(select(Sip).where(Sip.account_id == karthik.id))).scalars().one()
            history, orders = list(seeded.history or []), await count(s, Order, Order.firm_id == firm.id)
            nested = await s.begin_nested()
            await sip_failures.record_debit(s, firm, UserRole.OPERATIONS, by="a person", account_id=karthik.id, reference=india_sip_failures.REFERENCE,
                                            instalment_month="2027-04", outcome="confirmed", debited_on=D(2027, 4, 5), amount=10_000, document="Bank notice, filed")
            skipped: list[str] = []
            check("where a person has recorded a later debit, the seed leaves the SIP alone and says so",
                  (await india_sip_failures.add(s, firm, skipped), len(skipped), "left as it is" in skipped[0]), (0, 1, True))
            await nested.rollback()
            skipped = []
            check("it adds a bounce, its re-presentation, an open bounce and what was done", (await india_sip_failures.add(s, firm, skipped), skipped), (4, []))
            check("a second run adds nothing", (await india_sip_failures.add(s, firm, []), await count(s, MandateDebit, MandateDebit.recorded_by == india_sip_failures.BY),
                                                await count(s, SipFollowUp)), (0, 3, 1))
            got = await mine(seeded)
            check("one recovered in three days, one open", [(m, f["state"], f["days_to_recover"]) for (m, k), f in sorted(got.items())],
                  [("2027-05", "recovered", 3), ("2027-06", "open", None)])
            open_one = got[("2027-06", "debit_bounced")]
            check("the open one has its cause and what was done, labelled as demonstration",
                  (open_one["cause_label"], "demonstration" in open_one["reason"], "demonstration" in open_one["follow_up"]["done"]), ("Bank return", True, True))
            check("no run record, order or cash was written by it", (list(seeded.history or []), await count(s, Order, Order.firm_id == firm.id),
                                                                     float(karthik.cash_balance)), (history, orders, 50_000_000.0))
            papers = (await s.execute(select(MandateDebit.source_document).where(MandateDebit.recorded_by == india_sip_failures.BY))).scalars().all()
            check("every record says it is a demonstration record", all("Demonstration record" in p for p in papers), True)

            print("\n=== B-456: the first instalment is the one the card shows ===")
            terms = dict(instrument=FLEXI, amount=5000, day_of_month=5, starts_on=D(2027, 1, 1), ends_on=None, evidence_ref="Signed registration, filed")
            card = await sip_core.prepare(s, firm, karthik.id, **terms)
            check("recorded after this month's day, the card says next month", card["first"], D(2027, 7, 5))
            late = await make(karthik, day=5, recorded=D(2027, 6, 16), starts=D(2027, 1, 1))
            await run(D(2027, 6, 16))
            await run(D(2027, 6, 30))
            check("and nothing is bought this month", (late.history or [], late.last_month), ([], None))
            check("nor read as a month nobody tried", await mine(late), {})
            await run(D(2027, 7, 5))
            check("it is bought on the day the card showed", [(h["month"], h["on"], h["status"]) for h in late.history], [("2027-07", "2027-07-05", "bought")])
            await finish(late)
            mid = await make(karthik, day=10, recorded=D(2027, 6, 16), starts=D(2027, 6, 22))
            check("starting after this month's day: the card's next month", (await sip_core.prepare(s, firm, karthik.id, **{**terms, "day_of_month": 10,
                  "starts_on": D(2027, 6, 22)}))["first"], D(2027, 7, 10))
            await run(D(2027, 6, 22))
            check("nothing on the start day", mid.history or [], [])

            print("\n=== A weekend waits for Monday ===")
            check("Saturday and Sunday are tried on Monday; a weekday on itself",
                  [sip_core.try_day(d) for d in (D(2027, 7, 10), D(2027, 7, 11), D(2027, 7, 9))], [D(2027, 7, 12), D(2027, 7, 12), D(2027, 7, 9)])
            for day in (D(2027, 7, 10), D(2027, 7, 11)):
                await run(day)
            check("10 July 2027 is a Saturday: nothing on it or on Sunday", (mid.history or [], mid.last_month), ([], None))
            check("the list still shows it as next", next(r for r in (await sip_core.for_firm(s, firm))["sips"] if r["id"] == str(mid.id))["next_instalment"], "2027-07-10")
            NOW["day"] = D(2027, 7, 11)
            check("on the Sunday after, it is still the next one", next(r for r in (await sip_core.for_firm(s, firm))["sips"] if r["id"] == str(mid.id))["next_instalment"], "2027-07-10")
            NOW["day"] = D(2027, 6, 16)
            await run(D(2027, 7, 12))
            check("bought on Monday, with the day it was due", [(h["month"], h["on"], h["due_on"], h["status"]) for h in mid.history],
                  [("2027-07", "2027-07-12", "2027-07-10", "bought")])
            await run(D(2027, 7, 13))
            check("once", len(mid.history), 1)
            await finish(mid)
            end_month = await make(karthik, day=28, recorded=D(2027, 1, 4), ends=D(2027, 3, 28))
            await run(D(2027, 1, 28))
            await run(D(2027, 2, 26))
            check("28 February 2027 is a Sunday: not on the Friday before", [h["month"] for h in end_month.history], ["2027-01"])
            await run(D(2027, 3, 1))
            check("bought on 1 March as February's", [(h["month"], h["on"]) for h in end_month.history][1:], [("2027-02", "2027-03-01")])
            await run(D(2027, 3, 29))
            check("March's, due on the last day of the SIP (a Sunday), is bought the Monday after it", [(h["month"], h["on"]) for h in end_month.history][2:],
                  [("2027-03", "2027-03-29")])
            check("and nothing reads as missed or untried", await mine(end_month), {})
            await finish(end_month)

            print("\n=== No instalment on an old NAV ===")
            old = await make(karthik, day=7, recorded=D(2027, 5, 20), fund=NIFTY)
            await s.execute(delete(Price).where(Price.instrument_id == funds[NIFTY].id))
            await price(NIFTY, D(2027, 6, 1))
            before = await count(s, Order, Order.firm_id == firm.id)
            await sip_core.run_due(s, firm, today=D(2027, 6, 7))
            check("a NAV six days old buys nothing and says why", (old.history[-1]["status"], old.history[-1]["cause"], "2027-06-01" in old.history[-1]["reason"],
                  await count(s, Order, Order.firm_id == firm.id) - before), ("missed", "nav", True, 0))
            check("it is in the failure queue under that cause", [(f["cause_label"], f["state"]) for f in (await mine(old)).values()], [("No recent NAV", "open")])
            await price(NIFTY, D(2027, 7, 2))
            await sip_core.run_due(s, firm, today=D(2027, 7, 7))
            check("five days old is bought, and recovers the miss", (old.history[-1]["status"], (await mine(old))[("2027-06", "missed")]["days_to_recover"]), ("bought", 30))
            await finish(old)

            print("\n=== A miss: its cause, one task, what was done, and the recovery ===")
            lost = await make(karthik, day=7, recorded=D(2027, 3, 1))
            await run(D(2027, 3, 8))
            karthik.cash_balance = 0
            await s.flush()
            await run(D(2027, 4, 7))
            miss = (await mine(lost))[("2027-04", "missed")]
            check("the miss carries its cause", (lost.history[-1]["cause"], miss["cause_label"], "short of cash" in miss["reason"], miss["state"], miss["age_days"]),
                  ("cash", "Short of cash", True, "open", 70))
            tasks = await tasks_like("India: SIP instalment for April 2027 missed:%")
            check("it raised one task for the household's adviser at once, with the cause", (len(tasks), tasks[0].assigned_to, "Cause: short of cash" in tasks[0].detail),
                  (1, adviser.id, True))
            await india_reminders.raise_due(s, firm)
            check("the daily job raises no second one", len(await tasks_like("India: SIP instalment for April 2027 missed:%")), 1)
            entry = next(e for e in await queued(lost) if e["month"] == "2027-04")
            check("the mandate queue shows it with age, owner, task and amount", (entry["state"], entry["label"], entry["age_days"], entry["owner"] is not None, entry["task"],
                  entry["monthly"], entry["overdue"], entry["follow_up"]), ("instalment_missed", "Instalment missed", 70, True, "open", 5000.0, True, None))

            print("\n=== A month nobody tried is found, not forgotten ===")
            untried = [(m, f["cause_label"], f["state"]) for (m, k), f in sorted((await mine(lost)).items()) if k == "not_tried"]
            check("May and June owed an instalment and have no record", untried, [("2027-05", "No try on file", "open"), ("2027-06", "No try on file", "open")])
            check("each has its task from the daily job, once", len(await tasks_like("India: SIP instalment for % not tried: %day 7 on%")), 2)
            NOW["day"] = D(2027, 6, 8)
            check("the day after the instalment it is not yet untried", ("2027-06", "not_tried") in await mine(lost), False)
            NOW["day"] = D(2027, 6, 16)

            print("\n=== What a person did ===")
            say = dict(failure=miss["key"], done="Called the client; the bank account is being funded")
            await refused("compliance does not record it", sip_failures.prepare_follow_up(s, firm, UserRole.COMPLIANCE, **say), "records what was done")
            await refused("a key that is no failure is refused", sip_failures.prepare_follow_up(s, firm, UserRole.OPERATIONS, **{**say, "failure": "miss|x|2027-04"}), "No failed instalment")
            await refused("an empty note is refused", sip_failures.prepare_follow_up(s, firm, UserRole.OPERATIONS, **{**say, "done": " "}), "what was done")
            notes = await count(s, SipFollowUp)
            adv = ex(UserRole.ADVISER)
            rows = {r["label"]: r["value"] for r in (await adv.preview_change("record_sip_follow_up", say))["rows"]}
            check("the card names the failure, its cause and what was done, and writes nothing",
                  (rows["Failure"], rows["Instalment"], "short of cash" in rows["Cause"], rows["Done"], rows["Then"].startswith("Stays open"), await count(s, SipFollowUp) - notes),
                  ("Instalment missed", "April 2027", True, say["done"], True, 0))
            done = await adv.execute("record_sip_follow_up", say)
            NOW["day"] = D(2027, 6, 17)
            await sip_failures.record_follow_up(s, firm, UserRole.OPERATIONS, by="ops", failure=miss["key"], done="Funds confirmed received by the bank", document="Email, filed")
            NOW["day"] = D(2027, 6, 16)
            now = (await mine(lost))[("2027-04", "missed")]
            check("both notes are kept, the latest stands, and it is still open",
                  ([n["done"][:6] for n in now["follow_ups"]], now["follow_up"]["on"], now["state"], "stays open" in done["message"]),
                  (["Called", "Funds "], "2027-06-17", "open", True))
            check("the queue shows the latest", next(e for e in await queued(lost) if e["month"] == "2027-04")["follow_up"]["done"], "Funds confirmed received by the bank")

            print("\n=== Recovery, with the days counted ===")
            karthik.cash_balance = 50_000_000
            await s.flush()
            await run(D(2027, 5, 7))
            got = await mine(lost)
            april = got[("2027-04", "missed")]
            check("May bought closes April in 30 days", (april["state"], april["recovered_on"], april["recovered_by"], april["days_to_recover"]),
                  ("recovered", "2027-05-07", "Instalment bought", 30))
            check("May is no longer untried; June still is", sorted((m, f["state"]) for (m, k), f in got.items()), [("2027-04", "recovered"), ("2027-06", "open")])
            await run(D(2027, 6, 7))
            check("with June bought nothing of it waits", (await queued(lost), [f["state"] for f in (await mine(lost)).values()]), ([], ["recovered"]))
            check("the miss, its notes and its task stay on file", (len((await mine(lost))[("2027-04", "missed")]["follow_ups"]),
                  len(await tasks_like("India: SIP instalment for April 2027 missed:%"))), (2, 1))
            await refused("a recovered one is not closed by hand", sip_failures.prepare_follow_up(s, firm, UserRole.OPERATIONS, **say, close=True), "nothing to close")
            await finish(lost)

            print("\n=== Closed by a person, ended with its SIP, and run out ===")
            karthik.cash_balance = 0
            await s.flush()
            shut = await make(karthik, day=9, recorded=D(2027, 5, 3))
            await run(D(2027, 5, 10))
            await run(D(2027, 6, 9))
            may = (await mine(shut))[("2027-05", "missed")]
            await sip_failures.record_follow_up(s, firm, UserRole.PARAPLANNER, by="para", failure=may["key"], done="The client will not make up May", close=True)
            got = await mine(shut)
            check("closed is not recovered", (got[("2027-05", "missed")]["state"], got[("2027-05", "missed")]["days_to_recover"], [e["month"] for e in await queued(shut)]),
                  ("closed", None, ["2027-06"]))
            await sip_core.end(s, firm, shut.id, by="adviser", reason="The client stopped the SIP")
            await s.flush()
            check("ending the SIP takes the open one out as ended, on record", ((await mine(shut))[("2027-06", "missed")]["state"], await queued(shut)), ("ended", []))
            ran_out = await make(karthik, day=11, recorded=D(2027, 5, 3), ends=D(2027, 5, 31))
            await run(D(2027, 5, 11))
            check("a SIP that ran to its end date with its last instalment missed stays in the queue",
                  [(e["month"], e["state"]) for e in await queued(ran_out)], [("2027-05", "instalment_missed")])
            await sip_failures.record_follow_up(s, firm, UserRole.OPERATIONS, by="ops", failure=(await mine(ran_out))[("2027-05", "missed")]["key"],
                                                done="The registration has run out; the client was asked about a new one", close=True)
            check("until a person closes it", await queued(ran_out), [])
            await finish(ran_out)
            karthik.cash_balance = 50_000_000
            await s.flush()

            print("\n=== A bounce is what a person records from its notice ===")
            two = await make(karthik, day=5, recorded=D(2027, 3, 1))
            await run(D(2027, 4, 5))
            ref = india_sip_failures.REFERENCE
            firsts = await india_money.debits(s, firm.id, [karthik.id])
            board = (await india_scoreboard.mandates(s, firm))["data"]["all"]
            health = await planning_measures.sip_health(s, firm, await india_money.household_of(s, firm, karthik))
            base = dict(account_id=karthik.id, reference=ref, instalment_month="2027-04", outcome="failed", debited_on=D(2027, 4, 5), amount=5000,
                        reason="Insufficient funds", document="Bank's return memo, filed", sip_id=str(two.id))

            def bad(**change):
                return sip_failures.prepare_debit(s, firm, UserRole.OPERATIONS, **{**base, **change})

            await refused("compliance does not record a debit", sip_failures.prepare_debit(s, firm, UserRole.COMPLIANCE, **base), "records a debit result")
            await refused("two SIPs that month: say which", bad(sip_id=None), "say which")
            await refused("another account's SIP is not this one's", bad(sip_id=str(uuid.uuid4())), "was not running")
            await refused("the first debit's month goes to record_first_debit", bad(instalment_month="2026-12", debited_on=D(2026, 12, 5), sip_id=str(seeded.id)), "record_first_debit")
            await refused("a month ahead is refused", bad(instalment_month="2027-07"), "ahead")
            await refused("a month that is not one is refused", bad(instalment_month="April"), "YYYY-MM")
            await refused("a debit dated before its month is refused", bad(debited_on=D(2027, 3, 31)), "that month or the one after")
            await refused("a debit dated ahead is refused", bad(instalment_month="2027-06", debited_on=D(2027, 6, 30)), "ahead")
            await refused("a confirmed debit above the limit is refused", bad(outcome="confirmed", amount=99_000), "above the mandate's limit")
            await refused("a bounce needs the bank's reason", bad(reason=None), "reason")
            await refused("neither confirmed nor failed is refused", bad(outcome="pending"), "confirmed or failed")
            await refused("no notice, no record", bad(document=""), "notice is filed")
            await refused("no mandate under that reference", bad(reference="NOPE-1"), "no mandate")
            await refused("a mandate never registered has presented nothing", sip_failures.prepare_debit(s, firm, UserRole.OPERATIONS,
                          **{**base, "account_id": rajesh.id, "reference": "UPI-REQ-DEMO-SHARMA-1", "sip_id": None}), "never registered")

            ops = ex(UserRole.OPERATIONS)
            args = {**base, "account_id": str(karthik.id), "debited_on": "2027-04-05"}
            n, orders = await count(s, MandateDebit), await count(s, Order, Order.firm_id == firm.id)
            cash = float(karthik.cash_balance)
            rows = {r["label"]: r["value"] for r in (await ops.preview_change("record_sip_debit", args))["rows"]}
            check("the card names the month, the bounce, what the book shows and who gets the task, and writes nothing",
                  (rows["Instalment"], rows["Debit"], rows["Reason"], "bought" in rows["On the book"], rows["Then"].startswith("A task for "), await count(s, MandateDebit) - n),
                  ("April 2027", "Failed", "Insufficient funds", True, True, 0))
            done = await ops.execute("record_sip_debit", args)
            check("confirmed, it is recorded, tasked once, and moves nothing", (await count(s, MandateDebit) - n,
                  len(await tasks_like(f"India: SIP debit for April 2027 bounced under mandate {ref}: %")),
                  "A task is open" in done["message"], await count(s, Order, Order.firm_id == firm.id) - orders, float(karthik.cash_balance) - cash), (1, 1, True, 0, 0.0))
            entry = next(e for e in await queued(two) if e["state"] == "debit_bounced")
            check("the queue shows the bounce with its reason, mandate and owner", (entry["label"], entry["reason"], entry["reference"], entry["owner"] is not None, entry["task"]),
                  ("Debit bounced", "Insufficient funds", ref, True, "open"))
            check("and says the units were bought on the book", (await mine(two))[("2027-04", "debit_bounced")]["booked"], True)
            await refused("the same bounce twice is refused", bad(), "already recorded")
            await refused("an earlier debit after it is refused", bad(debited_on=D(2027, 4, 4)), "earlier than it")
            await run(D(2027, 5, 5))
            check("a later instalment bought on the book says nothing about the bank: the bounce stays open",
                  (two.history[-1]["status"], (await mine(two))[("2027-04", "debit_bounced")]["state"]), ("bought", "open"))
            await sip_failures.record_debit(s, firm, UserRole.ADVISER, by="adviser", **{**base, "outcome": "confirmed", "debited_on": D(2027, 4, 9), "reason": None})
            got = (await mine(two))[("2027-04", "debit_bounced")]
            check("the bank's re-presentation confirmed closes it in four days", (got["state"], got["days_to_recover"], got["recovered_by"]), ("recovered", 4, "Debit confirmed"))
            await refused("a confirmed month is not recorded again", bad(debited_on=D(2027, 4, 12)), "already recorded as confirmed")
            await sip_failures.record_debit(s, firm, UserRole.OPERATIONS, by="ops", **{**base, "instalment_month": "2027-05", "debited_on": D(2027, 5, 5)})
            await sip_failures.record_debit(s, firm, UserRole.OPERATIONS, by="ops", **{**base, "instalment_month": "2027-06", "outcome": "confirmed",
                                            "debited_on": D(2027, 6, 5), "reason": None})
            got = (await mine(two))[("2027-05", "debit_bounced")]
            check("a later month's confirmed debit closes May's bounce", (got["state"], got["days_to_recover"]), ("recovered", 31))
            check("first-debit records read as before", {k: v.id for k, v in (await india_money.debits(s, firm.id, [karthik.id])).items()}, {k: v.id for k, v in firsts.items()})
            after = (await india_scoreboard.mandates(s, firm))["data"]["all"]
            check("the scoreboard's first debits are unchanged", [after[k] for k in ("first_confirmed", "first_failed", "first_debit_pct")],
                  [board[k] for k in ("first_confirmed", "first_failed", "first_debit_pct")])
            later = await planning_measures.sip_health(s, firm, await india_money.household_of(s, firm, karthik))
            check("and so are the household's mandate failures", later["failures"], health["failures"])
            await finish(two)

            print("\n=== A failed first debit: unchanged until a confirmed debit takes it out ===")
            before_q = [e for e in await india_money.queue(s, firm) if e["account_id"] == str(subir.id)]
            check("the seeded first-debit failure is queued as before", [(e["state"], e["follow_up"]) for e in before_q], [("first_debit_failed", None)])
            key = before_q[0]["failure_key"]
            subir_sip = (await s.execute(select(Sip).where(Sip.account_id == subir.id))).scalars().one()
            await refused("it is not closed by hand", sip_failures.prepare_follow_up(s, firm, UserRole.OPERATIONS, failure=key, done="No further action", close=True), "not closed by hand")
            await sip_failures.record_follow_up(s, firm, UserRole.OPERATIONS, by="ops", failure=key, done="Asked the bank for a fresh presentation date")
            check("what was done shows on it", [e["follow_up"]["done"][:5] for e in await india_money.queue(s, firm) if e["account_id"] == str(subir.id)], ["Asked"])
            NOW["day"] = D(2027, 7, 20)
            await sip_failures.record_debit(s, firm, UserRole.OPERATIONS, by="ops", account_id=subir.id, reference="UMRN-DEMO-BANERJEE-0001", instalment_month="2027-07",
                                            outcome="confirmed", debited_on=D(2027, 7, 12), amount=5000, document="Bank's debit confirmation, filed")
            first = next(f for f in await sip_failures.find(s, firm) if f["key"] == key)
            check("a later confirmed debit under the mandate recovers it, with the days", (first["state"], first["days_to_recover"]), ("recovered", 30))
            check("and it leaves the queue", [e["state"] for e in await india_money.queue(s, firm) if e["account_id"] == str(subir.id) and e["state"] == "first_debit_failed"], [])
            NOW["day"] = D(2027, 6, 16)
            await finish(subir_sip)

            print("\n=== A client's pause is not a miss ===")
            held = await make(karthik, day=5, recorded=D(2027, 6, 16))
            ask = dict(from_on=D(2027, 7, 1), to_on=D(2027, 8, 31), document="Client's signed pause request, filed")

            def pause(**change):
                return sip_core.prepare_pause(s, firm, held.id, **{**ask, **change})

            await refused("nothing back-dated", pause(from_on=D(2027, 6, 1)), "starts today or later")
            await refused("no last day is not a pause", pause(to_on=None), "last day")
            await refused("a pause that stops nothing is refused", pause(from_on=D(2027, 6, 17), to_on=D(2027, 6, 30)), "stop nothing")
            await refused("it cannot end before it starts", pause(to_on=D(2027, 6, 30)), "before it starts")
            await refused("no instruction, no pause", pause(document=""), "instruction")
            await refused("nothing to resume", pause(resume=True), "no pause starting that day")
            targs = {"sip_id": str(held.id), "from_on": "2027-07-01", "to_on": "2027-08-31", "document": ask["document"]}
            rows = {r["label"]: r["value"] for r in (await adv.preview_change("record_sip_pause", targs))["rows"]}
            check("the card names the days not bought and the next, and writes nothing",
                  ("5 July 2027" in rows["Not bought"], "5 August 2027" in rows["Not bought"], "5 September 2027" in rows["Next instalment"], await count(s, SipPause)),
                  (True, True, True, 0))
            result = await adv.execute("record_sip_pause", targs)
            view = next(r for r in result["sips"] if r["id"] == str(held.id))
            check("the list shows the pause and the next instalment after it", (view["pause"]["to_on"], view["pause"]["running"], view["next_instalment"]),
                  ("2027-08-31", False, "2027-09-05"))
            await refused("a pause over it is refused", pause(from_on=D(2027, 8, 1), to_on=D(2027, 9, 30)), "overlaps")
            mandate = await s.get(Mandate, karthik.mandate_id)
            flow = await new_money.flows(s, firm, mandate, barred={}, today=NOW["day"])
            counted = next(c for c in flow["counted"] if c["sip_id"] == str(held.id))
            check("the paused instalments are not counted as new money, and it says so",
                  ([x["on"] for x in counted["schedule"]][:2], "2 instalment(s) paused" in counted["note"]), (["2027-09-05", "2027-10-05"], True))
            orders = await count(s, Order, Order.firm_id == firm.id, Order.reason == "SIP instalment, 2027-07", Order.account_id == karthik.id)
            out = await run(D(2027, 7, 5))
            check("nothing is bought and it is recorded as paused, not missed", (held.history[-1]["status"], held.history[-1]["month"], out.get("paused"),
                  await count(s, Order, Order.firm_id == firm.id, Order.reason == "SIP instalment, 2027-07", Order.account_id == karthik.id) - orders), ("paused", "2027-07", 1, 0))
            NOW["day"] = D(2027, 7, 20)
            check("a paused month is no failure", await mine(held), {})
            check("nor counted as a try", next(r for r in (await sip_core.for_firm(s, firm))["sips"] if r["id"] == str(held.id))["instalments"], 0)
            rows = {r["label"]: r["value"] for r in (await adv.preview_change("record_sip_pause", {"sip_id": str(held.id), "from_on": "2027-07-01", "resume": "true",
                                                                                                  "document": "Client's resume request, filed"}))["rows"]}
            check("the resume card names what is bought again", (rows["Recording"], "5 August 2027" in rows["Bought again"]), ("Resume", True))
            await sip_core.pause(s, firm, held.id, by="adviser", from_on=D(2027, 7, 1), resume=True, document="Client's resume request, filed")
            await run(D(2027, 8, 5))
            check("resumed, August is bought and July stays paused", [(h["month"], h["status"]) for h in held.history], [("2027-07", "paused"), ("2027-08", "bought")])
            check("both pause records are kept", await count(s, SipPause, SipPause.sip_id == held.id), 2)
            NOW["day"] = D(2027, 6, 16)
            await finish(held)

            print("\n=== The tools, their cards and who holds them ===")
            writes = ("record_sip_debit", "record_sip_follow_up", "record_sip_pause")
            check("every change stops for a Confirm; the read does not", ([TOOLS[k].change_state for k in writes], TOOLS["read_sip_failures"].change_state),
                  ([ToolChangeState.PAUSE_FOR_CONFIRMATION] * 3, ToolChangeState.NO))
            check("no client holds any of them", [k for k in (*writes, "read_sip_failures") if k in CLIENT_TOOLS], [])
            doers = {UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.OPERATIONS}
            check("debits and follow-ups are the adviser's, paraplanner's and operations'", [TOOLS[k].roles_required for k in writes[:2]], [doers, doers])
            check("a pause is held as a SIP is", TOOLS["record_sip_pause"].roles_required, TOOLS["record_sip"].roles_required)
            check("the queue opens beside the conversation", "SIP failure queue" in TOOLS["open_view"].description, True)
            check("record_sip no longer promises that day's NAV", "that day's NAV" in TOOLS["record_sip"].description, False)
            await refused("a card refuses a role the write refuses", ex(UserRole.COMPLIANCE).preview_change("record_sip_debit", args), "records a debit result")
            await refused("and so does the write", ex(UserRole.COMPLIANCE).execute("record_sip_follow_up", say), "records what was done")
            read = await ex(UserRole.COMPLIANCE).execute("read_sip_failures", {})
            summary = read["sip_failures"]["summary"]
            states = [f["state"] for f in read["sip_failures"]["failures"]]
            check("the queue reads open ones first, with the counts and the median days to recovery",
                  (states == sorted(states, key=lambda x: x != "open"), summary["open"] == states.count("open"), summary["recovered"] > 0,
                   summary["median_days_to_recover"] is not None, "open" in read["message"]), (True, True, True, True, True))
            home = await india_money.household_of(s, firm, karthik)
            one = await ex(UserRole.ADVISER).execute("read_sip_failures", {"household_id": str(home)})
            check("one household's queue is its own", {f["household_id"] for f in one["sip_failures"]["failures"]}, {str(home)})
            money_in = await ops.execute("read_money_in", {})
            check("the Money in page carries the failures", money_in["india"]["failures"]["summary"]["total"] > 0, True)
            check("with nothing recovered there is no recovery time", sip_failures.summary([])["median_days_to_recover"], None)
            health = await planning_measures.sip_health(s, firm, home)
            check("the household's SIP measure carries recovery time", sorted(health["instalment_failures"]), ["median_days_to_recover", "open", "recovered", "total"])
            board = await india_scoreboard.mandates(s, firm)
            check("and so does the scoreboard", (board["data"]["all"]["recovery"]["recovered"] > 0, any("recovered, median" in c for c in board["chips"])), (True, True))

            print("\n=== Firm scope, nothing sent, on the ledger ===")
            other = Firm(slug="other-in", name="Other", jurisdiction="IN", base_currency="INR", settings={})
            nz = Firm(slug="nz-x", name="NZ", jurisdiction="NZ", base_currency="NZD", settings={})
            s.add_all([other, nz])
            await s.flush()
            check("another firm's queue is empty", (await sip_failures.find(s, other), (await sip_failures.view(s, other))["failures"]), ([], []))
            await refused("it cannot follow up this firm's failure", sip_failures.prepare_follow_up(s, other, UserRole.OPERATIONS, **say), "No failed instalment")
            await refused("nor record a debit on its account", sip_failures.prepare_debit(s, other, UserRole.OPERATIONS, **base), "Account not found")
            await refused("nor pause its SIP", sip_core.prepare_pause(s, other, held.id, **ask), "No such SIP")
            check("a firm outside India has no queue", (await sip_failures.view(s, nz))["applies"], False)
            await refused("and records none", sip_failures.prepare_debit(s, nz, UserRole.OPERATIONS, **base), "Indian firm")
            check("nothing was sent to any client", await count(s, Message) - messages_before, 0)
            events = {e for e in (await s.execute(select(LedgerEntry.event_type).where(LedgerEntry.firm_id == firm.id))).scalars().all()}
            check("each record is on the ledger", {"sip_debit_result_recorded", "sip_failure_follow_up", "sip_pause_recorded", "sip_instalment"} <= events, True)
            bootstrap = (Path(__file__).resolve().parent.parent / "app" / "db_bootstrap.py").read_text(encoding="utf-8")
            check("the new columns are added to a database that exists", [f"ALTER TABLE mandate_debit ADD COLUMN IF NOT EXISTS {c} " in bootstrap
                  for c in ("instalment_month", "sip_id")], [True, True])
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
