"""One consent a client gave or withdrew, with its evidence (L200-1 §3 step 5). Added and never edited: a withdrawal
is a new row, so the record shows what stood on any day."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Date, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

# What an Indian adviser needs from a client before advising them (IA Master Circular, 6 Feb 2026): the signed agreement
# carrying Annexure A and the MITC, the disclosure of AI use, the investor charter, the client's consent to their risk
# profile, and their declaration on products outside SEBI's purview. Each is the client's act, from its evidence.
INDIA_KINDS = ("advisory_agreement", "ai_use_disclosure", "investor_charter", "risk_profile", "non_sebi_declaration")
# Personal data (B-609, aurea_core/data_protection.py): the firm's notice given to the client, and the client's consent to
# the purposes that notice names. Each is what a person recorded from its evidence; neither is read against the Act.
DPDP_KINDS = ("data_notice", "personal_data")
KINDS = ("e_delivery", "householding", "data_aggregation", "trusted_contact", "discretionary_authority", "fee_debit", "whatsapp", *INDIA_KINDS,
         *DPDP_KINDS)
METHODS = ("e_signature", "signed_form", "portal", "email", "recorded_call")


class ConsentRecord(Base):
    __tablename__ = "consent_record"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    case_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("onboarding_case.id", ondelete="CASCADE"), nullable=True, index=True)
    household_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(12))      # granted | withdrawn
    given_by: Mapped[str] = mapped_column(String(200))
    given_on: Mapped[date] = mapped_column(Date)
    method: Mapped[str] = mapped_column(String(16))
    evidence: Mapped[str] = mapped_column(String(300))
    recorded_by: Mapped[str] = mapped_column(String(200))
    # B-609: the notice version this consent was given under, and the purposes and kinds of data it covers, in the notice's
    # own words. Empty on a consent recorded without them, which is every one from before.
    notice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("data_notice.id", ondelete="SET NULL"), nullable=True, default=None)
    purposes: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    data_categories: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
