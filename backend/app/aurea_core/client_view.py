"""What a client sees of their own household, read once for the Canvas pages and for the client's tools.

A client's conversation and their pages answer from here, so the two cannot disagree. Everything is the
household's own record: a goal's likelihood is the planning engine's estimate and says which of its inputs
were assumed, and a fee no schedule or segment sets is not on file, never a default rate."""
from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import fees_taken, firm_time, goal_tradeoff, gst, planning, report_basis
from app.aurea_core.graph import household_brain
from app.models.client_experience import Message
from app.models.engagement import ClientReport
from app.models.enums import MessageAuthor, ReportStatus
from app.models.graph import Person
from app.models.identity import User
from app.models.tenant import Firm

STRESS_SCENARIO = "covid_2020"


class ClientViewError(Exception):
    pass


async def household_of(session: AsyncSession, user: User) -> uuid.UUID:
    """The one household a client may read: their own person's. A client tied to none gets none."""
    person = await session.get(Person, user.person_id) if user.person_id else None
    if person is None or person.household_id is None or person.firm_id != user.firm_id:
        raise ClientViewError("No household is linked to this client.")
    return person.household_id


async def adviser_for(session: AsyncSession, firm: Firm, brain: dict) -> dict | None:
    """The household's named adviser (aurea_core/advisers.py), or None when nobody is on file."""
    from app.aurea_core.advisers import adviser_of

    u = await adviser_of(session, firm.id, uuid.UUID(brain["household"]["id"]))
    if u is None:
        return None
    # New Zealand (B-730): a client reads the title the adviser register records, so a nominated representative is not
    # shown as a financial adviser. With nothing recorded, the person's own title, as before.
    from app.aurea_core import adviser_register

    return {"name": u.full_name, "title": await adviser_register.shown_title(session, firm, u), "email": u.email}


def goals(brain: dict, today) -> dict:
    """Each goal's likelihood from the one engine every screen reads (goal_tradeoff.likelihoods), with what
    it assumed: a goal's horizon where neither a date nor one is on file, and for the household whether
    career earnings were counted from an income on file."""
    result = goal_tradeoff.likelihoods(brain, today)
    return {"goals": [{"name": g["name"], "kind": g["kind"], "target_amount": g["target_amount"], "on_track": g["on_track"],
                       "probability": g["success_probability"], "projected_median": g["projected_median"],
                       "horizon_years": g["years"], "horizon": g["horizon"], "assumed": g["assumed"], "estimate": True,
                       "tier": g.get("tier")}
                      for g in result["goals"]],
            "assumed": result["assumed"], "earnings": result["earnings"]["basis"], "tiers": result.get("tiers")}


async def reports(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID, limit: int = 5) -> list[dict]:
    """Reports published to this household. A draft waiting for its proposal is not the client's yet."""
    rows = (await session.execute(
        select(ClientReport).where(ClientReport.firm_id == firm_id, ClientReport.household_id == household_id,
                                   ClientReport.status == ReportStatus.CLIENT_READY)
        .order_by(ClientReport.created_at.desc()).limit(limit))).scalars().all()
    return [{"id": str(r.id), "title": r.title, "period": r.period,
             "published_at": r.published_at.isoformat() if r.published_at else None,
             "synthetic_prices": ((r.data or {}).get("price_basis") or {}).get("synthetic") or []} for r in rows]


async def report(session: AsyncSession, report_id: uuid.UUID, household_id: uuid.UUID | None, *, firm_id: uuid.UUID) -> dict | None:
    """One published report, if it is this firm's and, where a household is named, that household's."""
    r = await session.get(ClientReport, report_id)
    if r is None or r.firm_id != firm_id or r.status != ReportStatus.CLIENT_READY:
        return None
    if household_id is not None and r.household_id != household_id:
        return None
    return {"id": str(r.id), "household_id": str(r.household_id), "title": r.title, "period": r.period,
            "sections": r.sections, "data": r.data, "status": r.status}


