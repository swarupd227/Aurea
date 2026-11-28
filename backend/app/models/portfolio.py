"""Instruments, prices, holdings, tax lots, transactions and target models.

These carry the substance of monitoring, tax-managed rebalancing and the total-portfolio
view (spec Table 7). Every value-bearing row carries lineage + confidence (spec §6.2)."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, Numeric, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.foundation import Sourced  # where a row came from (B-161)
from app.models.enums import AssetClass, MarketType


class Instrument(Base):
    """A tradable (or private) instrument. Public instruments price off the market feed."""

    __tablename__ = "instrument"
    __table_args__ = (UniqueConstraint("firm_id", "symbol", name="uq_instrument_symbol"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)  # e.g. AAPL, AIR.NZ
    name: Mapped[str] = mapped_column(String(200))
    asset_class: Mapped[AssetClass] = mapped_column(String(24))
    market_type: Mapped[MarketType] = mapped_column(String(12), default=MarketType.PUBLIC)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    # For real market data: the symbol used at the data provider (e.g. stooq).
    market_symbol: Mapped[str | None] = mapped_column(String(48))
    # Values tags for values-aligned screening, e.g. {"esg":"high","sin":false,"sectors":[...]}
    values_tags: Mapped[dict] = mapped_column(JSON, default=dict)
    # For alternatives/private: liquidity, pacing, look-through.
    private_attributes: Mapped[dict] = mapped_column(JSON, default=dict)


class Price(Base):
    """A point-in-time price for an instrument, with lineage to its source."""

    __tablename__ = "price"
    __table_args__ = (UniqueConstraint("instrument_id", "as_of", name="uq_price_point"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    instrument_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), index=True
    )
    as_of: Mapped[date] = mapped_column(Date)
    close: Mapped[float] = mapped_column(Numeric(20, 6))
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    source: Mapped[str] = mapped_column(String(48), default="stooq")  # lineage
    is_real: Mapped[bool] = mapped_column(Boolean, default=False)  # real feed vs synthetic


class Holding(Sourced, Base):
    """A position in an account. The golden-record holding is resolved across custodians."""

    __tablename__ = "holding"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    instrument_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("instrument.id", ondelete="CASCADE"), index=True
    )
    quantity: Mapped[float] = mapped_column(Numeric(24, 6))
    # Cached valuation (refreshed by the aggregation service) in account currency.
    market_value: Mapped[float] = mapped_column(Numeric(20, 2), default=0)
    cost_basis: Mapped[float] = mapped_column(Numeric(20, 2), default=0)
    # Lineage + confidence for this holding (spec §6.2/§6.4).
    lineage: Mapped[dict] = mapped_column(JSON, default=dict)
    confidence: Mapped[float] = mapped_column(Numeric(4, 3), default=1.0)

    account: Mapped["Account"] = relationship(back_populates="holdings")
    instrument: Mapped["Instrument"] = relationship()
    tax_lots: Mapped[list["TaxLot"]] = relationship(
        back_populates="holding", cascade="all, delete-orphan"
    )


class TaxLot(Sourced, Base):
    """A tax lot underpinning a holding — drives tax-lot selection & loss harvesting."""

    __tablename__ = "tax_lot"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    holding_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("holding.id", ondelete="CASCADE"), index=True
    )
    quantity: Mapped[float] = mapped_column(Numeric(24, 6))
    cost_per_unit: Mapped[float] = mapped_column(Numeric(20, 6))
    acquired_on: Mapped[date] = mapped_column(Date)

    holding: Mapped["Holding"] = relationship(back_populates="tax_lots")


class Transaction(Sourced, Base):
    """A historical transaction (buy/sell/dividend/capital-call/distribution)."""

    __tablename__ = "txn"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("account.id", ondelete="CASCADE"), index=True
    )
    instrument_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("instrument.id", ondelete="SET NULL"), nullable=True
    )
    txn_type: Mapped[str] = mapped_column(String(24))  # buy/sell/dividend/capital_call/distribution
    quantity: Mapped[float] = mapped_column(Numeric(24, 6), default=0)
    price: Mapped[float] = mapped_column(Numeric(20, 6), default=0)
    amount: Mapped[float] = mapped_column(Numeric(20, 2), default=0)
    trade_date: Mapped[date] = mapped_column(Date)
    lineage: Mapped[dict] = mapped_column(JSON, default=dict)


class ModelPortfolio(Base):
    """A target model (house allocation) a mandate is managed against."""

    __tablename__ = "model_portfolio"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(String(500))
    # Rebalancing tolerance band (drift threshold) as a fraction, e.g. 0.05 = 5%.
    drift_band: Mapped[float] = mapped_column(Numeric(5, 4), default=0.05)
    # Benchmark instrument symbol for alpha computation (e.g. "SPY", "^NZSX50G").
    benchmark_symbol: Mapped[str | None] = mapped_column(String(32))
    # Set by the first approved version (aurea_core/model_governance.py, B-431): from then it changes only through one.
    governed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    retired_on: Mapped[date | None] = mapped_column(Date, nullable=True)

    targets: Mapped[list["TargetAllocation"]] = relationship(
        back_populates="model", cascade="all, delete-orphan"
    )


class TargetAllocation(Base):
    """A single target weight within a model — by asset class and/or instrument."""

    __tablename__ = "target_allocation"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("model_portfolio.id", ondelete="CASCADE"), index=True
    )
    asset_class: Mapped[AssetClass] = mapped_column(String(24))
    instrument_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("instrument.id", ondelete="SET NULL"), nullable=True
    )
    target_weight: Mapped[float] = mapped_column(Numeric(6, 5))  # fraction summing to 1.0

    model: Mapped["ModelPortfolio"] = relationship(back_populates="targets")


class InvestmentPolicy(Base):
    """A mandate's investment policy statement as accepted: the terms it is monitored against.

    Added and never edited. A change is a new version, and the highest version is in force."""

    __tablename__ = "investment_policy"
    __table_args__ = (UniqueConstraint("mandate_id", "version", name="uq_investment_policy_version"),)

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    accepted_on: Mapped[date] = mapped_column(Date)
    targets: Mapped[dict] = mapped_column(JSON, default=dict)  # asset class -> fraction, summing to 1.0
    drift_band: Mapped[float] = mapped_column(Numeric(5, 4))
    max_position: Mapped[float | None] = mapped_column(Numeric(5, 4))  # largest share of any one instrument
    min_cash: Mapped[float | None] = mapped_column(Numeric(5, 4))      # the liquidity floor
    restricted: Mapped[list] = mapped_column(JSON, default=list)       # symbols and values flags
    # The guardrail spending rule the client agreed, if any (B-180): start rate, guardrails, cut and raise. Terms of the IPS
    # like the others, carried to the next version unless it gives new ones; nothing acts on it but the run beside fixed spending.
    guardrail_spending: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # A class's own range, and sleeve limits with a credit-quality floor (B-429, `aurea_core/ips_sleeves.py`). Empty: none.
    bands: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sleeve_limits: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # The screens a purchase must be recorded compliant with, and what is bought where another may not be (B-442,
    # `aurea_core/values_overlay.py`). Empty: none.
    required_screens: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    substitutions: Mapped[list | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # What the mandate said when this was accepted, so a later risk decision shows it is out of date.
    profile: Mapped[dict] = mapped_column(JSON, default=dict)
    document: Mapped[str] = mapped_column(String(300))  # which document these terms come from
    reason: Mapped[str | None] = mapped_column(String(500))  # why it replaced the one before
    source: Mapped[str] = mapped_column(String(24), default="recorded")  # recorded | onboarding
    recorded_by: Mapped[str] = mapped_column(String(200))
    recorded_by_role: Mapped[str] = mapped_column(String(32))


class IpsException(Base):
    """A person's acceptance of one breach of an IPS, for a limited time and up to how far it stood.

    A new version of the IPS leaves it behind. Withdrawn, never deleted."""

    __tablename__ = "ips_exception"

    firm_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("firm.id", ondelete="CASCADE"), index=True)
    mandate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("mandate.id", ondelete="CASCADE"), index=True)
    policy_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("investment_policy.id", ondelete="CASCADE"), index=True)
    term: Mapped[str] = mapped_column(String(80))  # e.g. allocation:equity, position:BTI, cash
    excess: Mapped[float] = mapped_column(Numeric(7, 5))  # how far outside the term it stood when accepted
    until: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(500))
    accepted_by: Mapped[str] = mapped_column(String(200))
    recommendation_id: Mapped[uuid.UUID | None] = mapped_column(index=True, nullable=True)
    withdrawn_by: Mapped[str | None] = mapped_column(String(200))
