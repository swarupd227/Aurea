"""Client care & retention agent (spec Table 10) — deep. An adviser or paraplanner approves outreach.

Detects at-risk and relationship signals — market volatility, life milestones, next-gen heir
engagement gaps — and proposes proactive, personalised outreach. During volatility it grounds
the proposal by running the household's plan through a stress scenario (a designed journey).

Two texts, never one (B-498). The rationale is for staff and is never sent. The `message` on the payload is what the
client would read: a model writes it apart from the rationale, and with no model there is none and the proposal says
so. Nothing is sent but the message, only as its approver saw it and in their name, and never without a person,
whatever the tier (`aurea_core/client_outreach.py`). A rollback withdraws the message and keeps it."""
from __future__ import annotations

from datetime import date

from app.agents._common import firm_voice, written
from app.atlas.base import AgentContext, BaseAgent, RecommendationDraft, Subject
from app.aurea_core import client_outreach, firm_time, markets, product_distribution
from app.aurea_core.graph import household_brain, list_households
from app.aurea_core.planning import stress_test
from app.models.enums import AgentKey, AutonomyTier

# What a model is told when it writes words a client would read.
_TO_THE_CLIENT = (
    " You are now writing the message itself, from their adviser to the client, who reads it exactly as you write it. "
    "Return only the message. No internal notes, no reasons the firm has for writing, no promise of any return or of "
    "safety, no recommendation to buy or sell, and no figure, date or fact that is not given to you."
)


def _age(dob: str | None, today: date) -> int | None:
    """Age on the firm's calendar: a birthday falls on the firm's day, not the server's."""
    if not dob:
        return None
    try:
        y, m, d = map(int, dob.split("-"))
        return today.year - y - ((today.month, today.day) < (m, d))
    except Exception:
        return None


