"""Prove a product's file reads what other modules hold, writes nothing and invents nothing (B-551, L200-6 row 18):
  - one read tool, no Confirm, readable by staff roles and not by a client
  - a product with nothing recorded: five lenses, each not assessed; not tiered; no alternatives; no figure supplied
  - the memo's lens, the shelf decision's cost terms, a scheme's recorded ratio, tax class, exit load and inflows sit under their lens
  - the tier and its sign-off, the target market and the shelf decision are carried as the modules hold them
  - alternatives not taken: a program line naming the product (declined or deferred, the selection in force) and an advice-file alternative naming it
  - an adviser sees the alternatives for their own clients' households only
  - reading adds no row anywhere; another firm's product is not found
  - the route, the card, the pane view and the product view are wired, and no menu entry was added

Runs against a throwaway SQLite database.

    python -m tests.verify_product_file
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import firm_time, product_file
from app.core.db import Base, utcnow
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.advice_file import AdviceRecommendation
from app.models.enums import UserRole
from app.models.graph import Household, RelationshipEdge
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.program_selection import ProgramOption, ProgramSelection
from app.models.scheme_facts import SchemeFact
from app.models.tenant import Firm

PASS, FAIL = [], []
R = UserRole
ROOT = Path(__file__).resolve().parents[2]


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = Firm(id=uuid.uuid4(), name="T", slug="t-in", base_currency="INR", jurisdiction="IN", settings={"licences": ["investment_adviser"]})
            other = Firm(id=uuid.uuid4(), name="O", slug="o-in", base_currency="INR", jurisdiction="IN", settings={})
            s.add_all([firm, other])
            await s.flush()
            today = firm_time.today(firm)

            def user(name, role):
                u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{name.split()[0].lower()}@t", full_name=name, role=role, hashed_password="x", is_active=True)
                s.add(u)
                return u
            rita, david, ann, bob = (user("Rita Shah", R.RESEARCH_CIO), user("David Okafor", R.COMPLIANCE), user("Ann Adviser", R.ADVISER),
                                     user("Bob Adviser", R.ADVISER))
            hs = {}
            for name in ("Ann Family", "Bob Family"):
                h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name)
                s.add(h)
                hs[name] = h
            await s.flush()
            s.add_all([RelationshipEdge(firm_id=firm.id, kind="adviser", from_type="user", from_id=ann.id, to_type="household", to_id=hs["Ann Family"].id),
                       RelationshipEdge(firm_id=firm.id, kind="adviser", from_type="user", from_id=bob.id, to_type="household", to_id=hs["Bob Family"].id)])
            plain = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="PLAIN", name="Plain Fund", asset_class="equity", currency="INR")
            sch = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="SCHEME1", name="Invented Flexi Fund", asset_class="equity", currency="INR",
                             values_tags={"amfi_code": "100001", "scheme": "Invented Flexi Fund", "fund_plan": "direct", "tax_class": "equity_fund",
                                          "tax_class_document": "Scheme information document"})
            foreign = Instrument(id=uuid.uuid4(), firm_id=other.id, symbol="THEIRS", name="Another firm's fund", asset_class="equity", currency="INR")
            s.add_all([plain, sch, foreign])
            await s.flush()
            await s.commit()
            ex = lambda u: ToolExecutors(s, u.id, u.role, firm.id)  # noqa: E731
            f = await s.get(Firm, firm.id)

            print("\n=== One read tool ===")
            check("read without a Confirm card", TOOLS["read_product_file"].change_state, ToolChangeState.NO)
            check("staff read it, a client does not", [("read_product_file" in tools_for_role(r)) for r in (R.ADVISER, R.COMPLIANCE, R.RESEARCH_CIO, R.CLIENT)],
                  [True, True, True, False])

            print("\n=== Nothing recorded is not assessed ===")
            file = await product_file.reading(s, f, plain, role=R.COMPLIANCE, user=david)
            check("five lenses", [l["lens"] for l in file["lenses"]], list(product_file.LENSES))
            check("each reads not assessed", {l["state"] for l in file["lenses"]}, {"not assessed"})
            check("and no reading under any is recorded", sum(l["readings_recorded"] for l in file["lenses"]), 0)
            check("not tiered, not offerable, no memo", (file["tier"]["label"], file["offerable"], file["memo"]["status"]), ("not tiered", False, "no memo"))
            check("no alternatives, and it says what none means", (file["alternatives"]["count"], "does not mean none was weighed" in file["alternatives"]["note"]), (0, True))
            check("it blocks nothing", file["blocks_offer"], False)

            print("\n=== The lenses carry what is recorded ===")
            await ex(rita).record_product_decision({"symbol": "SCHEME1", "status": "approved", "rationale": "Due diligence passed", "document": "DD memo 9",
                                                    "family": "Invented Flexi", "share_class": "direct"})
            await ex(rita).record_product_tier({"symbol": "SCHEME1", "tier": 3, "reason": "Equity, volatile", "document": "Research paper 4"})
            await ex(rita).record_target_market({"symbol": "SCHEME1", "document": "SID p.2", "objectives": ["growth"], "risk_profiles": ["growth"], "complexity": "simple"})
            await ex(rita).record_product_approval_part({"symbol": "SCHEME1", "part": "economics", "summary": "Total cost as the SID states", "document": "SID p.9"})
            await ex(rita).record_product_approval_part({"symbol": "SCHEME1", "part": "training", "summary": "Advisers briefed on the fund", "document": "Training log 3"})
            s.add(SchemeFact(created_at=utcnow(), firm_id=firm.id, instrument_id=sch.id, as_of=today, document="Factsheet Nov", exit_load=[{"rate": 0.01, "within_days": 365}],
                             inflow_status="open", recorded_by="r", recorded_by_role="research_cio"))
            await s.commit()
            file = await product_file.reading(s, f, sch, role=R.COMPLIANCE, user=david)
            lens = {l["lens"]: l for l in file["lenses"]}
            read = lambda l, k: next(r for r in lens[l]["readings"] if r["key"] == k)  # noqa: E731
            check("the memo's economics lens is recorded with its document", (lens["economics"]["state"], lens["economics"]["document"]), ("recorded", "SID p.9"))
            check("the other four lenses still read not assessed", [lens[k]["state"] for k in ("tax", "liquidity", "operations", "suitability")], ["not assessed"] * 4)
            check("a recorded tax class sits under tax, with its document", (read("tax", "tax_class")["state"], read("tax", "tax_class")["source"]),
                  ("recorded", "Scheme information document"))
            check("the exit load sits under liquidity, with its document", (read("liquidity", "exit_load")["value"], read("liquidity", "exit_load")["source"]),
                  ("1% within 365 days", "Factsheet Nov"))
            check("inflows sit under operations", read("operations", "inflow_status")["value"], "Open")
            check("share class and family sit under economics", read("economics", "share_class")["value"], "direct · Invented Flexi")
            check("no expense ratio recorded reads not assessed, never a figure", (read("economics", "ter")["state"], read("economics", "ter")["value"]), ("not assessed", None))
            check("a lock-in nobody recorded reads not assessed", read("liquidity", "lock_years")["state"], "not assessed")
            check("objectives come from the target market", read("suitability", "objectives")["value"], "growth")
            check("the other memo parts are carried", {p["part"]: p["state"] for p in file["other_parts"]},
                  {"operational_readiness": "not assessed", "counterparty": "not assessed", "training": "recorded", "sales_limits": "not assessed"})
            check("the tier is research's, awaiting compliance", (file["tier"]["label"], file["tier"]["needs_signoff"], file["tier"]["signed"]), ("Tier 3", True, False))
            check("not offerable, and the module's own reason is carried", file["why_not"], "compliance has not signed off its tier 3")
            await ex(david).sign_off_product_tier({"symbol": "SCHEME1", "reason": "Read the research paper and the offer document"})
            check("the sign-off shows", (await product_file.reading(s, f, sch, role=R.COMPLIANCE, user=david))["tier"]["signed_by"], "david@t")
            check("the shelf decision in force is carried (the tier is its newest)", (file["shelf"]["status"], file["shelf"]["document"]), ("approved", "Research paper 4"))
            check("the target market is carried", (file["target_market"]["document"], file["target_market"]["complexity"]), ("SID p.2", "simple"))

            print("\n=== Alternatives not taken ===")
            for name, h in hs.items():
                sel = ProgramSelection(firm_id=firm.id, household_id=h.id, version=1, decided_on=today, document="Selection note", assets={}, gates={},
                                       recorded_by="a", recorded_by_role="adviser")
                s.add(sel)
                await s.flush()
                s.add_all([ProgramOption(firm_id=firm.id, selection_id=sel.id, position=0, program="mf_model", status="declined", reason=f"{name}: fees too high",
                                         product="Invented Flexi Fund", instrument_id=sch.id),
                           ProgramOption(firm_id=firm.id, selection_id=sel.id, position=1, program="pms", status="chosen", reason="Chosen", product=None,
                                         instrument_id=plain.id)])
            s.add(AdviceRecommendation(firm_id=firm.id, household_id=hs["Ann Family"].id, category="investment", recommendation="Invest in an index fund",
                                       facts="Facts", data_as_of=today, assumption_version="v", alternatives=[{"option": "SCHEME1 active fund", "why_rejected": "Costlier"},
                                                                                                           {"option": "Do nothing", "why_rejected": "Idle cash"}],
                                       recommended_on=today, recorded_by="a", recorded_by_role="adviser"))
            await s.commit()
            alts = (await product_file.reading(s, f, sch, role=R.COMPLIANCE, user=david))["alternatives"]
            check("compliance reads the firm's: two program lines and one advice alternative", (alts["count"], alts["scope"]), (3, "the firm"))
            check("a chosen line is not an alternative not taken", all(a["status"] != "chosen" for a in alts["lines"]), True)
            check("an alternative that does not name the product is left out", all("Do nothing" != a["option"] for a in alts["lines"]), True)
            mine = (await product_file.reading(s, f, sch, role=R.ADVISER, user=ann))["alternatives"]
            check("an adviser reads their own clients': one program line and the advice alternative", (mine["count"], {a["household"] for a in mine["lines"]}, mine["scope"]),
                  (2, {"Ann Family"}, "the clients you advise"))
            bobs = (await product_file.reading(s, f, sch, role=R.ADVISER, user=bob))["alternatives"]
            check("the other adviser reads only theirs", (bobs["count"], {a["household"] for a in bobs["lines"]}), (1, {"Bob Family"}))
            check("a product chosen everywhere has none", (await product_file.reading(s, f, plain, role=R.COMPLIANCE, user=david))["alternatives"]["count"], 0)

            print("\n=== It reads and writes nothing ===")
            tables = [t.name for t in Base.metadata.sorted_tables]

            async def counts():
                return {t: (await s.execute(text(f'select count(*) from "{t}"'))).scalar() for t in tables}
            before = await counts()
            tool = await ex(ann).read_product_file({"symbol": "SCHEME1"})
            check("the tool reads the file and says what it holds", (len(tool["lenses"]), "holds nothing back" in tool["message"]), (5, True))
            check("no row was added to any table", await counts() == before, True)
            try:
                await ex(ann).read_product_file({"symbol": "THEIRS"})
                check("another firm's product is not found", False, True)
            except ExecutorError as e:
                check("another firm's product is not found", "no product" in str(e).lower(), True)
            check("the tool refuses nobody it should admit, and a client has none", ("read_product_file" in tools_for_role(R.CLIENT)), False)

            print("\n=== The module and the views ===")
            module = (ROOT / "backend" / "app" / "aurea_core" / "product_file.py").read_text(encoding="utf-8")
            check("the module adds, edits and deletes nothing", any(w in module for w in ("session.add", "session.delete", "setattr(", "flag_modified", "ledger.")), False)
            front = ROOT / "frontend"
            rd = lambda p: (front / p).read_text(encoding="utf-8")  # noqa: E731
            check("the card is drawn and the pane opens the products view", ('case "read_product_file":' in rd("app/workspace/components/artifacts/ArtifactRenderer.tsx"),
                                                                                 'case "read_product_file":' in rd("lib/paneViews.ts")), (True, True))
            check("the product view shows the file", "ProductFileCard" in rd("components/views/ProductsView.tsx"), True)
            check("the route returns it", '"file": await product_file.reading' in (ROOT / "backend" / "app" / "api" / "shelf.py").read_text(encoding="utf-8"), True)
            check("no menu entry of its own", "product-file" in rd("lib/nav.ts"), False)
            card = rd("app/workspace/components/artifacts/ProductFileCard.tsx")
            check("the card has its test ids", all(w in card for w in ("product-file-card", "product-file-lens-", "product-file-alternatives", "product-file-tier")), True)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for x in FAIL:
        print("  FAILED:", x)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
