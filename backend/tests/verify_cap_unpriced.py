"""A monthly cost cap and a model with no list price are never set together (B-640, B-663).

    python -m tests.verify_cap_unpriced

A cap counts only what has a list price (`llm/prices.py`), so while a cap is set no task is routed to a model without one
(`platform_admin.prepare_model_routing`, `prepare_firm`), and no cap is set while a task runs on one
(`rulebook.prepare_setting`). Nothing is guessed: a firm that needs the model sets the cap to 0 first.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.aurea_core import platform_admin as pa, rulebook
from app.core.db import Base
from app.llm import prices
from app.llm.service import TASK_DEFAULTS
from app.models.enums import UserRole
from app.models.identity import User
from app.models.tenant import Firm

PASS, FAIL = [], []
UNPRICED = "model-with-no-list-price"


def check(label, got, want):
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def words(fn) -> str | None:
    try:
        fn()
    except (pa.AdminError, rulebook.RulebookError) as e:
        return str(e)
    return None


async def main() -> int:
    path = os.path.join(tempfile.mkdtemp(), "cap.db")
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    S = async_sessionmaker(engine, expire_on_commit=False)
    async with S() as s:
        firm = Firm(id=uuid.uuid4(), name="Kauri", slug="kauri", jurisdiction="NZ", regulator="FMA", base_currency="NZD", settings={})
        s.add(firm)
        await s.flush()
        admin = User(id=uuid.uuid4(), firm_id=firm.id, email="admin@k.test", full_name="Admin", role=UserRole.ADMIN, hashed_password="x")
        s.add(admin)
        await s.flush()

        print("\n=== The defaults ===")
        check("every task's default model has a list price", all(prices.is_priced(m) for m in TASK_DEFAULTS.values()), True)

        print("\n=== With no cap ===")
        check("an unpriced model may be routed", words(lambda: pa.prepare_model_routing(firm, "advice", UNPRICED)), None)
        await pa.set_model_routing(s, firm, admin, task="advice", model=UNPRICED, reason="Trying a model")
        check("and is", prices.routed_models(firm)["advice"], UNPRICED)

        print("\n=== A cap while a task runs on it ===")
        said = words(lambda: rulebook.prepare_setting(firm, role=UserRole.ADMIN, key="monthly_cost_cap_usd", value=50, reason="Budget"))
        check("setting a cap is refused", bool(said), True)
        check("naming the model and the way through", (UNPRICED in (said or ""), "cap to 0" in (said or "")), (True, True))
        check("nothing was set", float((firm.settings or {}).get("foundation", {}).get("monthly_cost_cap_usd") or 0), 0.0)
        check("a cap of 0 is never refused for it", words(lambda: rulebook.prepare_setting(
            firm, role=UserRole.ADMIN, key="monthly_cost_cap_usd", value=0, reason="None")), "That is already the setting.")

        print("\n=== Routing while a cap is set ===")
        await pa.set_model_routing(s, firm, admin, task="advice", model="default", reason="Back to the default")
        check("back on a priced model", prices.is_priced(prices.routed_models(firm)["advice"]), True)
        await rulebook.set_setting(s, firm, actor=admin, key="monthly_cost_cap_usd", value=50, reason="Budget")
        check("now the cap is set", float(firm.settings["foundation"]["monthly_cost_cap_usd"]), 50.0)
        check("routing a task to an unpriced model is refused on the card",
              UNPRICED in (words(lambda: pa.prepare_model_routing(firm, "narrative", UNPRICED)) or ""), True)
        check("and through the firm's settings", UNPRICED in (words(lambda: pa.prepare_firm(firm, model_config={"classify": UNPRICED})) or ""), True)
        try:
            await pa.set_model_routing(s, firm, admin, task="narrative", model=UNPRICED, reason="Trying")
        except pa.AdminError:
            pass
        check("and nothing moved", prices.routed_models(firm)["narrative"], TASK_DEFAULTS["narrative"])
        check("a priced model may still be routed", words(lambda: pa.prepare_model_routing(firm, "narrative", "claude-sonnet-4-6")), None)
    await engine.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
