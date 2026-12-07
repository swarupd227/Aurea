"""B-560: the regulatory change register.

A change is recorded from its document with an owner, read, assessed and turned into a dated procedure update; unread items age,
raise a task and block nothing. Staff only, compliance records, each write behind a Confirm card that writes nothing.

Runs against a throwaway SQLite database.

    python -m tests.verify_regulatory_changes
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.aurea_core import compliance_artefacts, firm_time, india_deadlines, india_reminders
from app.aurea_core import regulatory_changes as engine
from app.core.db import Base
from app.core.security import UserRole
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.engagement import Task
from app.models.governance import LedgerEntry
from app.models.identity import User
from app.models.regulatory_changes import RegulatoryChange, RegulatoryChangeStep
from app.models.tenant import Firm
from seed import india_obligations, india_regulatory_changes

PASS, FAIL = [], []
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, work, words: str = "") -> None:
    try:
        await work
    except (ExecutorError, engine.ChangeError) as exc:
        check(label, words.lower() in str(exc).lower(), True)
        return
    check(label, "accepted", "refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(db, expire_on_commit=False)

    async with Session() as s:
        firm = Firm(id=uuid.uuid4(), name="Demo India", slug="in", jurisdiction="IN", settings={"licences": ["investment_adviser"]})
        other = Firm(id=uuid.uuid4(), name="Other India", slug="in2", jurisdiction="IN", settings={"licences": ["investment_adviser"]})
        usa = Firm(id=uuid.uuid4(), name="Demo US", slug="us", jurisdiction="US", settings={})
        s.add_all([firm, other, usa])
        await s.flush()

        def user(f, email, name, role):
            u = User(id=uuid.uuid4(), firm_id=f.id, email=email, full_name=name, role=role, hashed_password="x")
            s.add(u)
            return u

        cco = user(firm, "cco@x", "Cleo Officer", R.COMPLIANCE)
        ops = user(firm, "ops@x", "Omi Ops", R.OPERATIONS)
        client = user(firm, "cl@x", "Cal Client", R.CLIENT)
        theirs = user(other, "t@x", "Theo Other", R.COMPLIANCE)
        usc = user(usa, "u@x", "Uma Us", R.COMPLIANCE)
        await s.flush()

        ex = ToolExecutors(s, cco.id, R.COMPLIANCE, firm.id)
        today = firm_time.today(firm)

        def ago(n):
            return (today - timedelta(days=n)).isoformat()

        async def count(model, f=firm):
            return (await s.execute(select(func.count()).select_from(model).where(model.firm_id == f.id))).scalar()

        async def card(tool, inputs, who=ex):
            return {r["label"]: r["value"] for r in (await who.preview_change(tool, inputs))["rows"]}

        async def tasks():
            return (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.source == engine.SOURCE)
                                    .order_by(Task.title))).scalars().all()

        print("\n=== Who holds what ===")
        for tool in ("record_regulatory_change", "record_regulatory_change_step"):
            check(f"{tool} stops for confirmation", TOOLS[tool].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
            check(f"{tool} is compliance's", TOOLS[tool].roles_required, {R.COMPLIANCE})
        check("a client holds none of the three",
              [t for t in ("read_regulatory_changes", "record_regulatory_change", "record_regulatory_change_step") if t in tools_for_role(R.CLIENT)], [])
        check("an adviser does not read it", "read_regulatory_changes" in tools_for_role(R.ADVISER), False)

        print("\n=== An empty register ===")
        empty = await ex.read_regulatory_changes({})
        check("not assessed, not a pass", (empty["currency"]["state"], empty["currency"]["oldest_unread_days"]), ("not_assessed", None))
        check("says empty is not nothing changing", "does not mean" in empty["message"], True)

        print("\n=== Recording a change ===")
        args = {"issuer": "sebi", "source_reference": "TEST/CIR/1", "title": "A test circular on records", "issued_on": ago(12),
                "received_on": ago(10), "document": "Compliance share, circulars", "owner": "cleo officer",
                "figures": "in_cert_in_report_hours", "rules": "in.ia.reg19_rationale"}
        shown = await card("record_regulatory_change", args)
        check("the card names the entry, issuer, owner and that it blocks nothing",
              (shown["Their reference"], shown["Issuer"], shown["Owner"], shown["Takes effect"], shown["Blocks"]),
              ("TEST/CIR/1", "SEBI", "Cleo Officer", "No day stated", "Nothing"))
        check("showing it writes nothing", (await count(RegulatoryChange), len(await tasks())), (0, 0))
        await refused("no document", ex.preview_change("record_regulatory_change", {**args, "document": ""}), "filed")
        await refused("no owner", ex.preview_change("record_regulatory_change", {**args, "owner": ""}), "who owns")
        await refused("a client cannot own it", ex.preview_change("record_regulatory_change", {**args, "owner": "cl@x"}), "member of staff")
        await refused("another firm's person cannot own it", ex.preview_change("record_regulatory_change", {**args, "owner": "t@x"}), "member of staff")
        await refused("a future date", ex.preview_change("record_regulatory_change", {**args, "issued_on": ago(-1)}), "future")
        await refused("received before it was dated", ex.preview_change("record_regulatory_change", {**args, "received_on": ago(20)}), "before the day")
        await refused("a rule that is not the firm's", ex.preview_change("record_regulatory_change", {**args, "rules": "us.reg_bi"}), "rulebook")
        await refused("a figure that is not Indian", ex.preview_change("record_regulatory_change", {**args, "figures": "uk_nrb"}), "law figure")
        await refused("operations records nothing", ToolExecutors(s, ops.id, R.OPERATIONS, firm.id).record_regulatory_change(args), "compliance")
        await refused("nor does an adviser", ToolExecutors(s, cco.id, R.ADVISER, firm.id).record_regulatory_change(args), "compliance")
        await refused("a US firm keeps none", ToolExecutors(s, usc.id, R.COMPLIANCE, usa.id).record_regulatory_change({**args, "owner": "u@x"}), "indian licence")

        done = await ex.record_regulatory_change(args)
        ref = done["recorded"]
        check("it gets our reference", ref, f"REG-{today.year}-0001")
        v = done["changes"][0]
        check("unread, ageing from the day it reached the firm", (v["state"], v["unread_days"]), ("unread", 10))
        check("a read task for the owner, with no assumed due day",
              [(t.title.startswith(f"Read {ref}:"), t.assigned_to, t.due_date) for t in await tasks()], [(True, cco.id, None)])
        figure = v["figures"][0]
        check("a linked figure shows counsel's state", figure["counsel"]["state"], "not_reviewed")
        check("and whether it was read before the change", figure["read_before_change"], figure["as_of"] < ago(12))
        check("the linked rule is named", v["rules"][0]["id"], "in.ia.reg19_rationale")
        await refused("the same reference twice", ex.record_regulatory_change(args), "already on the register")
        check("on the ledger", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
            LedgerEntry.firm_id == firm.id, LedgerEntry.event_type == "regulatory_change_recorded"))).scalar(), 1)

        print("\n=== Read, assessed, updated ===")
        step = lambda kind, **kw: {"change": ref, "kind": kind, **kw}
        await refused("no impact before a read", ex.record_regulatory_change_step(step("impact", impact="no_change", note="Nothing changes here")), "record that first")
        await refused("no procedure before an impact", ex.record_regulatory_change_step(step("procedure", procedure="Records", document="Filed here", on=ago(1))), "impact first")
        await refused("read before it was dated", ex.preview_change("record_regulatory_change_step", step("read", on=ago(30))), "before the document")
        shown = await card("record_regulatory_change_step", step("read", on=ago(7)))
        check("the card names who read it and when", (shown["Read by"], shown["Now"]), ("Cleo Officer", "Unread"))
        check("showing it adds no step", await count(RegulatoryChangeStep), 0)
        out = await ex.record_regulatory_change_step(step("read", on=ago(7)))
        check("read, three days after it arrived", (out["changes"][0]["state"], out["changes"][0]["days_to_read"]), ("read", 3))
        await refused("read once", ex.record_regulatory_change_step(step("read", on=ago(6))), "already")
        await refused("the impact is the person's to give", ex.preview_change("record_regulatory_change_step", step("impact", note="Something changes")), "impact is one of")
        await refused("and needs why", ex.preview_change("record_regulatory_change_step", step("impact", impact="no_change")), "what changes")
        await refused("a due day only for an update", ex.preview_change("record_regulatory_change_step", step("impact", impact="no_change", note="Nothing changes", due_on=ago(-5))), "only where")
        impact = step("impact", impact="procedure_change", note="The records procedure changes", on=ago(6), due_on=ago(2))
        shown = await card("record_regulatory_change_step", impact)
        check("the card says a task follows", shown["Task"], "Update the procedure, for the owner")
        out = await ex.record_regulatory_change_step(impact)
        v = out["changes"][0]
        check("pending, past the firm's own day", (v["state"], v["update_due_on"], v["update_overdue"]), ("update_pending", ago(2), True))
        check("a task with that day", [t.due_date.isoformat() for t in await tasks() if t.title.startswith("Update")], [ago(2)])
        await refused("the read cannot be withdrawn under the assessment", ex.record_regulatory_change_step(step("withdraw", step_number=1, note="Wrong day")), "later step")
        await refused("a procedure needs its day", ex.preview_change("record_regulatory_change_step", step("procedure", procedure="Records", document="Filed here")), "day the procedure")
        await refused("and its document", ex.preview_change("record_regulatory_change_step", step("procedure", procedure="Records", on=ago(1))), "filed")
        out = await ex.record_regulatory_change_step(step("procedure", procedure="Records procedure", document="Procedures, v3", on=ago(1)))
        v, c = out["changes"][0], (await engine.overview(s, firm))["currency"]
        check("updated, with the procedure and its date", (v["state"], v["procedures"][0]["on"]), ("updated", ago(1)))
        check("currency counts it", (c["read"], c["unread"], c["updated"], c["needing_update"], c["average_days_to_read"]), (1, 0, 1, 1, 3.0))
        out = await ex.record_regulatory_change_step(step("withdraw", step_number=3, note="Not yet approved"))
        check("a withdrawn update is pending again and stays on file",
              (out["changes"][0]["state"], [x["withdrawn"] for x in out["changes"][0]["steps"]]), ("update_pending", [False, False, True, False]))

        print("\n=== Owner and links ===")
        shown = await card("record_regulatory_change_step", step("owner", owner="Omi Ops", note="Moved to operations"))
        check("the card names before and after", shown["Owner"], "Cleo Officer -> Omi Ops")
        out = await ex.record_regulatory_change_step(step("owner", owner="Omi Ops", note="Moved to operations"))
        check("the open tasks follow the owner", {t.assigned_to for t in await tasks()}, {ops.id})
        out = await ex.record_regulatory_change_step(step("link", figures="in_cert_in_report_hours", rules="in.ia.reg16c_ai"))
        check("links add without repeating", ([r["id"] for r in out["changes"][0]["rules"]], len(out["changes"][0]["figures"])),
              (["in.ia.reg19_rationale", "in.ia.reg16c_ai"], 1))

        print("\n=== Unread items age, raise tasks and block nothing ===")
        second = (await ex.record_regulatory_change({**args, "source_reference": "TEST/CIR/2", "effective_on": ago(1), "rules": "", "figures": ""}))["recorded"]
        third = (await ex.record_regulatory_change({**args, "source_reference": "TEST/CIR/3", "received_on": ago(4)}))["recorded"]
        view = await ex.read_regulatory_changes({})
        check("unread first, the oldest first", [x["reference"] for x in view["changes"]][:2], [second, third])
        check("the oldest unread age, with no target applied", (view["currency"]["oldest_unread_days"], "overdue" in str(view["currency"]["unread"])), (10, False))
        check("in effect and still unread says so", view["changes"][0]["in_effect_and_open"], True)
        items = [i for i in (await india_deadlines.firm_items(s, firm))["items"] if i["kind"] == "regulatory_change"]
        check("the countdown shows each open change", len(items), 3)
        check("from recorded days only", sorted((i["state"], i["due_on"] or "") for i in items),
              sorted([("overdue", ago(2)), ("in_force", ago(1)), ("not_dated", "")]))
        before = len(await tasks())
        await india_reminders.raise_due(s, firm)
        check("the daily job raises no second task",
              (len(await tasks()), (await s.execute(select(func.count()).select_from(Task).where(
                  Task.firm_id == firm.id, Task.source == india_reminders.SOURCE, Task.title.like("%TEST/CIR%")))).scalar()), (before, 0))
        out = await ex.record_regulatory_change_step({"change": third, "kind": "set_aside", "note": "Recorded twice by mistake"})
        check("set aside leaves the counts", (out["changes"][0]["state"], (await engine.overview(s, firm))["currency"]["total"]), ("set_aside", 2))
        await refused("and takes no more steps", ex.record_regulatory_change_step({"change": third, "kind": "read"}), "set aside")

        print("\n=== Reading and firm scope ===")
        for role, who in ((R.BRANCH_LEADER, ops), (R.OPERATIONS, ops), (R.ADMIN, cco)):
            check(f"{role.value} reads", (await ToolExecutors(s, who.id, role, firm.id).read_regulatory_changes({}))["applies"], True)
        await refused("an adviser does not", ToolExecutors(s, cco.id, R.ADVISER, firm.id).read_regulatory_changes({}), "read by")
        await refused("a client does not", ToolExecutors(s, client.id, R.CLIENT, firm.id).read_regulatory_changes({}), "")
        elsewhere = ToolExecutors(s, theirs.id, R.COMPLIANCE, other.id)
        check("another firm sees none", (await elsewhere.read_regulatory_changes({}))["changes"], [])
        await refused("nor adds to this one", elsewhere.record_regulatory_change_step(step("note", note="Not theirs")), "no regulatory change")

        print("\n=== The obligations grid reads it ===")
        reader = compliance_artefacts.READERS["in.change.register"]
        check("its latest step", (await reader.read(s, firm))[1], "Change read, assessed or acted on")
        check("nothing on file elsewhere", await reader.read(s, other), None)
        check("the row is seeded", "in.change.register" in [r[0] for r in india_obligations.ROWS], True)

        print("\n=== Demonstration entries ===")
        check("a firm with its own entries gets none", await india_regulatory_changes.add(s, firm), 0)
        check("a US firm gets none", await india_regulatory_changes.add(s, usa), 0)
        check("an empty register gets three", await india_regulatory_changes.add(s, other), 3)
        check("and none on a second run", await india_regulatory_changes.add(s, other), 0)
        demo = await engine.overview(s, other)
        check("one unread, one pending, one done", [x["state"] for x in demo["changes"]], ["unread", "update_pending", "updated"])
        check("every one says it is invented",
              all(x["title"].startswith("Demonstration (invented)") and x["source_reference"].startswith("DEMO-") for x in demo["changes"]), True)

    await db.dispose()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
