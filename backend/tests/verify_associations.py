"""B-566: the association and referral register.

An arrangement with a content creator, referrer, product maker or platform is recorded from its document, reviewed on the day a
person gave, changed or ended by later steps, and read by the conflicts inventory. Staff only, compliance records, each write
behind a Confirm card that writes nothing; it blocks nothing and calls nothing permitted.

Runs against a throwaway SQLite database.

    python -m tests.verify_associations
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.aurea_core import associations as engine
from app.aurea_core import compliance_artefacts, compliance_program, firm_time, india_deadlines, india_reminders
from app.core.db import Base
from app.core.security import UserRole
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.associations import Association, AssociationStep
from app.models.engagement import Task
from app.models.governance import LedgerEntry
from app.models.identity import User
from app.models.tenant import Firm
from seed import india_associations, india_obligations

PASS, FAIL = [], []
R = UserRole
TOOL_NAMES = ("read_associations", "record_association", "record_association_step")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, work, words: str = "") -> None:
    try:
        await work
    except (ExecutorError, engine.AssociationError) as exc:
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
        await india_obligations.add(s, firm)

        ex = ToolExecutors(s, cco.id, R.COMPLIANCE, firm.id)
        today = firm_time.today(firm)

        def ago(n):
            return (today - timedelta(days=n)).isoformat()

        async def count(model, f=firm):
            return (await s.execute(select(func.count()).select_from(model).where(model.firm_id == f.id))).scalar()

        async def card(tool, inputs, who=ex):
            return {r["label"]: r["value"] for r in (await who.preview_change(tool, inputs))["rows"]}

        async def fact(key):
            return next(c["fact"] for c in await compliance_program.conflicts(s, firm_id=firm.id) if c["conflict_key"] == key)

        async def reviews():
            return [i for i in (await india_deadlines.firm_items(s, firm))["items"] if i["kind"] == "association_review"]

        async def review_tasks():
            return (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.source == india_reminders.SOURCE,
                                                       Task.title.like("%arrangement with%")).order_by(Task.title))).scalars().all()

        print("\n=== Who holds what ===")
        for tool in TOOL_NAMES[1:]:
            check(f"{tool} stops for confirmation", TOOLS[tool].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
            check(f"{tool} is compliance's", TOOLS[tool].roles_required, {R.COMPLIANCE})
        check("a client holds none of the three", [t for t in TOOL_NAMES if t in tools_for_role(R.CLIENT)], [])
        check("an adviser does not read it", "read_associations" in tools_for_role(R.ADVISER), False)

        print("\n=== An empty register ===")
        empty = await ex.read_associations({})
        check("not assessed", empty["state"], "not_assessed")
        check("says empty is not none", "does not mean" in empty["message"], True)
        check("the conflicts say not assessed", [await fact(k) for k in ("in.referral_arrangements", "in.platform_revenue_share")],
              ["Not assessed: nothing on the association register"] * 2)

        print("\n=== Recording ===")
        args = {"party": "A Test Channel", "kind": "content_creator", "agreed_on": ago(40), "registration": "states_none",
                "form": "promotion", "payment": "fixed", "payment_terms": "A fixed fee per post", "review_on": ago(-5),
                "document": "Compliance share, agreements"}
        shown = await card("record_association", args)
        check("the card shows the terms and that counsel has not read the forms",
              (shown["With"], shown["Registration"], shown["Payment terms"], shown["Permitted forms"], shown["Blocks"]),
              ("A Test Channel", "Document states none", "A fixed fee per post", "Not read by counsel", "Nothing"))
        check("showing it writes nothing", await count(Association), 0)
        bad = lambda **kw: ex.preview_change("record_association", {**args, **kw})
        await refused("no document", bad(document=""), "document")
        await refused("a stated registration is quoted", bad(registration="stated"), "as the document states")
        await refused("no quote without one", bad(registration_detail="INA000000000"), "only where")
        await refused("a payment needs its terms", bad(payment_terms=""), "own words")
        await refused("no terms where nothing is paid", bad(payment="none"), "only where")
        await refused("an unknown form", bad(form="tips"), "one of")
        await refused("a document dated ahead", bad(agreed_on=ago(-1)), "future")
        await refused("a review before it was dated", bad(review_on=ago(50)), "before the day")
        await refused("operations records nothing", ToolExecutors(s, ops.id, R.OPERATIONS, firm.id).record_association(args), "compliance")
        await refused("a US firm keeps none", ToolExecutors(s, usc.id, R.COMPLIANCE, usa.id).record_association(args), "indian licence")

        done = await ex.record_association(args)
        ref = done["recorded"]
        check("it gets our reference", ref, f"ASC-{today.year}-0001")
        v = done["associations"][0]
        check("active, marked to read, review near", (v["state"], v["to_read"], v["review_state"]), ("active", True, "due_soon"))
        check("on the ledger", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
            LedgerEntry.firm_id == firm.id, LedgerEntry.event_type == "association_recorded"))).scalar(), 1)
        await refused("the same arrangement twice", ex.record_association(args), "already on the register")

        print("\n=== It feeds the conflicts inventory ===")
        check("referral arrangements read it", await fact("in.referral_arrangements"),
              "Active arrangements on file: 1. Paid: 1. Ended: 0. No registration on the document: 1")
        check("platform revenue share does not", await fact("in.platform_revenue_share"), "Not assessed: nothing on the association register")
        platform = (await ex.record_association({"party": "A Test Platform", "kind": "platform", "agreed_on": ago(10),
                                                 "registration": "not_stated", "form": "revenue_share", "payment": "revenue_share",
                                                 "payment_terms": "A share of platform revenue", "document": "Compliance share"}))["recorded"]
        check("until a platform is recorded", await fact("in.platform_revenue_share"), "Active arrangements on file: 1. Paid: 1. Ended: 0")
        row = next(r for r in await compliance_program.grid(s, firm_id=firm.id) if r["rule_key"] == "in.associations.register")
        check("the obligations grid reads the register", (row["module"], row["state"]), ("Association register", "current"))

        print("\n=== The review is in the calendar ===")
        items = await reviews()
        check("countdown shows each active one, only recorded days",
              sorted((i["state"], i["due_on"] or "") for i in items), [("due_soon", ago(-5)), ("not_dated", "")])
        await india_reminders.raise_due(s, firm)
        check("compliance gets one task", [(t.due_date.isoformat(), t.assigned_to) for t in await review_tasks()], [(ago(-5), cco.id)])
        await india_reminders.raise_due(s, firm)
        check("and not a second", len(await review_tasks()), 1)
        title = (await review_tasks())[0].title
        check("the title leads with the entry and the day", title.startswith(f"India: Review {ref} on {ago(-5)}:"), True)

        step = lambda kind, **kw: {"association": ref, "kind": kind, **kw}
        review = step("review", on=ago(1), note="Posts read: education only", document="Review note, compliance share", next_review_on=ago(-90))
        shown = await card("record_association_step", review)
        check("the card names the day and the next one", ("Reviewed on" in shown, shown["Next review"] != "No day set"), (True, True))
        check("showing it adds no step", await count(AssociationStep), 0)
        await refused("a review needs its document", ex.record_association_step({**review, "document": ""}), "document")
        await refused("and what was found", ex.record_association_step({**review, "note": ""}), "found")
        await refused("next review after this one", ex.record_association_step({**review, "next_review_on": ago(3)}), "after")
        out = await ex.record_association_step(review)
        check("the next review moves", (out["associations"][0]["review_on"], out["associations"][0]["reviewed_on"]), (ago(-90), ago(1)))
        out = await ex.record_association_step(step("review", note="Reviewed again", document="Review note 2"))
        check("a review with no next day leaves none", (out["associations"][0]["review_on"], out["associations"][0]["review_state"]), (None, "not_set"))
        out = await ex.record_association_step(step("withdraw", step_number=2, note="Recorded in error"))
        check("withdrawing it restores the day", out["associations"][0]["review_on"], ago(-90))

        print("\n=== Changed and ended ===")
        await refused("nothing differs", ex.record_association_step(step("change", payment="fixed", note="No change", document="Addendum")), "nothing given differs")
        change = step("change", registration="stated", registration_detail="As the addendum states: registration TEST-1",
                      payment="none", note="New addendum signed", document="Addendum, compliance share")
        shown = await card("record_association_step", change)
        check("the card shows before and after", shown["Payment"], "Fixed fee -> No payment")
        out = await ex.record_association_step(change)
        v = out["associations"][0]
        check("the terms stand as changed", (v["registration"], v["payment"], v["payment_terms"], v["to_read"]), ("stated", "none", None, False))
        check("the first record is not edited", (await s.execute(select(Association.payment).where(Association.reference == ref))).scalar(), "fixed")
        await refused("end needs its day", ex.record_association_step(step("end", note="Stopped working together")), "day it ended")
        out = await ex.record_association_step(step("end", on=ago(0), note="Stopped working together"))
        v = out["associations"][0]
        check("ended, with no review owed", (v["state"], v["ended_on"], v["review_state"]), ("ended", ago(0), None))
        await refused("nothing more is reviewed", ex.record_association_step(review), "has ended")
        check("and it leaves the calendar", len(await reviews()), 1)
        check("the conflict counts it as ended", await fact("in.referral_arrangements"),
              "Active arrangements on file: 0. Paid: 0. Ended: 1")
        out = await ex.record_association_step({"association": platform, "kind": "set_aside", "note": "Recorded by mistake"})
        check("set aside leaves the conflict", await fact("in.platform_revenue_share"), "Not assessed: nothing on the association register")

        print("\n=== Reading and firm scope ===")
        for role, who in ((R.BRANCH_LEADER, ops), (R.OPERATIONS, ops), (R.ADMIN, cco)):
            check(f"{role.value} reads", (await ToolExecutors(s, who.id, role, firm.id).read_associations({}))["applies"], True)
        await refused("an adviser does not", ToolExecutors(s, cco.id, R.ADVISER, firm.id).read_associations({}), "read by")
        await refused("a client does not", ToolExecutors(s, client.id, R.CLIENT, firm.id).read_associations({}), "")
        elsewhere = ToolExecutors(s, theirs.id, R.COMPLIANCE, other.id)
        check("another firm sees none", (await elsewhere.read_associations({}))["associations"], [])
        await refused("nor adds to this one", elsewhere.record_association_step(step("note", note="Not theirs")), "no single arrangement")
        check("the grid row reader finds nothing there", await compliance_artefacts.READERS["in.associations.register"].read(s, other), None)

        print("\n=== Demonstration entries ===")
        check("a firm with its own entries gets none", await india_associations.add(s, firm), 0)
        check("a US firm gets none", await india_associations.add(s, usa), 0)
        check("an empty register gets three", await india_associations.add(s, other), 3)
        check("and none on a second run", await india_associations.add(s, other), 0)
        demo = await engine.overview(s, other)
        check("one near, one overdue, one ended", [(x["state"], x["review_state"]) for x in demo["associations"]],
              [("active", "overdue"), ("active", "due_soon"), ("ended", None)])
        check("every one says it is invented",
              all(x["party"].startswith("Demonstration (invented)") and x["document"].startswith("Invented") for x in demo["associations"]), True)

    await db.dispose()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
