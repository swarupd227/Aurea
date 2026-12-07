"""B-565: the advertisement library.

Copy that promises a return cannot be approved; an approval stands to its day or the firm's period and can be withdrawn; what is live is a
person's record, compared with the approved wording; disclosure blocks are versioned; an outside reference is a field nothing requires.
Staff only, each write behind a Confirm card that writes nothing, tasks that block nothing.

Runs against a throwaway SQLite database.

    python -m tests.verify_ad_library
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.aurea_core import ad_approval, ad_library, firm_time, india_deadlines, india_reminders
from app.core.db import Base, utcnow
from app.core.security import UserRole
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.ad_library import AdDisclosureBlock, AdLibraryEvent, AdPlacement
from app.models.engagement import Task
from app.models.governance import LedgerEntry
from app.models.identity import User
from app.models.india_batch_c import AdDecision, AdSubmission
from app.models.tenant import Firm
from seed import india_ad_library

PASS, FAIL = [], []
R = UserRole
WRITES = ("record_ad_approval_step", "set_ad_approval_period", "record_ad_placement", "record_ad_disclosure_block")
PIECE = "Join our evening on planning for retirement. Investments in the securities market are subject to market risks."
# The usual registration disclaimer denies a guarantee, so it is not read as a promise.
DISCLAIMER = ("Registration granted by SEBI, membership of BASL and certification from NISM in no way guarantee performance of the intermediary "
              "or provide any assurance of returns to investors.")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, work, words: str = "") -> None:
    try:
        await work
    except (ExecutorError, ad_approval.AdApprovalError) as exc:
        check(label, words.lower() in str(exc).lower(), True)
        return
    check(label, "accepted", "refused")


async def count(s, model) -> int:
    return (await s.execute(select(func.count()).select_from(model))).scalar_one()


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
        adv = user(firm, "adv@x", "Ari Adviser", R.ADVISER)
        theirs = user(other, "t@x", "Theo Other", R.COMPLIANCE)
        await s.flush()
        comp = ToolExecutors(s, cco.id, R.COMPLIANCE, firm.id)
        mine = ToolExecutors(s, adv.id, R.ADVISER, firm.id)
        today = firm_time.today(firm)
        iso = today.isoformat()

        async def put(title: str, text: str) -> str:
            out = await ad_approval.submit(s, firm, adv, title=title, text=text, channel="website")
            return out["submissions"][0]["id"] if out["submissions"][0]["title"] == title else next(r["id"] for r in out["submissions"] if r["title"] == title)

        async def approve(sid: str, **extra) -> str:
            out = await ad_approval.decide(s, firm, cco, submission_id=sid, decision="approved", reason="Read and approved", **extra)
            return next(r["approval_id"] for r in out["submissions"] if r["id"] == sid)

        async def row(aid: str) -> dict:
            return next(r for r in (await ad_approval.overview(s, firm))["submissions"] if r["approval_id"] == aid)

        print("\n=== A promise of return cannot be approved; other findings are the person's ===")
        promise = await put("Promise", "We give guaranteed returns on every portfolio.")
        await refused("approving a promise is refused", ad_approval.decide(s, firm, cco, submission_id=promise, decision="approved", reason="Fine by me"), "may not approve")
        await refused("its Confirm card is refused too", comp.preview_change("decide_ad_copy", {"submission_id": promise, "decision": "approved", "reason": "Fine by me"}), "may not approve")
        check("nothing was decided", await count(s, AdDecision), 0)
        out = await ad_approval.decide(s, firm, cco, submission_id=promise, decision="rejected", reason="Promises a return")
        check("it can be rejected", out["rejected"], 1)
        flagged = await put("Superlative", "The best planning evening in town. Act now.")
        await approve(flagged)
        check("a superlative and pressure are the person's to weigh", (await ad_approval.overview(s, firm))["approved"], 1)
        disclaimed = await put("Disclaimer", DISCLAIMER)
        await approve(disclaimed)
        check("the registration disclaimer is not read as a promise", ad_approval.promises(firm, DISCLAIMER), [])

        print("\n=== No period is assumed ===")
        sid = await put("Evening", PIECE)
        aid = await approve(sid)
        v = (await row(aid))["validity"]
        check("with no day and no period an approval has no end", (v["state"], v["expires_on"]), ("no_end", None))
        check("live material is not assessed while none is recorded", ((await ad_approval.overview(s, firm))["library"]["live"]), None)

        print("\n=== The firm's period, and a day recorded for one approval ===")
        await refused("an adviser does not set the period", mine.preview_change("set_ad_approval_period", {"days": 90, "reason": "Our policy"}), "Compliance records")
        await refused("a period needs a reason", comp.preview_change("set_ad_approval_period", {"days": 90, "reason": ""}), "reason")
        await refused("a period is a number", comp.preview_change("set_ad_approval_period", {"days": "soon", "reason": "Our policy"}), "number of days")
        card = await comp.preview_change("set_ad_approval_period", {"days": 90, "reason": "Marketing policy v2"})
        check("the card says what it changes and writes nothing", (any(r["label"] == "Period" and "90 days" in r["value"] for r in card["rows"]), await count(s, AdLibraryEvent)), (True, 0))
        await comp.execute("set_ad_approval_period", {"days": 90, "reason": "Marketing policy v2"})
        check("the period gives the approval its day", (await row(aid))["validity"]["expires_on"], (today + timedelta(days=90)).isoformat())
        await refused("a day to stand to is after today", ad_library.prepare_step(s, firm, R.COMPLIANCE, approval_id=aid, kind="review_by", expires_on=iso, reason="Re-reviewed"), "after today")
        await comp.execute("record_ad_approval_step", {"approval_id": aid, "kind": "review_by", "expires_on": (today + timedelta(days=5)).isoformat(), "reason": "Short campaign"})
        check("a day recorded for it stands over the period and reads due", (await row(aid))["validity"]["state"], "due")
        tasks = (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.title.like("%Advertisement re-review: Evening%")))).scalars().all()
        check("a re-review task goes to compliance", (len(tasks), tasks[0].assigned_to == cco.id), (1, True))
        again = await india_reminders.raise_due(s, firm)
        check("the daily job does not raise it twice", [t for t in again["tasks"] if "re-review: Evening" in t["title"]], [])
        check("the countdown shows it", any(i["kind"] == "ad_review" and "Evening" in i["label"] for i in (await india_deadlines.firm_items(s, firm))["items"]), True)
        check("wording due for re-review may be submitted again", (await ad_approval.prepare_submit(s, firm, R.ADVISER, title="Evening again", text=PIECE, channel="website"))["prior"].id, uuid.UUID(sid))

        print("\n=== Expiry ===")
        old = (await s.get(AdDecision, uuid.UUID(aid)))
        s.add(AdLibraryEvent(created_at=utcnow(), firm_id=firm.id, kind="review_by", approval_id=old.id, expires_on=today - timedelta(days=1),
                             reason="Test: the day has passed", recorded_by="test"))
        await s.flush()
        check("past its day it reads expired", (await row(aid))["validity"]["state"], "expired")
        check("an expired approval is not cited", (await ad_approval.verify_citation(s, firm, aid, PIECE))["state"], "expired")
        await refused("a promotional text citing it is refused", ad_approval.gate(s, firm, PIECE, promotional=True, approval_id=aid), "expired")
        await refused("an expired approval is not simply extended", ad_library.prepare_step(s, firm, R.COMPLIANCE, approval_id=aid, kind="review_by",
                                                                                           expires_on=(today + timedelta(days=30)).isoformat(), reason="Carry on"), "submitted again")
        sid2 = await put("Evening, re-reviewed", PIECE)
        aid2 = await approve(sid2, expires_on=(today + timedelta(days=200)).isoformat(), external_reference="DEMO/AD/001")
        r = (await row(aid2))["validity"]
        check("the new approval carries its day and the outside reference", (r["expires_on"], r["external_reference"]["reference"]),
              ((today + timedelta(days=200)).isoformat(), "DEMO/AD/001"))
        check("the replaced approval asks for no further re-review", any(aid[:8] in d["label"] for d in await ad_library.deadline_items(s, firm)), False)
        await refused("a rejection carries no reference", ad_approval.prepare_decision(s, firm, cco, submission_id=await put("Other", "A plain note about our office hours."),
                                                                                      decision="rejected", reason="Not needed", external_reference="X"), "with an approval")
        plain = await put("No reference", "A plain note about how we meet clients.")
        check("an approval needs no outside reference", (await row(await approve(plain)))["validity"]["external_reference"], None)
        await comp.execute("record_ad_approval_step", {"approval_id": aid2, "kind": "external_reference", "reference": "DEMO/AD/002", "issued_by": "Demonstration body"})
        check("a later reference stands", (await row(aid2))["validity"]["external_reference"]["reference"], "DEMO/AD/002")

        print("\n=== Where a piece is live ===")
        base = {"place": "Website, events page", "channel": "website", "seen_on": iso, "evidence": "Screenshot, compliance drive"}
        await refused("a client records nothing", ad_library.prepare_placement(s, firm, R.CLIENT, **base, approval_id=aid2), "Staff record")
        await refused("a place needs words or an approval", ad_library.prepare_placement(s, firm, R.ADVISER, **base), "approval's id")
        await refused("evidence is named", ad_library.prepare_placement(s, firm, R.ADVISER, **{**base, "evidence": ""}, approval_id=aid2), "evidence")
        await refused("a day seen is not in the future", ad_library.prepare_placement(s, firm, R.ADVISER, **{**base, "seen_on": (today + timedelta(days=1)).isoformat()}, approval_id=aid2), "not after today")
        card = await mine.preview_change("record_ad_placement", {**base, "text": PIECE})
        check("the card finds the standing approval from the words and writes nothing",
              (any(r["label"] == "Reads as" and r["value"] == "Approved wording" for r in card["rows"]), await count(s, AdPlacement)), (True, 0))
        got = await mine.execute("record_ad_placement", {**base, "text": PIECE})
        check("recorded as the approved wording, nothing to do", (got["library"]["places"][0]["state"], got["library"]["live"], got["library"]["live_needing_action"]), ("matches", 1, 0))
        got = await mine.execute("record_ad_placement", {**base, "text": PIECE + " Returns are higher with us."})
        check("changed words differ from the approval and raise a task", (got["library"]["places"][0]["state"], any("Live material" in t["title"] for t in got["tasks_raised"])), ("differs", True))
        got = await mine.execute("record_ad_placement", {**base, "approval_id": aid2})
        check("with no words copied it is not compared", got["library"]["places"][0]["state"], "not_compared")
        got = await mine.execute("record_ad_placement", {**base, "place": "Social account", "channel": "social", "text": "Come and see us, we have ideas."})
        check("words no approval covers read as none on file", next(p for p in got["library"]["places"] if p["place"] == "Social account")["state"], "no_approval")
        got = await mine.execute("record_ad_placement", {**base, "place": "social ACCOUNT", "channel": "social", "removed": True})
        check("taking it down is a new record that stands", (got["library"]["live"], await count(s, AdPlacement)), (1, 5))
        await refused("nothing to take down at an unknown place", ad_library.prepare_placement(s, firm, R.ADVISER, **{**base, "place": "Nowhere page"}, removed=True), "Nothing is on file")

        print("\n=== Withdrawal ===")
        await refused("an adviser does not withdraw", mine.preview_change("record_ad_approval_step", {"approval_id": aid2, "kind": "withdraw", "reason": "Changed"}), "Compliance records")
        await refused("a withdrawal needs a reason", comp.preview_change("record_ad_approval_step", {"approval_id": aid2, "kind": "withdraw"}), "reason")
        card = await comp.preview_change("record_ad_approval_step", {"approval_id": aid2, "kind": "withdraw", "reason": "The event is cancelled"})
        check("the card names where it is live", any(r["label"] == "Recorded as live at" and "events page" in r["value"] for r in card["rows"]), True)
        got = await comp.execute("record_ad_approval_step", {"approval_id": aid2, "kind": "withdraw", "reason": "The event is cancelled"})
        check("the live place now needs action, with a task", (got["library"]["places"][0]["state"], got["library"]["live_needing_action"],
                                                             any("approval withdrawn" in t["title"] for t in got["tasks_raised"])), ("withdrawn", 1, True))
        check("a withdrawn approval covers nothing", (await ad_approval.verify_citation(s, firm, aid2, PIECE))["state"], "withdrawn")
        await refused("it is withdrawn once", ad_library.prepare_step(s, firm, R.COMPLIANCE, approval_id=aid2, kind="withdraw", reason="Again"), "already withdrawn")

        print("\n=== Disclosure blocks ===")
        await refused("an adviser records no block", mine.preview_change("record_ad_disclosure_block", {"name": "Market risk", "text": "Some words here.", "document": "Policy"}), "Compliance records")
        await comp.execute("record_ad_disclosure_block", {"name": "Market risk", "text": "Investments in the securities market are subject to market risks.", "document": "Disclosure sheet v1"})
        sid3 = await put("Newsletter", "Our newsletter for the quarter. Investments in the securities market are subject to market risks.")
        aid3 = await approve(sid3)
        check("the text is read as carrying the block", (await row(aid3))["disclosure"], [{"name": "Market risk", "version": 1, "state": "carried"}])
        newer = {"name": "market risk", "text": "Investments in securities are subject to market risks. Read all related documents.", "document": "Disclosure sheet v2"}
        await refused("a new version needs a reason", comp.preview_change("record_ad_disclosure_block", newer), "reason")
        card = await comp.preview_change("record_ad_disclosure_block", {**newer, "reason": "Wording revised"})
        check("the card names the approved pieces left behind", any(r["label"] == "Approved pieces with earlier wording" and "Newsletter" in r["value"] for r in card["rows"]), True)
        got = await comp.execute("record_ad_disclosure_block", {**newer, "reason": "Wording revised"})
        check("version 2 stands and version 1 is kept", ([(b["name"], b["version"]) for b in got["library"]["blocks"]], await count(s, AdDisclosureBlock)), ([("Market risk", 2)], 2))
        check("the approved piece reads earlier wording, with a re-review task",
              ((await row(aid3))["disclosure"][0]["state"], any("Newsletter" in t["title"] and "earlier" in t["title"] for t in got["tasks_raised"])), ("earlier", True))
        check("it is not withdrawn by that: a person decides", (await row(aid3))["validity"]["state"], "current")
        got = await mine.execute("record_ad_placement", {**base, "place": "Old newsletter page", "text": (await s.get(AdSubmission, uuid.UUID(sid3))).body})
        stale = next(p for p in got["library"]["places"] if p["place"] == "Old newsletter page")
        check("a live page with the earlier block needs action", (stale["state"], stale["earlier_blocks"], stale["action"]), ("matches", ["Market risk"], True))
        card = await mine.preview_change("submit_ad_copy", {"title": "Bare", "text": "A short note with nothing else in it.", "channel": "email"})
        check("a submission's card says a block is not in the text", any(r["label"] == "Disclosure blocks" and "not in the text" in r["value"] for r in card["rows"]), True)
        await comp.execute("record_ad_disclosure_block", {"name": "Market risk", "document": "Disclosure sheet v3", "reason": "No longer used", "retire": True})
        check("a retired block is read no more", (await row(aid3))["disclosure"], [])

        print("\n=== Who, and whose ===")
        check("every write pauses for confirmation", [TOOLS[k].change_state for k in WRITES], [ToolChangeState.PAUSE_FOR_CONFIRMATION] * 4)
        check("a client holds none of them", [k for k in WRITES if k in tools_for_role(R.CLIENT)], [])
        check("only compliance holds the approval, period and block tools", [TOOLS[k].roles_required == {R.COMPLIANCE} for k in (WRITES[0], WRITES[1], WRITES[3])], [True] * 3)
        await refused("another firm's approval is not found", ad_library.prepare_step(s, other, R.COMPLIANCE, approval_id=aid3, kind="withdraw", reason="Not ours"), "No approval")
        check("another firm reads an empty library", (await ad_approval.overview(s, other))["library"]["places"], [])
        await refused("a firm outside India has none", ad_library.prepare_period(s, usa, R.COMPLIANCE, days=90, reason="Our policy"), "Indian licence")
        events = {e for e in (await s.execute(select(LedgerEntry.event_type).where(LedgerEntry.firm_id == firm.id))).scalars().all()}
        check("each write is on the ledger", {"ad_library_event", "ad_placement", "ad_disclosure_block"} <= events, True)
        read = await mine.execute("read_ad_approvals", {})
        check("the read says what needs action", "needing action" in read["message"], True)

        print("\n=== The demonstration entries ===")
        check("not written outside India", await india_ad_library.add(s, usa), 0)
        check("not written over what a person recorded", await india_ad_library.add(s, firm), 0)
        demo = Firm(id=uuid.uuid4(), name="Demo seed", slug="in3", jurisdiction="IN", settings={"licences": ["investment_adviser"]})
        s.add(demo)
        await s.flush()
        a2 = user(demo, "a2@x", "Ada", R.ADVISER)
        c2 = user(demo, "c2@x", "Cai", R.COMPLIANCE)
        await s.flush()
        sub = await ad_approval.submit(s, demo, a2, title="Retirement planning evening (demonstration)", channel="email", text=PIECE)
        await ad_approval.decide(s, demo, c2, submission_id=sub["submissions"][0]["id"], decision="approved", reason="Demonstration")
        check("written where the library is empty", await india_ad_library.add(s, demo), 5)
        lib = (await ad_approval.overview(s, demo))["library"]
        check("one place is right and one stale page needs action", (lib["live"], lib["live_needing_action"], lib["period_days"]), (2, 1, 180))
        check("a second run adds nothing", await india_ad_library.add(s, demo), 0)
        check("the other firm's user is untouched", theirs.firm_id, other.id)

    await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
