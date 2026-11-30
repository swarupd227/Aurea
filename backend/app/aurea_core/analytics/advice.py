"""Layer 2.3 — Advice & next-best-action analytics (Analytics Companion §2.3).

Opportunity detection, goal-tracking probability and what is on record about contact with each household. No
attrition or engagement score is worked out: nothing on file says what any of these facts is worth against another
(B-504), so they are counted and shown as they are."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents._signals import book_signals
from app.aurea_core import firm_time, markets
from app.aurea_core.analytics._common import gather_brains, goal_projections_all
from app.models.client_experience import HeirJourney, Message
from app.models.engagement import Meeting
from app.models.enums import MessageAuthor
from app.models.tenant import Firm


async def compute(session: AsyncSession, firm_id: uuid.UUID, brains: list[dict] | None = None) -> dict:
    brains = brains if brains is not None else await gather_brains(session, firm_id)

    # What is on record about each household: meetings, the client's messages, an heir's journey.
    meetings = (await session.execute(select(Meeting).where(Meeting.firm_id == firm_id))).scalars().all()
    msgs = (await session.execute(select(Message).where(Message.firm_id == firm_id, Message.withdrawn_at.is_(None)))).scalars().all()
    journeys = (await session.execute(select(HeirJourney).where(HeirJourney.firm_id == firm_id))).scalars().all()
    meetings_of: dict[str, int] = {}
    for m in meetings:
        meetings_of[str(m.household_id)] = meetings_of.get(str(m.household_id), 0) + 1
    client_msgs: dict[str, int] = {}
    for m in msgs:
        if m.author_role == MessageAuthor.CLIENT:
            client_msgs[str(m.household_id)] = client_msgs.get(str(m.household_id), 0) + 1
    journey_done = {str(j.person_id): (j.status == "completed") for j in journeys}

    # Opportunity & risk detection (reuse the agentic signal scanner).
    opp_counts: dict[str, int] = {}
    opportunities = []
    today = await firm_time.today_of(session, firm_id)
    firm = await session.get(Firm, firm_id)
    for b in brains:
        # A loss worth harvesting in India is read lot by lot for each taxpayer (`tax_india`), so the signal worked
        # from a position's average cost is not an Indian tax figure and is left out here.
        market = markets.of_household(firm, b["household"].get("values"))
        indian = bool(market and market.code == "IN")
        for s in book_signals(b, today):
            if indian and s["kind"] == "loss_harvest":
                continue
            opp_counts[s["kind"]] = opp_counts.get(s["kind"], 0) + 1
            opportunities.append({"household": b["household"]["name"], "kind": s["kind"],
                                  "title": s["title"], "priority": s["priority"]})

    goals = await goal_projections_all(brains, today)
    off_track: dict[str, int] = {}
    for g in goals:
        if not g["on_track"]:
            off_track[g["household"]] = off_track.get(g["household"], 0) + 1

    contact = []
    for b in brains:
        hh = b["household"]
        heirs = [p for p in b["persons"] if p.get("is_next_gen")]
        contact.append({"household": hh["name"], "meetings": meetings_of.get(hh["id"], 0),
                        "client_messages": client_msgs.get(hh["id"], 0), "heirs": len(heirs),
                        "heirs_journey_completed": sum(1 for p in heirs if journey_done.get(p["id"], False)),
                        "goals_off_track": off_track.get(hh["name"], 0)})
    # Those with least on record first: an order of facts, not a score.
    contact.sort(key=lambda c: (bool(c["meetings"]), bool(c["client_messages"]), -c["goals_off_track"], c["household"]))

    return {
        "opportunities": {"total": len(opportunities), "by_kind": opp_counts,
                          "items": sorted(opportunities, key=lambda o: o["priority"])[:30]},
        "contact": {"households": len(contact),
                    "no_meeting_on_record": sum(1 for c in contact if not c["meetings"]),
                    "no_client_message": sum(1 for c in contact if not c["client_messages"]),
                    "heirs_not_through_journey": sum(1 for c in contact if c["heirs"] > c["heirs_journey_completed"]),
                    "by_household": contact},
        "goal_tracking": {"total": len(goals), "on_track": sum(1 for g in goals if g["on_track"]),
                          "avg_probability": round(sum(g["probability"] for g in goals) / len(goals), 3) if goals else None,
                          "at_risk": [g for g in goals if not g["on_track"]]},
    }
