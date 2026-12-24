"""Which role at the firm opened a client's file, and on which day (B-591).

One row per role, household, day and place (the client's page, or the conversation), written when a person on the firm's
staff reads that household. It is recorded from the day it shipped, never rebuilt for before. The person is kept for the
firm's own audit and never shown to the client, who sees the role and the day, and only when compliance switches it on.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class FileAccess(Base):
    __tablename__ = "file_access"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(24))
    on: Mapped[date] = mapped_column(Date, index=True)
    surface: Mapped[str] = mapped_column(String(16))       # page / conversation
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
