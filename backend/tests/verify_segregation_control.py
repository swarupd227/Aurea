"""The segregation control (B-558): the capacity register joined to the trail recorded and the advisory invoices.

Proves that a mandate with nothing recorded is not read as advised (it was, through the applied default); that an adviser's
tools no longer return the flags the page hides from them; that the scheduled run keeps what it found and gives compliance
its tasks once; that an exception becomes a case on the findings register, closed by a second person and not while the
records still show it; and that the demonstration firm shows one exception, with a second run adding nothing.

Run:  python -m tests.verify_segregation_control
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import (audit_findings, capacity_register, compliance_artefacts, distribution_separation as ds, firm_time,
                            segregation_control as sc)
from app.core.db import Base
from app.core.tools import TOOLS
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.billing import BillingRun, Invoice
from app.models.engagement import Task
from app.models.enums import UserRole
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.segregation_control import SegregationRun
from app.models.tenant import Firm
from seed import india_demo

PASS, FAIL = [], []
ENTITY = "Group Distribution Private Limited"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ExecutorError, audit_findings.FindingError) as exc:
        ok = contains.lower() in str(exc).lower()
        check(label, ok or str(exc), True)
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
            nz = Firm(id=uuid.uuid4(), name="Kiwi", slug="kiwi", jurisdiction="NZ", regulator="FMA", base_currency="NZD", settings={})
            s.add_all([firm, nz])
            await s.flush()
            people = {}
            for role in (UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.ADVISER, UserRole.OPERATIONS):
                people[role] = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{role.value}@x", full_name=f"{role.value.title()} Person",
                                    hashed_password="x", role=role)
                s.add(people[role])
            await s.flush()
            today = firm_time.today(firm)

            async def client(name):
                home = Household(id=uuid.uuid4(), firm_id=firm.id, name=f"{name} Family")
                s.add(home)
                await s.flush()
                person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name=f"{name} Rao")
                s.add(person)
                await s.flush()
                mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name=f"{name} mandate", mandate_type="advisory",
                                  suitability={}, constraints={})
                s.add(mandate)
                await s.flush()
                s.add(Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name=f"{name} demat", currency="INR"))
                await s.flush()
                return home, mandate

            def ex(role):
                return ToolExecutors(s, people[role].id, role, firm.id)

            asha_home, asha = await client("Asha")
            ben_home, ben = await client("Ben")
            cara_home, cara = await client("Cara")
            await ds.record_entity(s, firm, UserRole.COMPLIANCE, by="test", name=ENTITY, relationship="subsidiary", holds_arn=True,
                                   arn="ARN-1", document="Group chart, filed")

            async def trail(home, day, **more):
                await ds.record_trail(s, firm, UserRole.COMPLIANCE, by="test", household_id=home.id, entity=ENTITY, statement_on=day,
                                      document="Trail statement, filed", **more)

            for home in (asha_home, ben_home, cara_home):
                await trail(home, today - timedelta(days=40))

            print("\n=== A default is not advice ===")
            c = await ds.check(s, firm)
            check("with nothing recorded, nobody is read as advised or flagged", (c["advised_households"], len(c["flags"])), (0, 0))
            check("each needs its capacity first", (len(c["facts_needed"]), c["households_not_recorded"],
                                                    all("no capacity is recorded" in n["needs"] for n in c["facts_needed"])), (3, 3, True))

            async def capacity(mandate, key):
                await capacity_register.record(s, firm, UserRole.COMPLIANCE, by="test", mandate_id=mandate.id, capacity=key,
                                               agreement_signed_on=today - timedelta(days=100), document=f"Agreement, {mandate.name}")

            await capacity(asha, "investment_adviser")
            await capacity(cara, "pms_discretionary")
            c = await ds.check(s, firm)
            check("only the recorded adviser's client is flagged", [f["household"] for f in c["flags"]], ["Asha Family"])
            check("the unrecorded one still needs the fact, and a recorded portfolio client is neither",
                  [n["household"] for n in c["facts_needed"]], ["Ben Family"])

            print("\n=== The join with advisory invoices ===")
            run = BillingRun(id=uuid.uuid4(), firm_id=firm.id, as_of=today, status="issued", summary={})
            s.add(run)
            await s.flush()
            for mandate, status, kind, amount in ((asha, "issued", "invoice", 1000), (asha, "debited", "invoice", 500),
                                                  (asha, "draft", "invoice", 70), (asha, "credited", "invoice", 90),
                                                  (asha, "issued", "credit_note", -90), (cara, "issued", "invoice", 800)):
                s.add(Invoice(firm_id=firm.id, run_id=run.id, mandate_id=mandate.id, mandate_name=mandate.name, kind=kind, status=status,
                              amount=amount, currency="INR", period_start=today - timedelta(days=120), period_end=today - timedelta(days=30)))
            await s.flush()
            flag = (await sc.view(s, firm))["flags"][0]
            check("the standing advisory bills sit beside it", (flag["advisory_invoices"]["count"], flag["advisory_invoices"]["amount"]), (2, 1500.0))
            check("and it has no case", (flag["case"], [m["mandate"] for m in flag["mandates"]]), (None, ["Asha mandate"]))

            print("\n=== Who reads the flags ===")
            r = await ex(UserRole.ADVISER).execute("read_distribution_separation", {})
            check("an adviser's tool returns no flags, as the page does not", ("check" in r, "flag" in r["message"]), (False, False))
            r = await ex(UserRole.ADVISER).execute("read_licences", {})
            check("nor does their licences read", "separation" in r, False)
            r = await ex(UserRole.COMPLIANCE).execute("read_distribution_separation", {})
            check("compliance's does", (len(r["check"]["flags"]), r["check"]["control"]["without_case"]), (1, 1))
            check("no client reads it", UserRole.CLIENT in TOOLS["read_distribution_separation"].roles_required, False)

            print("\n=== The scheduled run ===")
            check("a firm outside India has no control", (await sc.run(s, nz))["applies"], False)
            done = await sc.run(s, firm)
            check("it keeps what it found and raises a task for each", (done["recorded"], done["raised"]), (True, 2))
            rows = (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.title.contains("Segregation")))).scalars().all()
            check("to compliance, on the client", sorted((t.household_id, t.assigned_to) for t in rows),
                  sorted((h.id, people[UserRole.COMPLIANCE].id) for h in (asha_home, ben_home)))
            again = await sc.run(s, firm)
            check("a second run adds nothing", (again["recorded"], again["raised"]), (False, 0))
            kept = (await s.execute(select(SegregationRun))).scalars().one()
            check("the record", (kept.state, kept.advised, kept.exceptions, kept.needs_fact, kept.rows[0]["invoices"]), ("assessed", 1, 1, 1, 2))
            last = await compliance_artefacts.READERS["in.separation.group_trail"].read(s, firm)
            check("the obligations grid can read the run", last is not None, True)

            print("\n=== An exception becomes a case ===")
            offered = [x for x in await audit_findings.not_carried(s, firm) if x["source_kind"] == "segregation"]
            check("the findings register offers it", [x["title"] for x in offered], [f"Segregation: Asha Family, trail to {ENTITY}"])
            terms = {"source_kind": "segregation", "source_id": offered[0]["source_id"], "owner": "Operations Person",
                     "due_on": (today + timedelta(days=14)).isoformat()}
            await refused("an adviser cannot open it", ex(UserRole.ADVISER).preview_change("record_audit_finding", terms), "compliance")
            card = {x["label"]: x["value"] for x in (await ex(UserRole.COMPLIANCE).preview_change("record_audit_finding", terms))["rows"]}
            check("the card names the source, the owner and what was found",
                  (card["From"], card["Owner"], "2 advisory invoice(s)" in card["Found"]), ("Segregation check", "Operations Person", True))
            await ex(UserRole.COMPLIANCE).record_audit_finding(terms)
            flag = (await sc.view(s, firm))["flags"][0]
            ref = flag["case"]["reference"]
            check("the exception now carries its case", (flag["case"]["state"], flag["case"]["owner"]), ("open", "Operations Person"))
            check("it is no longer offered", [x for x in await audit_findings.not_carried(s, firm) if x["source_kind"] == "segregation"], [])
            await refused("nor opened twice", ex(UserRole.COMPLIANCE).preview_change("record_audit_finding", terms), "already on the register")
            await refused("closing needs remediation evidence",
                          ex(UserRole.BRANCH_LEADER).preview_change("record_finding_step", {"finding": ref, "kind": "closed", "note": "Checked"}),
                          "without remediation evidence")
            await ex(UserRole.COMPLIANCE).record_finding_step({"finding": ref, "kind": "remediation", "note": "Folio moved to the direct plan",
                                                               "document": "Registrar confirmation, file S-1"})
            close = {"finding": ref, "kind": "closed", "note": "Read the confirmation and the statement"}
            await refused("the person who recorded the remediation cannot close",
                          ex(UserRole.COMPLIANCE).preview_change("record_finding_step", close), "second person")
            await refused("nor anyone while the records still show the trail",
                          ex(UserRole.BRANCH_LEADER).preview_change("record_finding_step", close), "records still show")
            await ds.record_entity(s, firm, UserRole.COMPLIANCE, by="test", name=ENTITY, relationship="subsidiary", holds_arn=False,
                                   document="Revised chart, filed")
            await refused("a missing fact does not clear it",
                          ex(UserRole.BRANCH_LEADER).preview_change("record_finding_step", close), "records still show")
            await ds.record_entity(s, firm, UserRole.COMPLIANCE, by="test", name=ENTITY, relationship="subsidiary", holds_arn=True,
                                   arn="ARN-1", document="Group chart, filed")
            await trail(asha_home, today - timedelta(days=5), ceased=True, reason="The statement shows no trail")
            await ex(UserRole.BRANCH_LEADER).record_finding_step(close)
            view = await audit_findings.overview(s, firm, people[UserRole.COMPLIANCE])
            check("closed by the second person", [(f["state"], f["closed_by"]) for f in view["findings"]], [("closed", "branch_leader@x")])
            done = await sc.run(s, firm)
            check("the next run records the change", (done["recorded"], done["exceptions"]), (True, 0))

            print("\n=== The same trail again is a new exception ===")
            await trail(asha_home, today)
            flag = (await sc.view(s, firm))["flags"][0]
            check("with no case, under its own reference", (flag["case"], flag["source_id"] != terms["source_id"]), (None, True))
            check("offered again", len([x for x in await audit_findings.not_carried(s, firm) if x["source_kind"] == "segregation"]), 1)
            await ex(UserRole.COMPLIANCE).record_audit_finding({**terms, "source_id": flag["source_id"]})
            await ds.record_determination(s, firm, UserRole.COMPLIANCE, by="test", entity=ENTITY, determination="outside",
                                          counsel_name="A Counsel", determined_on=today, document="Opinion, filed")
            second = (await audit_findings.overview(s, firm, people[UserRole.COMPLIANCE]))["findings"][0]["reference"]
            await ex(UserRole.COMPLIANCE).record_finding_step({"finding": second, "kind": "remediation", "note": "Counsel's opinion taken",
                                                               "document": "Opinion, filed"})
            await ex(UserRole.BRANCH_LEADER).record_finding_step({**close, "finding": second})
            check("counsel's determination clears it too", (await sc.view(s, firm))["flags"], [])

            print("\n=== The demonstration firm ===")
            demo = await india_demo.build(s)
            view = await sc.view(s, demo)
            check("one exception, from a recorded capacity", (len(view["flags"]), bool(view["flags"][0]["mandates"])), (1, True))
            check("the control has run and has a task for it", (view["control"]["last_run_on"] is not None, len((await s.execute(
                select(Task).where(Task.firm_id == demo.id, Task.title.contains("Segregation exception")))).scalars().all())), (True, 1))
            again = await sc.run(s, demo)
            check("the backfill's step adds nothing a second time", (again["recorded"], again["raised"]), (False, 0))
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
