"""The admin policy routes record what they change (B-623).

    python -m tests.verify_admin_policies

`POST` and `DELETE /api/admin/policies` go through `aurea_core/autonomy` (`set_policy`, `remove`): a reason is required,
and each change is on the audit log with what it was before. The removal's reason travels in the body
(`api/withdrawals.WithdrawalIn`), never the address, and a removed policy is withdrawn: no longer read, and never deleted.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api import admin as A
from app.api.withdrawals import WithdrawalIn
from app.core.db import Base
from app.models.enums import AgentKey, UserRole

from app.models.identity import AuditEvent, User
from app.models.tenant import AutonomyPolicy, Firm

PASS, FAIL = [], []


def check(label, got, want):
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(coro) -> int | None:
    try:
        await coro
    except HTTPException as exc:
        return exc.status_code
    return None


async def main() -> int:
    tmp = tempfile.mkdtemp()
    engine = create_async_engine(f"sqlite+aiosqlite:///{os.path.join(tmp, 'a.db')}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    S = async_sessionmaker(engine, expire_on_commit=False)
    async with S() as s:
        firm = Firm(id=uuid.uuid4(), name="F", slug="f")
        s.add(firm)
        await s.flush()
        admin = User(id=uuid.uuid4(), firm_id=firm.id, email="admin@x", full_name="A", hashed_password="x", role=UserRole.ADMIN)
        s.add(admin)
        await s.commit()
        key = AgentKey.CLIENT_CARE

        print("\n=== Setting a policy ===")
        body = A.PolicyUpsert(agent_key=key, tier="tier_2")
        check("no reason, refused", await refused(A.upsert_policy(body, user=admin, firm=firm, db=s)), 422)
        body = A.PolicyUpsert(agent_key=key, tier="tier_2", rationale="Reviewed its record")
        check("with a reason, set", await refused(A.upsert_policy(body, user=admin, firm=firm, db=s)), None)
        pol = (await s.execute(select(AutonomyPolicy).where(AutonomyPolicy.firm_id == firm.id))).scalars().one()
        events = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "autonomy.policy_set"))).scalars().all()
        check("and on the audit log with its reason", (len(events), events[-1].detail["reason"] if events else None), (1, "Reviewed its record"))

        print("\n=== Deleting it ===")
        check("no reason, refused", await refused(A.delete_policy(pol.id, body=None, user=admin, firm=firm, db=s)), 422)
        check("the policy is still there", await s.get(AutonomyPolicy, pol.id) is not None, True)
        check("with a reason, removed", await refused(A.delete_policy(pol.id, body=WithdrawalIn(reason="Back to default"), user=admin, firm=firm, db=s)), None)
        await s.flush()
        check("gone", (await s.execute(select(AutonomyPolicy).where(AutonomyPolicy.firm_id == firm.id))).scalars().first(), None)
        events = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "autonomy.policy_set").order_by(AuditEvent.created_at))).scalars().all()
        last = events[-1].detail if events else {}
        check("recorded: what it was, nothing after, and why", (len(events), (last.get("before") or {}).get("tier"), last.get("after"), last.get("reason")),
              (2, "tier_2", None, "Back to default"))
        check("another firm's policy is not found", await refused(A.delete_policy(uuid.uuid4(), body=WithdrawalIn(reason="x"), user=admin, firm=firm, db=s)), 404)
    await engine.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
