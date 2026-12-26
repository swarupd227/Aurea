""""Show me" for the client (B-591).

    python -m tests.verify_client_basis

On the demo firm from seed/run.py in a throwaway SQLite file:
  - a decided rebalance on the client's own mandate reaches them as fixed fields: dates, outcome, the orders placed (the
    changed set where it was changed), weights before and target, the model version; never the rationale, the evidence,
    the decision note or who decided; a proposal still open, dismissed, or another household's is not shown;
  - a staff read of the household is recorded once per role, day and place; a client's own read and another firm's
    household are not; the conversation and the page are recorded apart;
  - the client sees the log only when compliance switches `client_access_log` on: roles and days, never a name;
  - the client's tools take no household id and are read-only.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_cb_"), "b.db")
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
from app.aurea_core import client_basis  # noqa: E402
from app.aurea_core.billing import _mandate_households  # noqa: E402
from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.core.tools import TOOLS, ToolChangeState  # noqa: E402
from app.llm.executors import ToolExecutors  # noqa: E402
from app.models.enums import AgentRunStatus, RecommendationStatus, UserRole  # noqa: E402
from app.models.file_access import FileAccess  # noqa: E402
from app.models.governance import AgentRun, Recommendation  # noqa: E402
from app.models.graph import Household, Mandate, Person  # noqa: E402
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
        adviser = next(u for u in users if UserRole(u.role) == UserRole.ADVISER)
        comp = next(u for u in users if UserRole(u.role) == UserRole.COMPLIANCE)
        mandates = (await s.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()
        owners = await _mandate_households(s, firm.id, list(mandates))
        mandate = next(m for m in mandates if owners.get(m.id))
        hid = owners[mandate.id]
        other_mandate = next((m for m in mandates if owners.get(m.id) and owners[m.id] != hid), None)
        member = (await s.execute(select(Person).where(Person.household_id == hid))).scalars().first()
        client = User(firm_id=firm.id, email=f"client-{uuid.uuid4().hex[:6]}@example.test", full_name="A Client", hashed_password="x",
                      role=UserRole.CLIENT, is_active=True, person_id=member.id)
        s.add(client)
        await s.flush()

        print("\n=== What a decision rested on ===")
        run = AgentRun(firm_id=firm.id, agent_key="drift_rebalancing", status=AgentRunStatus.COMPLETED, tier="tier_2", trigger="manual", context={})
        s.add(run)
        await s.flush()
        now = datetime.now(timezone.utc)
        order = {"side": "sell", "symbol": "AAA", "name": "Alpha Fund", "quantity": 10, "est_value": 1000.0, "reason": "INTERNAL-REASON",
                 "est_realised_gain": 55.0, "account_id": "x"}

        def rec(status, mid=mandate.id, **kw):
            return Recommendation(firm_id=firm.id, run_id=run.id, agent_key="drift_rebalancing", tier="tier_2", status=status,
                                  title="Rebalance", summary="SECRET-SUMMARY", rationale="SECRET-RATIONALE", subject_type="mandate", subject_id=mid,
                                  subject_label="Growth", payload={"order_set": [order], "mandate": {"name": "Growth"}, "currency": firm.base_currency,
                                                                   "current_weights": {"equity": 0.7, "bonds": 0.3}, "target_weights": {"equity": 0.6, "bonds": 0.4},
                                                                   "model_version": {"model": "Balanced", "version": 3, "label": "Q4"}},
                                  evidence={"data_confidence": 0.9, "suitability_gaps": ["SECRET-GAP"]}, decided_by=adviser.id, **kw)

        changed = {**rec(RecommendationStatus.MODIFIED).payload, "order_set": [{**order, "quantity": 6, "est_value": 600.0}]}
        s.add_all([rec(RecommendationStatus.APPROVED, decided_at=now - timedelta(days=5), decision_note="SECRET-NOTE"),
                   rec(RecommendationStatus.MODIFIED, decided_at=now - timedelta(days=1), modified_payload=changed),
                   rec(RecommendationStatus.PROPOSED), rec(RecommendationStatus.DISMISSED, decided_at=now)])
        if other_mandate:
            s.add(rec(RecommendationStatus.APPROVED, mid=other_mandate.id, decided_at=now))
        await s.flush()
        mine = ToolExecutors(s, client.id, client.role, firm.id)
        out = await mine.read_my_decisions({})
        check("only the two decided changes on the client's own book", [d["outcome"] for d in out["decisions"]], ["approved with changes", "approved"])
        first = out["decisions"][0]
        check("the changed order set is the one shown", (first["orders"][0]["quantity"], first["orders"][0]["est_value"]), (6, 600.0))
        check("weights before and target", first["weights"], [{"asset_class": "bonds", "before": 0.3, "target": 0.4}, {"asset_class": "equity", "before": 0.7, "target": 0.6}])
        check("the model version", first["model"], {"name": "Balanced", "version": 3, "label": "Q4"})
        check("dated on the firm's clock", (bool(first["proposed_on"]), bool(first["decided_on"])), (True, True))
        text = json.dumps(out)
        check("no reasoning, evidence, note, gain or person reaches the client",
              [w for w in ("SECRET", "INTERNAL-REASON", "est_realised_gain", str(adviser.id), adviser.full_name, "decided_by") if w in text], [])
        check("a rebalance says the planning assumptions were not used", first["assumptions"].startswith("not used"), True)

        print("\n=== Who opened the file ===")
        staff = ToolExecutors(s, adviser.id, adviser.role, firm.id)
        await staff.execute("read_household", {"household_id": str(hid)})
        await staff.execute("read_household", {"household_id": str(hid)})
        check("a staff read in the conversation is recorded once a day",
              (await s.execute(select(func.count(FileAccess.id)).where(FileAccess.household_id == hid, FileAccess.surface == "conversation"))).scalar(), 1)
        # One write feeds this and the firm's own access log (B-638): access_log.note_read.
        from app.aurea_core import access_log

        async def files() -> int:
            return (await s.execute(select(func.count(FileAccess.id)))).scalar()

        async def read(role, user_id, household=hid) -> int:
            before = await files()
            await access_log.note_read(s, firm_id=firm.id, user_id=user_id, role=role, household_id=household, surface="route", what="GET /test")
            return await files() - before
        check("the page is recorded apart", await read(adviser.role, adviser.id), 1)
        check("a second role is its own row", await read(comp.role, comp.id), 1)
        check("a client's own read is not recorded", await read(UserRole.CLIENT, client.id), 0)
        check("the platform owner is not recorded", await read(UserRole.SUPERADMIN, uuid.uuid4()), 0)
        check("a household not in this firm is not recorded", await read(adviser.role, adviser.id, uuid.uuid4()), 0)

        print("\n=== What the client sees ===")
        off = await mine.read_my_file_access({})
        check("off until compliance switches it on, and says so", (off["on"], off["entries"], "not switched this on" in off["message"]), (False, [], True))
        firm.settings = {**(firm.settings or {}), "foundation": {**((firm.settings or {}).get("foundation") or {}), client_basis.SETTING: True}}
        await s.flush()
        seen = await mine.read_my_file_access({})
        check("on: roles by day, with where", sorted((e["role"], tuple(e["where"])) for e in seen["entries"]),
              [("Adviser", ("a conversation", "your page")), ("Compliance", ("your page",))])
        check("never a name or an email", [w for w in (adviser.full_name, adviser.email, comp.full_name, comp.email) if w in json.dumps(seen)], [])
        check("it says the day it was recorded from", (bool(seen["since"]), "nothing before" in seen["recorded_from"]), (True, True))

        print("\n=== The tools ===")
        check("both client tools read only, no household id, client only",
              [(TOOLS[k].change_state, [i.name for i in TOOLS[k].inputs], sorted(r.value for r in TOOLS[k].roles_required))
               for k in ("read_my_decisions", "read_my_file_access")],
              [(ToolChangeState.NO, [], ["client"])] * 2)
        check("the setting is compliance's", __import__("app.aurea_core.rulebook", fromlist=["SETTINGS"]).SETTINGS[client_basis.SETTING][2], UserRole.COMPLIANCE)

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
