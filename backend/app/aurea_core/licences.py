"""What a firm's SEBI licence lets an agent do, client by client.

In India the licence attaches to the client relationship and decides what may lawfully happen, so a
firm's autonomy tier cannot be the only word. An Investment Adviser needs the client's specific and
positive consent to every trade and may not hold a power of attorney. A Research Analyst may not
execute at all. Only a discretionary Portfolio Manager acts without per-trade consent, inside the
mandate, and it stays answerable for every decision.

A firm holds licences in settings["licences"], and each mandate sits on one service track in
constraints["service_track"]. A firm with no licences on file is not governed here: this says
nothing about the US or the UK.

New Zealand (B-725, B-726). A firm there may hold a financial advice provider licence and a DIMS licence (FMC Act
2013 s 388(b), (c)), and each mandate sits on the advice track or the DIMS track. On the advice track the firm advises
and the client decides, so no order is placed until the client's own answer to those exact orders is on record. On
the DIMS track the firm decides inside the client's written investment authority, and the track opens only with its
five documents on file (`dims_gate.py`). Section 432A(2) says a right to be consulted or to countermand does not stop
a service being a DIMS, so on the advice track an adviser's approval alone is never used. This is the stricter
reading and it waits on counsel (research 1, lawyer question 3, "L1"): if counsel says an adviser's approval of a
model rebalance client by client is advice with execution, nothing here needs to loosen, and if counsel says it is a
DIMS, the mandate belongs on the DIMS track. A licence is a market's: an Indian licence says nothing in New Zealand,
and a New Zealand one is held only by a firm in New Zealand. Both New Zealand tracks stop at Tier 2, which is a design
choice and not the Act's: a named person approves every order set until a person widens it.

Autonomy stops short of acting alone for every licence, the discretionary one included. A SEBI order
of May 2026, known here only through one law-firm note, treated quantities, timing and client-level
translation as investment decisions, so for now a named person at the firm approves every order set.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import markets
from app.core.read_once import read_once
from app.models.enums import AutonomyTier
from app.models.graph import Household, LegalEntity, Mandate, Person

_TIER_ORDER = (AutonomyTier.TIER_1, AutonomyTier.TIER_2, AutonomyTier.TIER_3)


@dataclass(frozen=True)
class Licence:
    key: str
    name: str
    may_execute: bool           # may a trade be placed under this track at all
    per_trade_consent: bool     # does each trade need the client's own consent
    max_tier: AutonomyTier
    citation: str
    # The mutual fund plans this licence buys for a client. An adviser or a portfolio manager is paid by the
    # client and takes no distribution commission, so it buys direct plans; a distributor is paid through the
    # regular plan's commission. From the research report (3.4, I13), for counsel to confirm.
    fund_plans: tuple[str, ...] = ("direct",)
    market: str = "IN"          # the market whose regulator grants it


NZ_ADVICE, NZ_DIMS = "nz_fap", "nz_dims"

LICENCES: dict[str, Licence] = {l.key: l for l in (
    Licence("investment_adviser", "Investment Adviser", True, True, AutonomyTier.TIER_2,
            "IA Master Circular (6 Feb 2026), MITC cl 5"),
    Licence("research_analyst", "Research Analyst", False, False, AutonomyTier.TIER_1,
            "RA Master Circular (Feb 2026)"),
    Licence("pms_discretionary", "Portfolio Manager, discretionary", True, False, AutonomyTier.TIER_2,
            "SEBI (Portfolio Managers) Regulations"),
    Licence("pms_non_discretionary", "Portfolio Manager, non-discretionary", True, True, AutonomyTier.TIER_2,
            "SEBI (Portfolio Managers) Regulations"),
    Licence("pms_advisory", "Portfolio Manager, advisory", False, False, AutonomyTier.TIER_1,
            "SEBI (Portfolio Managers) Regulations"),
    Licence("mutual_fund_distributor", "Mutual Fund Distributor", True, True, AutonomyTier.TIER_1,
            "MF Master Circular (Mar 2026)", ("regular",)),
    # New Zealand. No plan is barred: direct and regular plans are an Indian distinction.
    Licence(NZ_ADVICE, "Financial advice provider (advice track)", True, True, AutonomyTier.TIER_2,
            "FMC Act 2013 ss 388(b), 431F; s 432A(2) read strictly, waiting on counsel", ("direct", "regular"), "NZ"),
    Licence(NZ_DIMS, "DIMS provider (discretionary track)", True, False, AutonomyTier.TIER_2,
            "FMC Act 2013 ss 388(c), 432A, 437", ("direct", "regular"), "NZ"),
)}
# Where each New Zealand licence's law is cited from (aurea_core/law_figures.py).
NZ_LAW = {NZ_ADVICE: ("nz_fmc_licensed_services", "nz_fmc_who_may_advise", "nz_fmc_dims_meaning"),
          NZ_DIMS: ("nz_fmc_licensed_services", "nz_fmc_dims_meaning", "nz_dims_investment_authority")}


def held(firm) -> list[Licence]:
    """The licences on the firm's file. An Indian one is read as it always was; one of another market only by a firm in
    that market, so a key recorded on the wrong firm governs nothing."""
    keys = ((getattr(firm, "settings", None) or {}).get("licences")) or []
    home = markets.code(getattr(firm, "jurisdiction", None))
    return [LICENCES[k] for k in keys if k in LICENCES and LICENCES[k].market in ("IN", home)]


def in_market(firm, code: str) -> list[Licence]:
    """The firm's licences granted in one market."""
    return [l for l in held(firm) if l.market == code]


