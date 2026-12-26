"""The Client State Graph (spec §6.1, Table 7).

A client's world is modelled as a connected graph — people, households, legal entities,
mandates, accounts, goals — joined by typed relationship edges, not as isolated logins."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.foundation import Sourced  # where a row came from (B-161)
from app.models.withdrawal import Withdrawable  # removed rows are kept, marked (B-603)
from app.models.enums import ClientSegment, EntityType, MandateType


class Household(Sourced, Base):
    """Links people who plan together (spec: 'advice is rarely about one account')."""

    __tablename__ = "household"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    segment: Mapped[ClientSegment] = mapped_column(String(32), default=ClientSegment.PRIVATE_WEALTH)
    # Shared values / impact objectives, used for values-aligned reporting (spec §9).
    values: Mapped[dict] = mapped_column(JSON, default=dict)
    notes: Mapped[str | None] = mapped_column(Text)
    # Set by an adviser; none means the firm's default (aurea_core.reviews).
    review_cadence_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Set when a departure closes (aurea_core/exits.py). A household that has gone leaves every scan.
    left_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # The currency its money is in, recorded by a person (aurea_core/household_currency.py, B-713); none means the firm's.
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)

    persons: Mapped[list["Person"]] = relationship(back_populates="household")


class Person(Sourced, Base):
    """The unit of relationship and suitability (spec Table 7)."""

    __tablename__ = "person"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("household.id", ondelete="SET NULL"), nullable=True, index=True
    )
    full_name: Mapped[str] = mapped_column(String(200))
    preferred_name: Mapped[str | None] = mapped_column(String(120))
    # The name as written in its own script, recorded by a person so the masker can hide it (aurea_core/native_name.py).
    native_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    email: Mapped[str | None] = mapped_column(String(254))
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    segment: Mapped[ClientSegment] = mapped_column(String(32), default=ClientSegment.PRIVATE_WEALTH)

    # KYC / AML status object: {"status":"verified","aml_screened":true,"as_of":"..."}.
    kyc: Mapped[dict] = mapped_column(JSON, default=dict)
    # India's tax identifier, recorded by a person from a document, shown only masked (aurea_core/pan.py).
    pan: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # Stated preferences, values, life-stage signals.
    profile: Mapped[dict] = mapped_column(JSON, default=dict)
    is_next_gen: Mapped[bool] = mapped_column(Boolean, default=False)
    # Recorded by a person from a document (aurea_core/exits.py). Nothing infers it.
    deceased_on: Mapped[date | None] = mapped_column(Date, nullable=True)

    household: Mapped["Household | None"] = relationship(back_populates="persons")


class LegalEntity(Sourced, Base):
    """Trusts, foundations, for-purpose & indigenous entities — first-class (spec §4)."""

    __tablename__ = "legal_entity"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("household.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    entity_type: Mapped[EntityType] = mapped_column(String(24))
    # Governance: trustees, settlor, beneficiaries, decision rules.
    governance: Mapped[dict] = mapped_column(JSON, default=dict)
    pan: Mapped[str | None] = mapped_column(String(10), nullable=True)   # aurea_core/pan.py
    # Mandate / impact objectives for for-purpose entities.
    impact_objectives: Mapped[dict] = mapped_column(JSON, default=dict)
    jurisdiction: Mapped[str] = mapped_column(String(8), default="IN")


class Mandate(Sourced, Base):
    """Determines what an agent may do autonomously (spec Table 7).

    Owned by exactly one of person / entity (the holder of the advisory relationship)."""

    __tablename__ = "mandate"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("person.id", ondelete="CASCADE"), nullable=True
    )
    entity_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("legal_entity.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(200))
    mandate_type: Mapped[MandateType] = mapped_column(String(24))
    # Suitability profile: risk tolerance, capacity, constraints, ESG/values exclusions.
    suitability: Mapped[dict] = mapped_column(JSON, default=dict)
    # Scope/constraints: asset-class limits, CGT budget, concentration caps.
    constraints: Mapped[dict] = mapped_column(JSON, default=dict)
    # The target model this mandate is managed against.
    model_portfolio_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("model_portfolio.id", ondelete="SET NULL"), nullable=True
    )
    # The fee schedule confirmed under maker/checker during onboarding (propagated from
    # OnboardingCase.fee_schedule_id at materialisation). Null for a mandate that predates
    # this column or was never routed through onboarding's fee step — the client-facing fee
    # panel falls back to a segment-based estimate in that case, never a fabricated figure.
    fee_schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("fee_schedule.id", ondelete="SET NULL"), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Set while a departure or estate is open: leaving | deceased | executor (aurea_core/exits.py).
    exit_hold: Mapped[str | None] = mapped_column(String(16), nullable=True)

    accounts: Mapped[list["Account"]] = relationship(back_populates="mandate")


class Account(Sourced, Base):
    """A portfolio/account holding positions at a custodian (spec Table 7)."""

    __tablename__ = "account"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("mandate.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    account_number: Mapped[str | None] = mapped_column(String(64))
    custodian: Mapped[str | None] = mapped_column(String(120))  # source system / connector
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    cash_balance: Mapped[float] = mapped_column(Numeric(20, 2), default=0)
    # Lineage for the account-level figures (source connector, as_of, confidence).
    lineage: Mapped[dict] = mapped_column(JSON, default=dict)

    # L200-1 §4: the registration matrix — onboarding sets `OnboardingCase.registration_type`
    # but that never reached the live account record, so nothing downstream (RMDs,
    # beneficiary requirements) could tell an IRA from a taxable account after materialization.
    registration_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Inherited-account specifics — which RMD regime applies is a function of these two,
    # not of registration_type alone (a spouse-inheritor and a non-spouse EDB differ).
    original_owner_death_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    rmd_election_method: Mapped[str | None] = mapped_column(String(24), nullable=True)  # 10_year_rule | life_expectancy
    status: Mapped[str] = mapped_column(String(16), default="active")     # active | closed
    closed_on: Mapped[date | None] = mapped_column(Date, nullable=True)

    mandate: Mapped["Mandate | None"] = relationship(back_populates="accounts")
    holdings: Mapped[list["Holding"]] = relationship(back_populates="account")
    beneficiaries: Mapped[list["AccountBeneficiary"]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )


class AccountBeneficiary(Withdrawable, Base):
    """A primary or contingent beneficiary designation on an account (L200-1 §4).

    Real structured data — the prior state of the art was a free-text truthy check on
    `OnboardingCase.intake["beneficiary_name"]`, which could not answer "do the
    percentages sum to 100" or "who inherits if the primary predeceases", the exact
    questions L200-1 §4 calls the #1 practical estate failure."""

    __tablename__ = "account_beneficiary"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    beneficiary_name: Mapped[str] = mapped_column(String(200))
    relationship_to_owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    designation_class: Mapped[str] = mapped_column(String(16), default="primary")  # primary | contingent
    percentage: Mapped[float] = mapped_column(Numeric(5, 2), default=0)
    per_stirpes: Mapped[bool] = mapped_column(default=False)
    date_designated: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    account: Mapped["Account"] = relationship(back_populates="beneficiaries")


class Goal(Base):
    """Turns performance into 'am I on track?' (spec Table 7, §9)."""

    __tablename__ = "goal"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    household_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("household.id", ondelete="SET NULL"), nullable=True, index=True
    )
    person_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("person.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(48), default="retirement")  # retirement/education/legacy
    target_amount: Mapped[float] = mapped_column(Numeric(20, 2), default=0)
    target_date: Mapped[date | None] = mapped_column(Date)
    # Decumulation / longevity assumptions.
    assumptions: Mapped[dict] = mapped_column(JSON, default=dict)
    priority: Mapped[int] = mapped_column(default=1)


class RelationshipEdge(Base):
    """Typed edges between graph nodes — powers retention across the wealth transfer."""

    __tablename__ = "relationship_edge"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # RelationshipKind value
    # Generic endpoints by (node_type, node_id) so any node can connect to any node.
    from_type: Mapped[str] = mapped_column(String(24))  # person|entity|user|household
    from_id: Mapped[uuid.UUID] = mapped_column()
    to_type: Mapped[str] = mapped_column(String(24))
    to_id: Mapped[uuid.UUID] = mapped_column()
    attributes: Mapped[dict] = mapped_column(JSON, default=dict)
