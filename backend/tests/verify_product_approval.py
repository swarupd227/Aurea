"""Prove a product's approval memo is nine recorded parts that show and block nothing (B-536, L200-6 R39):
  - five lenses, operational readiness, counterparty review, training and sales limits; each from a document, by a person
  - a part with nothing recorded reads "not assessed"; nothing is worked out, and "no memo" is not "memo complete"
  - added and never edited: a later record of a part replaces it as the one in force, the earlier stays
  - the counterparty review names who was reviewed; no other part does
  - research, the portfolio team, operations and compliance record; an adviser holds no state-changing tool
  - `product_distribution.offerable` carries the memo and an incomplete memo does not change its answer
  - compliance's distribution sign-off card shows the memo; the tier's sign-off rules are untouched

Runs against a throwaway SQLite database.

    python -m tests.verify_product_approval
"""
from __future__ import annotations

import asyncio
import sys
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import product_approval, product_distribution as pd
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import UserRole
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.product_approval import ProductApprovalPart
from app.models.tenant import Firm
from app.models.governance import LedgerEntry

PASS, FAIL = [], []
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, product_approval.ApprovalError) as e:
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
            other = Firm(id=uuid.uuid4(), name="O", slug="o", base_currency="NZD", jurisdiction="NZ")
            s.add_all([firm, other])
            await s.flush()

            def user(name, role):
                return User(id=uuid.uuid4(), firm_id=firm.id, email=f"{name.split()[0].lower()}@t", full_name=name, role=role, hashed_password="x")
            rita, olive, david, sophie, bea = (user("Rita Shah", R.RESEARCH_CIO), user("Olive Ng", R.OPERATIONS), user("David Okafor", R.COMPLIANCE),
                                               user("Sophie Tran", R.ADVISER), user("Pat Lee", R.PORTFOLIO_TEAM))
            s.add_all([rita, olive, david, sophie, bea])
            for sym in ("SIFA", "PLAIN"):
                s.add(Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=sym, name=f"{sym} fund", asset_class="multi_asset", currency="NZD"))
            await s.flush()
            research, ops, compliance, adviser, pm = (ToolExecutors(s, u.id, u.role, firm.id) for u in (rita, olive, david, sophie, bea))
            f = await s.get(Firm, firm.id)

            async def card(ex, tool, inputs):
                return {r["label"]: r["value"] for r in (await ex.preview_change(tool, inputs))["rows"]}

            print("\n=== Who may do what ===")
            check("recording is behind a Confirm card", TOOLS["record_product_approval_part"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
            check("the memo is read without one", TOOLS["read_product_approval"].change_state, ToolChangeState.NO)
            check("research, the portfolio team, operations and compliance record", TOOLS["record_product_approval_part"].roles_required,
                  {R.RESEARCH_CIO, R.PORTFOLIO_TEAM, R.OPERATIONS, R.COMPLIANCE})
            check("an adviser reads and does not record", ["record_product_approval_part" in tools_for_role(R.ADVISER), "read_product_approval" in tools_for_role(R.ADVISER)], [False, True])
            check("a client holds neither", [k in tools_for_role(R.CLIENT) for k in ("record_product_approval_part", "read_product_approval")], [False, False])

            print("\n=== Nothing recorded is not assessed ===")
            sif = await pd.instrument(s, firm.id, "SIFA")
            memo = await product_approval.reading(s, f, sif)
            check("nine parts, none recorded, no memo", (len(memo["parts"]), memo["recorded"], memo["status"], memo["complete"]), (9, 0, "no memo", False))
            check("each reads not assessed", {p["state"] for p in memo["parts"]}, {"not assessed"})
            check("conflict is not assessed with no target market", memo["conflict"], "not assessed")
            check("a product with no tier reads not tiered", memo["tier"], "not tiered")

            print("\n=== Recording a part ===")
            econ = {"symbol": "SIFA", "part": "economics", "summary": "Total cost 1.9 percent a year, as the offer document states", "document": "SIFA offer document p.14"}
            shown = await card(research, "record_product_approval_part", econ)
            check("the card reads it back and says nothing is held back", (shown["Part"], shown["Document"], shown["Replaces"], shown["Effect"]),
                  ("Economics lens", "SIFA offer document p.14", "Nothing on file: it reads not assessed now", "Shown on the memo; it holds nothing back and signs nothing"))
            await refused("no summary", research.preview_change("record_product_approval_part", {**econ, "summary": "ok"}), "document shows")
            await refused("no document", research.preview_change("record_product_approval_part", {**econ, "document": ""}), "which document")
            await refused("an unknown part", research.preview_change("record_product_approval_part", {**econ, "part": "vibes"}), "part is one of")
            await refused("an unknown product", research.preview_change("record_product_approval_part", {**econ, "symbol": "NOPE"}), "no product")
            await refused("a counterparty on a lens", research.preview_change("record_product_approval_part", {**econ, "counterparty": "Some AMC"}), "only the counterparty")
            cp = {"symbol": "SIFA", "part": "counterparty", "summary": "Registered manager, audited accounts for three years", "document": "AMC due diligence file 7"}
            await refused("a counterparty review names who", research.preview_change("record_product_approval_part", cp), "name the amc")
            await refused("an adviser cannot record", adviser.record_product_approval_part(econ), "only research")
            before = (await s.execute(select(func.count(ProductApprovalPart.id)))).scalar()
            await research.record_product_approval_part(econ)
            await ops.record_product_approval_part({"symbol": "SIFA", "part": "operational readiness", "summary": "Custody and dealing set up with the registrar",
                                                    "document": "Operations checklist 3"})
            await compliance.record_product_approval_part({"symbol": "SIFA", "part": "training", "summary": "Advisers briefed on the interval window", "document": "Training log 12"})
            await pm.record_product_approval_part({**cp, "counterparty": "Example Asset Management"})
            check("four rows added", (await s.execute(select(func.count(ProductApprovalPart.id)))).scalar(), before + 4)
            memo = await product_approval.reading(s, f, sif)
            by = {p["part"]: p for p in memo["parts"]}
            check("four recorded, five not assessed, incomplete", (memo["recorded"], memo["status"]), (4, "memo incomplete"))
            check("the part says who, what and from where", (by["lens_economics"]["recorded_by"], by["lens_economics"]["document"]), ("rita@t", "SIFA offer document p.14"))
            check("the counterparty is named", by["counterparty"]["counterparty"], "Example Asset Management")
            check("a part not recorded still reads not assessed", by["sales_limits"]["state"], "not assessed")
            check("each recording is on the ledger", (await s.execute(select(func.count(LedgerEntry.id)).where(LedgerEntry.event_type == "product_approval_part_recorded"))).scalar(), 4)

            print("\n=== Added and never edited ===")
            await research.record_product_approval_part({**econ, "summary": "Total cost 1.7 percent after the fee cut, per the supplement"})
            rows = (await s.execute(select(func.count(ProductApprovalPart.id)).where(ProductApprovalPart.part == "lens_economics"))).scalar()
            memo = await product_approval.reading(s, f, sif)
            by = {p["part"]: p for p in memo["parts"]}
            check("both economics records stand on file", rows, 2)
            check("the latest is the one in force, and says it is a second", (by["lens_economics"]["summary"][:21], by["lens_economics"]["versions"]), ("Total cost 1.7 percen", 2))
            check("the card says what it replaces", (await card(research, "record_product_approval_part", econ))["Replaces"].startswith("The part recorded"), True)

            print("\n=== A complete memo, and another firm's ===")
            for part in ("tax", "liquidity", "operations", "suitability", "sales_limits"):
                await research.record_product_approval_part({"symbol": "SIFA", "part": part, "summary": f"What the document shows for {part}", "document": "Product paper 5"})
            memo = await product_approval.reading(s, f, sif)
            check("all nine: complete", (memo["recorded"], memo["status"], memo["complete"]), (9, "memo complete", True))
            plain = await pd.instrument(s, firm.id, "PLAIN")
            check("another product is still no memo", (await product_approval.reading(s, f, plain))["status"], "no memo")
            outsider = ToolExecutors(s, rita.id, R.RESEARCH_CIO, other.id)
            await refused("another firm's product", outsider.preview_change("record_product_approval_part", econ), "no product")

            print("\n=== It shows and blocks nothing ===")
            for sym in ("SIFA", "PLAIN"):
                await research.record_product_decision({"symbol": sym, "status": "approved", "rationale": "Due diligence passed", "document": "DD memo 9", "family": "F", "share_class": "A"})
                await research.record_target_market({"symbol": sym, "document": f"{sym} offer document", "objectives": ["growth"], "risk_profiles": ["growth"], "complexity": "simple"})
            check("no memo and offerable: nothing is held back", ((await pd.offerable(s, f, plain))["offerable"], (await pd.offerable(s, f, plain))["approval"]["status"]), (True, "no memo"))
            check("a complete memo adds nothing either", (await pd.offerable(s, f, sif))["offerable"], True)
            check("the memo reads the conflict from the target market", (await product_approval.reading(s, f, plain))["conflict"], "none")
            check("and says it blocks nothing", (await product_approval.reading(s, f, plain))["blocks_offer"], False)
            # A control that already holds a product back still does, memo or no memo.
            await research.record_product_tier({"symbol": "PLAIN", "tier": 4, "reason": "Private credit, locked", "document": "Research memo 19"})
            state = await pd.offerable(s, f, plain)
            check("an unsigned tier 4 holds it back, for its own reason and not for the memo", (state["offerable"], state["why_not"]), (False, "compliance has not signed off its tier 4"))
            await compliance.record_product_approval_part({"symbol": "PLAIN", "part": "economics", "summary": "Fees as stated in the factsheet", "document": "Factsheet 2"})
            check("a memo part does not sign the tier", (await pd.offerable(s, f, plain))["offerable"], False)

            print("\n=== The views that read it ===")
            read = await adviser.read_product_approval({"symbol": "SIFA"})
            check("the tool reads the memo", (read["status"], read["recorded"], "holds nothing back" in read["message"]), ("memo complete", 9, True))
            await research.record_target_market({"symbol": "PLAIN", "document": "PLAIN offer document 2", "objectives": ["growth"], "risk_profiles": ["growth"], "complexity": "complex"})
            sign = await card(compliance, "approve_distribution", {"symbol": "PLAIN", "reason": "Read the offer document and the memo"})
            check("compliance's distribution card shows the memo", sign["Approval memo"], "Memo incomplete: 1 of 9 parts recorded, the rest not assessed")
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for x in FAIL:
        print("  FAILED:", x)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
