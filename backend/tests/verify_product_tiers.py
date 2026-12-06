"""Prove a product's risk tier is a label the shelf's existing controls read (B-535, L200-6 R38):
  - research records tier 1 to 4 from a paper as a new shelf decision that keeps every other term; no tier is "not tiered"
  - compliance signs off tiers 3 and 4, never the person who recorded the tier; tiers 1 and 2 need none
  - an unsigned tier 3 or 4 keeps a product from being offered; nothing else changes with a tier
  - a later decision carries the tier and its sign-off; a new tier needs its own sign-off
  - `product_tiers.current_tier` is the one reading of a tier and who signed it

Runs against a throwaway SQLite database.

    python -m tests.verify_product_tiers
"""
from __future__ import annotations

import asyncio
import sys
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import firm_time, product_distribution as pd, product_tiers, shelf
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import UserRole
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.shelf import ProductDecision
from app.models.tenant import Firm

PASS, FAIL = [], []
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, product_tiers.TierError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:140]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="T", slug="t", base_currency="NZD", jurisdiction="NZ")
            s.add(firm)
            await s.flush()
            today = firm_time.today(firm)

            def user(name, role):
                return User(id=uuid.uuid4(), firm_id=firm.id, email=f"{name.split()[0].lower()}@t", full_name=name, role=role, hashed_password="x")
            rita, pat, david, sophie = user("Rita Shah", R.RESEARCH_CIO), user("Pat Lee", R.PORTFOLIO_TEAM), user("David Okafor", R.COMPLIANCE), user("Sophie Tran", R.ADVISER)
            s.add_all([rita, pat, david, sophie])
            for sym in ("SIFA", "PLAIN", "UNTIERED"):
                s.add(Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=sym, name=f"{sym} fund", asset_class="multi_asset", currency="NZD"))
            await s.flush()
            research, pm, compliance, adviser = (ToolExecutors(s, u.id, u.role, firm.id) for u in (rita, pat, david, sophie))

            async def card(ex, tool, inputs):
                return {r["label"]: r["value"] for r in (await ex.preview_change(tool, inputs))["rows"]}

            print("\n=== Who may do what ===")
            check("research and the portfolio team record a tier", TOOLS["record_product_tier"].roles_required, {R.RESEARCH_CIO, R.PORTFOLIO_TEAM})
            check("compliance alone signs one off", TOOLS["sign_off_product_tier"].roles_required, {R.COMPLIANCE})
            check("both behind a Confirm card", [TOOLS[k].change_state for k in ("record_product_tier", "sign_off_product_tier")],
                  [ToolChangeState.PAUSE_FOR_CONFIRMATION] * 2)
            check("an adviser holds neither", [k in tools_for_role(R.ADVISER) for k in ("record_product_tier", "sign_off_product_tier")], [False, False])

            print("\n=== Not tiered is not a default ===")
            sif = (await s.execute(select(Instrument).where(Instrument.symbol == "SIFA"))).scalar_one()
            check("no decision, not tiered", (await product_tiers.current_tier(s, firm_id=firm.id, instrument_id=sif.id))["tier"], None)
            await refused("a tier sits on a shelf decision", research.preview_change("record_product_tier", {
                "symbol": "SIFA", "tier": 3, "reason": "Complex payoff", "document": "Research memo 1"}), "no shelf decision")
            for sym in ("SIFA", "PLAIN", "UNTIERED"):
                await research.record_product_decision({"symbol": sym, "status": "approved", "rationale": "Due diligence passed", "document": "DD memo 9",
                                                        "family": "F", "share_class": "A", "expense_ratio_pct": 0.5, "minimum_class": "accredited" if sym == "SIFA" else None})
            read = await product_tiers.current_tier(s, firm_id=firm.id, instrument_id=sif.id)
            check("a decided product with no tier is still not tiered", (read["tier"], read["label"], read["in_force"]), (None, "not tiered", False))
            rows = {r["symbol"]: r for r in (await shelf.for_firm(s, firm.id))["products"]}
            check("the shelf says not tiered, and counts them", (rows["SIFA"]["tier"], rows["SIFA"]["tier_label"], (await shelf.for_firm(s, firm.id))["summary"]["not_tiered"]),
                  (None, "not tiered", 3))

            print("\n=== Recording a tier ===")
            tier3 = {"symbol": "SIFA", "tier": 3, "reason": "Short exposure and an interval window", "document": "Research memo 17"}
            shown = await card(research, "record_product_tier", tier3)
            check("the card reads it back and says what it decides", (shown["Tier"], shown["Effect"]),
                  ("not tiered becomes Tier 3", "Not offered until compliance signs the tier off"))
            await refused("no reason", research.preview_change("record_product_tier", {**tier3, "reason": ""}), "reason")
            await refused("no paper", research.preview_change("record_product_tier", {**tier3, "document": ""}), "paper")
            await refused("a tier of 5", research.preview_change("record_product_tier", {**tier3, "tier": 5}), "tier is one of")
            await refused("a tier that is not a number", research.preview_change("record_product_tier", {**tier3, "tier": "high"}), "tier is one of")
            await refused("an unknown product", research.preview_change("record_product_tier", {**tier3, "symbol": "NOPE"}), "no instrument")
            before = (await s.execute(select(func.count(ProductDecision.id)))).scalar()
            await research.record_product_tier(tier3)
            read = await product_tiers.current_tier(s, firm_id=firm.id, instrument_id=sif.id)
            check("it is now tier 3, recorded by research, awaiting sign-off",
                  (read["tier"], read["recorded_by"], read["needs_signoff"], read["signed"], read["signed_by"]), (3, "rita@t", True, False, None))
            check("a new tier is a new decision, none edited", (await s.execute(select(func.count(ProductDecision.id)))).scalar(), before + 1)
            latest = (await shelf.decisions(s, firm.id))[sif.id]
            check("it keeps status, class gate, family and cost", (latest.status, latest.minimum_class, latest.family, float(latest.expense_ratio)),
                  ("approved", "accredited", "F", 0.005))
            await refused("the same tier again", research.preview_change("record_product_tier", tier3), "already tier 3")
            await pm.record_product_tier({"symbol": "PLAIN", "tier": 1, "reason": "Plain index fund", "document": "Research memo 18"})
            check("the portfolio team records too, and tier 1 needs no sign-off",
                  (lambda r: (r["tier"], r["needs_signoff"], r["in_force"]))(await product_tiers.current_tier(
                      s, firm_id=firm.id, instrument_id=(await pd.instrument(s, firm.id, "PLAIN")).id)), (1, False, True))

            print("\n=== Compliance signs tier 3 and 4 off, not the recorder ===")
            sign = {"symbol": "SIFA", "reason": "Read the memo and the offer document"}
            await refused("the recorder may not sign", ToolExecutors(s, rita.id, R.COMPLIANCE, firm.id).preview_change("sign_off_product_tier", sign), "recorded the tier")
            await refused("a reason is needed", compliance.preview_change("sign_off_product_tier", {**sign, "reason": "ok"}), "reason")
            await refused("tier 1 has nothing to sign", compliance.preview_change("sign_off_product_tier", {**sign, "symbol": "PLAIN"}), "need compliance")
            await refused("a product with no tier has nothing to sign", compliance.preview_change("sign_off_product_tier", {**sign, "symbol": "UNTIERED"}), "not tiered")
            shown = await card(compliance, "sign_off_product_tier", sign)
            check("the card names the tier and who recorded it", (shown["Tier"], shown["Recorded by"]), ("Tier 3", "rita@t"))
            await compliance.sign_off_product_tier(sign)
            read = await product_tiers.current_tier(s, firm_id=firm.id, instrument_id=sif.id)
            check("signed by compliance, in force", (read["signed"], read["signed_by"], read["in_force"]), (True, "david@t", True))
            await refused("signed once", compliance.preview_change("sign_off_product_tier", {**sign, "reason": "Again, for good measure"}), "already signed")

            print("\n=== What a tier decides: offering ===")
            tm = {"symbol": "SIFA", "document": "SIFA offer document", "objectives": ["growth"], "risk_profiles": ["growth"], "complexity": "simple"}
            await research.record_target_market(tm)
            sif_firm = await s.get(Firm, firm.id)
            check("signed tier 3: it may be offered", (await pd.offerable(s, sif_firm, sif))["offerable"], True)
            check("offerable carries the tier reading", (await pd.offerable(s, sif_firm, sif))["tier"]["signed_by"], "david@t")
            # a second product at tier 4, unsigned
            await research.record_product_tier({"symbol": "UNTIERED", "tier": 4, "reason": "Private credit, locked", "document": "Research memo 19"})
            await research.record_target_market({**tm, "symbol": "UNTIERED"})
            unt = await pd.instrument(s, firm.id, "UNTIERED")
            state = await pd.offerable(s, sif_firm, unt)
            check("unsigned tier 4: not offered, and why", (state["offerable"], state["why_not"]), (False, "compliance has not signed off its tier 4"))
            await ToolExecutors(s, david.id, R.COMPLIANCE, firm.id).sign_off_product_tier({"symbol": "UNTIERED", "reason": "Reviewed the structure and the lock"})
            check("signed, it may be offered", (await pd.offerable(s, sif_firm, unt))["offerable"], True)
            plain = await pd.instrument(s, firm.id, "PLAIN")
            await research.record_target_market({**tm, "symbol": "PLAIN"})
            check("a tier 1 product is offered with no sign-off", (await pd.offerable(s, sif_firm, plain))["offerable"], True)

            print("\n=== A later decision carries the tier; a new tier needs its own sign-off ===")
            await research.record_product_decision({"symbol": "SIFA", "status": "watch", "rationale": "Watching performance", "document": "DD memo 10"})
            read = await product_tiers.current_tier(s, firm_id=firm.id, instrument_id=sif.id)
            check("tier 3 and its sign-off stand across an ordinary decision", (read["tier"], read["signed_by"], read["in_force"]), (3, "david@t", True))
            await research.record_product_tier({"symbol": "SIFA", "tier": 4, "reason": "Leverage added", "document": "Research memo 20"})
            read = await product_tiers.current_tier(s, firm_id=firm.id, instrument_id=sif.id)
            check("a new tier is awaiting its own sign-off", (read["tier"], read["signed"], read["in_force"]), (4, False, False))
            await research.record_product_decision({"symbol": "SIFA", "status": "approved", "rationale": "Back to approved", "document": "DD memo 11"})
            check("an ordinary decision does not sign it", (await product_tiers.current_tier(s, firm_id=firm.id, instrument_id=sif.id))["signed"], False)
            await research.record_product_tier({"symbol": "SIFA", "tier": 2, "reason": "Leverage removed", "document": "Research memo 21"})
            read = await product_tiers.current_tier(s, firm_id=firm.id, instrument_id=sif.id)
            check("tier 2 needs none: in force again", (read["tier"], read["needs_signoff"], read["in_force"]), (2, False, True))

            print("\n=== The shelf view ===")
            result = await research.read_product_shelf({})
            by = {r["symbol"]: r for r in result["products"]}
            check("rows carry tier, label and who signed", (by["UNTIERED"]["tier"], by["UNTIERED"]["tier_label"], by["UNTIERED"]["tier_signed_by"]), (4, "Tier 4", "david@t"))
            check("the summary counts by tier", result["summary"]["tiers"], {"1": 1, "2": 1, "3": 0, "4": 1})
            check("none awaits sign-off now", result["summary"]["tiers_awaiting_signoff"], 0)
            check("a plain tier 1 product keeps its tier", by["PLAIN"]["tier"], 1)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
