"""Survivor readiness: what happens to a couple's plan if either dies first (B-584).

Over the next decade much of a household's wealth will pass between spouses before it passes to the next generation, and
the survivor's plan is where that shows. For each adult dying first, from what is on file:

  - income: the survivor keeps their own streams; the one who died stops being paid, except that a US survivor's Social
    Security becomes the law's survivor benefit where that is more than their own (social_security.benefits, B-184: the
    larger of the two, at least 82.5% of the deceased's full-age benefit). A pension recorded on a single life stops,
    and what its joint option would have kept is shown beside it; rental and other income is not assessed, because
    whether it passes depends on who owns what pays it;
  - the retirement plan run again for the survivor alone (their ages, their plan-to age, the same managed book, the same
    spending, which is held at the household's and named), without and with the life cover on file paid in;
  - what papers say: the accounts in the deceased's name with the beneficiaries on file, or none, which means the estate;
    and whether a will is on file.

It decides nothing and changes no figure. Not on file never reads as none. A single filer's tax after the death, a
survivor claiming early, the estate's costs and time, and a lower spending need after a death are named as not modelled.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

NOT_MODELLED = ["single_filer_tax_after_the_death", "survivor_claiming_social_security_early", "spending_after_a_death_held_at_the_households",
                "the_estates_costs_and_time", "income_that_passes_by_ownership"]
DECIDES = "nothing: it lays out what is on file, and what to change is for the client and their adviser"
SINGLE_LIFE = ("employer_pension", "state_pension", "annuity", "eps_pension", "nps_annuity")


def _age(dob: date, today: date) -> int:
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def _income_rows(streams: list[dict], dead_id: str, survivor_id: str, ss_survivor: float | None) -> list[dict]:
    rows = []
    for s in streams:
        planned = float(s["planned_annual"])
        row = {"name": s["name"], "person": s["person"], "kind": s["kind"], "before": round(planned, 2)}
        if s["person_id"] == survivor_id:
            after = max(planned, ss_survivor) if s["kind"] == "social_security" and ss_survivor else planned
            row |= {"after": round(after, 2), "status": "raised_to_the_survivor_benefit" if after > planned else "continues"}
        elif s["person_id"] == dead_id:
            if s["kind"] == "social_security":
                row |= {"after": 0.0, "status": "replaced_by_the_survivor_benefit" if ss_survivor else "stops"}
            elif s["kind"] in SINGLE_LIFE:
                opt = s.get("pension_options") or {}
                joint = opt.get("joint_annual")
                share = opt.get("joint_survivor_share")
                row |= {"after": 0.0, "status": "stops_on_a_single_life",
                        "joint_option_would_keep": round(joint * share, 2) if joint and share else None}
            else:
                row |= {"after": None, "status": "not_assessed", "why": "whether it passes depends on who owns what pays it"}
        else:
            continue
        rows.append(row)
    return rows


async def for_household(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    from app.aurea_core import financial_plan, firm_time, markets, protection, retirement, social_security
    from app.models.client_file import EstateDocument
    from app.models.graph import Account, AccountBeneficiary, Household, Mandate, Person
    from app.models.protection import ProtectionPolicy
    from app.models.tenant import Firm

    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        return None
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    head = {"household_id": str(household.id), "household": household.name, "as_of": today.isoformat(), "currency": firm.base_currency,
            "money_basis": "today", "not_modelled": NOT_MODELLED, "decides": DECIDES, "estimate": True}
    adults = (await session.execute(select(Person).where(Person.household_id == household.id, Person.deceased_on.is_(None),
                                                         Person.is_next_gen.is_(False)).order_by(Person.full_name))).scalars().all()
    # Whether the read applies at all: a couple is told why it could not be assessed; anyone else is not a couple, and a page
    # leaves the section out.
    if len(adults) != 2:
        return {**head, "applies": False, "status": "not_assessed", "reason": "Survivor readiness is for a couple: two adults in the household.", "scenarios": []}
    head["applies"] = True
    missing = [p.full_name for p in adults if p.date_of_birth is None]
    if missing:
        return {**head, "status": "not_assessed", "reason": f"No date of birth is on file for {', '.join(missing)}.", "scenarios": []}
    base = await retirement.for_household(session, household.id, firm_id=firm_id)
    if base is None:
        return {**head, "status": "not_assessed", "reason": "No retirement plan can be run for this household.", "scenarios": []}
    market = markets.of_household(firm, household.values)
    us = bool(market and market.code == "US")
    streams = await financial_plan.streams_of(session, household.id, firm, today)
    ss = {s["person_id"]: s for s in streams if s["kind"] == "social_security"}
    years_to = int(base["years_to_retirement"])
    policies = (await session.execute(select(ProtectionPolicy).where(ProtectionPolicy.household_id == household.id,
                                                                     ProtectionPolicy.firm_id == firm_id))).scalars().all()

    scenarios = []
    for dead, alive in ((adults[0], adults[1]), (adults[1], adults[0])):
        dead_id, alive_id = str(dead.id), str(alive.id)
        ss_survivor, ss_status = None, "not_applicable" if not us else "not_assessed"
        ss_reason = None if not us else "A Social Security statement is not on file for both: the survivor benefit is not assessed."
        if us and dead_id in ss and alive_id in ss:
            pa, pb = social_security._person(ss[dead_id], dead, today), social_security._person(ss[alive_id], alive, today)
            paid = social_security.benefits(pa, pb, int(ss[dead_id]["start_age"]), int(ss[alive_id]["start_age"]))
            ss_survivor = float(paid["survivor"][f"if_{dead_id}_dies"])
            ss_status, ss_reason = "assessed", None
        income = _income_rows(streams, dead_id, alive_id, ss_survivor)
        cover = sum(float(p.sum_insured or 0) for p in policies if p.person_id == dead.id and p.kind == "life" and p.status == "in_force"
                    and (p.expires_on is None or p.expires_on >= today) and protection.not_counted(p) is None)
        alive_age = _age(alive.date_of_birth, today)
        ov = {"survivor": {"dead_id": dead_id, "survivor_id": alive_id, "ss_survivor": ss_survivor}, "retirement_age": alive_age + years_to}
        after = await retirement.for_household(session, household.id, firm_id=firm_id, overrides=ov)
        with_cover = await retirement.for_household(session, household.id, firm_id=firm_id,
                                                    overrides={**ov, "survivor": {**ov["survivor"], "paid_in": cover}}) if cover else None
        accounts = (await session.execute(select(Account).join(Mandate, Mandate.id == Account.mandate_id).where(
            Mandate.person_id == dead.id, Account.status == "active").order_by(Account.name))).scalars().all()
        named = {}
        if accounts:
            for b in (await session.execute(select(AccountBeneficiary).where(AccountBeneficiary.account_id.in_([a.id for a in accounts])))).scalars().all():
                named.setdefault(b.account_id, []).append(b.beneficiary_name)
        will = (await session.execute(select(EstateDocument).where(EstateDocument.person_id == dead.id, EstateDocument.kind == "will")
                                      .order_by(EstateDocument.signed_on.desc()))).scalars().first()
        before_income = sum(r["before"] for r in income)
        after_income = sum(r["after"] for r in income if r["after"] is not None)
        scenarios.append({
            "dies": dead.full_name, "dies_id": dead_id, "survivor": alive.full_name, "survivor_id": alive_id, "survivor_age": alive_age,
            "income": income, "income_before": round(before_income, 2), "income_after": round(after_income, 2),
            "income_not_assessed": sum(1 for r in income if r["after"] is None),
            "social_security": {"status": ss_status, "survivor_benefit": round(ss_survivor, 2) if ss_survivor else None, "reason": ss_reason},
            "plan": {"before": base["success_probability"], "after": after["success_probability"] if after else None,
                     "after_with_cover": with_cover["success_probability"] if with_cover else None,
                     "income_target_after": after["income_target"] if after else None, "plan_to": after["end_age"] if after else None,
                     "spending": "held at the household's"},
            "life_cover_paid": round(cover, 2),
            "accounts": [{"account": a.name, "registration": a.registration_type, "beneficiaries": named.get(a.id, []),
                          "passes": "to the beneficiaries named" if named.get(a.id) else "through the estate: no beneficiary on file"} for a in accounts],
            "will": {"on_file": will is not None, "signed_on": will.signed_on.isoformat() if will else None},
        })
    weakest = min((s["plan"]["after"] for s in scenarios if s["plan"]["after"] is not None), default=None)
    return {**head, "status": "assessed", "scenarios": scenarios, "plan_before": base["success_probability"], "weakest_after": weakest,
            "assumptions_version": base.get("assumptions_version")}
