"""B-559: an Indian firm's obligations grid and conflicts inventory (defects E2 and E3).

E2: the US rows written to every firm are marked inactive on an Indian one and Indian rows replace them. E3: evidence and
reviews carry a document and a history, "automated" is what a module reads and not a flag, and an empty grid is not assessed.

Runs against a throwaway SQLite database.

    python -m tests.verify_compliance_program
"""
from __future__ import annotations

import asyncio
import inspect
import sys
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
import seed.conflicts_wsp_backfill as backfill
from app.aurea_core import compliance_program as engine
from app.aurea_core import firm_time
from app.core.db import Base, utcnow
from app.core.security import UserRole
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.aml_monitoring import AlertDecision
from app.models.compliance_calendar import ComplianceFiling
from app.models.compliance_program import ComplianceProgramEvent, ConflictInventoryItem, WSPRule
from app.models.governance import LedgerEntry
from app.models.identity import User
from app.models.tenant import Firm
from seed import india_demo_backfill, india_obligations

PASS, FAIL = [], []
DOC = "Review memo, compliance share drive"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, work, words: str = "") -> None:
    try:
        await work
    except (ExecutorError, engine.ProgramError) as exc:
        check(label, words.lower() in str(exc).lower(), True)
        return
    check(label, "accepted", "refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(db, expire_on_commit=False)
    backfill.SessionLocal = Session

    async with Session() as s:
        firm = Firm(id=uuid.uuid4(), name="Demo India", slug="in", jurisdiction="IN",
                    settings={"licences": ["investment_adviser"]})
        usa = Firm(id=uuid.uuid4(), name="Demo US", slug="us", jurisdiction="US", settings={})
        s.add_all([firm, usa])
        await s.flush()
        user = User(firm_id=firm.id, email="cco@x", full_name="CCO", role=UserRole.COMPLIANCE, hashed_password="x")
        s.add(user)
        await s.flush()

        print("\n=== Empty reads not assessed ===")
        empty = await engine.overview(s, firm_id=firm.id)
        check("empty grid has no percentage", empty["summary"]["evidence_coverage"]["coverage_pct"], None)
        check("and says so", (empty["summary"]["evidence_coverage"]["state"], empty["summary"]["conflicts"]["state"]),
              ("not_assessed", "not_assessed"))

        # The state a deployed Indian firm is in: every US row, as the old backfill wrote them.
        for spec in backfill.CONFLICTS:
            s.add(ConflictInventoryItem(firm_id=firm.id, status="active", **spec))
        for spec in backfill.WSP_ROWS:
            s.add(WSPRule(firm_id=firm.id, is_active=True, change_log=[], **spec))
        await s.flush()
        # One a person has rewritten, and one carrying a date stamped the old way.
        own = (await s.execute(select(ConflictInventoryItem).where(ConflictInventoryItem.firm_id == firm.id,
                                                                  ConflictInventoryItem.conflict_key == "affiliated_products"))).scalar_one()
        own.mitigation = "The firm's own words"
        stamped = (await s.execute(select(WSPRule).where(WSPRule.firm_id == firm.id,
                                                         WSPRule.rule_key == "marketing.advertising_review"))).scalar_one()
        stamped.last_evidence_at = utcnow()
        await s.commit()

    print("\n=== E2: the backfill on an Indian and a US firm ===")
    await backfill.backfill()
    async with Session() as s:
        firm, usa = await s.get(Firm, firm.id), await s.get(Firm, usa.id)
        rows = await engine.grid(s, firm_id=firm.id, role=UserRole.COMPLIANCE)
        inventory = await engine.conflicts(s, firm_id=firm.id)
        live = {r["rule_key"] for r in rows if r["is_active"]}
        check("only Indian obligations are active", sorted(k for k in live if not k.startswith("in.")), [])
        check("the US rows are kept, inactive", sum(1 for r in rows if not r["is_active"]), len(backfill.WSP_ROWS))
        check("an adviser licence brings no portfolio manager row", "in.pms.monthly_report" in live, False)
        active = sorted(c["conflict_key"] for c in inventory if c["status"] == "active")
        check("the five Indian conflicts, and the one a person rewrote", active,
              ["affiliated_products", "in.advice_vs_distribution", "in.group_products", "in.platform_revenue_share",
               "in.referral_arrangements", "in.second_opinion_fee"])
        check("the other US conflicts are retired, not deleted", sum(1 for c in inventory if c["status"] == "retired"), 5)
        why = (await s.execute(select(ComplianceProgramEvent).where(ComplianceProgramEvent.firm_id == firm.id))).scalars().all()
        check("each carries why", {e.note for e in why}, {india_obligations.WHY_INACTIVE})
        check("a US firm keeps its US rows active", sum(1 for r in await engine.grid(s, firm_id=usa.id) if r["is_active"]),
              len(backfill.WSP_ROWS))
        check("a second run changes nothing", await india_obligations.add(s, firm), 0)
        check("nor on a US firm", await india_obligations.add(s, usa), 0)
        said = {c["conflict_key"]: c["fact"] for c in inventory}
        check("no group entity is not assessed", said["in.advice_vs_distribution"], "Not assessed: no group entity on file")
        check("an empty association register is not assessed", said["in.referral_arrangements"],
              "Not assessed: nothing on the association register")

        print("\n=== Obligations name their module and read its last record ===")
        by = {r["rule_key"]: r for r in rows}
        check("module named", (by["in.ia.annual_audit"]["module"], by["in.records.decision_ledger"]["module"]),
              ("Filing calendar", "Audit ledger"))
        check("nothing on file is not a pass", (by["in.ia.annual_audit"]["artefact"], by["in.ia.annual_audit"]["state"]), (None, "none"))
        check("a row no module evidences says so", (by["marketing.advertising_review"]["module"], by["marketing.advertising_review"]["evidence_automated"]),
              (None, False))
        today = firm_time.today(firm)
        s.add(ComplianceFiling(firm_id=firm.id, obligation="compliance_audit", period="2025-26", due_on=today, filed_on=today,
                               reference="AUD-1", recorded_by="cco@x"))
        s.add(AlertDecision(**_alert(firm)))
        await s.flush()
        by = {r["rule_key"]: r for r in await engine.grid(s, firm_id=firm.id, role=UserRole.COMPLIANCE)}
        check("the filing is read", by["in.ia.annual_audit"]["artefact"], {"on": today.isoformat(), "said": "Filed for 2025-26: AUD-1"})
        check("compliance reads the monitoring row", by["in.pmla.monitoring"]["artefact"]["said"], "Alert decided")
        adviser = {r["rule_key"]: r for r in await engine.grid(s, firm_id=firm.id, role=UserRole.ADVISER)}
        check("an adviser is told nothing about monitoring",
              (adviser["in.pmla.monitoring"]["state"], adviser["in.pmla.monitoring"]["artefact"], adviser["in.pmla.monitoring"]["stale"]),
              ("restricted", None, False))
        told = await ToolExecutors(s, user.id, UserRole.ADVISER, firm.id).read_compliance_program({})
        check("nor in the conversation", next(r for r in told["wsp_rules"] if r["rule_key"] == "in.pmla.monitoring")["artefact"], None)

        print("\n=== E3: evidence carries a document, a person and a history ===")
        ex = ToolExecutors(s, user.id, UserRole.COMPLIANCE, firm.id)
        key = "in.channel.off_channel"
        await refused("no document", ex.log_wsp_evidence({"rule_key": key}), "name the document")
        await refused("a date ahead", ex.log_wsp_evidence({"rule_key": key, "document": DOC,
                                                            "evidenced_on": (today + timedelta(days=1)).isoformat()}), "ahead")
        await refused("an adviser", ToolExecutors(s, user.id, UserRole.ADVISER, firm.id).log_wsp_evidence({"rule_key": key, "document": DOC}),
                      "compliance")
        await refused("an inactive US row", ex.log_wsp_evidence({"rule_key": "marketing.advertising_review", "document": DOC}), "inactive")
        await refused("another firm's row", ToolExecutors(s, user.id, UserRole.COMPLIANCE, usa.id).log_wsp_evidence(
            {"rule_key": key, "document": DOC}), "no wsp rule")
        entries = len((await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id))).scalars().all())
        card = await ex.preview_change("log_wsp_evidence", {"rule_key": key, "document": DOC})
        check("the card names the document", {r["label"]: r["value"] for r in card["rows"]}["Document"], DOC)
        await ex.log_wsp_evidence({"rule_key": key, "document": "First check", "evidenced_on": (today - timedelta(days=40)).isoformat()})
        await ex.log_wsp_evidence({"rule_key": key, "document": DOC})
        row = next(r for r in await engine.grid(s, firm_id=firm.id) if r["rule_key"] == key)
        check("both records kept", [h["document"] for h in row["history"]], ["First check", DOC])
        check("latest stands with who", (row["evidence"]["document"], row["evidence"]["by"], row["state"]), (DOC, "cco@x", "current"))
        check("each on the ledger", len((await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id))).scalars().all()) - entries, 2)
        old = next(r for r in await engine.grid(s, firm_id=firm.id) if r["rule_key"] == "marketing.advertising_review")
        check("a date stamped with no document is shown and not counted",
              (old["undocumented_stamp"] is not None, old["evidence"], old["state"]), (True, None, "none"))

        print("\n=== E3: reviews and changes do not overwrite ===")
        ck = "in.referral_arrangements"
        await refused("a review with no document", ex.mark_conflict_reviewed({"conflict_key": ck}), "name the document")
        await ex.mark_conflict_reviewed({"conflict_key": ck, "document": "Memo one", "notes": "first",
                                         "reviewed_on": (today - timedelta(days=30)).isoformat()})
        await ex.mark_conflict_reviewed({"conflict_key": ck, "document": "Memo two", "notes": "second"})
        await refused("a change with no reason", ex.record_conflict({"conflict_key": ck, "mitigation": "Referrers are listed"}), "reason")
        await refused("a change of nothing", ex.record_conflict({"conflict_key": ck, "mitigation": "Not recorded.", "reason": "no change"}),
                      "nothing given differs")
        await ex.record_conflict({"conflict_key": ck, "mitigation": "Referrers are listed", "reason": "Policy adopted"})
        item = next(c for c in await engine.conflicts(s, firm_id=firm.id) if c["conflict_key"] == ck)
        check("both reviews and their notes kept", [h["note"] for h in item["history"] if h["kind"] == "review"], ["first", "second"])
        check("the change keeps what it said before", next(h["changes"] for h in item["history"] if h["kind"] == "changed"),
              {"mitigation": ["Not recorded.", "Referrers are listed"]})
        await ex.mark_conflict_reviewed({"conflict_key": ck, "document": "Old memo", "reviewed_on": (today - timedelta(days=90)).isoformat()})
        item = next(c for c in await engine.conflicts(s, firm_id=firm.id) if c["conflict_key"] == ck)
        check("an earlier review added later does not move the date back", item["last_reviewed_at"][:10] >= (today - timedelta(days=1)).isoformat(), True)

        print("\n=== Automated is what a module reads ===")
        await refused("a new obligation missing its words", ex.record_obligation({"rule_key": "own.one", "obligation": "Own"}), "needs")
        await ex.record_obligation({"rule_key": "own.one", "obligation": "Own check", "designated_role": "Compliance",
                                    "supervisory_activity": "A check", "frequency": "monthly", "evidence_description": "A note"})
        mine = next(r for r in await engine.grid(s, firm_id=firm.id) if r["rule_key"] == "own.one")
        check("nobody can declare a row automated", (mine["evidence_automated"], mine["stale"]), (False, True))
        await refused("an unknown frequency", ex.record_obligation({"rule_key": "own.one", "frequency": "sometimes", "reason": "testing"}),
                      "frequency")

        print("\n=== A US row a person switched back on stays on ===")
        await ex.record_obligation({"rule_key": "records.decision_recorded", "is_active": True, "reason": "A US client book"})
        await india_obligations.add(s, firm)
        check("left as the person set it", (await s.execute(select(WSPRule.is_active).where(
            WSPRule.firm_id == firm.id, WSPRule.rule_key == "records.decision_recorded"))).scalar_one(), True)

    print("\n=== Entitlements ===")
    writes = ("mark_conflict_reviewed", "log_wsp_evidence", "record_conflict", "record_obligation")
    check("every write waits for a Confirm card", {TOOLS[k].change_state for k in writes}, {ToolChangeState.PAUSE_FOR_CONFIRMATION})
    check("and is compliance's or an admin's", {frozenset(TOOLS[k].roles_required) for k in writes},
          {frozenset({UserRole.COMPLIANCE, UserRole.ADMIN})})

    print("\n=== The India backfill runs the step ===")
    check("called from the backfill", "india_obligations.add" in inspect.getsource(india_demo_backfill.main), True)

    await db.dispose()
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


def _alert(firm: Firm) -> dict:
    """An alert decision with whatever its table requires."""
    from sqlalchemy import Date, DateTime, Integer, Numeric, Uuid

    values: dict = {"firm_id": firm.id}
    for column in AlertDecision.__table__.columns:
        if column.name in values or column.nullable or column.default is not None or column.server_default is not None or column.primary_key:
            continue
        kind = column.type
        values[column.name] = (utcnow() if isinstance(kind, DateTime) else utcnow().date() if isinstance(kind, Date)
                               else 1 if isinstance(kind, (Integer, Numeric)) else uuid.uuid4() if isinstance(kind, Uuid) else "x")
    return values


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
