"""Scheme Watch - reads every research thesis's triggers against the recorded facts and puts what fired to research
(B-446, India L200-3 section 8).

One proposal per scheme while any of its watch items is open, brought up to date by each run and closed when none is
left to decide. A trigger fires only on recorded facts (`aurea_core/research_file.py`), and each item keeps the day it
was raised and the day it is to be decided by.

It never trades and changes no holding, model or mandate. Approving records the proposed disposition with the
approver's reason: watch (the shelf moves to watch), or exit where the shelf already closes the scheme (each holding
household's adviser gets a task). Keeping a scheme as it stands, or choosing otherwise, is `disposition_watch`.
Dismissing decides nothing: the triggers stay open and keep ageing, and the next run raises them again. It stops at a
proposal whatever its tier, and only research or the portfolio team decides (`decision_rights.RESEARCH_WATCH_AGENTS`).
"""
from __future__ import annotations

from datetime import date

from app.atlas.base import AgentContext, BaseAgent, RecommendationDraft, Subject
from app.aurea_core import firm_time, product_exit, research_file, shelf
from app.models.enums import AgentKey, AutonomyTier
from app.models.identity import User
from app.models.portfolio import Instrument


class SchemeWatchAgent(BaseAgent):
    key = AgentKey.SCHEME_WATCH
    name = "Scheme Watch"
    lifecycle_stage = "manage_optimise"
    default_tier = AutonomyTier.TIER_2
    scheduled = True
    # A scheme with nothing left to decide has no proposal.
    expires_unraised = True
    # Held for a person at any tier: a disposition is research's judgment.
    always_proposes = True

    def on_approval(self, rec) -> str:
        picked = (rec.payload or {}).get("disposition")
        return ("Records the exit with your reason and gives each holding household's adviser a task; nothing is sold"
                if picked == "exit" else "Records watch with your reason and moves the shelf to watch; nothing is traded")

    async def sense(self, ctx: AgentContext) -> dict:
        s = ctx.session
        only = ctx.subject.id if ctx.subject.type == "instrument" else None
        counts = await research_file.raise_items(s, ctx.firm, instrument_id=only)
        if not research_file.applies(ctx.firm):
            return {"rows": [], **counts}
        today = firm_time.today(ctx.firm)
        decided = await shelf.decisions(s, ctx.firm.id)
        theses = await research_file.standing_theses(s, firm_id=ctx.firm.id)
        grouped: dict = {}
        for item, rows in await research_file.open_items(s, ctx.firm, instrument_id=only):
            grouped.setdefault(item.instrument_id, []).append((item, rows))
        out = []
        for instrument_id, mine in grouped.items():
            inst = await s.get(Instrument, instrument_id)
            households = await product_exit.holder_households(s, ctx.firm, inst)
            row = decided.get(instrument_id)
            thesis = theses.get(instrument_id)
            out.append({
                "instrument_id": str(inst.id), "symbol": inst.symbol, "name": inst.name,
                "shelf_status": row.status if row else "not_reviewed",
                "thesis_version": thesis.version if thesis else None,
                "items": [research_file.item_view(i, d, today, inst) for i, d in mine],
                "households": sum(1 for h in households if h["units"])})
        out.sort(key=lambda r: r["symbol"])
        return {"rows": out, **counts}

    async def think(self, ctx: AgentContext, sensed: dict) -> list[RecommendationDraft]:
        drafts = []
        for row in sensed.get("rows") or []:
            items = row["items"]
            past = [i for i in items if i["past_clock"]]
            due = min(i["due_on"] for i in items)
            closed = row["shelf_status"] == "closed"
            proposed = "exit" if closed else "watch"
            what = ("Approving records an exit, since the shelf already closes it: each holding household's adviser gets a task."
                    if closed else "Approving moves it to watch on the shelf.")
            found = " ".join(f"{i['kind_label']}: {i['finding']}." for i in items)
            drafts.append(RecommendationDraft(
                title=f"Watch triggers to decide - {row['name']}",
                summary=(f"{len(items)} trigger(s) waiting on {row['symbol']}, decide by {firm_time.spoken(date.fromisoformat(due))}"
                         + (f"; {len(past)} past the clock" if past else "") + "."),
                rationale=(f"{found} Read against version {row['thesis_version']} of the research file. {what} Give the reason. "
                           "To keep it as it stands, or to choose otherwise, record the disposition instead. Dismissing "
                           "decides nothing and the triggers keep ageing. Nothing is traded either way."),
                confidence=0.9, priority=2 if past else 3,
                subject=Subject("instrument", row["instrument_id"], row["name"]),
                payload={"signal": "scheme_watch", "instrument_id": row["instrument_id"], "symbol": row["symbol"],
                         "disposition": proposed, "shelf_status": row["shelf_status"], "households": row["households"],
                         "items": [{k: i[k] for k in ("id", "kind", "kind_label", "finding", "raised_on", "due_on", "age_days",
                                                      "past_clock", "cleared_on")} for i in items]},
                evidence={"source": "Scheme screen and recorded scheme facts", "thesis_version": row["thesis_version"],
                          "triggers": len(items), "past_clock": len(past)},
            ))
        return drafts

    async def act(self, ctx: AgentContext, recommendation) -> dict:
        if not recommendation.decided_by:
            return {"executed": False, "note": "A watch trigger is decided only by research or the portfolio team; this proposal "
                                               "is waiting for that decision."}
        payload = {**(recommendation.payload or {}), **(recommendation.modified_payload or {})}
        approver = await ctx.session.get(User, recommendation.decided_by)
        try:
            done = await research_file.disposition(
                ctx.session, ctx.firm, approver.role if approver else None, by=approver.email if approver else "unknown",
                user_id=recommendation.decided_by, recommendation_id=recommendation.id, symbol=(recommendation.payload or {}).get("symbol"),
                decision=payload.get("disposition"), reason=recommendation.decision_note,
                item_ids=[i["id"] for i in payload.get("items") or []])
        except research_file.ResearchError as exc:
            return {"executed": False, "note": f"Nothing was recorded: {exc}"}
        note = f"Recorded {done['decision']} for {done['instrument'].symbol} on {len(done['items'])} trigger(s)"
        if done["shelf_decision_id"]:
            note += f"; the shelf now reads {done['becomes']}"
        if done["task_ids"]:
            note += f"; {len(done['task_ids'])} task(s) for advisers"
        return {"executed": True, "decision": done["decision"], "task_ids": done["task_ids"], "note": note + ". Nothing was traded."}

    async def rollback(self, ctx: AgentContext, recommendation) -> dict:
        result = await research_file.withdraw(ctx.session, ctx.firm, recommendation.id, by="rollback", role="rollback")
        note = f"Reopened {result['reopened']} trigger(s) and dismissed {result['tasks_dismissed']} open task(s)."
        if result["shelf_left"]:
            note += " The shelf decision stays on file: research records the next one."
        return {"reversed": result["reopened"] > 0, **result, "note": note}
