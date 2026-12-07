"""Prove product facts cited on advice (B-564, India L200-7 item 8).

  1. A recommendation names the products it relies on, and each record on file for them is frozen onto it as read.
  2. The Confirm card names what will be cited, and writes nothing; a record asked for and not on file is refused.
  3. A later version of a record changes nothing already on file; a record dated after the advice is not cited.
  4. A product with nothing on file may be named: the recommendation reads "not cited", and nothing is blocked.
  5. The sample audit shows each drawn file as cited or not cited, and one made before this as not kept.
  6. Another firm's product is never cited, and no client holds a tool for any of it.

Runs against a throwaway SQLite database.

    python -m tests.verify_advice_citations
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import firm_time
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.advice_file import AdviceRecommendation
from app.models.enums import UserRole as R
from app.models.graph import Household
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.product_approval import ProductApprovalPart
from app.models.product_distribution import ProductTargetMarket
from app.models.research_file import ResearchThesis
from app.models.scheme_facts import SchemeFact
from app.models.shelf import ProductDecision
from app.models.tenant import Firm

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except ExecutorError as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:160]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def section(title: str, fn) -> None:
    print(f"\n=== {title} ===")
    try:
        await fn()
    except Exception as exc:  # noqa: BLE001 - reported as a failure with what raised
        FAIL.append(title)
        print(f"  FAIL  {title}: {type(exc).__name__}: {str(exc)[:300]}")


def labels(card: dict) -> dict:
    return {r["label"]: r["value"] for r in card["rows"]}


def advice(household_id, **over) -> dict:
    return {"household_id": str(household_id), "category": "investment", "recommendation": "Move the idle cash into the index fund",
            "facts": "The index fund carries no exit load after 30 days",
            "alternatives": [{"option": "Leave it", "why_rejected": "It earns less"}], **over}


def facts_of(row: dict, symbol: str, kind: str) -> dict:
    product = next(p for p in row["product_citations"] if p["symbol"] == symbol)
    record = next(r for r in product["records"] if r["kind"] == kind)
    return {f["label"]: f["value"] for f in record["facts"]}


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            # An Indian firm with no adviser licence recorded is not held before advice; the sample audit needs the licence.
            firm = Firm(id=uuid.uuid4(), name="Neem", slug="neem", base_currency="INR", jurisdiction="IN", settings={})
            other = Firm(id=uuid.uuid4(), name="Other", slug="other", base_currency="INR", jurisdiction="IN", settings={})
            s.add_all([firm, other])
            await s.flush()
            today = firm_time.today(firm)
            ann = User(id=uuid.uuid4(), firm_id=firm.id, email="ann@x.test", full_name="Ann Adviser", role=R.ADVISER, hashed_password="x", is_active=True)
            cora = User(id=uuid.uuid4(), firm_id=firm.id, email="cora@x.test", full_name="Cora Compliance", role=R.COMPLIANCE, hashed_password="x", is_active=True)
            home = Household(id=uuid.uuid4(), firm_id=firm.id, name="The Raos")
            index = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="NIFTYIDX", name="Demo Nifty Index Fund", asset_class="equity",
                               currency="INR", values_tags={"amfi_code": "900001"})
            bare = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="BAREFUND", name="Demo Unreviewed Fund", asset_class="equity", currency="INR")
            theirs = Instrument(id=uuid.uuid4(), firm_id=other.id, symbol="THEIRS", name="Demo Other Firm Fund", asset_class="equity", currency="INR")
            s.add_all([ann, cora, home, index, bare, theirs])
            await s.flush()
            before = today - timedelta(days=10)

            def thesis(version, why, on):
                return ResearchThesis(firm_id=firm.id, instrument_id=index.id, version=version, segment="large_cap", role="core", choice="passive",
                                      why=why, would_end="Tracking error widening for a year", evidence=[], triggers=[{"kind": "manager_change"}],
                                      clock_days=14, review_due=today + timedelta(days=90), baseline={}, document="Demo research note one",
                                      written_on=on, recorded_by="research", recorded_by_role="research_cio")

            s.add_all([
                thesis(1, "Low cost exposure to large companies", before),
                ProductDecision(firm_id=firm.id, instrument_id=index.id, status="approved", rationale="Core large cap exposure",
                                document="Demo shelf minute", reviewed_on=before, expense_ratio=0.002, decided_by="research",
                                decided_by_role="research_cio"),
                SchemeFact(firm_id=firm.id, instrument_id=index.id, as_of=before, document="Demo scheme document",
                           exit_load=[{"rate": 0.0025, "within_days": 30}], recorded_by="research", recorded_by_role="research_cio"),
                ProductApprovalPart(firm_id=firm.id, instrument_id=index.id, part="lens_economics", summary="Cheaper than the active peers read",
                                    document="Demo approval memo", recorded_on=before, recorded_by="research", recorded_by_role="research_cio"),
                ProductTargetMarket(firm_id=firm.id, instrument_id=index.id, version=1, risk_profiles=["balanced"], min_horizon_years=5,
                                    liquidity="daily", document="Demo scheme document", as_of=before, recorded_by="research",
                                    recorded_by_role="research_cio"),
            ])
            await s.commit()

            def ex(u) -> ToolExecutors:
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def count() -> int:
                return (await s.execute(select(func.count()).select_from(AdviceRecommendation))).scalar_one()

            made: dict = {}

            async def tools():
                inputs = {i.name for i in TOOLS["record_recommendation"].inputs}
                check("record_recommendation takes the products relied on", "product_records" in inputs, True)
                check("no client holds the advice file's tools",
                      [k for k in ("record_recommendation", "read_advice_file", "record_advice_audit")
                       if k in CLIENT_TOOLS or k in tools_for_role(R.CLIENT)], [])
                renderer = (ROOT / "frontend" / "app" / "workspace" / "components" / "artifacts" / "AdviceFileCard.tsx").read_text(encoding="utf-8")
                view = (ROOT / "frontend" / "components" / "views" / "AdviceFileView.tsx").read_text(encoding="utf-8")
                audit = (ROOT / "frontend" / "app" / "workspace" / "components" / "artifacts" / "AdvicePracticeCard.tsx").read_text(encoding="utf-8")
                check("the card, the page and the audit chips show it",
                      ("CitationChips" in renderer, "CitationChips" in view, "audit-product-facts" in audit), (True, True, True))
                boot = (ROOT / "backend" / "app" / "db_bootstrap.py").read_text(encoding="utf-8")
                check("the new column is added to a deployed table", "ADD COLUMN IF NOT EXISTS product_citations JSON" in boot, True)

            await section("The tool, the screens and the column", tools)

            async def cite():
                terms = advice(home.id, product_records=[{"symbol": "NIFTYIDX"}])
                card = labels(await ex(ann).preview_change("record_recommendation", terms))
                said = card.get("Product records cited", "")
                check("the card names each record that will be cited",
                      [w for w in ("Research thesis", "Shelf decision", "Scheme documents", "Approval memo", "Target market") if w not in said], [])
                check("  and writes nothing", await count(), 0)
                row = await ex(ann).record_recommendation(terms)
                made["cited"] = row
                check("the record reads cited", row["product_facts"], "cited")
                check("with every record on file for the product",
                      [r["kind"] for r in row["product_citations"][0]["records"]], ["research", "shelf", "scheme", "memo", "target_market"])
                check("  the exit load as the scheme document states it", facts_of(row, "NIFTYIDX", "scheme")["Exit load"], "0.25% within 30 days")
                check("  the thesis's reason", facts_of(row, "NIFTYIDX", "research")["Why held"], "Low cost exposure to large companies")
                check("  the shelf's expense ratio", facts_of(row, "NIFTYIDX", "shelf")["Expense ratio"], "0.2%")
                one = await ex(ann).record_recommendation(advice(home.id, product_records=[{"symbol": "niftyidx", "record": "research"}]))
                check("one record may be named alone", [r["kind"] for r in one["product_citations"][0]["records"]], ["research"])

            await section("Records are cited, frozen as read", cite)

            async def frozen():
                s.add(thesis(2, "A different reason recorded later", today))
                await s.flush()
                got = await ex(ann).read_advice_file({"household_id": str(home.id)})
                kept = next(r for r in got["recommendations"] if r["id"] == made["cited"]["id"])
                check("a later thesis changes no record", facts_of(kept, "NIFTYIDX", "research")["Why held"], "Low cost exposure to large companies")
                old = await ex(ann).record_recommendation(advice(home.id, product_records=["NIFTYIDX"],
                                                                 recommended_on=(today - timedelta(days=2)).isoformat()))
                check("advice made before the new version cites the one then on file",
                      facts_of(old, "NIFTYIDX", "research")["Why held"], "Low cost exposure to large companies")
                early = await ex(ann).record_recommendation(advice(home.id, product_records=["NIFTYIDX"],
                                                                   recommended_on=(before - timedelta(days=1)).isoformat()))
                check("a record dated after the advice is not cited", (early["product_facts"], early["product_citations"][0]["records"]), ("not_cited", []))

            await section("Frozen, and as on file that day", frozen)

            async def not_cited():
                none = await ex(ann).record_recommendation(advice(home.id))
                made["none"] = none
                check("a recommendation naming no record reads not cited", (none["product_facts"], none["product_citations"]), ("not_cited", []))
                card = labels(await ex(ann).preview_change("record_recommendation", advice(home.id)))
                check("  and the card says none is cited", card["Product records cited"], "None")
                terms = advice(home.id, product_records=["NIFTYIDX", "BAREFUND"])
                card = labels(await ex(ann).preview_change("record_recommendation", terms))
                check("a product with nothing on file is named as such", "BAREFUND: nothing on file" in card["Product records cited"], True)
                part = await ex(ann).record_recommendation(terms)
                check("  it is recorded, not blocked, and reads not cited", (part["status"], part["product_facts"]), ("open", "not_cited"))
                n = await count()
                await refused("a record asked for and not on file is refused",
                              ex(ann).preview_change("record_recommendation", advice(home.id, product_records=[{"symbol": "BAREFUND", "record": "research"}])),
                              "no research thesis")
                await refused("an unknown record kind is refused",
                              ex(ann).record_recommendation(advice(home.id, product_records=[{"symbol": "NIFTYIDX", "record": "brochure"}])), "research, shelf")
                await refused("another firm's product is never cited",
                              ex(ann).record_recommendation(advice(home.id, product_records=["THEIRS"])), "THEIRS")
                await refused("compliance records no advice", ex(cora).record_recommendation(advice(home.id, product_records=["NIFTYIDX"])), "adviser")
                check("nothing was written by any refusal", await count(), n)

            await section("Not cited", not_cited)

            async def audit():
                firm.settings = {"licences": ["investment_adviser"]}
                await s.flush()
                row = (await s.execute(select(AdviceRecommendation).where(AdviceRecommendation.id == uuid.UUID(made["none"]["id"])))).scalar_one()
                row.product_citations = None            # as a record made before this was kept
                await s.flush()
                size = await count()
                drawn = await ex(cora).draw_advice_audit({"size": size})
                states = {f["recommendation_id"]: f["checks"]["product_facts"] for f in drawn["audits"][0]["files"]}
                check("a drawn file with its records reads cited", states[made["cited"]["id"]], "cited")
                check("one made before this reads not kept", states[made["none"]["id"]], "not_kept")
                check("the rest read cited or not cited", sorted(set(states.values())), ["cited", "not_cited", "not_kept"])
                read = await ex(cora).read_advice_audit({})
                check("the conversation is told how many cite nothing", "no product record cited" in read["message"], True)
                rid = next(k for k, v in states.items() if v == "not_cited")
                finding = {"recommendation_id": rid, "outcome": "finding",
                           "findings": [{"item": "product_facts", "words": "The rationale states a product fact the file does not show"}]}
                card = labels(await ex(cora).preview_change("record_advice_audit", finding))
                check("the result's card shows it", card["Product facts on the record"], "not cited")
                done = await ex(cora).record_advice_audit(finding)
                check("and the finding is counted under product facts", done["metrics"]["by_item"], {"product_facts": 1})

            await section("The sample audit", audit)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("Failed: " + "; ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