async def home(session: AsyncSession, household_id: uuid.UUID, *, firm: Firm) -> dict | None:
    """The client's home page: what they hold, their goals, who looks after them, and what is waiting."""
    brain = await household_brain(session, household_id, firm_id=firm.id)
    if not brain:
        return None
    total = brain["totals"]["total_value"]
    allocation = brain["totals"]["by_asset_class"]
    planned = goals(brain, firm_time.today(firm))
    projected = planned["goals"]
    unread = (await session.execute(
        select(func.count(Message.id)).where(Message.firm_id == firm.id, Message.household_id == household_id,
                                             Message.read_by_client.is_(False), Message.withdrawn_at.is_(None),
                                             Message.author_role != MessageAuthor.CLIENT))).scalar_one()
    stress = planning.stress_test(allocation, [STRESS_SCENARIO]).get(STRESS_SCENARIO) if allocation else None
    return {
        "firm": {"name": firm.name, "branding": firm.branding},
        "household": brain["household"],
        "household_id": str(household_id),
        "currency": firm.base_currency,
        "adviser": await adviser_for(session, firm, brain),
        "members": [{"id": p["id"], "name": p.get("preferred_name") or p["full_name"]} for p in brain["persons"]],
        "total_wealth": total,
        "allocation": allocation,
        "data_confidence": brain["totals"]["data_confidence"],
        "goals": projected,
        "goals_on_track": sum(1 for g in projected if g["on_track"]),
        "goals_assumed": planned["assumed"],
        "goals_tiers": planned.get("tiers"),
        "earnings": planned["earnings"],
        "stress": {"scenario": STRESS_SCENARIO, "impact_pct": stress["impact_pct"], "estimate": True} if stress else None,
        "values": brain["household"].get("values", {}),
        "reports": await reports(session, household_id, firm_id=firm.id),
        "unread_messages": unread,
        "next_gen": [{"id": p["id"], "name": p.get("preferred_name") or p["full_name"]}
                     for p in brain["persons"] if p.get("is_next_gen")],
        "as_of": firm_time.today(firm).isoformat(),
        # What the total and the likelihoods rest on, as a report says it (report_basis.py, B-499).
        "price_basis": await report_basis.prices(session, firm.id, [a["id"] for a in brain["accounts"]], firm_time.today(firm)),
        "projections": {"version": planning.version_of(brain), "source": planning.source_of(brain)},
        "disclosure": report_basis.disclosure(firm),
    }


