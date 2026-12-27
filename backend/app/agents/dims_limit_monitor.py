"""DIMS limit monitor (New Zealand) - reads each discretionary mandate against its investment authority and puts each
limit break, with its two clocks, to a person (B-729).

A break is one proposal per mandate, kept up to date while it stands and closed when the book is back inside. The
quarter's report to the FMA is one proposal for the firm while it is due and not on record as filed.

It never trades, never changes an authority and files nothing with the FMA: a person does, and compliance records the
filing with its reference (`aurea_core/dims_limits.py`). Approving a proposal gives its approver a task with the date
the law's clock runs to. Whatever its tier it stops at a proposal, and the portfolio team or compliance decides
(`decision_rights.DIMS_LIMIT_AGENTS`).
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select

from app.atlas.base import AgentContext, BaseAgent, RecommendationDraft, Subject
from app.aurea_core import dims_gate, dims_limits, firm_time, investment_authority
from app.models.engagement import Task
from app.models.enums import AgentKey, AutonomyTier, TaskStatus
from app.models.graph import Mandate

SOURCE = "dims_limit_monitor"


class DimsLimitMonitorAgent(BaseAgent):
    key = AgentKey.DIMS_LIMIT_MONITOR
    name = "DIMS Limit Monitor"
    lifecycle_stage = "manage_optimise"
    default_tier = AutonomyTier.TIER_2
    scheduled = True
    # One proposal per mandate while a break stands; a run that no longer finds it closes it.
    expires_unraised = True
    # A report to a regulator is a person's: held for one whatever the tier.
    always_proposes = True

    async def sense(self, ctx: AgentContext) -> dict:
        if not dims_gate.holds_dims(ctx.firm):
            return {"applies": False, "rows": [], "quarter": None}
        logged = await dims_limits.observe(ctx.session, ctx.firm)
        view = await dims_limits.overview(ctx.session, ctx.firm)
        by_mandate: dict[str, dict] = {}
        for b in view["breaks"]:
            if b["state"] in (dims_limits.OPEN, dims_limits.REPORT_DUE):
                row = by_mandate.setdefault(b["mandate_id"], {"mandate_id": b["mandate_id"], "mandate": b["mandate"], "breaks": []})
                row["breaks"].append(b)
        return {"applies": True, "rows": list(by_mandate.values()), "quarter": view["quarter"], "logged": logged,
                "break_days": view["break_days"], "report_days": view["report_days"], "notes": view["notes"]}

    async def think(self, ctx: AgentContext, sensed: dict) -> list[RecommendationDraft]:
        if not sensed.get("applies"):
            return []
        drafts = []
        for row in sensed.get("rows") or []:
            breaks = row["breaks"]
            due = [b for b in breaks if b["state"] == dims_limits.REPORT_DUE]
            standing = [b for b in breaks if not b["cleared_on"]]
            said = "; ".join(investment_authority.words(b) + f", first seen {b['first_seen_on']}" for b in breaks)
            earliest = min(b["correct_by"] for b in breaks)
            household = await dims_gate.household_of(ctx.session, await ctx.session.get(Mandate, uuid.UUID(row["mandate_id"])))
            drafts.append(RecommendationDraft(
                # "limit(s)", not a plural that changes with the count: the title is the proposal's identity once its
                # numbers are stripped, and it must not change when one limit clears.
                title=f"Limit break - {row['mandate']}: {len(breaks)} limit(s) outside the investment authority",
                summary=said[0].upper() + said[1:] + ".",
                rationale=(
                    f"Read against the investment authority on file for this mandate. A break not corrected within "
                    f"{sensed['break_days']} working days of the firm becoming aware of it is reported to the FMA as soon as "
                    f"practicable after those days"
                    + (f": {len(due)} here has passed its days and is not on record as reported." if due
                       else f", and the earliest here runs to {earliest}.")
                    + (f" {len(breaks) - len(standing)} has since cleared and still counts, because it was not corrected in time."
                       if due and len(standing) < len(breaks) else "")
                    + " Approving gives you a task to correct or report it. Nothing trades and nothing is filed from here: a "
                      "person files with the FMA and compliance records the filing. Whether a break is material is a person's "
                      "judgement. Working days are counted as weekdays, with public holidays not modelled."
                ),
                confidence=0.9 if all(b.get("price_source") != "synthetic" for b in breaks) else 0.75,
                priority=1 if due else 2,
                subject=Subject("mandate", uuid.UUID(row["mandate_id"]), row["mandate"]),
                payload={"signal": "dims_limit_break", "breaks": breaks, "break_days": sensed["break_days"],
                         "correct_by": earliest, "report_due": len(due), "household": household.name if household else None,
                         "household_id": str(household.id) if household else None, "notes": sensed.get("notes")},
                evidence={"breaks": len(breaks), "report_due": len(due),
                          "price_source": "synthetic" if any(b.get("price_source") == "synthetic" for b in breaks) else "real"},
            ))
        q = sensed.get("quarter") or {}
        if q.get("state") in ("due", "overdue"):
            drafts.append(RecommendationDraft(
                title="Quarterly limit break report to the FMA",
                summary=(f"Quarter to {q['quarter_end']}: {q['breaks']} limit break(s) on the log; report due by {q['due_on']}"
                         + (", now overdue." if q["state"] == "overdue" else ".")),
                rationale=(
                    f"Within {sensed['report_days']} working days after each quarter a DIMS licensee reports to the FMA whether "
                    f"any limit break occurred. No filing for the quarter to {q['quarter_end']} is on record here. Approving "
                    f"gives you a task to file it; compliance then records the filing with its reference. Nothing is filed "
                    f"from here. Quarters are taken as calendar quarters and working days as weekdays, with public holidays "
                    f"not modelled."
                ),
                confidence=0.9,
                priority=1 if q["state"] == "overdue" else 2,
                # The quarter is in the subject, so one quarter's proposal is not the next one's.
                subject=Subject("firm", None, f"Quarter to {q['quarter_end']}"),
                payload={"signal": "dims_quarter_report", "quarter": q, "report_days": sensed["report_days"], "notes": sensed.get("notes")},
                evidence={"breaks": q["breaks"], "state": q["state"]},
            ))
        return drafts

    async def act(self, ctx: AgentContext, recommendation) -> dict:
        # At Tier 3 the runtime calls act() with nobody having decided, so the proposal stays open for one.
        if not recommendation.decided_by:
            return {"executed": False, "note": "A limit break is a person's to correct or report; this proposal is waiting "
                                               "for the portfolio team or compliance."}
        payload = {**(recommendation.payload or {}), **(recommendation.modified_payload or {})}
        quarterly = payload.get("signal") == "dims_quarter_report"
        due = (payload.get("quarter") or {}).get("due_on") if quarterly else payload.get("correct_by")
        title = (f"File the limit break report for the {recommendation.subject_label.lower()} with the FMA" if quarterly
                 else f"Correct or report the limit break on {recommendation.subject_label}")
        household_id = uuid.UUID(payload["household_id"]) if payload.get("household_id") else None
        existing = (await ctx.session.execute(select(Task).where(
            Task.firm_id == ctx.firm.id, Task.source == SOURCE, Task.title == title, Task.status == TaskStatus.OPEN).limit(1))).scalars().first()
        if existing:
            existing.detail = recommendation.summary
            await ctx.session.flush()
            return {"executed": True, "task_id": str(existing.id), "added": False,
                    "note": f"'{existing.title}' was already open, and now says what was found this time. Nothing was traded or filed."}
        task = Task(firm_id=ctx.firm.id, household_id=household_id, title=title[:280], detail=recommendation.summary,
                    status=TaskStatus.OPEN, source=SOURCE, subject_label=recommendation.subject_label,
                    due_date=max(date.fromisoformat(due), firm_time.today(ctx.firm)) if due else None,
                    assigned_to=recommendation.decided_by, assigned_by=recommendation.decided_by)
        ctx.session.add(task)
        await ctx.session.flush()
        return {"executed": True, "task_id": str(task.id), "added": True, "note": f"Added '{title}'. Nothing was traded or filed."}

    async def rollback(self, ctx: AgentContext, recommendation) -> dict:
        result = (recommendation.payload or {}).get("execution_result") or {}
        if not result.get("task_id") or not result.get("added"):
            return {"reversed": False, "note": "This decision added no task."}
        task = await ctx.session.get(Task, uuid.UUID(result["task_id"]))
        if task is None or str(task.status) != TaskStatus.OPEN.value:
            return {"reversed": False, "note": "The task has already been dealt with, so it stays."}
        task.status = TaskStatus.DISMISSED
        await ctx.session.flush()
        return {"reversed": True, "note": f"'{task.title}' was taken off the list."}
