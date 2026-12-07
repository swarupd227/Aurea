"""The client-to-capacity register (B-557, defect E1): a default is not a record.

Proves that a mandate nobody recorded reads "not recorded" while the strict default still holds its trades; that a person
records a capacity from the signed agreement, behind a Confirm card, into what `licences.track_for` reads; that history is
added and never edited; that a change to the mandate or its accounts, or a new mandate with none, raises compliance a task once; and that the
demonstration seed is idempotent and overwrites nothing a person recorded.

Run:  python -m tests.verify_capacity_register
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import capacity_register, firm_time, india_reminders, licences
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.capacity_register import CapacityRecord
from app.models.engagement import Task
from app.models.enums import UserRole
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.tenant import Firm
from seed import india_capacity

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, capacity_register.CapacityError) as exc:
        check(label, contains.lower() in str(exc).lower(), True)
        return
    check(label, "not refused", "refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = Firm(id=uuid.uuid4(), name="Astra India", slug="in", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                        settings={"timezone": "Asia/Kolkata", "licences": ["investment_adviser", "pms_discretionary"]})
            other = Firm(id=uuid.uuid4(), name="Other India", slug="other", jurisdiction="IN", regulator="SEBI", base_currency="INR",
                         settings={"licences": ["investment_adviser"]})
            nz = Firm(id=uuid.uuid4(), name="Kiwi", slug="kiwi", jurisdiction="NZ", regulator="FMA", base_currency="NZD", settings={})
            s.add_all([firm, other, nz])
            await s.flush()
            people = {}
            for role in (UserRole.COMPLIANCE, UserRole.ADVISER, UserRole.BRANCH_LEADER, UserRole.ADMIN):
                u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{role.value}@x", full_name=role.value.title(), hashed_password="x", role=role)
                people[role] = u
                s.add(u)
            await s.flush()
            today = firm_time.today(firm)

            async def client(f, name, *, track=None, account=True):
                home = Household(id=uuid.uuid4(), firm_id=f.id, name=f"{name} Family")
                s.add(home)
                await s.flush()
                person = Person(id=uuid.uuid4(), firm_id=f.id, household_id=home.id, full_name=f"{name} Rao")
                s.add(person)
                await s.flush()
                mandate = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=person.id, name=f"{name} mandate", mandate_type="advisory",
                                  suitability={}, constraints={"service_track": track} if track else {})
                s.add(mandate)
                await s.flush()
                if account:
                    s.add(Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=mandate.id, name=f"{name} demat", currency="INR"))
                    await s.flush()
                return home, mandate

            asha_home, asha = await client(firm, "Asha")
            ben_home, ben = await client(firm, "Ben", track="pms_discretionary")
            _, theirs = await client(other, "Zed")

            def ex(role, f=firm):
                return ToolExecutors(s, people[UserRole.COMPLIANCE].id, role, f.id)

            compliance = ex(UserRole.COMPLIANCE)

            async def row(mandate):
                return next(r for r in (await capacity_register.register(s, firm))["rows"] if r["mandate_id"] == str(mandate.id))

            async def titles():
                return sorted((await s.execute(select(Task.title).where(Task.firm_id == firm.id))).scalars().all())

            print("\n=== E1: a default is not a record ===")
            check("track_for gives an unrecorded mandate a licence anyway", licences.track_for(firm, asha).key, "investment_adviser")
            listed = {m["mandate"]: m for m in (await licences.overview(s, firm))["mandates"]}
            check("the Licences list says that licence is not a recorded capacity",
                  (listed["Asha mandate"]["licence"], listed["Asha mandate"]["capacity_state"]), ("investment_adviser", "not_recorded"))
            r = await row(asha)
            check("the register says not recorded", (r["capacity"], r["capacity_name"], r["state"]), (None, "Not recorded", "not_recorded"))
            check("and keeps the strict default for what is placed", (r["applied"], r["basis"], r["per_trade_consent"]), ("investment_adviser", "default", True))
            r = await row(ben)
            check("a track with no agreement behind it is not a record either", (r["state"], r["capacity"], r["basis"]), ("not_recorded", None, "on_mandate"))
            counts = (await capacity_register.register(s, firm))["counts"]
            check("both are listed for a person", (counts["mandates"], counts["recorded"], counts["not_recorded"]), (2, 0, 2))
            check("one client's register is theirs alone",
                  [x["mandate"] for x in (await compliance.read_capacity_register({"household_id": str(asha_home.id)}))["rows"]], ["Asha mandate"])
            check("a firm with no licences has no register", (await capacity_register.register(s, nz))["applies"], False)
            await refused("another firm's household", compliance.read_capacity_register({"household_id": str(uuid.uuid4())}), "not found")

            print("\n=== Recording, from the signed agreement ===")
            check("a read has no card; the write waits for one", (TOOLS["read_capacity_register"].change_state, TOOLS["record_capacity"].change_state),
                  (ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION))
            check("compliance and a branch leader record; no client reads",
                  (TOOLS["record_capacity"].roles_required, UserRole.CLIENT in TOOLS["read_capacity_register"].roles_required),
                  ({UserRole.COMPLIANCE, UserRole.BRANCH_LEADER}, False))
            terms = {"mandate_id": str(asha.id), "capacity": "pms_discretionary", "agreement_signed_on": (today - timedelta(days=30)).isoformat(),
                     "document": "PMS agreement, file A-12"}
            for role in (UserRole.ADVISER, UserRole.ADMIN):
                await refused(f"not {role.value}", ex(role).preview_change("record_capacity", terms), "Compliance or a branch leader")
            await refused("a licence the firm does not hold", compliance.preview_change("record_capacity", {**terms, "capacity": "research_analyst"}), "the firm holds")
            await refused("no document", compliance.preview_change("record_capacity", {**terms, "document": ""}), "signed agreement")
            await refused("no day", compliance.preview_change("record_capacity", {**terms, "agreement_signed_on": ""}), "YYYY-MM-DD")
            await refused("a day to come", compliance.preview_change("record_capacity", {**terms, "agreement_signed_on": (today + timedelta(days=1)).isoformat()}), "future")
            await refused("another firm's mandate", compliance.preview_change("record_capacity", {**terms, "mandate_id": str(theirs.id)}), "not found")
            shown = {x["label"]: x["value"] for x in (await compliance.preview_change("record_capacity", terms))["rows"]}
            check("the card names the client, what is applied and what changes",
                  (shown["Client"], shown["On record"], shown["Applied now"], shown["Capacity"], shown["Open accounts"]),
                  ("Asha Family", "Not recorded", "Investment Adviser: Client consents to every trade",
                   "Portfolio Manager, discretionary: No per-trade consent", "Asha demat"))
            check("the card wrote nothing", ((await s.execute(select(CapacityRecord))).scalars().all(), asha.constraints), ([], {}))
            await compliance.record_capacity(terms)
            r = await row(asha)
            check("recorded", (r["state"], r["capacity"], r["basis"], r["document"]), ("recorded", "pms_discretionary", "recorded", "PMS agreement, file A-12"))
            check("and is what orders are held to", licences.track_for(firm, asha).key, "pms_discretionary")
            await refused("the same again", compliance.preview_change("record_capacity", {**terms, "reason": "again"}), "Nothing changes")
            second = {**terms, "capacity": "investment_adviser", "document": "IA agreement, file A-19", "agreement_signed_on": today.isoformat()}
            await refused("a change needs its reason", compliance.preview_change("record_capacity", second), "say why")
            await ex(UserRole.BRANCH_LEADER).record_capacity({**second, "reason": "Moved to advice"})
            r = await row(asha)
            check("the latest stands and the first is kept",
                  (r["capacity"], r["records"], [h["capacity"] for h in r["history"]]), ("investment_adviser", 2, ["investment_adviser", "pms_discretionary"]))

            print("\n=== A change raises a review task ===")
            await india_reminders.raise_due(s, firm)
            check("a mandate that predates the register is listed, not tasked", ([t for t in await titles() if "apacity" in t], (await row(ben))["state"]),
                  ([], "not_recorded"))
            fay_home, fay = await client(firm, "Fay")
            fay.created_at = datetime.now(timezone.utc) + timedelta(minutes=1)
            await s.flush()
            await india_reminders.raise_due(s, firm)
            check("a mandate opened since, with none, is", [t for t in await titles() if "apacity" in t], ["India: Capacity not recorded: Fay mandate"])
            task = (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.title.contains("Capacity not recorded")))).scalar_one()
            check("to compliance, on the client", (task.assigned_to, task.household_id), (people[UserRole.COMPLIANCE].id, fay_home.id))
            fay.is_active = False
            await s.flush()
            extra = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=asha.id, name="Asha folio", currency="INR")
            s.add(extra)
            await s.flush()
            r = await row(asha)
            check("a new account makes it due for review", (r["state"], r["changes"]), ("review_due", ["account added: Asha folio"]))
            check("its capacity and what is applied are unchanged", (r["capacity"], r["applied"]), ("investment_adviser", "investment_adviser"))
            first = await india_reminders.raise_due(s, firm)
            again = await india_reminders.raise_due(s, firm)
            check("raised once", ([t["title"] for t in first["tasks"] if "apacity" in t["title"]], again["raised"]),
                  (["India: Capacity review, record 2: Asha mandate: account added: Asha folio"], 0))
            reviewed = {**second, "reason": "Reviewed after a new folio"}
            await compliance.record_capacity(reviewed)
            check("recording it again after the change clears the review", (await row(asha))["state"], "recorded")
            asha.mandate_type = "discretionary"
            extra.status = "closed"
            await s.flush()
            check("a changed type and a closed account both show", (await row(asha))["changes"],
                  ["mandate type advisory to discretionary", "account gone or closed: Asha folio"])
            asha.mandate_type = "advisory"
            extra.status = "active"
            asha.constraints = {**asha.constraints, "service_track": "pms_discretionary"}
            await s.flush()
            r = await row(asha)
            check("a track changed behind the record is not read as recorded", (r["state"], r["basis"], r["changes"]),
                  ("review_due", "on_mandate", ["applied now is Portfolio Manager, discretionary, not Investment Adviser"]))
            asha.constraints = {**asha.constraints, "service_track": "investment_adviser"}
            asha.is_active = False
            await s.flush()
            r = await row(asha)
            check("an ended mandate stays on the register", (r["state"], r["changes"]), ("ended", ["mandate no longer active"]))
            await refused("and takes no new record", compliance.preview_change("record_capacity", reviewed), "not active")

            print("\n=== The demonstration seed ===")
            check("writes nothing outside a demonstration firm", await india_capacity.add(s, firm), 0)
            firm.settings = {**firm.settings, "demonstration": True}
            _, cara = await client(firm, "Cara", track="investment_adviser")
            _, dev = await client(firm, "Dev", track="investment_adviser")
            _, eve = await client(firm, "Eve")
            asha.is_active = True
            await s.flush()
            before = [(a.id, float(a.cash_balance)) for a in (await s.execute(select(Account).order_by(Account.name))).scalars().all()]
            kept = (await row(asha))["document"]
            added = await india_capacity.add(s, firm)
            check("records the seeded tracks, leaving the last by name", (added, (await row(ben))["state"], (await row(cara))["state"], (await row(dev))["state"], (await row(eve))["state"]),
                  (2, "recorded", "recorded", "not_recorded", "not_recorded"))
            check("labelled as invented", (await row(ben))["document"].startswith("Demonstration agreement (invented)"), True)
            check("leaves what a person recorded, and no cash moves",
                  ((await row(asha))["document"], [(a.id, float(a.cash_balance)) for a in (await s.execute(select(Account).order_by(Account.name))).scalars().all()]),
                  (kept, before))
            check("a second run adds nothing", await india_capacity.add(s, firm), 0)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