async def billing(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> dict:
    """What this household has actually been charged: issued bills and credit notes, any tax beside them, and any
    performance fee taken from cash. A client never sees a draft or a held bill. A year is the market's financial year,
    and `billed_ytd` is everything charged in this one, in the firm's currency."""
    from app.models.billing import Invoice

    rows = (await session.execute(
        select(Invoice).where(Invoice.firm_id == firm.id, Invoice.household_id == household_id,
                              Invoice.status.in_(fees_taken.ISSUED))
        .order_by(Invoice.issued_at.desc()))).scalars().all()
    performance = await fees_taken.performance_fees(session, firm, household_id=household_id)
    years = fees_taken.by_year(firm, rows, performance, await fees_taken.repayments(session, firm, household_id=household_id))
    year = fees_taken.financial_year(firm, firm_time.today(firm))["label"]
    this_year = [y for y in years if y["financial_year"] == year]
    mine = [y for y in this_year if y["currency"] == firm.base_currency]
    # Nothing ever charged is no figure, not a zero; nor is a year charged only in another currency (listed by year).
    billed_ytd = round(sum(y["total"] for y in mine), 2) + 0.0 if years and (mine or not this_year) else None
    return {
        "invoices": [{
            "id": str(i.id), "number": i.invoice_number, "kind": i.kind, "status": i.status,
            "period_start": i.period_start.isoformat(), "period_end": i.period_end.isoformat(),
            "amount": float(i.amount), "tax_amount": None if i.tax_amount is None else float(i.tax_amount),
            "total": float(gst.total(i)), "currency": i.currency, "paid": i.debit_status == "posted",
        } for i in rows],
        "performance_fees": performance,
        "years": years,
        "financial_year": year,
        "billed_ytd": billed_ytd,
        "gst": gst.client_status(firm),
    }


# A firm segment's threshold (`FirmSegment.min_aum_usd`) is in the segment's own `currency`; a row with none is US dollars,
# which is all the column held before B-255.
THRESHOLD_CURRENCY = "USD"


async def _by_mandate(session: AsyncSession, firm: Firm, mandates: list, balances: dict) -> dict | None:
    """The yearly fee across the household's mandates, each on its own schedule; None where none has one and no terms
    have ended. A mandate whose terms ended with none after them carries no fee and says when, and where that leaves no
    fee at all the reading is "not on file", never a segment estimate standing in for terms that were ended."""
    from app.aurea_core import fees as fees_core
    from app.models.billing import FeeArrangement
    from app.models.onboarding import FeeSchedule

    every = (await session.execute(select(FeeArrangement).where(
        FeeArrangement.firm_id == firm.id, FeeArrangement.mandate_id.in_([m.id for m in mandates])))).scalars().all() if mandates else []
    arrangements = {a.mandate_id: a for a in every if a.status == "active" and a.is_confirmed}
    running = {a.mandate_id for a in every if a.status == "active"}
    ended = {a.mandate_id: a.ended_on for a in sorted((a for a in every if a.status == "ended" and a.ended_on),
                                                      key=lambda a: a.ended_on) if a.mandate_id not in running}
    # Mandates billed together reach a breakpoint on their combined balance, as `billing` reads them.
    groups: dict[tuple, list] = {}
    schedules: dict = {}
    for m in mandates:
        arr = arrangements.get(m.id)
        sid = None if m.id in ended else arr.fee_schedule_id if arr else m.fee_schedule_id
        schedule = await session.get(FeeSchedule, sid) if sid else None
        if schedule is None or schedule.firm_id != firm.id:
            continue
        schedules[sid] = schedule
        key = (sid, arr.billing_frequency, arr.billing_method) if arr and arr.householding else (sid, m.id)
        groups.setdefault(key, []).append(m)
    if not groups and not ended:
        return None
    fee: dict = {}                            # mandate id to (schedule, its yearly fee)
    computed = []
    for key, members in groups.items():
        schedule = schedules[key[0]]
        value = sum(balances.get(m.id, 0.0) for m in members)
        result = fees_core.compute_annual_fee(schedule, value)
        computed.append((schedule, result))
        for m in members:
            share = balances.get(m.id, 0.0) / value if value else 1 / len(members)
            fee[m.id] = (schedule, (result["annual_fee"] or 0.0) * share)
    rows = []
    for m in mandates:
        schedule, annual = fee.get(m.id, (None, None))
        balance = balances.get(m.id, 0.0)
        rows.append({"mandate_id": str(m.id), "mandate_name": m.name, "balance": round(balance, 2),
                     "fee_schedule_name": schedule.name if schedule else None,
                     "currency": (schedule.currency or firm.base_currency) if schedule else None,
                     "annual_fee": None if annual is None else round(annual, 2),
                     "fee_bps": round(annual / balance * 10_000, 2) if annual is not None and balance else None,
                     "terms_ended_on": ended[m.id].isoformat() if m.id in ended else None})
    if not groups:
        return {"source": "not_on_file", "currency": firm.base_currency, "fee_bps": None, "fee_pct": None, "annual_fee": None,
                "monthly_fee": None, "fee_schedule_name": None, "breakdown": [], "mandates": rows}
    currencies = {s.currency or firm.base_currency for s, _ in computed}
    annual = sum(v for _, v in fee.values()) if len(currencies) == 1 else None    # nothing here converts
    covered = sum(balances.get(i, 0.0) for i in fee)
    one = computed[0][1] if len(computed) == 1 else None
    bps = (one["effective_bps"] or 0.0) if one else (round(annual / covered * 10_000, 2) if annual is not None and covered else None)
    names = sorted({s.name for s, _ in computed})
    return {"currency": currencies.pop() if len(currencies) == 1 else firm.base_currency, "fee_bps": bps,
            "fee_pct": None if bps is None else round(bps / 100, 4),
            "annual_fee": None if annual is None else round(annual, 2),
            "monthly_fee": None if annual is None else round(annual / 12, 2),
            "fee_schedule_name": names[0] if len(names) == 1 else f"{len(names)} schedules",
            "breakdown": one["breakdown"] if one else [], "mandates": rows}


async def fee_terms(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> dict:
    """The fee for this household: each mandate on the schedule it is billed on (its confirmed fee arrangement's, else the
    one confirmed at onboarding), with mandates billed on their combined balance read together. A mandate with no
    schedule is listed with no fee, never charged another's. With no schedule on any, the firm's segment estimate,
    labelled as one. With neither, the fee is not on file - no rate is supplied in its place. Fees are before any tax."""
    from app.aurea_core.performance import household_account_ids
    from app.models.graph import Account, Mandate
    from app.models.portfolio import Holding
    from app.models.tenant import FirmSegment

    # Every account under every person and entity in the household, cash included: the balance billing charges on.
    account_ids = await household_account_ids(session, household_id, firm_id=firm.id) or []
    balances: dict = {}                       # mandate id (or None) to what its accounts hold
    mandates: list[Mandate] = []
    if account_ids:
        accounts = (await session.execute(select(Account).where(Account.id.in_(account_ids)))).scalars().all()
        held = dict((await session.execute(
            select(Holding.account_id, func.coalesce(func.sum(Holding.market_value), 0))
            .where(Holding.account_id.in_(account_ids)).group_by(Holding.account_id))).all())
        for a in accounts:
            balances[a.mandate_id] = balances.get(a.mandate_id, 0.0) + float(held.get(a.id, 0)) + float(a.cash_balance or 0)
        ids = {m for m in balances if m}
        mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.id.in_(ids))
                                          .order_by(Mandate.name))).scalars().all() if ids else []
    total_aum = float(sum(balances.values()))
    today = firm_time.today(firm)
    months = (today.month - fees_taken.financial_year(firm, today)["start"].month) % 12 + 1

    scheduled = await _by_mandate(session, firm, mandates, balances)
    if scheduled:
        return {"aum": total_aum, "source": "confirmed_fee_schedule", "applicable_segment": None, "fee_schedule": [],
                **scheduled, "ytd_fee": None if scheduled["annual_fee"] is None else round(scheduled["annual_fee"] / 12 * months, 2)}

    segments = (await session.execute(
        select(FirmSegment).where(FirmSegment.firm_id == firm.id, FirmSegment.is_active.is_(True))
        .order_by(FirmSegment.min_aum_usd))).scalars().all()
    # The segment a person gave the household decides its band (B-132). The balance is a fallback only for a
    # household with none, only against segments that have a threshold, and only where the balance is in that segment's
    # own currency (`FirmSegment.currency`, else US dollars): nothing here converts, so rupees are never read against dollars.
    from app.models.graph import Household
    household = await session.get(Household, household_id)
    assigned = str(household.segment) if household and household.segment else None
    applicable = next((s for s in segments if s.slug == assigned), None)
    basis = "assigned" if applicable else None
    if applicable is None:
        for seg in segments:
            if seg.min_aum_usd is not None and (seg.currency or THRESHOLD_CURRENCY) == (firm.base_currency or "USD") and total_aum >= seg.min_aum_usd:
                applicable, basis = seg, "balance"
    schedule_rows = [{"slug": s.slug, "label": s.label, "fee_bps": s.fee_tier_bps,
                      "fee_pct": round((s.fee_tier_bps or 0) / 100, 4), "min_aum": s.min_aum_usd,
                      "min_aum_currency": s.currency or THRESHOLD_CURRENCY}
                     for s in segments if s.fee_tier_bps]
    bps = applicable.fee_tier_bps if applicable and applicable.fee_tier_bps else None
    if bps is None:
        return {"aum": total_aum, "currency": firm.base_currency, "fee_bps": None, "fee_pct": None, "annual_fee": None,
                "monthly_fee": None, "ytd_fee": None, "source": "not_on_file", "applicable_segment": None,
                "fee_schedule": schedule_rows}
    annual = total_aum * bps / 10000
    return {"aum": total_aum, "currency": firm.base_currency, "fee_bps": bps, "fee_pct": round(bps / 100, 4),
            "annual_fee": round(annual, 2), "monthly_fee": round(annual / 12, 2), "ytd_fee": round(annual / 12 * months, 2),
            "source": "segment_estimate", "segment_basis": basis,
            "applicable_segment": {"slug": applicable.slug, "label": applicable.label, "fee_bps": applicable.fee_tier_bps,
                                   "min_aum": applicable.min_aum_usd, "min_aum_currency": applicable.currency or THRESHOLD_CURRENCY},
            "fee_schedule": schedule_rows}


