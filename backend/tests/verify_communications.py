"""B-572: advice given outside Astra, its attestation, and retention on communications.

A person records advice given by phone, personal chat or meeting with where the copy is kept; each adviser and paraplanner
attests for themselves; the cycle is the firm's own; records, attestations and client messages say how long they are kept,
and nothing is deleted. Each write sits behind a Confirm card that writes nothing; it blocks nothing; a client reads none of it.

Runs against a throwaway SQLite database.

    python -m tests.verify_communications
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.aurea_core import communications as engine
from app.aurea_core import advice_practice, compliance_artefacts, compliance_program, firm_time, india_reminders, messages
from app.core.db import Base
from app.core.security import UserRole
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.client_experience import Message
from app.models.communications import CommsAttestation, CommsRecord, CommsSetAside
from app.models.engagement import Task
from app.models.enums import MessageAuthor
from app.models.governance import LedgerEntry
from app.models.graph import Household, Mandate, Person
from app.models.identity import User
from app.models.tenant import Firm
from seed import india_communications, india_obligations

PASS, FAIL = [], []
R = UserRole
NAMES = ("read_communications", "record_off_channel_advice", "attest_communications", "set_aside_communication",
         "set_communication_attestation_cycle")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, work, words: str = "") -> None:
    try:
        await work
    except (ExecutorError, engine.CommsError) as exc:
        check(label, words.lower() in str(exc).lower() or str(exc), True)
        return
    check(label, "accepted", "refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(db, expire_on_commit=False)

    async with Session() as s:
        ia = {"licences": ["investment_adviser"]}
        firm = Firm(id=uuid.uuid4(), name="Demo India", slug="in", jurisdiction="IN", settings=dict(ia))
        other = Firm(id=uuid.uuid4(), name="Other India", slug="in2", jurisdiction="IN", settings=dict(ia))
        usa = Firm(id=uuid.uuid4(), name="Demo US", slug="us", jurisdiction="US", settings={})
        s.add_all([firm, other, usa])
        await s.flush()

        def user(f, email, name, role):
            u = User(id=uuid.uuid4(), firm_id=f.id, email=email, full_name=name, role=role, hashed_password="x")
            s.add(u)
            return u

        adv = user(firm, "adv@x", "Asha Adviser", R.ADVISER)
        para = user(firm, "para@x", "Pat Para", R.PARAPLANNER)
        cco = user(firm, "cco@x", "Cleo Officer", R.COMPLIANCE)
        client = user(firm, "cl@x", "Cal Client", R.CLIENT)
        theirs = user(other, "t@x", "Theo Other", R.ADVISER)
        usa_adv = user(usa, "u@x", "Uma Us", R.ADVISER)
        home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Rao household")
        away = Household(id=uuid.uuid4(), firm_id=other.id, name="Elsewhere household")
        s.add_all([home, away])
        await s.flush()
        rao = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Meera Rao")
        s.add(rao)
        await s.flush()
        s.add(Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=rao.id, name="Rao mandate", mandate_type="advisory",
                      suitability={}, constraints={"service_track": "investment_adviser"}))
        await s.flush()
        await india_obligations.add(s, firm)

        def who(u, f=firm):
            return ToolExecutors(s, u.id, u.role, f.id)

        ex = who(adv)
        today = firm_time.today(firm)

        def ago(n):
            return (today - timedelta(days=n)).isoformat()

        async def count(model, f=firm):
            return (await s.execute(select(func.count()).select_from(model).where(model.firm_id == f.id))).scalar()

        async def card(tool, inputs, by=ex):
            return {r["label"]: r["value"] for r in (await by.preview_change(tool, inputs))["rows"]}

        async def tasks():
            return (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.source == india_reminders.SOURCE,
                                                       Task.title.like("%outside Astra%")).order_by(Task.title))).scalars().all()

        async def ledger(event):
            return (await s.execute(select(func.count()).select_from(LedgerEntry).where(
                LedgerEntry.firm_id == firm.id, LedgerEntry.event_type == event))).scalar()

        async def grid_row():
            return next(r for r in await compliance_program.grid(s, firm_id=firm.id) if r["rule_key"] == "in.channel.off_channel")

        print("\n=== Who holds what ===")
        for tool in NAMES[1:]:
            check(f"{tool} stops for confirmation", TOOLS[tool].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
        check("a client holds none of them", [t for t in NAMES if t in tools_for_role(R.CLIENT)], [])
        check("only those who advise record and attest",
              [TOOLS[t].roles_required for t in ("record_off_channel_advice", "attest_communications")], [{R.ADVISER, R.PARAPLANNER}] * 2)
        check("the cycle is compliance's", TOOLS["set_communication_attestation_cycle"].roles_required, {R.COMPLIANCE})

        print("\n=== Nothing on file ===")
        empty = await ex.read_communications({})
        check("says no record is not no advice", "does not mean no advice" in empty["message"], True)
        check("no cycle, so no due day", (empty["cycle"], empty["people"][0]["state"], empty["people"][0]["due_on"]), (None, "no_cycle", None))
        check("an adviser sees their own row only", [p["name"] for p in empty["people"]], ["Asha Adviser"])
        check("compliance sees everyone who advises", sorted(p["name"] for p in (await who(cco).read_communications({}))["people"]),
              ["Asha Adviser", "Pat Para"])
        check("the obligation row reads the module and finds nothing", ((await grid_row())["module"], (await grid_row())["state"]),
              ("Communications record", "none"))

        print("\n=== Recording advice given outside Astra ===")
        args = {"household_id": str(home.id), "channel": "phone", "happened_on": ago(10),
                "advised": "Told them to hold the debt fund until March", "stored_form": "recording",
                "stored_at": "Compliance share, calls, December"}
        shown = await card("record_off_channel_advice", args)
        check("the card shows the words and where the copy is", (shown["Advised"], shown["Kept at"], shown["Given by"], shown["Advice file"]),
              (args["advised"], args["stored_at"], "Asha Adviser", "Not tied"))
        check("missing paperwork is shown, not refused", shown["Paperwork before advice"].startswith("Incomplete"), True)
        check("showing it writes nothing", await count(CommsRecord), 0)
        bad = lambda **kw: ex.preview_change("record_off_channel_advice", {**args, **kw})
        await refused("no place for the copy", bad(stored_at=""), "kept")
        await refused("no words", bad(advised=""), "what was advised")
        await refused("a day ahead", bad(happened_on=ago(-1)), "given, not what is planned")
        await refused("an unknown channel", bad(channel="pigeon"), "one of")
        await refused("another firm's client", bad(household_id=str(away.id)), "name the client")
        await refused("a recommendation not on file", bad(recommendation_id=str(uuid.uuid4())), "advice file")
        await refused("a colleague nobody knows", bad(given_by="Nobody"), "no single")
        await refused("compliance records no advice", who(cco).record_off_channel_advice(args), "adviser or paraplanner")
        await refused("a US firm keeps none", who(usa_adv, usa).record_off_channel_advice(args), "indian licence")

        done = await ex.record_off_channel_advice(args)
        v = done["records"][0]
        check("our reference", done["recorded"], f"COM-{today.year}-0001")
        years = done["retention"]["years"]
        check("kept for the assumed period from the day recorded",
              (v["keep_until"], done["retention"]["assumed"], done["retention"]["deletes"]),
              (advice_practice.keep_until(today, years).isoformat(), True, False))
        check("on the ledger", await ledger("off_channel_advice_recorded"), 1)
        await refused("the same twice", ex.record_off_channel_advice(args), "already on record")
        check("the obligation row reads it", ((await grid_row())["state"], (await grid_row())["artefact"]["said"]),
              ("current", "Advice outside Astra recorded"))
        mine = await ex.read_communications({"household_id": str(home.id)})
        check("one client's records carry no attestation", (len(mine["records"]), mine["people"], mine["attestations_shown"]), (1, [], False))

        print("\n=== Attesting ===")
        att = {"answer": "all_recorded", "period_from": ago(30), "period_to": ago(1)}
        shown = await card("attest_communications", att)
        check("the card shows the answer and the count", (shown["Your answer"], shown["Your records for the period"]),
              ("All of it is on record", "1"))
        check("showing it writes nothing", await count(CommsAttestation), 0)
        await refused("none given, with a record on file", ex.attest_communications({**att, "answer": "none_given"}), "not so")
        await refused("all recorded, with none on file", who(para).attest_communications(att), "no record")
        await refused("not all says what", ex.attest_communications({**att, "answer": "not_all"}), "not on record")
        await refused("a period not yet passed", ex.attest_communications({**att, "period_to": ago(-1)}), "passed")
        await refused("the first period is given", ex.attest_communications({"answer": "all_recorded"}), "first day")
        await refused("compliance attests for nobody", who(cco).attest_communications(att), "themselves")
        done = await ex.attest_communications(att)
        first = done["recorded"]
        check("recorded and kept", (first, done["attestations"][0]["keep_until"] is not None), (f"ATT-{today.year}-0001", True))
        await refused("no overlap", ex.attest_communications(att), "overlap")
        await ex.record_off_channel_advice({**args, "happened_on": ago(5), "advised": "Suggested topping up the reserve"})
        check("a record added after is shown", (await ex.read_communications({}))["attestations"][0]["added_since"], 1)

        print("\n=== The firm's own cycle, and tasks ===")
        await refused("an adviser sets no cycle", ex.set_communication_attestation_cycle({"months": 3, "source": "Policy", "reason": "x y z"}), "compliance")
        boss = who(cco)
        await refused("no source", boss.set_communication_attestation_cycle({"months": 3, "reason": "Adopted"}), "document")
        shown = await card("set_communication_attestation_cycle", {"months": 1, "source": "Comms policy 4", "reason": "Adopted"}, boss)
        check("the card shows before and after", (shown["Attestation cycle"], shown["Now"]), ("every 1 months", "none recorded"))
        check("showing it records nothing", engine.cycle(firm), None)
        await boss.set_communication_attestation_cycle({"months": 1, "source": "Comms policy 4", "reason": "Adopted"})
        seen = {p["name"]: p for p in (await boss.read_communications({}))["people"]}
        check("never attested is due a cycle after the cycle was recorded",
              (seen["Pat Para"]["attested_to"], seen["Pat Para"]["due_on"]),
              (None, engine.profile_refresh.due_day(today, 1).isoformat()))
        check("an attestation moves the due day", seen["Asha Adviser"]["due_on"],
              engine.profile_refresh.due_day(date.fromisoformat(ago(1)), 1).isoformat())
        old = await who(para).attest_communications({"answer": "not_all", "period_from": ago(120), "period_to": ago(60),
                                                     "exceptions": "Two calls from the road are not written up"})
        check("an old period reads overdue", old["people"][0]["state"], "overdue")
        await india_reminders.raise_due(s, firm)
        got = {t.title: t.assigned_to for t in await tasks()}
        check("a late attestation is its person's task, a not-all is compliance's",
              sorted((("Attest" in t), a) for t, a in got.items()), sorted([(True, para.id), (False, cco.id)]))
        await india_reminders.raise_due(s, firm)
        check("raised once", len(await tasks()), 2)
        check("and nothing is blocked: advice can still be recorded",
              (await who(para).record_off_channel_advice({**args, "advised": "Said to wait for the maturity"}))["recorded"],
              f"COM-{today.year}-0003")

        print("\n=== Set aside, never edited ===")
        ref = f"COM-{today.year}-0001"
        await refused("not another person's", who(para).set_aside_communication({"reference": ref, "reason": "Wrong client chosen"}), "not yours")
        await refused("needs a reason", ex.set_aside_communication({"reference": ref}), "why")
        shown = await card("set_aside_communication", {"reference": ref, "reason": "Wrong client chosen"})
        check("the card says the entry is kept", shown["The entry"], "Kept, marked set aside")
        check("showing it sets nothing aside", await count(CommsSetAside), 0)
        await ex.set_aside_communication({"reference": ref, "reason": "Wrong client chosen"})
        rows = {r["reference"]: r for r in (await ex.read_communications({}))["records"]}
        check("kept and marked", (rows[ref]["set_aside"]["reason"], await count(CommsRecord)), ("Wrong client chosen", 3))
        await refused("not twice", boss.set_aside_communication({"reference": ref, "reason": "Wrong client chosen"}), "already")
        out = await boss.set_aside_communication({"reference": old["recorded"], "reason": "Recorded against the wrong period"})
        check("compliance may set aside another's", out["counts"]["exceptions"], 0)

        print("\n=== Reading, firm scope and messages ===")
        await refused("a client reads none", who(client).read_communications({}), "read by")
        elsewhere = who(theirs, other)
        check("another firm sees none", (await elsewhere.read_communications({}))["records"], [])
        await refused("nor this firm's household", elsewhere.read_communications({"household_id": str(home.id)}), "access denied")
        s.add(Message(firm_id=firm.id, household_id=home.id, author_role=MessageAuthor.ADVISER, author_name="Asha Adviser",
                      body="Your statement is ready"))
        await s.flush()
        thread = await ex.read_messages({"household_id": str(home.id)})
        check("a staff read says how long a message is kept",
              (thread["messages"][0]["keep_until"] is not None, thread["retention"]["years"]), (True, years))
        row = (await messages.thread(s, firm.id, home.id))[0]
        check("a read with no firm, as the client's is, carries nothing", "keep_until" in messages.view(row), False)
        check("a US firm's messages carry none", "keep_until" in messages.view(row, usa), False)
        check("the grid row reader finds nothing elsewhere", await compliance_artefacts.READERS["in.channel.off_channel"].read(s, other), None)

        print("\n=== Demonstration entries ===")
        from app.aurea_core import advisers

        original = advisers.adviser_of

        async def theirs_is(session, firm_id, household_id):
            return theirs if firm_id == other.id else await original(session, firm_id, household_id)

        advisers.adviser_of = theirs_is
        try:
            user(other, "c2@x", "Cy Compliance", R.COMPLIANCE)
            await s.flush()
            check("a firm with its own entries gets none", await india_communications.add(s, firm), 0)
            check("a US firm gets none", await india_communications.add(s, usa), 0)
            check("an empty firm gets three", await india_communications.add(s, other), 3)
            check("and none on a second run", await india_communications.add(s, other), 0)
        finally:
            advisers.adviser_of = original
        demo = await engine.overview(s, other, "compliance")
        check("invented, and says so", all(r["advised"].startswith("Demonstration (invented)") and r["stored_at"].startswith("Invented")
                                            for r in demo["records"]), True)
        check("a stated cycle and one overdue person", (demo["cycle"]["months"], demo["counts"]["overdue"]), (3, 1))

    await db.dispose()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
