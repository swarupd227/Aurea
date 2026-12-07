"""A distributor's numbers as the documents state them (B-569)."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Boolean, Date, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class DistributorNumber(Base):
    """One ARN registration (the firm's or a recorded group entity's) or one person's EUIN, from its certificate or card. Added and
    never edited: a renewal or a suspension is a new row and the latest stands. Never checked against AMFI."""

    __tablename__ = "distributor_number"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(4))                    # arn | euin
    number: Mapped[str] = mapped_column(String(20), index=True)     # ARN-nnn, or E and six digits
    holder: Mapped[str] = mapped_column(String(200))                # the company (arn) or the person (euin)
    holder_is_firm: Mapped[bool] = mapped_column(Boolean, default=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    under_arn: Mapped[str | None] = mapped_column(String(20), nullable=True)     # the ARN a person's EUIN sits under
    valid_from: Mapped[date] = mapped_column(Date)
    valid_to: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(10), default="valid")             # valid | suspended | cancelled
    status_on: Mapped[date | None] = mapped_column(Date, nullable=True)          # the day a suspension or cancellation took effect
    document: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
