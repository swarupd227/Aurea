"""Family governance and family-office coverage (B-592).

    python -m tests.verify_family_office

On the demo firm from seed/run.py in a throwaway SQLite file, on one household:
  - a charter is recorded from its document by an adviser or a paraplanner, never compliance, operations or a client; a
    preview writes nothing; a future adoption, no members, a member without a role, another firm's person, no document
    and a cadence out of range are refused; the decision rules are kept in the charter's words;
  - a newer charter stands over the older, which stays on record;
  - a meeting is recorded from its minutes, never a future booking, and needs who attended and what it covered or decided;
  - the next meeting is the last one recorded plus the charter's cadence; no meeting on record, or no cadence, gives no
    date and says why; past it reads overdue;
  - coverage reads each service on file with its evidence or not on file, never none; giving is not kept here; a tax
    return outside the US is not used; an estate document on file turns estate papers on;
  - every record is on the ledger; a client does not read; the tools: a read and two records behind Confirm cards.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid
from datetime import date, timedelta

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_fo_"), "f.db")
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
from app.aurea_core import advisers, family_office, firm_time, markets  # noqa: E402
from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.core.tools import TOOLS, ToolChangeState  # noqa: E402
from app.llm.executors import ExecutorError, ToolExecutors  # noqa: E402
from app.models.client_file import EstateDocument  # noqa: E402
from app.models.enums import UserRole  # noqa: E402
from app.models.family_office import FamilyCharter, FamilyMeeting  # noqa: E402
from app.models.governance import LedgerEntry  # noqa: E402
from app.models.graph import Household, Person  # noqa: E402
from app.models.identity import User  # noqa: E402
from app.models.tenant import Firm  # noqa: E402

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, words: str) -> None:
    try:
        await coro
        check(label, "allowed", "refused")
    except (family_office.FamilyOfficeError, ExecutorError) as exc:
        ok = words in str(exc)
        check(label, ok if ok else str(exc), True)


def status(out: dict, service: str) -> str:
    return next(c["status"] for c in out["coverage"] if c["service"] == service)


async def main() -> int:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    from seed import run as seed_run
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).order_by(Firm.created_at))).scalars().first()
        today = firm_time.today(firm)
        users = (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)))).scalars().all()
        adviser = next(u for u in users if UserRole(u.role) == UserRole.ADVISER)
        ops = next(u for u in users if UserRole(u.role) == UserRole.OPERATIONS)
        comp = next(u for u in users if UserRole(u.role) == UserRole.COMPLIANCE)
        held = await advisers.of_households(s, firm.id)
        hid = next(iter(held))
        h = await s.get(Household, hid)
        people = (await s.execute(select(Person).where(Person.household_id == hid))).scalars().all()
        ex = ToolExecutors(s, adviser.id, adviser.role, firm.id)

        print("\n=== Before anything is recorded ===")
        out = await ex.read_family_office({"household_id": str(hid)})
        check("no charter says it is not the family's absence", (out["charter"], "does not mean" in out["charter_basis"]), (None, True))
        check("no next meeting without a charter", (out["next_meeting"]["due_on"], out["next_meeting"]["basis"]), (None, "no charter on file"))
        check("every service is listed", [c["service"] for c in out["coverage"]], list(family_office.SERVICES))
        check("no service reads none", any(c["status"] == "none" or c["evidence"] == "none" for c in out["coverage"]), False)
        check("governance not on file, with its words", (status(out, "governance"), "does not mean there is none" in
              next(c["evidence"] for c in out["coverage"] if c["service"] == "governance")), ("not_on_file", True))
        check("giving is not kept here", status(out, "giving"), "not_kept_here")
        us = (markets.of_household(firm, h.values) or type("M", (), {"code": None})).code == "US"
        check("a tax return is used only for a US household", status(out, "tax_return") == "not_used", not us)

        print("\n=== Recording a charter ===")
        member = people[0]
        base = {"household_id": str(hid), "adopted_on": (today - timedelta(days=500)).isoformat(), "source_document": "Family charter, signed",
                "members": [{"person_id": str(member.id), "role": "Chair"}, {"name": "An outside trustee", "role": "Independent member"}],
                "decision_rules": ["Distributions above one million need two thirds of the council.", "Each branch has one vote."],
                "meeting_every_months": 6}
        await refused("compliance does not record", family_office.prepare_charter(s, firm, role=comp.role, **base), "adviser or a paraplanner")
        await refused("operations does not record", family_office.prepare_charter(s, firm, role=ops.role, **base), "adviser or a paraplanner")
        await refused("a client does not record", family_office.prepare_charter(s, firm, role=UserRole.CLIENT, **base), "adviser")
        await refused("a future adoption is refused", family_office.prepare_charter(s, firm, role=adviser.role, **{**base, "adopted_on": (today + timedelta(days=2)).isoformat()}),
                      "once it has been adopted")
        await refused("members are needed", family_office.prepare_charter(s, firm, role=adviser.role, **{**base, "members": []}), "members")
        await refused("a member needs a role", family_office.prepare_charter(s, firm, role=adviser.role, **{**base, "members": [{"name": "Somebody"}]}), "role")
        await refused("another firm's person is refused", family_office.prepare_charter(s, firm, role=adviser.role, **{**base, "members": [{"person_id": str(uuid.uuid4()), "role": "Chair"}]}),
                      "not one of this firm's people")
        await refused("a document is needed", family_office.prepare_charter(s, firm, role=adviser.role, **{**base, "source_document": ""}), "Name the document")
        await refused("a cadence out of range is refused", family_office.prepare_charter(s, firm, role=adviser.role, **{**base, "meeting_every_months": 40}), "1 to 36")
        await ex._family_plan("record_family_charter", base)
        check("a preview writes nothing", (await s.execute(select(func.count(FamilyCharter.id)))).scalar(), 0)
        out = await ex.record_family_charter(base)
        ch = out["charter"]
        check("members as the charter names them, an id filled from the person", [(m["name"], m["role"]) for m in ch["members"]],
              [(member.full_name, "Chair"), ("An outside trustee", "Independent member")])
        check("the rules in the charter's words", ch["decision_rules"], base["decision_rules"])
        check("no meeting on record gives no date, and says why", (out["next_meeting"]["due_on"], "does not mean none was held" in out["next_meeting"]["basis"]), (None, True))
        check("governance is now on file", status(out, "governance"), "on_file")
        lines = await ex.record_family_charter({**base, "adopted_on": (today - timedelta(days=100)).isoformat(), "members": '["Elder: Chair", "Heir: Member"]',
                                                "decision_rules": None, "meeting_every_months": None, "source_document": "Charter, second edition"})
        check("a newer charter stands, from lines", [(m["name"], m["role"]) for m in lines["charter"]["members"]], [("Elder", "Chair"), ("Heir", "Member")])
        check("the older stays on record", [c["document"] for c in lines["earlier_charters"]], ["Family charter, signed"])
        check("a charter with no cadence gives no date", lines["next_meeting"]["basis"], "the charter states no cadence")
        out = await ex.record_family_charter({**base, "adopted_on": (today - timedelta(days=50)).isoformat(), "source_document": "Charter, third edition"})

        print("\n=== Meetings ===")
        mt = {"household_id": str(hid), "held_on": (today - timedelta(days=200)).isoformat(), "attendees": ["Elder", "Heir"],
              "covered": "The trust's distributions", "decisions": ["Fund the education trust"], "source_document": "Minutes"}
        await refused("a booking is not a meeting", family_office.prepare_meeting(s, firm, role=adviser.role, **{**mt, "held_on": (today + timedelta(days=5)).isoformat()}),
                      "booking is not a meeting")
        await refused("attendees are needed", family_office.prepare_meeting(s, firm, role=adviser.role, **{**mt, "attendees": []}), "who attended")
        await refused("what it covered or decided is needed", family_office.prepare_meeting(s, firm, role=adviser.role, **{**mt, "covered": None, "decisions": []}),
                      "covered or what it decided")
        await refused("compliance does not record a meeting", family_office.prepare_meeting(s, firm, role=comp.role, **mt), "adviser or a paraplanner")
        out = await ex.record_family_meeting(mt)
        last = today - timedelta(days=200)
        due = family_office.add_months(last, 6)
        check("the next meeting is the last plus the cadence", out["next_meeting"]["due_on"], due.isoformat())
        check("past it reads overdue, by the days", (out["next_meeting"]["overdue"], out["next_meeting"]["days_over"]), (due < today, max((today - due).days, 0)))
        out = await ex.record_family_meeting({**mt, "held_on": (today - timedelta(days=10)).isoformat(), "covered": None})
        check("the latest meeting moves the date", out["next_meeting"]["due_on"], family_office.add_months(today - timedelta(days=10), 6).isoformat())
        check("meetings newest first", [m["held_on"] for m in out["meetings"]], [(today - timedelta(days=10)).isoformat(), last.isoformat()])

        print("\n=== Coverage reads where each service is kept ===")
        before = status(out, "estate_papers")
        if before == "not_on_file":
            s.add(EstateDocument(firm_id=firm.id, person_id=member.id, kind="will", signed_on=today - timedelta(days=30), source_document="Will",
                                 recorded_by="t"))
            await s.flush()
        out = await family_office.for_household(s, hid, firm_id=firm.id)
        row = next(c for c in out["coverage"] if c["service"] == "estate_papers")
        check("an estate document on file turns estate papers on, with its evidence", (row["status"], "document" in row["evidence"]), ("on_file", True))
        check("counts add up", out["on_file"] + out["not_on_file"] + sum(1 for c in out["coverage"] if c["status"] in ("not_kept_here", "not_used")), len(family_office.SERVICES))

        print("\n=== Records, reads and the conversation ===")
        check("every record is on the ledger", (await s.execute(select(func.count(LedgerEntry.id)).where(
            LedgerEntry.event_type.in_(["family_charter_recorded", "family_meeting_recorded"])))).scalar(), 3 + 2)
        check("meetings are added, never edited", (await s.execute(select(func.count(FamilyMeeting.id)))).scalar(), 2)
        await refused("a client does not read", _client_read(), "staff")
        other = Firm(name="Other", slug="other-fo", base_currency=firm.base_currency, jurisdiction=firm.jurisdiction)
        s.add(other)
        await s.flush()
        check("another firm sees nothing", await family_office.for_household(s, hid, firm_id=other.id), None)
        check("a read and two records behind Confirm cards",
              (TOOLS["read_family_office"].change_state, TOOLS["record_family_charter"].change_state, TOOLS["record_family_meeting"].change_state),
              (ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION, ToolChangeState.PAUSE_FOR_CONFIRMATION))
        preview = await ex.preview_change("record_family_meeting", mt)
        check("the Confirm card shows the minutes' words", "Fund the education trust" in str(preview), True)
        msg = (await ex.read_family_office({"household_id": str(hid)}))["message"]
        check("Astra says what is and is not on file", ("On file:" in msg, "someone else may hold it" in msg, "next meeting is due" in msg), (True, True, True))

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


async def _client_read():
    family_office.check_reader(UserRole.CLIENT)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
