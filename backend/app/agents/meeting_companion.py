"""Meeting companion & note agent (spec Table 9) — deep. Tier 1/2 — adviser approves.

Turns a meeting transcript into structured notes, action items and proposed goals — 'the
transcript becomes the control plane for downstream work'. Extraction is deterministic
(auditable); the LLM adds a narrative summary. On approval, action items become Tasks and
proposed objectives become Goals, and the meeting is marked completed. A goal is created with what was said and nothing
else (B-393): no horizon, funding share or date is made up (the goals engine names what it assumes), and one with no
amount is not created, because a goal of nothing would read as met."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta

from app.agents._common import firm_voice, narrate
from app.llm import usage as usage_mod
from app.llm.service import firm_llm_creds, llm_service
from app.atlas.base import AgentContext, BaseAgent, RecommendationDraft, Subject
from app.aurea_core import firm_time
from app.core.db import utcnow
from app.models.engagement import Meeting, Task
from app.models.enums import AgentKey, AutonomyTier, MeetingStatus, TaskStatus
from app.models.graph import Goal

ACTION_CUES = ["send", "review", "model", "free up", "set up", "follow up", "prepare",
               "update", "rebalance", "arrange", "schedule", "draft", "look at"]
GOAL_WORDS = {"deposit": "property", "house": "property", "gift": "legacy", "education": "education",
              "retire": "retirement", "retirement": "retirement", "school": "education"}
NEG_SENTIMENT = ["nervous", "worried", "anxious", "concerned", "scared", "uneasy"]
POS_SENTIMENT = ["happy", "confident", "pleased", "excited", "reassured"]


def _parse_amount(text: str) -> float | None:
    m = re.search(r"\$?\s?([\d,]+(?:\.\d+)?)\s?([kKmM])?", text)
    if not m:
        return None
    try:
        val = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    suffix = (m.group(2) or "").lower()
    if suffix == "k":
        val *= 1_000
    elif suffix == "m":
        val *= 1_000_000
    return val if val >= 100 else None



# The shape the meeting companion's notes come back in (B-625): a tool the model must call, not JSON in free text.
NOTES_SCHEMA = {
    "name": "record_meeting_notes",
    "description": "The notes, follow-ups and goals a meeting transcript states, never estimated.",
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {"type": "array", "items": {"type": "string"}, "maxItems": 5, "description": "Up to 5 short factual bullets"},
            "sentiment": {"type": "string", "enum": ["positive", "neutral", "cautious"]},
            "action_items": {"type": "array", "items": {"type": "string"}, "description": "Short imperative adviser commitments"},
            "proposed_goals": {"type": "array", "items": {"type": "object", "properties": {
                "name": {"type": "string"},
                "kind": {"type": "string", "enum": ["retirement", "education", "property", "legacy", "other"]},
                "target_amount": {"type": "number", "description": "0 if no amount was said"},
                "target_date": {"type": ["string", "null"], "description": "YYYY-MM-DD only if the transcript states a date"}},
                "required": ["name", "kind", "target_amount"]}},
        },
        "required": ["summary", "sentiment", "action_items", "proposed_goals"],
    },
}

class MeetingCompanionAgent(BaseAgent):
    key = AgentKey.MEETING_COMPANION
    name = "Meeting Companion & Note"
    lifecycle_stage = "advise_engage"
    default_tier = AutonomyTier.TIER_1

    async def sense(self, ctx: AgentContext) -> dict:
        meeting = await ctx.session.get(Meeting, ctx.subject.id) if ctx.subject.type == "meeting" else None
        transcript = (meeting.transcript if meeting else None) or (ctx.config or {}).get("transcript")
        if not transcript:
            transcript = (
                "Adviser: How are you feeling about the portfolio?\n"
                "Client: A bit nervous after the dip, and we want to help our daughter with a "
                "house deposit next year — about $150k.\n"
                "Adviser: Understood. I'll review your cash buffer and model a tax-efficient drawdown, "
                "and set up the gifting goal in your plan."
            )
        return {"applicable": bool(meeting or ctx.subject.id),
                "meeting_id": str(meeting.id) if meeting else None,
                "household_id": str(meeting.household_id) if meeting else None,
                "transcript": transcript}

    async def think(self, ctx: AgentContext, sensed: dict) -> list[RecommendationDraft]:
        if not sensed.get("applicable"):
            return []
        transcript = sensed["transcript"]
        lines = [ln.strip() for ln in transcript.splitlines() if ln.strip()]

        action_items, proposed_goals, summary = [], [], []
        sentiment = "neutral"
        for ln in lines:
            low = ln.lower()
            speaker, _, said = ln.partition(":")
            said = said.strip() or ln
            if any(w in low for w in NEG_SENTIMENT):
                sentiment = "cautious"
            elif any(w in low for w in POS_SENTIMENT) and sentiment == "neutral":
                sentiment = "positive"
            # Action items from the adviser's commitments.
            if "adviser" in speaker.lower():
                for clause in re.split(r"[,;.]| and ", said):
                    cl = clause.strip()
                    if any(cue in cl.lower() for cue in ACTION_CUES) and len(cl) > 8:
                        action_items.append(cl[0].upper() + cl[1:])
            else:
                if said and "?" not in said:
                    summary.append(said)
            # Proposed goals from amounts + context.
            amount = _parse_amount(said)
            if amount:
                kind = next((v for k, v in GOAL_WORDS.items() if k in low), None)
                if kind:
                    # No date: the words matched here do not date the goal.
                    proposed_goals.append({"name": f"{kind.title()} goal", "kind": kind, "target_amount": amount, "target_date": None})

        notes = {"summary": summary[:5], "sentiment": sentiment,
                 "action_items": action_items, "proposed_goals": proposed_goals,
                 "extracted_by": "rules"}

        # Prefer a real LLM structured extraction when a provider is configured;
        # the deterministic rules above remain the auditable fallback.
        llm_notes = await self._llm_extract(ctx, transcript)
        if llm_notes:
            notes = {**notes, **llm_notes, "extracted_by": "llm"}

        if sensed.get("meeting_id"):
            meeting = await ctx.session.get(Meeting, sensed["meeting_id"])
            if meeting:
                meeting.notes = notes
                await ctx.session.flush()

        fallback = (
            f"Meeting notes captured ({sentiment} sentiment). {len(action_items)} follow-up task(s) and "
            f"{len(proposed_goals)} proposed goal(s) drafted for approval: "
            + "; ".join(action_items) + "."
        )
        prompt = (
            "Write a 3-bullet summary of this client meeting for the adviser to approve. Note the "
            f"client's sentiment ({sentiment}). Keep it factual.\n\nTranscript:\n{transcript}"
        )
        rationale = await narrate(ctx, task="narrative", system=firm_voice(ctx), prompt=prompt, fallback=fallback)

        return [RecommendationDraft(
            title="Meeting notes & follow-ups",
            summary=f"{len(action_items)} task(s), {len(proposed_goals)} proposed goal(s); sentiment {sentiment}.",
            rationale=rationale, confidence=0.8, priority=2,
            subject=Subject("household", sensed.get("household_id"), None),
            payload={**notes, "meeting_id": sensed.get("meeting_id")},
            evidence={"source": "meeting_transcript", "sentiment": sentiment},
        )]

    async def _llm_extract(self, ctx, transcript: str) -> dict | None:
        """LLM structured extraction → notes/tasks/goals. Returns None if no LLM or parse fails."""
        creds = firm_llm_creds(ctx.firm)
        if not llm_service.enabled(creds):
            return None
        system = (firm_voice(ctx) + " You extract structured data from a meeting transcript by calling record_meeting_notes. "
                  "Never estimate an amount or a date: an amount nobody said is 0, a date nobody said is null.")
        prompt = f"Transcript:\n{transcript}"
        # Through the one recorded path (B-602): the firm's routing, cost cap and masker, and a record tied to this run.
        run = getattr(ctx, "run", None)
        res = await usage_mod.generate(ctx.session, ctx.firm, use=str(self.key), surface="agent", task="advice",
                                       system=system, prompt=prompt, max_tokens=700, fallback=lambda: "",
                                       agent_key=self.key, run_id=getattr(run, "id", None), schema=NOTES_SCHEMA)
        # Tool-shaped output (B-625): the notes are the schema's fields, never fished out of free text, and a reply cut off
        # at the length limit gives none, because half a list of follow-ups reads as the whole list.
        if res.is_fallback or res.cut_off or not isinstance(res.data, dict):
            return None
        try:
            data = res.data
            out = {
                "summary": [str(x) for x in (data.get("summary") or [])][:5],
                "sentiment": data.get("sentiment") if data.get("sentiment") in ("positive", "neutral", "cautious") else "neutral",
                "action_items": [str(x) for x in (data.get("action_items") or [])],
                "proposed_goals": [
                    {"name": str(g.get("name", "Goal")), "kind": str(g.get("kind", "other")),
                     "target_amount": float(g.get("target_amount") or 0),
                     "target_date": g.get("target_date")}
                    for g in (data.get("proposed_goals") or []) if isinstance(g, dict)
                ],
            }
            return out if (out["action_items"] or out["proposed_goals"] or out["summary"]) else None
        except Exception:
            return None

    async def act(self, ctx: AgentContext, recommendation) -> dict:
        """On approval, create Tasks and Goals, and complete the meeting."""
        s = ctx.session
        payload = recommendation.modified_payload or recommendation.payload or {}
        household_id = recommendation.subject_id
        created_tasks = created_goals = 0

        task_ids, goal_ids = [], []
        no_amount = 0
        for item in payload.get("action_items", []):
            t = Task(firm_id=ctx.firm.id, household_id=household_id,
                     meeting_id=payload.get("meeting_id"), title=item, source="meeting_companion",
                     status=TaskStatus.OPEN, due_date=firm_time.today(ctx.firm) + timedelta(days=7),
                     subject_label=recommendation.subject_label)
            s.add(t)
            await s.flush()
            task_ids.append(str(t.id))
            created_tasks += 1

        for g in payload.get("proposed_goals", []):
            if float(g.get("target_amount") or 0) <= 0:
                no_amount += 1
                continue
            td = g.get("target_date")
            goal = Goal(firm_id=ctx.firm.id, household_id=household_id, name=g["name"], kind=g["kind"],
                        target_amount=g["target_amount"],
                        target_date=date.fromisoformat(td) if td else None,
                        assumptions={})
            s.add(goal)
            await s.flush()
            goal_ids.append(str(goal.id))
            created_goals += 1

        if payload.get("meeting_id"):
            meeting = await s.get(Meeting, payload["meeting_id"])
            if meeting:
                meeting.status = MeetingStatus.COMPLETED
        await s.flush()
        return {"executed": True, "tasks_created": created_tasks, "goals_created": created_goals,
                "task_ids": task_ids, "goal_ids": goal_ids,
                "note": f"{created_tasks} task(s) and {created_goals} goal(s) added to the plan."
                        + (f" {no_amount} goal(s) not added: no target amount was stated." if no_amount else "")}

    async def rollback(self, ctx: AgentContext, recommendation) -> dict:
        """Delete created tasks/goals and reopen the meeting."""
        s = ctx.session
        result = (recommendation.payload or {}).get("execution_result", {})
        removed = 0
        for tid in result.get("task_ids", []):
            obj = await s.get(Task, tid)
            if obj:
                await s.delete(obj)
                removed += 1
        for gid in result.get("goal_ids", []):
            obj = await s.get(Goal, gid)
            if obj:
                await s.delete(obj)
                removed += 1
        mid = (recommendation.payload or {}).get("meeting_id")
        if mid:
            meeting = await s.get(Meeting, mid)
            if meeting:
                meeting.status = MeetingStatus.PREPPED if meeting.brief else MeetingStatus.SCHEDULED
        await s.flush()
        return {"reversed": True, "removed": removed,
                "note": f"Removed {removed} task(s)/goal(s) and reopened the meeting."}
