"""B-569: a distributor's ARN with its validity, each person's EUIN, and an order's EUIN read against them.

Compliance records each number from its document, behind a Confirm card that writes nothing. An ARN belongs to a recorded group
company (or the firm only where it holds a distributor licence). An order's EUIN reads as matched, not valid, under another ARN,
nobody on record or not assessed. A number due, run out or stopped is one task for compliance, once. No validity is worked out and
nothing is checked with AMFI.

Runs against a throwaway SQLite database.

    python -m tests.verify_distributor_numbers
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.aurea_core import distribution_separation as ds
from app.aurea_core import distributor_numbers as dn
from app.aurea_core import firm_time, india_agreements, india_deadlines, india_reminders, licences
from app.core.db import Base
from app.core.security import UserRole
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.distributor_numbers import DistributorNumber
from app.models.engagement import Task
from app.models.enums import AssetClass, MandateType, OrderSide, OrderStatus
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from app.models.trading import Order
from seed import india_distributor_numbers

PASS, FAIL = [], []
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, work, words: str = "") -> None:
    try:
        await work
    except (ExecutorError, dn.NumberError) as exc:
        ok = words.lower() in str(exc).lower()
        check(label, ok or str(exc), True)
        return
    check(label, "accepted", "refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(db, expire_on_commit=False)

    async with Session() as s:
        firm = Firm(id=uuid.uuid4(), name="Demo India", slug="in", jurisdiction="IN", base_currency="INR",
                    settings={"licences": ["investment_adviser"], "demonstration": True, "timezone": "Asia/Kolkata"})
        mfd = Firm(id=uuid.uuid4(), name="Mfd India", slug="mfd", jurisdiction="IN", settings={"licences": ["mutual_fund_distributor"]})
        usa = Firm(id=uuid.uuid4(), name="Demo US", slug="us", jurisdiction="US", settings={})
        s.add_all([firm, mfd, usa])
        await s.flush()

        def user(f, email, name, role):
            u = User(id=uuid.uuid4(), firm_id=f.id, email=email, full_name=name, role=role, hashed_password="x")
            s.add(u)
            return u

        cco = user(firm, "cco@x", "Cleo Officer", R.COMPLIANCE)
        ops = user(firm, "ops@x", "Omi Ops", R.OPERATIONS)
        adviser = user(firm, "adv@x", "Ada Adviser", R.ADVISER)
        client = user(firm, "cl@x", "Cal Client", R.CLIENT)
        mfd_cco = user(mfd, "m@x", "Mo Officer", R.COMPLIANCE)
        user(mfd, "ma@x", "Mira Adviser", R.ADVISER)
        theirs = user(usa, "u@x", "Uma Us", R.COMPLIANCE)
        await s.flush()
        today = firm_time.today(firm)

        home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Pinto household")
        s.add(home)
        await s.flush()
        person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Rohan Pinto")
        s.add(person)
        await s.flush()
        mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name="Rohan - Growth", mandate_type=MandateType.DISCRETIONARY)
        fund = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="FLEXI-DEMO", name="Flexi Cap (invented)", currency="INR", asset_class=AssetClass.EQUITY,
                          values_tags={"fund_plan": "regular", "amc": "Invented AMC"})
        s.add_all([mandate, fund])
        await s.flush()
        account = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="Folio", currency="INR")
        s.add(account)
        await s.flush()

        async def order(back: int) -> Order:
            day = today - timedelta(days=back)
            o = Order(firm_id=firm.id, account_id=account.id, instrument_id=fund.id, mandate_id=mandate.id, side=OrderSide.BUY,
                      status=OrderStatus.FILLED, quantity=10, est_price=25, est_value=250, filled_quantity=10, avg_fill_price=25,
                      fees=0, venue="demonstration", reason="Test", created_at=datetime(day.year, day.month, day.day, 6, tzinfo=timezone.utc))
            s.add(o)
            await s.flush()
            return o

        orders = [await order(back) for back in (40, 41, 42, 43, 600)]

        async def count(model=DistributorNumber) -> int:
            return (await s.execute(select(func.count()).select_from(model))).scalar_one()

        def ex(u: User, role=None) -> ToolExecutors:
            return ToolExecutors(s, u.id, role or u.role, u.firm_id)

        async def euin(o: Order, code: str, arn: str | None) -> None:
            await india_agreements.record_euin(s, firm, R.OPERATIONS, by="ops@x", order_id=o.id, euin=code, arn=arn, document="Confirmation, filed")

        async def reading(o: Order) -> str:
            view = await india_agreements.household_view(s, firm, home.id)
            row = next(x for x in view["funds"]["orders"] if x["order_id"] == str(o.id))
            return row["euin_reading"]["state"]

        print("\n=== Before anything is recorded ===")
        await euin(orders[0], "E000001", "ARN-000000")
        check("an EUIN with nothing on record is not assessed, never wrong", await reading(orders[0]), "not_assessed")
        empty = await dn.overview(s, firm)
        check("an advisory firm with no group ARN lists none and asks no adviser for an EUIN", (empty["arns"], empty["people"]), ([], []))

        print("\n=== The tools ===")
        check("staff read, compliance alone records", (sorted(r.value for r in TOOLS["record_distributor_number"].roles_required),
                                                       "read_distributor_numbers" in tools_for_role(R.ADVISER)), ([R.COMPLIANCE.value], True))
        check("a client has neither", [t for t in ("read_distributor_numbers", "record_distributor_number") if t in tools_for_role(R.CLIENT)], [])
        check("the write pauses for a Confirm card", TOOLS["record_distributor_number"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)

        print("\n=== The ARN ===")
        arn = {"kind": "arn", "number": "ARN-000000", "holder": "Distribution Co", "valid_from": (today - timedelta(days=500)).isoformat(),
               "valid_to": (today + timedelta(days=60)).isoformat(), "document": "ARN certificate, filed"}
        await refused("a company not on file as holding it is refused", ex(cco).preview_change("record_distributor_number", arn), "record the group entity")
        await refused("a firm with no distributor licence has no ARN of its own", dn.prepare(s, firm, R.COMPLIANCE, **{**arn, "holder": None}), "no mutual fund distributor licence")
        await ds.record_entity(s, firm, R.COMPLIANCE, by="cco@x", name="Distribution Co", relationship="subsidiary", holds_arn=True,
                               arn="ARN-000000 (invented)", document="Group chart, filed")
        listed = await dn.overview(s, firm)
        check("a group company's ARN shows with no validity on file", [(a["holder"], a["number"], a["state"]) for a in listed["arns"]],
              [("Distribution Co", "ARN-000000", "not_on_file")])
        check("an order under our ARN with nobody recorded for its EUIN says so", await reading(orders[0]), "nobody")
        await refused("another number than the group record's is refused", dn.prepare(s, firm, R.COMPLIANCE, **{**arn, "number": "ARN-9"}), "record the group entity")
        await refused("operations does not record", ex(ops).preview_change("record_distributor_number", arn), "Compliance records")
        await refused("a validity is required", dn.prepare(s, firm, R.COMPLIANCE, **{**arn, "valid_to": None}), "valid to")
        await refused("it ends after it starts", dn.prepare(s, firm, R.COMPLIANCE, **{**arn, "valid_to": arn["valid_from"]}), "after the one it starts")
        await refused("a suspension needs its day", dn.prepare(s, firm, R.COMPLIANCE, **{**arn, "status": "suspended"}), "day the number was suspended")
        await refused("a US firm records none", dn.prepare(s, usa, R.COMPLIANCE, **arn), "Indian firm")
        card = {r["label"]: r["value"] for r in (await ex(cco).preview_change("record_distributor_number", arn))["rows"]}
        check("the card names the number, holder and reading", (card["Number"], card["Held by"], card["Reads as"]), ("ARN ARN-000000", "Distribution Co", "Due within 90 days"))
        check("the card writes nothing", await count(), 0)
        done = await ex(cco).record_distributor_number(arn)
        check("confirmed, it is on file as due soon", (await count(), done["arns"][0]["state"]), (1, "due_soon"))
        await refused("the same record twice is refused", ex(cco).preview_change("record_distributor_number", arn), "already on file")
        entry = (await s.execute(select(LedgerEntry).where(LedgerEntry.event_type == "distributor_number_recorded"))).scalars().all()
        check("it is on the ledger", len(entry), 1)

        print("\n=== A person's EUIN ===")
        person_euin = {"kind": "euin", "number": "E000001", "user_id": str(adviser.id), "arn": "ARN-000000",
                       "valid_from": (today - timedelta(days=100)).isoformat(), "valid_to": (today + timedelta(days=700)).isoformat(),
                       "document": "EUIN card, filed"}
        await refused("an EUIN is E and six digits", dn.prepare(s, firm, R.COMPLIANCE, **{**person_euin, "number": "123"}), "E and six digits")
        await refused("it sits under an ARN on record", dn.prepare(s, firm, R.COMPLIANCE, **{**person_euin, "arn": "ARN-77"}), "record that ARN first")
        await refused("a client holds none", dn.prepare(s, firm, R.COMPLIANCE, **{**person_euin, "user_id": str(client.id)}), "not an active person")
        await refused("another firm's person is refused", dn.prepare(s, firm, R.COMPLIANCE, **{**person_euin, "user_id": str(theirs.id)}), "not an active person")
        await ex(cco).record_distributor_number(person_euin)
        await refused("one EUIN is one person's", dn.prepare(s, firm, R.COMPLIANCE, **{**person_euin, "user_id": str(ops.id)}), "on file for Ada Adviser")

        print("\n=== An order's EUIN read against the person ===")
        check("matched", await reading(orders[0]), "matched")
        await euin(orders[1], "E000002", "ARN-000000")
        check("our ARN, nobody's EUIN", await reading(orders[1]), "nobody")
        await euin(orders[2], "E000001", "ARN-555")
        check("the person's EUIN under another ARN", await reading(orders[2]), "other_arn")
        await euin(orders[3], "E999999", "ARN-555")
        check("another distributor's is not assessed", await reading(orders[3]), "not_assessed")
        await euin(orders[4], "E000001", "ARN-000000")
        check("an order older than the validity on file is not assessed", await reading(orders[4]), "not_assessed")
        card = {r["label"]: r["value"] for r in (await ex(ops).preview_change("record_order_euin", {
            "order_id": str(orders[1].id), "euin": "E000001", "arn": "ARN-000000", "document": "Corrected confirmation"}))["rows"]}
        check("the order's card shows the reading", card["Against the records"].startswith("Matches the record"), True)
        await dn.record(s, firm, R.COMPLIANCE, by="cco@x", **{**person_euin, "status": "suspended", "status_on": (today - timedelta(days=60)).isoformat()})
        check("an order after a suspension is not valid", await reading(orders[0]), "not_valid")
        got = await ex(adviser).execute("read_distributor_numbers", {})
        check("the firm list reads every recorded EUIN, problems first", ([o["reading"]["state"] in dn.PROBLEMS for o in got["orders"]], got["counts"]["order_problems"]),
              ([True, True, True, False, False], 3))
        check("the sentence says nothing is checked with AMFI", "checked with AMFI" in got["message"], True)
        await dn.record(s, firm, R.COMPLIANCE, by="cco@x", **{**person_euin, "valid_from": (today - timedelta(days=50)).isoformat()})
        check("a renewal does not erase the suspension from history but stands today",
              (next(p for p in (await dn.overview(s, firm))["people"])["state"]), "valid")

        print("\n=== The countdown and compliance's task ===")
        items = [i for i in (await india_deadlines.firm_items(session=s, firm=firm))["items"] if i["kind"] == "distributor_number"]
        check("the ARN due in 60 days is in the countdown", [(i["state"], i["days"]) for i in items], [("due_soon", 60)])
        await india_reminders.raise_due(s, firm)
        tasks = (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.title.like("India: ARN%")))).scalars().all()
        check("one task, for compliance", [(t.assigned_to == cco.id, t.household_id) for t in tasks], [(True, None)])
        await india_reminders.raise_due(s, firm)
        check("raised once", len((await s.execute(select(Task).where(Task.firm_id == firm.id, Task.title.like("India: ARN%")))).scalars().all()), 1)
        await dn.record(s, firm, R.COMPLIANCE, by="cco@x", **{**arn, "valid_from": (today - timedelta(days=1)).isoformat(),
                                                              "valid_to": (today + timedelta(days=1095)).isoformat()})
        check("a renewal clears the countdown", [i for i in (await india_deadlines.firm_items(session=s, firm=firm))["items"] if i["kind"] == "distributor_number"], [])
        await ds.record_entity(s, firm, R.COMPLIANCE, by="cco@x", name="Distribution Co", relationship="subsidiary", holds_arn=True,
                               arn="ARN-000000", document="Group chart, filed", ended=True, reason="Sold")
        check("a company that left the group is no longer listed", (await dn.overview(s, firm))["arns"], [])

        print("\n=== A firm that distributes ===")
        own = await dn.overview(s, mfd)
        check("its own ARN and its adviser's EUIN read not on file", ([a["state"] for a in own["arns"]], [p["state"] for p in own["people"]]),
              (["not_on_file"], ["not_on_file"]))
        past = {"kind": "arn", "number": "ARN 42", "valid_from": (today - timedelta(days=900)).isoformat(),
                "valid_to": (today - timedelta(days=5)).isoformat(), "document": "ARN certificate, filed"}
        own = await dn.record(s, mfd, R.COMPLIANCE, by="m@x", **past)
        check("it records its own, past validity", [(a["holder_kind"], a["number"], a["state"]) for a in own["arns"]], [("firm", "ARN-42", "expired")])
        await india_reminders.raise_due(s, mfd)
        t = (await s.execute(select(Task).where(Task.firm_id == mfd.id, Task.title.like("India: ARN%")))).scalars().all()
        check("a lapse raises its compliance's task", [x.assigned_to == mfd_cco.id for x in t], [True])
        check("firm scope: the first firm's records are not read", [a["number"] for a in own["arns"]], ["ARN-42"])
        page = await licences.overview(s, firm)
        check("the licences page carries the numbers", page["distributor_numbers"]["applies"], True)

        print("\n=== The demonstration seed ===")
        await s.execute(DistributorNumber.__table__.delete().where(DistributorNumber.firm_id == firm.id))
        check("with no group company holding the ARN it writes nothing", await india_distributor_numbers.add(s, firm), 0)
        await ds.record_entity(s, firm, R.COMPLIANCE, by="cco@x", name="Demo Distribution (invented)", relationship="subsidiary", holds_arn=True,
                               arn="ARN-000000 (invented)", document="Group chart, filed")
        await s.execute(Task.__table__.delete().where(Task.firm_id == firm.id))
        check("two invented records", await india_distributor_numbers.add(s, firm), 2)
        check("the demonstration's renewal has its task", len((await s.execute(select(Task).where(Task.firm_id == firm.id, Task.title.like("India: ARN%")))).scalars().all()), 1)
        check("so the daily job raises no second one", [t["title"] for t in (await india_reminders.raise_due(s, firm))["tasks"] if "ARN" in t["title"]], [])
        check("a second run adds nothing", await india_distributor_numbers.add(s, firm), 0)
        check("a firm that is not a demonstration is left alone", await india_distributor_numbers.add(s, mfd), 0)

    await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  failed: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
