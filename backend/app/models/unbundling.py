"""A recorded unbundling comparison (B-539, L200-6 gap analysis item 6): a unit-linked or endowment policy against a term policy
plus a fund, on figures the adviser stated, kept with its inputs. Added and never edited."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class UnbundlingComparison(Base):
    __tablename__ = "unbundling_comparison"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), index=True)
    policy_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("protection_policy.id", ondelete="CASCADE"), index=True)
    statement_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("policy_value_statement.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)                       # the policy's own count, from 1
    recorded_on: Mapped[date] = mapped_column(Date)
    # What the adviser stated, "stated by the adviser, not a forecast": the term policy's yearly premium and the cover it quotes,
    # and the yearly fund return. The document is where the term quote and the return come from.
    term_premium: Mapped[float] = mapped_column(Numeric(20, 2))
    term_cover: Mapped[float] = mapped_column(Numeric(20, 2))
    fund_return_percent: Mapped[float] = mapped_column(Numeric(6, 2))
    document: Mapped[str] = mapped_column(String(300))
    # The SIP the surrendered proceeds are meant for, as a person recorded it. It changes nothing on the SIP.
    sip_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("sip.id", ondelete="SET NULL"), nullable=True)
    comparison: Mapped[dict] = mapped_column(JSON, default=dict)        # the comparison as it stood
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))