def describe(licence: Licence | None) -> dict | None:
    if licence is None:
        return None
    return {"key": licence.key, "name": licence.name, "may_execute": licence.may_execute,
            "per_trade_consent": licence.per_trade_consent, "max_tier": licence.max_tier.value,
            "citation": licence.citation, "fund_plans": list(licence.fund_plans)}


def track_for(firm, mandate: Mandate | None) -> Licence | None:
    """The licence a mandate sits under. None where the firm holds none.

    A licensed firm's mandate on no recognised track gets the strictest licence the firm holds,
    since guessing the other way would place a trade nobody consented to."""
    licences = held(firm)
    if not licences:
        return None
    chosen = ((mandate.constraints or {}).get("service_track") if mandate else None)
    if chosen in {l.key for l in licences}:
        return LICENCES[chosen]
    return next((l for l in licences if not l.may_execute), None) or next(
        (l for l in licences if l.per_trade_consent), licences[0])


def ceiling(firm) -> AutonomyTier | None:
    """The highest tier any agent may run at in this firm. None where no licence applies."""
    licences = held(firm)
    if not licences:
        return None
    return max((l.max_tier for l in licences), key=_TIER_ORDER.index)


def cap(firm, tier: AutonomyTier) -> AutonomyTier:
    """A licence caps a tier and never raises one: the firm's preference can only narrow it."""
    limit = ceiling(firm)
    if limit is None:
        return tier
    return min(AutonomyTier(tier), limit, key=_TIER_ORDER.index)


def refusal(firm, tier: AutonomyTier) -> str | None:
    """Why this firm may not set this tier, or None if it may."""
    limit = ceiling(firm)
    if limit is None or _TIER_ORDER.index(AutonomyTier(tier)) <= _TIER_ORDER.index(limit):
        return None
    names = ", ".join(l.name for l in held(firm))
    return f"Licensed as {names}, this firm's agents may not run above {limit.value}."


async def overview(session: AsyncSession, firm) -> dict:
    """The firm's licences, what each lets an agent do, and which mandate sits where.

    India's page gathers some thirty sections that ask the same things, so each question is asked once (`core/read_once.py`)."""
    async with read_once(session):
        return await _overview(session, firm)


async def _overview(session: AsyncSession, firm) -> dict:
    from app.aurea_core import consent

    licences = held(firm)
    mandates = (await session.execute(
        select(Mandate).where(Mandate.firm_id == firm.id, Mandate.is_active.is_(True)).order_by(Mandate.name)
    )).scalars().all()
    from app.aurea_core import capacity_register

    register = await capacity_register.register(session, firm)
    capacity = {r["mandate_id"]: r for r in register["rows"]}
    rows = []
    for m in mandates:
        owner = await session.get(Person, m.person_id) if m.person_id else None
        owner = owner or (await session.get(LegalEntity, m.entity_id) if m.entity_id else None)
        household = await session.get(Household, owner.household_id) if owner and owner.household_id else None
        track = track_for(firm, m)
        rows.append({"mandate_id": str(m.id), "mandate": m.name, "mandate_type": str(m.mandate_type),
                     "household": household.name if household else None,
                     "licence": track.key if track else None, "licence_name": track.name if track else None,
                     "per_trade_consent": track.per_trade_consent if track else None,
                     # B-557: `licence` is what is applied; it is the mandate's capacity only where one is recorded.
                     "capacity_state": capacity[str(m.id)]["state"] if str(m.id) in capacity else None})
    limit = ceiling(firm)
    result = {
        "applies": bool(licences),
        "licences": [describe(l) for l in licences],
        "ceiling": limit.value if limit else None,
        "demonstration": bool((firm.settings or {}).get("demonstration")),
        "mandates": rows,
        "capacity_register": register,
        "awaiting_consent": await consent.awaiting(session, firm),
        "recent_consents": await consent.recent(session, firm),
        # India's sections for India's licences, New Zealand's for New Zealand's: neither is given the other's.
        **(await _india_pack(session, firm) if any(l.market == "IN" for l in licences) else {}),
        **(await _nz_pack(session, firm) if any(l.market == "NZ" for l in licences) else {}),
    }
    from app.aurea_core import counsel_review

    return await counsel_review.annotate(session, firm, result)