async def fees(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> dict:
    return {**(await fee_terms(session, firm, household_id)), **(await billing(session, firm, household_id))}


async def privacy(session: AsyncSession, firm: Firm, household_id: uuid.UUID, *, who: str | None = None) -> dict:
    """The privacy notice version given to this household and each purpose it consented to or withdrew, as fixed fields
    (B-650): a version, a day, a purpose in the notice's own words and where it stands. Not who recorded it, how it was
    given, where the evidence is filed, or which of the firm's processing a purpose covers; those stay with the firm.
    Beside them, which of the client's own asks are still open with their adviser or compliance (B-651): a fixed kind and
    whether one is open, never a response time. `who` is the person asking, whose own data requests are the ones marked open.
    Reads only. Not on file does not mean not given."""
    from app.aurea_core import client_data_request, data_protection

    from app.aurea_core import nz_privacy_requests

    if nz_privacy_requests.applies(firm):
        # New Zealand (B-795): no notice register here; the client may ask to see or correct their information, as a task.
        asks = await client_data_request.open_asks(session, firm.id, household_id)
        return {"household_id": str(household_id), "as_of": firm_time.today(firm).isoformat(), "applies": True, "market": "NZ",
                "notice": None, "purposes": [],
                "requests": [{"kind": k, "label": label,
                              "open": bool(asked := asks.get(client_data_request.request_title(k))) and (who is None or who in asked)}
                             for k, label in client_data_request.NZ_KINDS.items()],
                "response_time": "not_stated"}
    base = {"household_id": str(household_id), "as_of": firm_time.today(firm).isoformat(), "applies": data_protection.applies(firm)}
    if not base["applies"]:
        return {**base, "notice": None, "purposes": [], "requests": [], "response_time": None}
    seen = await data_protection.view(session, firm, household_id=household_id)
    mine = seen["households"][0] if seen["households"] else {"notice_given": None, "notice_current": False, "purposes": []}
    given = mine["notice_given"]
    open_asks = await client_data_request.open_asks(session, firm.id, household_id)
    return {
        **base,
        "notice": {"state": "given" if given else "not_on_file", "version": given["version"] if given else None,
                   "on": given["on"] if given else None, "current": bool(mine["notice_current"]),
                   "in_effect": seen["standing"]["version"] if seen["standing"] else None},
        "purposes": [{"purpose": p["purpose"], "state": p["state"], "on": p["on"], "notice_version": p["notice_version"],
                      "ask_open": client_data_request.withdraw_title(p["purpose"]) in open_asks} for p in mine["purposes"]],
        "requests": [{"kind": k, "label": label,
                      "open": bool(asked := open_asks.get(client_data_request.request_title(k))) and (who is None or who in asked)}
                     for k, label in client_data_request.KINDS.items()],
        # No response time is stated to a client: the rule is counsel's to state (data_requests.clock).
        "response_time": "not_assessed",
    }
