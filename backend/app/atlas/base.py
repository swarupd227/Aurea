"""AgentBase — every Aurea agent follows a sense → think → act → learn loop at a defined
autonomy tier with an explicit human checkpoint (spec §7)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import AgentKey, AutonomyTier
from app.models.governance import AgentRun
from app.models.tenant import Firm


@dataclass
class Subject:
    """What a run is about (a household / mandate / person)."""

    type: str | None = None
    id: uuid.UUID | None = None
    label: str | None = None

    def __post_init__(self) -> None:
        # Agents read ids from the household brain as text. A subject's id is a UUID column, which Postgres
        # casts and SQLite refuses, so it is made one here, for every agent at once (B-226). Text that is
        # not an id raises ValueError rather than reaching the database.
        if self.id is not None and not isinstance(self.id, uuid.UUID):
            self.id = uuid.UUID(str(self.id))


@dataclass
class RecommendationDraft:
    title: str
    summary: str
    rationale: str = ""
    confidence: float = 0.7
    priority: int = 3
    subject: Subject = field(default_factory=Subject)
    payload: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    citations: list = field(default_factory=list)


@dataclass
class AgentContext:
    session: AsyncSession
    firm: Firm
    run: AgentRun
    tier: AutonomyTier
    guardrails: dict
    config: dict  # per-firm agent config
    subject: Subject


class BaseAgent:
    """Subclasses implement sense/think; act has a safe default (no live external effect)."""

    key: AgentKey
    name: str
    lifecycle_stage: str
    default_tier: AutonomyTier = AutonomyTier.TIER_1
    # Whether this agent runs on a schedule (monitoring) vs on demand.
    scheduled: bool = False
    # A scheduled agent that finds the same thing again updates its open proposal instead of
    # raising another (atlas/proposals.py). False for an agent whose every run is its own
    # event, such as a billing run for a new period.
    refreshes_open_proposals: bool = True
    # A full-book scan that stops finding a condition closes the proposal it raised for it.
    expires_unraised: bool = False
    # Held for a person whatever its tier, on a schedule as much as when a person starts it.
    always_proposes: bool = False

    async def sense(self, ctx: AgentContext) -> dict:
        """Gather signals from the client brain. Returns a JSON-able 'sensed' state."""
        return {}

    async def think(self, ctx: AgentContext, sensed: dict) -> list[RecommendationDraft]:
        """Reason over sensed state and produce zero or more recommendation drafts."""
        return []

    async def act(self, ctx: AgentContext, recommendation) -> dict:
        """Execute an APPROVED recommendation. Default: record intent only (no live effect).

        The drift agent overrides this to route a draft order set to the (mock) OMS."""
        return {"executed": False, "note": "No external action implemented for this agent."}

    async def approved(self, ctx: AgentContext, recommendation) -> None:
        """Called once when a person approves, before any client consent is asked and whether or not act() follows.
        For what the decision itself leaves behind, such as a task. Default: nothing."""

    async def rollback(self, ctx: AgentContext, recommendation) -> dict:
        """Reverse the effect of a previously executed recommendation (spec §10.2 — rollback is
        first-class). Default: nothing to reverse. Agents that mutate the brain override this."""
        return {"reversed": False, "note": "This action has no reversible effect."}
