"""Quarterly Client Pack (B-512): drafts one household's pack for the last finished quarter and proposes it.

The figures are other modules' readings, frozen on the draft (aurea_core/quarterly_pack.py); no model writes any of it.
It is a client report: only the household's recorded adviser approves it, compliance may stop it, and it stops at a
proposal whatever its tier (`agent_runs.forced_to_proposal`). Publishing and withdrawing are Research & Reporting's own
`act` and `rollback`. A rerun rewrites the draft still waiting for a decision."""
from __future__ import annotations

import uuid
from datetime import date

from app.agents.research_reporting import ResearchReportingAgent
from app.atlas.base import AgentContext, RecommendationDraft, Subject
from app.aurea_core import quarterly_pack, report_basis, reports
from app.aurea_core.graph import household_brain
from app.models.engagement import ClientReport
from app.models.enums import AgentKey, ReportStatus


class QuarterlyPackAgent(ResearchReportingAgent):
    key = AgentKey.QUARTERLY_PACK
    name = "Quarterly Client Pack"

    def on_approval(self, rec) -> str:
        return "The pack is published, and the client can read it"

    async def sense(self, ctx: AgentContext) -> dict:
        hid = ctx.subject.id if ctx.subject.type == "household" else None
        brain = await household_brain(ctx.session, hid, firm_id=ctx.firm.id) if hid else None
        if not brain:
            return {"applicable": False, "why": "A quarterly pack is drafted for one household."}
        return {"applicable": True, "household_id": str(hid), "brain": brain}

    async def think(self, ctx: AgentContext, sensed: dict) -> list[RecommendationDraft]:
        if not sensed.get("applicable"):
            return []
        brain = sensed["brain"]
        hid = uuid.UUID(sensed["household_id"])
        household = brain["household"]["name"]
        pack = await quarterly_pack.build(ctx.session, hid, firm_id=ctx.firm.id)
        quarter = pack["quarter"]
        today = pack["as_of"]
        basis = await report_basis.prices(ctx.session, ctx.firm.id, [a["id"] for a in brain.get("accounts") or []],
                                          date.fromisoformat(today))
        said = report_basis.disclosure(ctx.firm)
        sections = [
            {"heading": "About this pack",
             "body": f"For the quarter {quarter['label']}, {quarter['from']} to {quarter['to']}. Holdings, goals and "
                     f"allocation are as they stand on {today}."},
            {"heading": report_basis.BASIS_HEADING, "body": report_basis.words(basis)},
            *[{"heading": s["title"], "body": quarterly_pack.body(s)} for s in pack["sections"]],
            *[{"heading": b["title"], "body": b["words"]} for b in pack["block_words"]],
            report_basis.disclosure_section(ctx.firm, said),
        ]
        data = {"kind": quarterly_pack.KIND, "as_of": today, "pack": pack, "price_basis": basis, "disclosure": said,
                "allocation": brain["totals"]["by_asset_class"],
                **({"price_source": "synthetic"} if basis["synthetic"] else {})}
        title = f"Quarterly client pack — {household}"
        period = f"{quarter['label']} · as at {today}"
        report = await reports.waiting_draft(ctx.session, ctx.firm.id, hid, agent=AgentKey.QUARTERLY_PACK.value)
        if report:
            report.title, report.period, report.sections, report.data = title, period, sections, data
        else:
            report = ClientReport(firm_id=ctx.firm.id, household_id=hid, title=title, period=period,
                                  status=ReportStatus.DRAFT, sections=sections, data=data)
            ctx.session.add(report)
        await ctx.session.flush()
        missing = [s["title"] for s in pack["sections"] if s["status"] == quarterly_pack.NOT_ASSESSED]
        return [RecommendationDraft(
            title=f"Quarterly client pack — {household}",
            summary=(f"Pack for {quarter['label']} drafted: {len(pack['sections'])} sections."
                     + (f" Not assessed: {', '.join(missing)}." if missing else "")
                     + (f" Synthetic price under its figures: {', '.join(basis['synthetic'])}." if basis["synthetic"] else "")
                     + ("" if pack["blocks"] else " No disclosure blocks are recorded.")),
            rationale=("Set out from the figures on file, frozen as drafted; no model wrote any of it. Approving publishes "
                       "it to the client."),
            confidence=0.9, priority=3,
            subject=Subject("household", hid, household),
            payload={"report_id": str(report.id), "sections": sections, "period": period, "kind": quarterly_pack.KIND,
                     "quarter": quarter["label"], **report_basis.summary(data)},
            evidence={"data_confidence": brain["totals"]["data_confidence"], "as_of": today,
                      "sections": {s["key"]: s["status"] for s in pack["sections"]}},
        )]
