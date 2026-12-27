"""The platform's default model key (B-641).

    python -m tests.verify_platform_model_key

A firm's own key comes first; without one, the platform owner's default saved on /superadmin; without that, the
deployment's ANTHROPIC_API_KEY. Only the platform owner sets the default, with a reason, on the page; the key is never
returned whole and never reaches the audit log; clearing it goes back to the deployment's; and a save on one process
reaches the other within a minute (`platform_key.fresh`).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api import superadmin as SA
from app.core.config import settings
from app.core.db import Base
from app.llm import platform_key
from app.llm.service import firm_llm_creds, llm_service
from app.models.enums import UserRole
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm, PlatformSetting

PASS, FAIL = [], []
ENV_KEY = "sk-ant-environment-key-000000000000ENV1"
DEFAULT_KEY = "sk-ant-platform-default-0000000000000DEF9"
OWN_KEY = "sk-ant-firm-own-key-000000000000000OWN7"


def check(label, got, want):
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def status_of(coro) -> int | None:
    try:
        await coro
    except HTTPException as exc:
        return exc.status_code
    return None


async def main() -> int:
    settings.anthropic_api_key = ENV_KEY
    path = os.path.join(tempfile.mkdtemp(), "key.db")
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    S = async_sessionmaker(engine, expire_on_commit=False)
    async with S() as s:
        plain = Firm(id=uuid.uuid4(), name="Kauri", slug="kauri", jurisdiction="NZ", regulator="FMA", base_currency="NZD", settings={})
        owned = Firm(id=uuid.uuid4(), name="Rata", slug="rata", jurisdiction="NZ", regulator="FMA", base_currency="NZD", settings={},
                     llm_config={"anthropic_api_key": OWN_KEY})
        s.add_all([plain, owned])
        await s.flush()
        owner = User(id=uuid.uuid4(), firm_id=plain.id, email="owner@p.test", full_name="Owner", role=UserRole.SUPERADMIN, hashed_password="x")
        admin = User(id=uuid.uuid4(), firm_id=plain.id, email="admin@k.test", full_name="Admin", role=UserRole.ADMIN, hashed_password="x")
        s.add_all([owner, admin])
        await s.flush()

        print("\n=== Before anything is saved ===")
        got = await SA.get_model_key(actor=owner, db=s)
        check("the deployment's key is the default, named as such", (got["source"], got["ending"]), ("environment", "ENV1"))
        check("the firms on the default are named", got["firms_on_default"], ["Kauri"])
        check("a firm with no key of its own uses it", firm_llm_creds(plain)["anthropic_api_key"], ENV_KEY)
        check("a firm's own key comes first", firm_llm_creds(owned)["anthropic_api_key"], OWN_KEY)
        firms = await SA.list_firms(actor=owner, db=s)
        check("the firm list says which hold their own key", sorted((f["name"], f["own_model_key"]) for f in firms),
              [("Kauri", False), ("Rata", True)])

        print("\n=== Who may save it, and how ===")
        check("only the platform owner", await status_of(SA._superadmin_only(user=admin)), 403)
        check("a reason is required", await status_of(SA.set_model_key(SA.ModelKeyIn(key=DEFAULT_KEY), actor=owner, db=s)), 422)
        check("it must look like an Anthropic key", await status_of(
            SA.set_model_key(SA.ModelKeyIn(key="not a key", reason="Rotating"), actor=owner, db=s)), 422)
        check("nothing was saved by either", (await s.execute(select(PlatformSetting))).scalars().all(), [])

        print("\n=== Saved ===")
        got = await SA.set_model_key(SA.ModelKeyIn(key=DEFAULT_KEY, reason="The deployment's key was revoked"), actor=owner, db=s)
        check("the page reads the platform's key, by its last four", (got["source"], got["ending"], got["set_by"]),
              ("platform", "DEF9", "owner@p.test"))
        check("the key is never returned whole", DEFAULT_KEY in json.dumps(got), False)
        check("a firm with no key of its own now uses it", firm_llm_creds(plain)["anthropic_api_key"], DEFAULT_KEY)
        check("and the model service sees one", llm_service.enabled(firm_llm_creds(plain)), True)
        check("a firm's own key still comes first", firm_llm_creds(owned)["anthropic_api_key"], OWN_KEY)
        events = (await s.execute(select(AuditEvent).where(AuditEvent.event_type.like("platform.model_key%")))).scalars().all()
        check("the change is on the audit log with its reason", [(e.event_type, e.detail["reason"]) for e in events],
              [("platform.model_key_set", "The deployment's key was revoked")])
        check("and the audit log never holds the key", any(DEFAULT_KEY in json.dumps(e.detail) for e in events), False)
        check("saving the same key again is refused", await status_of(
            SA.set_model_key(SA.ModelKeyIn(key=DEFAULT_KEY, reason="Again"), actor=owner, db=s)), 422)

        print("\n=== The other process ===")
        row = (await s.execute(select(PlatformSetting))).scalar_one()
        row.value = {"key": "sk-ant-saved-on-the-other-container-00NEW2"}
        await s.flush()
        await platform_key.fresh(s)
        check("a copy under a minute old is kept", platform_key.status()["ending"], "DEF9")
        platform_key._cached["loaded"] -= platform_key.MAX_AGE_SECONDS + 1
        await platform_key.fresh(s)
        check("a copy a minute old is read again", platform_key.status()["ending"], "NEW2")

        print("\n=== Cleared ===")
        got = await SA.set_model_key(SA.ModelKeyIn(key="", reason="Back to the deployment's"), actor=owner, db=s)
        check("clearing goes back to the deployment's key", (got["source"], got["ending"]), ("environment", "ENV1"))
        check("and the firm with none of its own uses it", firm_llm_creds(plain)["anthropic_api_key"], ENV_KEY)
        settings.anthropic_api_key = ""
        check("with neither, a firm with no key of its own has none", firm_llm_creds(plain)["anthropic_api_key"], None)
        check("and the test says so without calling anyone", (await platform_key.test())["ok"], False)
    await engine.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
