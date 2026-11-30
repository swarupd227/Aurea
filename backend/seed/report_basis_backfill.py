"""List the client reports that reached a client without saying what they rest on (B-499). It only reads.

    python -m seed.report_basis_backfill

A report published before this is listed with each thing it lacked: no price basis, no disclosure words, a claim of
stated values where none are on file, an approval by someone who is not the household's adviser (as recorded today), or
paperwork not on file today. Nothing published is rewritten: a person withdraws it (withdraw_report) and has it
redrafted, or writes to the client. The undecided drafts that can no longer be published as they stand are listed too; a
rerun of the agent redrafts each. No firm's data is changed.
"""
from __future__ import annotations

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import advisers, pre_advice, report_basis, reports
from app.core.db import SessionLocal
from app.models.engagement import ClientReport
from app.models.enums import RecommendationStatus, ReportStatus
from app.models.graph import Household
from app.models.identity import User
from app.models.tenant import Firm


def _why(report: ClientReport, household: Household | None) -> list[str]:
    """What the report itself lacked or claimed; asked only of one published before it carried the firm's words."""
    data = report.data or {}
    out = []
    if data.get("kind") != "plan_summary" and "price_basis" not in data:
        out.append("no price basis")
    out.append("no disclosure words")
    text = reports.client_text(report).lower()
    values = (household.values if household else None) or {}
    themes, exclusions = values.get("themes"), values.get("exclusions")
    if ("stated values" in text or "stated exclusions" in text) and not (themes or exclusions):
        out.append("claims stated values; none are on file")
    elif "stated exclusions" in text and not exclusions:
        out.append("claims stated exclusions; none are on file")
    return out


async def found(session: AsyncSession, firm: Firm) -> dict:
    homes = {h.id: h for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    people = {u.id: u.full_name for u in (await session.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
    held = await advisers.of_households(session, firm.id)
    proposed = await reports.proposals(session, firm.id)
    published, redraft = [], []
    for r in (await session.execute(select(ClientReport).where(ClientReport.firm_id == firm.id)
                                    .order_by(ClientReport.created_at.asc()))).scalars().all():
        home = homes.get(r.household_id)
        rec = proposed.get(str(r.id))
        row = {"report_id": str(r.id), "household": home.name if home else None, "title": r.title, "period": r.period}
        if str(r.status) != ReportStatus.CLIENT_READY.value:
            why = report_basis.release_refusal(firm, r.data)
            if why and rec is not None and str(rec.status) == RecommendationStatus.PROPOSED.value:
                redraft.append({**row, "recommendation_id": str(rec.id), "why": why})
            continue
        if "disclosure" in (r.data or {}):       # published through today's checks: nothing to list
            continue
        why = _why(r, home)
        summary = (r.data or {}).get("kind") == "plan_summary"       # any adviser may publish one nobody holds (B-196)
        # Judged on whose client the household is, and on its paperwork, as recorded today.
        if rec is not None and rec.decided_by and rec.decided_by != held.get(r.household_id) and not (summary and r.household_id not in held):
            why.append("published by someone who is not the household's adviser")
        if await pre_advice.household_refusal(session, firm, r.household_id):
            why.append("the household's paperwork is not on file")
        if why:
            published.append({**row, "published_at": r.published_at.isoformat() if r.published_at else None,
                              "decided_by": people.get(rec.decided_by) if rec is not None else None, "why": why})
    return {"published": published, "redraft": redraft}


def lines(result: dict) -> list[str]:
    out = [f"Published client reports that did not say what they rest on, or went out ungated: {len(result['published'])}"]
    for r in result["published"]:
        out.append(f"  {r['household']}: {r['title']} ({r['period']}), published {r['published_at']}"
                   + (f" on {r['decided_by']}'s approval" if r["decided_by"] else "") + f". Report {r['report_id']}: "
                   + "; ".join(r["why"]) + ".")
    out.append(f"Undecided drafts to redraft before they can be published: {len(result['redraft'])}")
    out += [f"  {r['household']}: {r['title']} ({r['period']}). Proposal {r['recommendation_id']}" for r in result["redraft"]]
    return out


async def main() -> None:
    async with SessionLocal() as session:
        for firm in (await session.execute(select(Firm).order_by(Firm.slug))).scalars().all():
            print(f"\n{firm.name} ({firm.slug})")
            for line in lines(await found(session, firm)):
                print(line)


if __name__ == "__main__":
    asyncio.run(main())