async def _nz_pack(session: AsyncSession, firm) -> dict:
    """What a New Zealand licence adds: each DIMS mandate's five documents, its investment authority and the register."""
    from app.aurea_core import nz_licence

    return {"nz": await nz_licence.pack(session, firm)}


async def _india_pack(session: AsyncSession, firm) -> dict:
    """Before advice, the fee cap per family and the filing calendar, for a firm whose licences are India's."""
    from app.aurea_core import (account_aggregator, billing, compliance_calendar, counsel_review, governance, guardianship, india_estate,
                                india_reminders, kyc_india, pms, pre_advice, residency, sebi_family)
    from app.aurea_core import accredited, adviser_fees, india_stack, product_gates, rate_card, whatsapp
    from app.aurea_core import india_savings, lrs, pledges, sip_mandates
    from app.aurea_core import ad_approval, adviser_certification, distribution_separation, manager_staff, mf_orders, platform_admin, tax_habits
    from app.aurea_core import international_routes, securities_loans

    caps: dict[str, dict] = {}
    for e in (await billing.preview(session, firm.id))["arrangements"]:
        # A household's capped bill reads over an accredited investor's exempt one (B-291): the cap is what the page is about.
        if e.get("fee_cap") and not e["fee_cap"].get("earlier_year") and (e["household_id"] not in caps or (caps[e["household_id"]].get("exempt") and not e["fee_cap"].get("exempt"))):
            caps[e["household_id"]] = {"household_id": e["household_id"], "household": e["household_name"], **e["fee_cap"]}
    from app.aurea_core import distributor_numbers

    return {"distributor_numbers": await distributor_numbers.overview(session, firm),   # B-569
            "pre_advice": await pre_advice.for_firm(session, firm),
            "fee_caps": sorted(caps.values(), key=lambda c: c["household"] or ""),
            "calendar": await compliance_calendar.overview(session, firm),
            "residency": await residency.overview(session, firm), "guardians": await guardianship.overview(session, firm),
            "pms": await pms.overview(session, firm), "aggregator": await account_aggregator.overview(session, firm),
            "kyc": await kyc_india.overview(session, firm), "reminders": await india_reminders.view(session, firm),
            "family": await sebi_family.overview(session, firm), "estate": await india_estate.overview(session, firm),
            "governance": {"policies": await governance.policies(session, firm), "map": await governance.licence_map(session, firm),
                           "certifications": await adviser_certification.overview(session, firm)},
            "counsel": await counsel_review.overview(session, firm),
            # The L100 items: ticket-size gates, accredited investors, an adviser's fee terms and the February rate card.
            "ticket_gates": await product_gates.for_firm(session, firm), "accredited": await accredited.overview(session, firm),
            "fee_terms": await adviser_fees.overview(session, firm), "rate_card": await rate_card.overview(session, firm),
            # B-301 and B-302: a client's language and WhatsApp, and the DigiLocker and eSign seams.
            "channels": await whatsapp.overview(session, firm), "india_stack": await india_stack.overview(session, firm),
            # Batch A: overseas remittances, SIP debit mandates, the Indian shelf's other classes, and units pledged to a lender.
            "lrs": await lrs.overview(session, firm), "sip_mandates": await sip_mandates.overview(session, firm),
            "savings": await india_savings.overview(session, firm), "pledges": await pledges.overview(session, firm),
            # Batch C: a mutual fund order's rail and NAV day, advice kept apart from distribution, and advertisement pre-approval.
            "mf_orders": await mf_orders.overview(session, firm), "separation": await distribution_separation.overview(session, firm),
            "ad_approvals": await ad_approval.overview(session, firm),
            # The remainders (B-303, B-283): a manager's own staff, the PMS unit-value ledger with its verification and fee lines, a minor's guardian papers,
            # and the KYC review period by band.
            "manager_staff": await manager_staff.overview(session, firm), "pms_ledger": await _pms_ledger(session, firm),
            "guardian_papers": await guardianship.papers(session, firm), "kyc_review": platform_admin.kyc_review_table(firm),
            # B-312: each taxpayer's gain-harvesting room.
            "gain_harvest": await tax_habits.for_firm(session, firm),
            # B-547: loans against securities, with their headroom and the fall to a call.
            "securities_loans": await securities_loans.overview(session, firm),
            # B-548: overseas fund headroom and GIFT City funds, as recorded.
            "international_routes": await international_routes.overview(session, firm)}


async def _pms_ledger(session: AsyncSession, firm) -> dict:
    from app.aurea_core import pms_ledger

    view = await pms_ledger.ledger_view(session, firm)
    if view["applies"]:
        view["lines"] = await pms_ledger.open_lines(session, firm)
    return view
