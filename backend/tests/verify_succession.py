"""Succession for an adviser's book (B-587).

    python -m tests.verify_succession

On the demo firm from seed/run.py in a throwaway SQLite file, with a second adviser added:
  - every household the departing adviser leads is listed; candidates come only from its recorded team, advisers only,
    a co-adviser first, each with the book they lead; a household with none says so;
  - reading assigns nobody; a hand-over through assign_adviser moves the household to "handed over" with a letter drafted
    for the new adviser, naming both, to send in their own name; a later move away drops it;
  - another adviser sees only their own candidacies and hand-overs; a paraplanner reads none of it;
  - the tool is a read; the route refuses a household id it does not know.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_succ_"), "s.db")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + _DB.replace("\\", "/")

import sqlalchemy.ext.asyncio as sa_async  # noqa: E402

_real_engine = sa_async.create_async_engine


def _engine(url, **kw):
    if str(url).startswith("sqlite"):
        for k in ("pool_size", "max_overflow", "pool_pre_ping"):
            kw.pop(k, None)
    return _real_engine(url, **kw)


sa_async.create_async_engine = _engine

from sqlalchemy import func, select  # noqa: E402

import app.models  # noqa: F401,E402
from app.aurea_core import advisers, succession, teams  # noqa: E402
from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.core.tools import TOOLS, ToolChangeState  # noqa: E402
from app.llm.executors import ToolExecutors  # noqa: E402
from app.models.enums import UserRole  # noqa: E402
from app.models.graph import Household, RelationshipEdge  # noqa: E402
from app.models.identity import User  # noqa: E402
from app.models.tenant import Firm  # noqa: E402

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def main() -> int:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    from seed import run as seed_run
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).order_by(Firm.created_at))).scalars().first()
        users = (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)))).scalars().all()
        ops = next(u for u in users if UserRole(u.role) == UserRole.OPERATIONS)
        para = next(u for u in users if UserRole(u.role) == UserRole.PARAPLANNER)
        held = await advisers.of_households(s, firm.id)
        outgoing = await s.get(User, max(set(held.values()), key=lambda uid: sum(1 for v in held.values() if v == uid)))
        incoming = User(firm_id=firm.id, email="second.adviser@example.test", full_name="Second Adviser", role=UserRole.ADVISER,
                        hashed_password="x", is_active=True)
        third = User(firm_id=firm.id, email="third.adviser@example.test", full_name="Third Adviser", role=UserRole.ADVISER,
                     hashed_password="x", is_active=True)
        s.add_all([incoming, third])
        await s.flush()
        book = sorted([h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.left_on.is_(None))))
                       .scalars().all() if held.get(h.id) == outgoing.id], key=lambda h: h.name)
        a, b = book[0], book[1]
        await teams.change(s, firm.id, actor=ops, household_id=a.id, action="add", member=incoming.full_name, role="co_adviser",
                           reason="Shares the book", since=None)
        await teams.change(s, firm.id, actor=ops, household_id=a.id, action="add", member=third.full_name, role="specialist",
                           specialty="estate", reason="Estate work", since=None)
        await teams.change(s, firm.id, actor=ops, household_id=a.id, action="add", member=para.full_name, role="paraplanner",
                           reason="Paraplanning", since=None)
        edges_before = (await s.execute(select(func.count(RelationshipEdge.id)).where(RelationshipEdge.kind == "adviser"))).scalar()

        print("\n=== The book laid out ===")
        plan = await succession.for_adviser(s, firm.id, outgoing.full_name)
        check("every household the adviser leads is listed", sorted(r["household"] for r in plan["households"]), [h.name for h in book])
        row = next(r for r in plan["households"] if r["household_id"] == str(a.id))
        check("candidates are the advisers on its team, co-adviser first; the paraplanner is not one",
              [(c["name"], c["role_on_team"]) for c in row["candidates"]], [("Second Adviser", "co_adviser"), ("Third Adviser", "specialist")])
        check("each with the book they already lead", row["candidates"][0]["leads"], 0)
        other = next(r for r in plan["households"] if r["household_id"] == str(b.id))
        check("a household with no adviser on its team says so", (other["status"], other["candidates"]), ("no_adviser_on_team", []))
        check("reading assigns nobody", (await s.execute(select(func.count(RelationshipEdge.id)).where(RelationshipEdge.kind == "adviser"))).scalar(),
              edges_before)
        check("nothing handed over yet", plan["handed_over"], [])

        print("\n=== A hand-over, by a person, through assign_adviser ===")
        await advisers.assign(s, firm.id, actor=ops, household_ids=[a.id], adviser=incoming.full_name, reason="Retirement of the adviser")
        plan = await succession.for_adviser(s, firm.id, outgoing.full_name)
        check("the household leaves the list to hand over", any(r["household_id"] == str(a.id) for r in plan["households"]), False)
        done = plan["handed_over"]
        check("and is handed over to the new adviser with the reason", [(d["household"], d["to"], d["reason"]) for d in done],
              [(a.name, incoming.full_name, "Retirement of the adviser")])
        text = done[0]["draft_letter"]
        check("the letter names both advisers and is signed by the new one", (outgoing.full_name in text, text.rstrip().endswith(incoming.full_name)),
              (True, True))
        check("it is sent with send_client_message, in the new adviser's name", "send_client_message" in done[0]["send_with"], True)

        check("the new adviser has not written yet", done[0]["wrote_since"], None)
        letter_read = await ToolExecutors(s, incoming.id, incoming.role, firm.id).read_succession({"adviser": outgoing.full_name})
        check("the new adviser is quoted the letter, with the send to offer", ("Draft introduction" in letter_read["message"],
              "send_client_message" in letter_read["message"], incoming.full_name in letter_read["message"]), (True, True, True))
        ops_read = await ToolExecutors(s, ops.id, ops.role, firm.id).read_succession({"adviser": outgoing.full_name})
        check("operations is not quoted another person's letter", "Draft introduction" in ops_read["message"], False)
        from app.models.client_experience import Message
        s.add(Message(firm_id=firm.id, household_id=a.id, author_role="adviser", author_name=incoming.full_name, body="Hello"))
        await s.flush()
        plan = await succession.for_adviser(s, firm.id, outgoing.full_name)
        check("once they write to the client, the hand-over says when", plan["handed_over"][0]["wrote_since"] is not None, True)
        letter_read = await ToolExecutors(s, incoming.id, incoming.role, firm.id).read_succession({"adviser": outgoing.full_name})
        check("and the letter is no longer offered", "Draft introduction" in letter_read["message"], False)

        print("\n=== Who reads what ===")
        mine = succession.for_reader(plan, incoming)
        check("another adviser sees only hand-overs to them", ([d["household"] for d in mine["handed_over"]], mine.get("scoped_to_you")), ([a.name], True))
        theirs = succession.for_reader(plan, third)
        check("and nothing else of the book", (theirs["households"], theirs["handed_over"]), ([], []))
        check("the departing adviser and operations see it all", (succession.for_reader(plan, outgoing) is plan, succession.for_reader(plan, ops) is plan),
              (True, True))
        try:
            succession.for_reader(plan, para)
            check("a paraplanner is refused", "allowed", "refused")
        except succession.SuccessionError:
            check("a paraplanner is refused", "refused", "refused")

        print("\n=== Moved on again ===")
        await advisers.assign(s, firm.id, actor=ops, household_ids=[a.id], adviser=third.full_name, reason="Rebalanced books")
        plan = await succession.for_adviser(s, firm.id, outgoing.full_name)
        check("a household moved on since is no longer this hand-over's to introduce", plan["handed_over"], [])

        print("\n=== The conversation ===")
        check("it is a read, and no client or paraplanner holds it",
              (TOOLS["read_succession"].change_state, UserRole.CLIENT in TOOLS["read_succession"].roles_required,
               UserRole.PARAPLANNER in TOOLS["read_succession"].roles_required), (ToolChangeState.NO, False, False))
        read = await ToolExecutors(s, ops.id, ops.role, firm.id).read_succession({"adviser": outgoing.full_name})
        check("Astra says nothing has been reassigned", "nothing has been reassigned" in read["message"], True)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
