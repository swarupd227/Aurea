"""What the New Zealand licence suites share (verify_nz_licences, _dims_gate, _investment_authority, _limit_monitor,
_adviser_register): a throwaway SQLite database, a New Zealand firm, its people, and a small real-priced book.

Not a suite. The model and the research store are stubbed; no key is read and nothing leaves the machine.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta
from types import SimpleNamespace as N

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents import drift_rebalancing as drift
from app.atlas import runtime
from app.atlas.base import Subject
from app.aurea_core import firm_time
from app.core.db import Base
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.consent_registry import ConsentRecord
from app.models.enums import AgentKey, HumanAction, MarketType, UserRole
from app.models.governance import Recommendation
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.nz_dims import DimsCustodian, InvestmentAuthority
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation, TaxLot
from app.models.tenant import Firm
from app.models.trading import Order

PASS, FAIL = [], []
DIMS_KINDS = ("nz_dims_client_agreement", "nz_dims_investment_proposal", "nz_dims_service_disclosure")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str | None = None, kinds: tuple = (ExecutorError,)) -> None:
    try:
        await coro
    except kinds as e:
        ok = contains is None or contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:150]}")
    except Exception as e:  # noqa: BLE001
        FAIL.append(label)
        print(f"  FAIL  {label}: raised {type(e).__name__}: {e}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def run(main) -> None:
    """Run a suite and leave. A check that raises is a failure with its traceback, and the process still ends: an
    engine left open by an exception would otherwise keep its thread, and the suite, alive."""
    import asyncio
    import os
    import sys
    import traceback

    try:
        code = asyncio.run(main())
    except BaseException:  # noqa: BLE001
        traceback.print_exc()
        print(f"\n{len(PASS)} passed, {len(FAIL) + 1} failed\n  FAILED: the suite raised before it finished")
        code = 1
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def finish() -> int:
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


async def world(*, licences: list[str] | None = ("nz_fap", "nz_dims"), jurisdiction: str = "NZ"):
    """An engine, a session and a firm with one of each role. `licences=None` leaves the firm with none on file."""
    async def _no_research(*a, **k):
        return []

    async def _fallback(ctx, *, fallback, **k):
        return fallback

    drift.knowledge.retrieve = _no_research
    drift.narrate = _fallback

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    s = async_sessionmaker(db, expire_on_commit=False)()
    settings = {"demonstration": True, "execution": {"fee_bps": 0, "fee_minimum": 0}}
    if licences:
        settings["licences"] = list(licences)
    firm = Firm(id=uuid.uuid4(), name="Kiwi Wealth Partners", slug=f"kiwi-{uuid.uuid4().hex[:6]}", jurisdiction=jurisdiction,
                regulator="FMA" if jurisdiction == "NZ" else "SEC", base_currency="NZD" if jurisdiction == "NZ" else "USD",
                settings=settings)
    s.add(firm)
    await s.flush()
    people = {}
    for key, role in (("admin", UserRole.ADMIN), ("adviser", UserRole.ADVISER), ("second", UserRole.ADVISER),
                      ("para", UserRole.PARAPLANNER), ("portfolio", UserRole.PORTFOLIO_TEAM), ("compliance", UserRole.COMPLIANCE),
                      ("ops", UserRole.OPERATIONS), ("branch", UserRole.BRANCH_LEADER), ("research", UserRole.RESEARCH_CIO)):
        people[key] = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{key}-{firm.slug}@example.test", full_name=key.capitalize(),
                           hashed_password="x", role=role, title="Wealth Adviser" if role == UserRole.ADVISER else None)
        s.add(people[key])
    await s.flush()
    return N(db=db, s=s, firm=firm, today=firm_time.today(firm), **people)


def ex(w, who) -> ToolExecutors:
    return ToolExecutors(w.s, who.id, who.role, w.firm.id)


async def book(w, name: str, *, track: str | None = None, equity: float = 100000, bonds: float = 0, cash: float = 0,
               target: tuple[float, float] = (0.5, 0.5), firm=None):
    """A household with one mandate, one account, an equity and a bond instrument on real prices, and a two-class model."""
    s, f = w.s, firm or w.firm
    eq = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=f"EQ{uuid.uuid4().hex[:10]}", name="NZ Shares Fund", asset_class="equity",
                    market_type=MarketType.PUBLIC, currency=f.base_currency, values_tags={})
    fi = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=f"FI{uuid.uuid4().hex[:10]}", name="NZ Bond Fund", asset_class="fixed_income",
                    market_type=MarketType.PUBLIC, currency=f.base_currency, values_tags={})
    s.add_all([eq, fi])
    await s.flush()
    for i in (eq, fi):
        s.add(Price(firm_id=f.id, instrument_id=i.id, as_of=w.today, close=100, currency=f.base_currency, source="yahoo", is_real=True))
    model = ModelPortfolio(id=uuid.uuid4(), firm_id=f.id, name=f"{name} model", drift_band=0.05)
    s.add(model)
    await s.flush()
    s.add_all([TargetAllocation(firm_id=f.id, model_id=model.id, asset_class="equity", target_weight=target[0], instrument_id=eq.id),
               TargetAllocation(firm_id=f.id, model_id=model.id, asset_class="fixed_income", target_weight=target[1], instrument_id=fi.id)])
    h = Household(id=uuid.uuid4(), firm_id=f.id, name=name, values={})
    s.add(h)
    await s.flush()
    p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name=f"{name} client")
    s.add(p)
    await s.flush()
    constraints = {"service_track": track} if track else {}
    m = Mandate(id=uuid.uuid4(), firm_id=f.id, person_id=p.id, name=f"{name} mandate", mandate_type="discretionary" if track == "nz_dims" else "advisory",
                model_portfolio_id=model.id, suitability={"capacity_for_loss": "high"}, constraints=constraints)
    s.add(m)
    await s.flush()
    a = Account(id=uuid.uuid4(), firm_id=f.id, mandate_id=m.id, name=f"{name} account", currency=f.base_currency, cash_balance=cash)
    s.add(a)
    await s.flush()
    for inst, value in ((eq, equity), (fi, bonds)):
        if value:
            hold = Holding(id=uuid.uuid4(), firm_id=f.id, account_id=a.id, instrument_id=inst.id, quantity=value / 100,
                           market_value=value, cost_basis=value * 0.8)
            s.add(hold)
            await s.flush()
            s.add(TaxLot(firm_id=f.id, holding_id=hold.id, quantity=value / 100, cost_per_unit=80, acquired_on=w.today - timedelta(days=800)))
    await s.flush()
    return N(household=h, person=p, mandate=m, account=a, eq=eq, fi=fi, model=model)


async def dims_papers(w, b, *, skip: tuple = (), day: date | None = None, authority: dict | None = None) -> None:
    """Put a DIMS mandate's five on file as rows, as a person's records would leave them. `skip` leaves named ones out:
    any of the three consent kinds, "authority", "custodian"."""
    s, f = w.s, w.firm
    on = day or w.today - timedelta(days=30)
    for kind in DIMS_KINDS:
        if kind not in skip:
            s.add(ConsentRecord(firm_id=f.id, household_id=b.household.id, kind=kind, status="granted", given_by=b.person.full_name,
                                given_on=on, method="signed_form", evidence=f"{kind} - signed pack, client file", recorded_by="test"))
    if "authority" not in skip:
        terms = {"investment_types": ["equity", "fixed_income"], "limits": {"equity": {"min": None, "max": 0.7}},
                 **(authority or {})}
        s.add(InvestmentAuthority(firm_id=f.id, mandate_id=b.mandate.id, version=1, granted_on=on, document="Signed investment authority, client file",
                                  investment_types=terms["investment_types"], limits=terms["limits"], states_no_limits=False,
                                  changeable_without_consent=False, recorded_by="test", recorded_by_role="adviser"))
    if "custodian" not in skip:
        s.add(DimsCustodian(firm_id=f.id, mandate_id=b.mandate.id, version=1, name="Southern Custody Limited", appointed_on=on,
                            document="Custody agreement, client file", body_corporate=True, is_licensee=False, associated=False,
                            recorded_by="test"))
    await s.flush()


async def propose(w, m, firm=None):
    run = await runtime.run_agent(w.s, firm=firm or w.firm, agent_key=AgentKey.DRIFT_REBALANCING,
                                  subject=Subject("mandate", m.id, m.name), trigger="manual", require_human=True)
    await w.s.flush()
    rec = (await w.s.execute(select(Recommendation).where(Recommendation.run_id == run.id))).scalars().first()
    return rec, run


async def orders_of(w, rec) -> int:
    return (await w.s.execute(select(func.count()).select_from(Order).where(Order.recommendation_id == rec.id))).scalar_one()


async def approve(w, rec, who=None, firm=None, **more):
    who = who or w.adviser
    return await runtime.decide(w.s, firm=firm or w.firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=who.id,
                                actor_label=who.email, **more)
