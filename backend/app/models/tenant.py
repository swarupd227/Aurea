"""Tenant (firm) and firm-wide configuration.

This is the backbone of Aurea-as-a-platform: almost everything a firm would want to
brand, enable, or govern lives in JSONB config here or in related config tables, so the
product is generic rather than wired to one client (build guideline #1)."""
from __future__ import annotations

import uuid

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.enums import AgentKey, AutonomyTier, MandateType
from app.models.withdrawal import Withdrawable  # a removed policy is kept, marked (B-623)


def _market_regulator(context) -> str | None:
    """The regulator of the market a firm is being created in, for a firm created without one. It was a fixed "SEBI"
    whatever the country, so a New Zealand firm was stored as SEBI's and checked against India's rules (B-460, B-461).
    A country with no market here stores none."""
    from app.aurea_core import markets

    market = markets.get(context.get_current_parameters().get("jurisdiction"))
    return market.regulator if market else None


class Firm(Base):
    """A tenant. The platform supports many; the demo seeds one."""

    __tablename__ = "firm"

    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    legal_name: Mapped[str | None] = mapped_column(String(200))
    # Jurisdiction drives regulatory framing (India by default). The regulator is the firm's own where one is said,
    # else its market's (`_market_regulator`): never India's for a firm somewhere else.
    jurisdiction: Mapped[str] = mapped_column(String(8), default="IN")
    regulator: Mapped[str | None] = mapped_column(String(120), default=_market_regulator)
    base_currency: Mapped[str] = mapped_column(String(3), default="INR")

    # Branding for Studio + Canvas white-labelling.
    branding: Mapped[dict] = mapped_column(JSON, default=dict)
    # e.g. {"primary":"#1f3a5f","accent":"#c9a227","logo_text":"...","tagline":"..."}

    # Free-form firm-wide settings (data residency note, AI usage policy text, etc.).
    settings: Mapped[dict] = mapped_column(JSON, default=dict)

    # Per-task model selection (overrides global defaults). {"advice":"claude-opus-4-8",...}
    model_config_json: Mapped[dict] = mapped_column("model_config", JSON, default=dict)

    # LLM provider credentials, set in-app by an admin (write-only; redacted on read).
    # {"anthropic_api_key": "...", "openai_api_key": "..."}
    llm_config: Mapped[dict] = mapped_column(JSON, default=dict)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    agent_configs: Mapped[list["AgentConfig"]] = relationship(
        back_populates="firm", cascade="all, delete-orphan"
    )
    autonomy_policies: Mapped[list["AutonomyPolicy"]] = relationship(
        back_populates="firm", cascade="all, delete-orphan"
    )


class AgentConfig(Base):
    """Per-firm enablement and default tier for each agent in the catalogue (spec App. B)."""

    __tablename__ = "agent_config"
    __table_args__ = (UniqueConstraint("firm_id", "agent_key", name="uq_firm_agent"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"))
    agent_key: Mapped[AgentKey] = mapped_column(String(48))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    default_tier: Mapped[AutonomyTier] = mapped_column(String(16), default=AutonomyTier.TIER_1)
    # Kill-switch: when paused the runtime refuses to start runs for this agent.
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    paused_reason: Mapped[str | None] = mapped_column(Text)
    # Scheduler: cron expression (e.g. "0 7 * * 1") and enable flag.
    schedule_cron: Mapped[str | None] = mapped_column(String(64), nullable=True)
    schedule_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Agent-specific tunables (thresholds, cadence, prompt overrides, model override).
    config: Mapped[dict] = mapped_column(JSON, default=dict)

    firm: Mapped["Firm"] = relationship(back_populates="agent_configs")


class AutonomyPolicy(Withdrawable, Base):
    """Binds (agent × mandate-type) → tier + guardrails (spec §10.2).

    The most specific matching policy wins; a row with mandate_type=NULL is the default
    for that agent across all mandates. A policy taken off is kept, marked with who and why (B-623), and no read
    sees it; one scope has one policy among those still standing."""

    __tablename__ = "autonomy_policy"
    __table_args__ = (
        Index("uq_policy_scope_live", "firm_id", "agent_key", "mandate_type", unique=True,
              sqlite_where=text("withdrawn_at IS NULL"), postgresql_where=text("withdrawn_at IS NULL")),
    )

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"))
    agent_key: Mapped[AgentKey] = mapped_column(String(48))
    mandate_type: Mapped[MandateType | None] = mapped_column(String(24), nullable=True)
    tier: Mapped[AutonomyTier] = mapped_column(String(16), default=AutonomyTier.TIER_1)
    # Guardrails: max trade value, requires_compliance, blocked actions, etc.
    guardrails: Mapped[dict] = mapped_column(JSON, default=dict)
    rationale: Mapped[str | None] = mapped_column(Text)

    firm: Mapped["Firm"] = relationship(back_populates="autonomy_policies")


class FirmSegment(Base):
    """Configurable client segments with fee structure (spec §4 — generic platform config)."""

    __tablename__ = "firm_segment"
    __table_args__ = (UniqueConstraint("firm_id", "slug", name="uq_firm_segment"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(48))
    label: Mapped[str] = mapped_column(String(120))
    fee_tier_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The minimum assets for the segment. The column keeps its old name, which said US dollars; `currency` says what the figure is in
    # (B-255). None reads as USD, which is all the column ever held before.
    min_aum_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class MandateTypeConfig(Base):
    """Per-firm mandate type labels and default autonomy tier."""

    __tablename__ = "mandate_type_config"
    __table_args__ = (UniqueConstraint("firm_id", "slug", name="uq_firm_mandate_type"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(48))
    label: Mapped[str] = mapped_column(String(120))
    default_autonomy_tier: Mapped[AutonomyTier] = mapped_column(String(16), default=AutonomyTier.TIER_2)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class NotificationConfig(Base):
    """Per-firm notification rules: which events trigger which channels."""

    __tablename__ = "notification_config"
    __table_args__ = (UniqueConstraint("firm_id", "event_type", "channel", name="uq_notif_config"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"))
    event_type: Mapped[str] = mapped_column(String(64))
    channel: Mapped[str] = mapped_column(String(32))   # email | in_app | webhook
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    recipients: Mapped[list] = mapped_column(JSON, default=list)   # email addrs or role names
    config: Mapped[dict] = mapped_column(JSON, default=dict)       # throttle_minutes, digest_time, etc.


class PlatformSetting(Base):
    """A setting the platform owner holds for every firm, one row per key (B-641: the default model key). Who set it,
    when and why are on the row; each change is also on the audit log, never with a secret's value."""

    __tablename__ = "platform_setting"

    key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    value: Mapped[dict | None] = mapped_column(JSON, default=None)
    set_by: Mapped[str | None] = mapped_column(String(254), default=None)
    reason: Mapped[str | None] = mapped_column(Text, default=None)