class ClientCareAgent(BaseAgent):
    key = AgentKey.CLIENT_CARE
    name = "Client Care & Retention"
    lifecycle_stage = "manage_optimise"
    default_tier = AutonomyTier.TIER_1
    scheduled = True
    always_proposes = True      # a message to a client is a person's to send, at any tier

    async def sense(self, ctx: AgentContext) -> dict:
        s = ctx.session
        if ctx.subject.type in (None, "firm"):
            ids = [h["id"] for h in await list_households(s, ctx.firm.id)]
        else:
            ids = [str(ctx.subject.id)]
        brains = [b for b in [await household_brain(s, hid, firm_id=ctx.firm.id) for hid in ids] if b]
        scenario = (ctx.config or {}).get("scenario", "covid_2020")
        return {"brains": brains, "scenario": scenario}

    async def think(self, ctx: AgentContext, sensed: dict) -> list[RecommendationDraft]:
        drafts: list[RecommendationDraft] = []
        scenario = sensed["scenario"]
        today = firm_time.today(ctx.firm)
        for brain in sensed["brains"]:
            hh = brain["household"]
            allocation = brain["totals"]["by_asset_class"]
            stress = stress_test(allocation, [scenario]).get(scenario, {})

            # 1. Volatility reassurance (stress-grounded).
            drafts.append(await self._volatility(ctx, hh, scenario, stress))

            # 2. Next-gen heir engagement gap.
            living = [p for p in brain.get("persons", []) if not p.get("deceased_on")]
            for p in living:
                if p.get("is_next_gen"):
                    drafts.append(await self._heir(ctx, hh, p))
                    break

            # 3. Pre-retirement milestone.
            for p in living:
                age = _age(p.get("date_of_birth"), today)
                stage = (p.get("profile") or {}).get("life_stage")
                if (age is not None and 60 <= age <= 67) or stage == "pre-retirement":
                    drafts.append(await self._milestone(ctx, hh, p, age))
                    break
        return drafts

    async def _message(self, ctx, prompt: str) -> dict:
        """The payload's client-facing part: the words a model wrote, with any named product's document, or none."""
        text = await written(ctx, task="narrative", system=firm_voice(ctx) + _TO_THE_CLIENT, prompt=prompt, max_tokens=400)
        if not text:
            return {"message": None, "message_note": client_outreach.NO_MODEL}
        return {"message": (await product_distribution.with_disclosures(ctx.session, ctx.firm.id, text)).strip()}

    @staticmethod
    def _draft(hh: dict, message: dict, *, title: str, summary: str, **kw) -> RecommendationDraft:
        if not message["message"]:
            summary = f"{summary} No message is drafted: no model is available."
        return RecommendationDraft(title=title, summary=summary, subject=Subject("household", hh["id"], hh["name"]), **kw)

    async def _volatility(self, ctx, hh, scenario, stress) -> RecommendationDraft:
        impact_pct = stress.get("impact_pct", 0)
        impact = f"{impact_pct:.0%} ({markets.money_for(ctx.firm)(stress.get('impact_value', 0))})"
        message = await self._message(ctx, (
            f"Write a short, calm message to household '{hh['name']}' during market volatility. A '{scenario}' stress "
            f"scenario applied to their current mix is an estimated move of {impact}; if you mention it, call it an "
            "estimate of a past shock and not a forecast. Offer a conversation."))
        return self._draft(
            hh, message, title=f"Volatility outreach — {hh['name']}",
            summary=f"Stress-grounded reassurance ({scenario}: {impact_pct:.0%}).",
            rationale=(f"Under a '{scenario}' stress {hh['name']}'s mix would move an estimated {impact}. Propose that "
                       "their adviser writes to them and offers a conversation about what their plan says to do."),
            confidence=0.8, priority=2,
            payload={"signal": "volatility", "scenario": scenario, "stress": stress, "channel": "secure_message", **message},
            evidence={"scenario": scenario})

    async def _heir(self, ctx, hh, person) -> RecommendationDraft:
        name = person.get("preferred_name") or person["full_name"]
        message = await self._message(ctx, (
            f"Write a short message to household '{hh['name']}' asking whether {name} would like to join a conversation "
            "about the family's plans, at a time that suits them. Say nothing about inheritance, death or money."))
        return self._draft(
            hh, message, title=f"Engage next-gen heir — {name}",
            summary=f"{hh['name']}: a values-led, digital-first onboarding for {name} protects the relationship through the wealth transfer.",
            rationale="Heirs frequently leave a parent's adviser once wealth transfers. Propose an "
                      f"education-led, values-aligned engagement for {name} now — earn the next relationship early.",
            confidence=0.72, priority=3,
            payload={"signal": "heir_engagement", "person_id": person["id"], "channel": "secure_message", **message},
            evidence={"source": "relationship_graph"})

    async def _milestone(self, ctx, hh, person, age) -> RecommendationDraft:
        name = person.get("preferred_name") or person["full_name"]
        message = await self._message(ctx, (
            f"Write a short message to household '{hh['name']}' suggesting a conversation to review {name}'s retirement "
            "plans and the cash set aside for the first years. State no age and no figure."))
        return self._draft(
            hh, message, title=f"Retirement milestone — {name}",
            summary=f"{hh['name']}: {name} is approaching retirement — review decumulation and the cash buffer.",
            rationale=f"{name}{f' (age {age})' if age else ''} is in the retirement window where sequencing-"
                      "of-returns risk dominates. Propose a decumulation review and a 1–2 year cash buffer.",
            confidence=0.74, priority=2,
            payload={"signal": "milestone", "person_id": person["id"], "theme": "decumulation", "channel": "secure_message",
                     **message},
            evidence={"source": "life_stage"})

    async def act(self, ctx: AgentContext, recommendation) -> dict:
        """Send the approved message, and only it, into the client's secure thread in the approver's name."""
        return await client_outreach.deliver(ctx.session, ctx.firm, recommendation)

    async def rollback(self, ctx: AgentContext, recommendation) -> dict:
        result = (recommendation.payload or {}).get("execution_result", {})
        return await client_outreach.withdraw(ctx.session, ctx.firm.id, result.get("message_id"),
                                              by=(ctx.config or {}).get("actor") or "rollback")
