"""Signals that may be a life event (B-589).

    python -m tests.verify_life_signals

On the demo firm from seed/run.py in a throwaway SQLite file, on one household led by an adviser:
  - a deposit at or over the firm's deposit-hold threshold is a signal; a small one and a returned one are not;
  - a payment out at or over it is a signal; a cancelled one is not;
  - grants naming a new employer, a beneficiary designated and one taken off, a minor added after the household was
    opened (one that came with it is not) and a death on file are each a signal, with what it may mean;
  - a life event of a kind a signal may mean, near it, answers it; one of another kind does not;
  - with no threshold, money is not watched and says so; a move is never watched;
  - only the household's adviser, a paraplanner or a branch leader dismisses, with a reason, once, on the ledger;
    a dismissal records no event and raises no task;
  - an adviser's book holds their households only; a client reads nothing; My Day lists the open ones;
  - the tools: a read, and the dismissal behind a Confirm card whose preview writes nothing.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_sig_"), "s.db")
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
from app.aurea_core import advisers, firm_time, life_signals  # noqa: E402
from app.aurea_core.billing import _mandate_households  # noqa: E402
from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.core.tools import TOOLS, ToolChangeState  # noqa: E402
from app.llm.executors import ExecutorError, ToolExecutors  # noqa: E402
from app.models.cash_movement import CashRequest  # noqa: E402
from app.models.client_file import LifeEvent, LifeSignalDismissal  # noqa: E402
from app.models.enums import UserRole  # noqa: E402
from app.models.equity_comp import EquityGrant  # noqa: E402
from app.models.graph import Account, AccountBeneficiary, Household, Mandate, Person  # noqa: E402
from app.models.identity import User  # noqa: E402
from app.models.money_in import IncomingDeposit  # noqa: E402
from app.models.engagement import Task  # noqa: E402
from app.models.tenant import Firm  # noqa: E402
from app.models.governance import LedgerEntry  # noqa: E402

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, words: str) -> None:
    try:
        await coro
        check(label, "allowed", "refused")
    except (life_signals.LifeSignalError, ExecutorError) as exc:
        check(label, words in str(exc), True)


async def main() -> int:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    from seed import run as seed_run
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).order_by(Firm.created_at))).scalars().first()
        today = firm_time.today(firm)
        users = (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)))).scalars().all()
        ops = next(u for u in users if UserRole(u.role) == UserRole.OPERATIONS)
        para = next(u for u in users if UserRole(u.role) == UserRole.PARAPLANNER)
        held = await advisers.of_households(s, firm.id)
        mandates = (await s.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()
        owners = await _mandate_households(s, firm.id, list(mandates))
        accounts = (await s.execute(select(Account).where(Account.firm_id == firm.id))).scalars().all()
        hid = next(owners[a.mandate_id] for a in accounts if owners.get(a.mandate_id) in held)
        hh = await s.get(Household, hid)
        account = next(a for a in accounts if owners.get(a.mandate_id) == hid)
        lead = await s.get(User, held[hid])
        other = User(firm_id=firm.id, email="sig.other@example.test", full_name="Other Adviser", role=UserRole.ADVISER, hashed_password="x", is_active=True)
        s.add(other)
        hh.created_at = datetime.now(timezone.utc) - timedelta(days=400)
        member = next(p for p in (await s.execute(select(Person).where(Person.household_id == hid))).scalars().all())
        threshold = 25000.0

        def deposit(amount, **kw):
            return IncomingDeposit(firm_id=firm.id, account_id=account.id, method="wire", amount=amount, received_on=today - timedelta(days=10),
                                   evidence="Custodian credit", recorded_by="ops", **kw)
        big, small, back = deposit(threshold * 2), deposit(1000), deposit(threshold * 3, returned_on=today - timedelta(days=5), return_code="R01")
        pay = CashRequest(firm_id=firm.id, account_id=account.id, kind="withdrawal", amount=threshold * 1.5, payee="Title company", reason="House",
                          status="paid", requested_by="ops", paid_on=today - timedelta(days=20))
        cancelled = CashRequest(firm_id=firm.id, account_id=account.id, kind="withdrawal", amount=threshold * 4, payee="X", reason="Y",
                                status="cancelled", requested_by="ops")
        g1 = EquityGrant(firm_id=firm.id, household_id=hid, person_id=member.id, kind="rsu", employer="Old Co", units=10, grant_date=today - timedelta(days=700),
                         source_document="Plan statement", recorded_by="adv")
        g2 = EquityGrant(firm_id=firm.id, household_id=hid, person_id=member.id, kind="rsu", employer="New Co", units=10, grant_date=today - timedelta(days=30),
                         source_document="Plan statement", recorded_by="adv")
        named = AccountBeneficiary(firm_id=firm.id, account_id=account.id, beneficiary_name="A Beneficiary", designation_class="primary", percentage=100,
                                   date_designated=today - timedelta(days=40))
        gone = AccountBeneficiary(firm_id=firm.id, account_id=account.id, beneficiary_name="B Beneficiary", designation_class="contingent", percentage=100,
                                  date_designated=today - timedelta(days=900), withdrawn_at=datetime.now(timezone.utc) - timedelta(days=15),
                                  withdrawn_by="ops", withdrawal_reason="Form")
        child = Person(firm_id=firm.id, household_id=hid, full_name="New Child", date_of_birth=today - timedelta(days=60))
        s.add_all([big, small, back, pay, cancelled, g1, g2, named, gone, child])
        await s.flush()
        member.deceased_on = None
        await s.flush()

        print("\n=== The signals on file ===")
        view = await life_signals.for_reader(s, firm, lead, hid)
        keys = {x["key"]: x for x in view["signals"]}
        check("a large deposit is a signal, may be an inheritance or a sale", keys.get(f"large_deposit:{big.id}", {}).get("may_be"), ["inheritance", "business_sale"])
        check("a small deposit and a returned one are not", (f"large_deposit:{small.id}" in keys, f"large_deposit:{back.id}" in keys), (False, False))
        check("a large payment out is a signal; a cancelled one is not", (f"large_payment:{pay.id}" in keys, f"large_payment:{cancelled.id}" in keys), (True, False))
        check("a new employer is a signal, with both names", keys.get(f"new_employer:{g2.id}", {}).get("evidence"), "Old Co before, New Co now")
        check("a beneficiary designated and one taken off", (f"beneficiary_added:{named.id}" in keys, f"beneficiary_removed:{gone.id}" in keys), (True, True))
        check("a minor added after opening is a new dependant", keys.get(f"new_dependant:{child.id}", {}).get("may_be"), ["birth"])
        check("members that came with the household are not", any(k.startswith("new_dependant:") and k != f"new_dependant:{child.id}" for k in keys), False)
        check("a move is never watched", any("address" in w for w in view["not_watched"]), True)
        check("every signal starts open", {keys[k]["status"] for k in (f"large_deposit:{big.id}", f"new_employer:{g2.id}")}, {"open"})

        member.deceased_on = today - timedelta(days=3)
        await s.flush()
        view = await life_signals.for_reader(s, firm, lead, hid)
        check("a death on file is a signal", f"member_died:{member.id}" in {x["key"] for x in view["signals"]}, True)

        print("\n=== Answered by a recorded event ===")
        s.add(LifeEvent(firm_id=firm.id, household_id=hid, kind="relocation", happened_on=today - timedelta(days=200), source_document="Note", recorded_by="adv"))
        s.add(LifeEvent(firm_id=firm.id, household_id=hid, kind="inheritance", happened_on=today - timedelta(days=12), source_document="Note", recorded_by="adv"))
        await s.flush()
        view = await life_signals.for_reader(s, firm, lead, hid)
        keys = {x["key"]: x for x in view["signals"]}
        check("an inheritance near the deposit answers it", (keys[f"large_deposit:{big.id}"]["status"], keys[f"large_deposit:{big.id}"]["answer"]["kind"]),
              ("recorded", "inheritance"))
        check("an event of another kind leaves the new employer open", keys[f"new_employer:{g2.id}"]["status"], "open")

        print("\n=== Not watched without a threshold ===")
        firm.settings = {**(firm.settings or {}), "money_in": {**((firm.settings or {}).get("money_in") or {}), "deposit_hold_threshold": None}}
        await s.flush()
        bare = await life_signals.for_reader(s, firm, lead, hid)
        check("money is not watched, and says so", (any(x["kind"] in ("large_deposit", "large_payment") for x in bare["signals"]),
                                                  any("threshold" in w for w in bare["not_watched"])), (False, True))
        firm.settings = {k: v for k, v in firm.settings.items() if k != "money_in"}
        await s.flush()

        print("\n=== Dismissing ===")
        key = f"new_employer:{g2.id}"
        await refused("operations may not dismiss", life_signals.prepare_dismiss(s, firm, ops, household_id=hid, signal_key=key, reason="Not an event"), "adviser")
        await refused("another adviser may not", life_signals.prepare_dismiss(s, firm, other, household_id=hid, signal_key=key, reason="Not an event"), "own adviser")
        await refused("a reason is needed", life_signals.prepare_dismiss(s, firm, lead, household_id=hid, signal_key=key, reason="no"), "Say why")
        await refused("an unknown key is refused", life_signals.prepare_dismiss(s, firm, lead, household_id=hid, signal_key="x:1", reason="Not an event"), "not on this household")
        await refused("a recorded one is not dismissed", life_signals.prepare_dismiss(s, firm, lead, household_id=hid, signal_key=f"large_deposit:{big.id}",
                                                                                         reason="Not an event"), "already recorded")
        tasks_before = (await s.execute(select(func.count(Task.id)))).scalar()
        events_before = (await s.execute(select(func.count(LifeEvent.id)))).scalar()
        ex = ToolExecutors(s, lead.id, lead.role, firm.id)
        await ex._signal_plan({"household_id": str(hid), "signal_key": key, "reason": "Same group, renamed"})
        check("a preview writes nothing", (await s.execute(select(func.count(LifeSignalDismissal.id)))).scalar(), 0)
        out = await ex.dismiss_life_signal({"household_id": str(hid), "signal_key": key, "reason": "Same group, renamed"})
        row = next(x for x in out["signals"] if x["key"] == key)
        check("dismissed, with the reason", (row["status"], row["answer"]["reason"]), ("dismissed", "Same group, renamed"))
        check("no event and no task", ((await s.execute(select(func.count(LifeEvent.id)))).scalar(), (await s.execute(select(func.count(Task.id)))).scalar()),
              (events_before, tasks_before))
        check("on the ledger", (await s.execute(select(func.count(LedgerEntry.id)).where(LedgerEntry.event_type == "life_signal_dismissed"))).scalar(), 1)
        await refused("dismissing twice is refused", life_signals.prepare_dismiss(s, firm, lead, household_id=hid, signal_key=key, reason="Again please"), "already dismissed")
        para_key = f"beneficiary_added:{named.id}"
        await life_signals.dismiss(s, firm, para, household_id=hid, signal_key=para_key, reason="Correction of a typo")
        check("a paraplanner may dismiss", next(x for x in (await life_signals.for_reader(s, firm, lead, hid))["signals"] if x["key"] == para_key)["status"], "dismissed")

        print("\n=== Who reads what ===")
        mine = await life_signals.for_reader(s, firm, lead)
        check("an adviser's book is their households", ({x["household_id"] for x in mine["signals"]} <= {str(h) for h, u in held.items() if u == lead.id}, mine["scope"]),
              (True, "yours"))
        check("another adviser's book has none of it", any(x["household_id"] == str(hid) for x in (await life_signals.for_reader(s, firm, other))["signals"]), False)
        client = User(firm_id=firm.id, email="sig.client@example.test", full_name="Client", role=UserRole.CLIENT, hashed_password="x", is_active=True)
        await refused("a client reads nothing", life_signals.for_reader(s, firm, client, hid), "never by a client")
        day = await advisers.day(s, firm, lead)
        check("My Day lists the open signals", (day["life_signals"]["count"] > 0, all(i["household_id"] for i in day["life_signals"]["items"])), (True, True))

        print("\n=== The conversation ===")
        check("read is a read; dismissing waits for a Confirm card",
              (TOOLS["read_life_signals"].change_state, TOOLS["dismiss_life_signal"].change_state, UserRole.CLIENT in TOOLS["read_life_signals"].roles_required),
              (ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION, False))
        msg = (await ToolExecutors(s, lead.id, lead.role, firm.id).read_life_signals({"household_id": str(hid)}))["message"]
        check("Astra names the open ones and what is not watched", ("open signal" in msg, "Not watched" in msg, "record_life_event" in msg), (True, True, True))

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
