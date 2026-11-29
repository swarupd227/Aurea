"""A consented model-change campaign (B-437, aurea_core/model_campaign.py).

A campaign is one approved model version being put to the mandates that follow the model, inside a window a person
states. A member row is what came of one mandate: the proposal it was given, why it was given none, or the task its
adviser was given once the window closed. Both are added and never edited. Where a client stands is not stored: it is
read from the proposal, the consent on it and its orders. A close (B-480, aurea_core/campaign_report.py) is the report a
campaign was closed on: added once and never edited.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ModelCampaign(Base):
    __tablename__ = "model_campaign"
    __table_args__ = (UniqueConstraint("version_id", name="uq_model_campaign_version"),)   # one campaign per version

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    model_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_portfolio.id", ondelete="CASCADE"), index=True)
    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_version.id", ondelete="CASCADE"))
    version_label: Mapped[str] = mapped_column(String(24))
    opened_on: Mapped[date] = mapped_column(Date)                   # on the firm's calendar
    window_end: Mapped[date] = mapped_column(Date)                  # the last day of the window, as a person stated it
    reason: Mapped[str] = mapped_column(String(500))
    opened_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    opened_by_name: Mapped[str] = mapped_column(String(200))
    demonstration: Mapped[bool] = mapped_column(Boolean, default=False)
    # B-479: what each consent request raised under the campaign carries, as the opener stated them. Empty: none stated.
    consent_expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    chase_days: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # B-480: the least a trade of this campaign may be worth, in the firm's currency, as the opener stated it. Empty: none.
    min_trade: Mapped[float | None] = mapped_column(Numeric(18, 2), nullable=True)


class ModelCampaignMember(Base):
    __tablename__ = "model_campaign_member"
    __table_args__ = (UniqueConstraint("campaign_id", "seq", name="uq_model_campaign_member_seq"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    campaign_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_campaign.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)                       # the order rows were added in, per campaign
    kind: Mapped[str] = mapped_column(String(16))                   # proposed | skipped | no_change | chased
    recommendation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("recommendation.id", ondelete="SET NULL"), nullable=True)
    skip_code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task.id", ondelete="SET NULL"), nullable=True)
    happened_on: Mapped[date] = mapped_column(Date)


class ModelCampaignClose(Base):
    __tablename__ = "model_campaign_close"
    __table_args__ = (UniqueConstraint("campaign_id", name="uq_model_campaign_close"),)    # closed once

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    campaign_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("model_campaign.id", ondelete="CASCADE"))
    closed_on: Mapped[date] = mapped_column(Date)                   # on the firm's calendar
    closed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    closed_by_name: Mapped[str] = mapped_column(String(200))
    report: Mapped[dict] = mapped_column(JSON)                      # the figures as they stood at the close, frozen
    demonstration: Mapped[bool] = mapped_column(Boolean, default=False)
