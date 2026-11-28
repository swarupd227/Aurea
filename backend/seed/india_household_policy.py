"""India demonstration: the Mehtas' household allocation policy (B-430), for `seed.india_demo` and
`seed.india_demo_backfill`. The owner decided on 28 November 2026 that the L200-3 case is added to the existing Mehta
story; this adds one policy beside what is there and changes none of it.

The L200-3 case: the household at 60 equity, 30 debt and 10 gold and international against financial assets, as three
goal portfolios and the liquidity base, with Anjali Mehta's accounts taking the debt-heavy sleeves. The demonstration's
own, invented and labelled: gold and international as 5 each (international counted as equity, so 65 in all), each
portfolio's targets, the band, and which account and holding each is read against. Nothing here moves money between the
couple or anywhere else.

Vivek Mehta's accounts and folios are read against the retirement portfolio, and the liquidity base against the liquid
fund that holds the emergency fund. Where the case meets what is already on file: each demat has an IPS carried from
onboarding, and Anjali Mehta's allows at most 35% debt. So their demat is split, most to the retirement portfolio and the
rest to a child's education portfolio, which stays within that IPS; their debt folios take the education portfolios
whole. The portfolios together hold less equity than the household target, and the read shows it.

It goes in through the record function a person's entry goes through, so a policy that would put an account over its
capacity ceiling or outside its IPS, or equity into money due within three years, is refused, reported as SKIPPED, and
nothing is written. Written once: with any policy on file for the household, nothing is added.
"""
from __future__ import annotations

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import consolidation, firm_time, household_policy
from app.models.enums import UserRole
from app.models.graph import Account, Goal, Household, Mandate, Person
from app.models.held_away import HeldAwayHolding
from app.models.tenant import Firm
from seed import india_mehta

log = structlog.get_logger(__name__)

BY = "seed: India Mehta allocation policy (demonstration)"
DOCUMENT = "Household allocation policy, signed by both (Demonstration record, invented for the demonstration firm)"
TARGETS = ["equity 60", "international_equity 5", "debt 30", "gold 5"]
BAND = 5
VIVEK_PREFERS = 75
RETIREMENT_TARGETS = ["equity 63", "international_equity 5", "debt 15", "gold 10", "reit_invit 7"]
DEBT_ONLY = ["debt 100"]
RETIREMENT_OF_ANJALI = 78          # percent of their demat; the rest is Dev Mehta's education
RETIREMENT, RHEA_GOAL, DEV_GOAL = "Retirement at 58", f"Education · {india_mehta.RHEA}", f"Education · {india_mehta.DEV}"
# The invented folios each portfolio is read against, by the folio the demonstration's statement names.
RHEA_FOLIOS = ("Folio MEH-102/27", "Folio MEH-403/45")
DEV_FOLIOS = ("Folio MEH-103/72",)
RETIREMENT_FOLIOS = ("Folio MEH-101/11", "Folio MEH-201/08", "Folio MEH-301/62", "Folio MEH-401/33", "Folio MEH-402/90",
                     "Folio MEH-501/04", "Folio MEH-202/54", "Folio MEH-302/19", "Folio MEH-502/81", "Folio MEH-203/15")
RETIREMENT_SAVINGS = ("epf", "nps")


async def add(s: AsyncSession, firm: Firm, report: list[str] | None = None) -> int:
    """1 where the policy was written, else 0. A refusal is appended to `report` and nothing is written."""
    if not (firm.settings or {}).get("demonstration") or not consolidation.applies(firm):
        return 0
    home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == india_mehta.HOME))).scalars().first()
    if home is None or await household_policy.standing(s, home.id, firm_id=firm.id) is not None:
        return 0

    def skip(why) -> int:
        if report is not None:
            report.append(f"The Mehtas' allocation policy: skipped, {why}")
        log.warning("india_household_policy_skipped", why=str(why)[:500])
        return 0

    accounts = {a.name: a for a in (await s.execute(select(Account).join(Mandate, Mandate.id == Account.mandate_id)
                .join(Person, Person.id == Mandate.person_id).where(Account.firm_id == firm.id, Person.household_id == home.id))).scalars().all()}
    his, theirs, joint = (f"{india_mehta.VIVEK} demat", f"{india_mehta.ANJALI} demat", india_mehta.JOINT)
    lacking = [n for n in (his, theirs, joint) if n not in accounts]
    goals = set((await s.execute(select(Goal.name).where(Goal.firm_id == firm.id, Goal.household_id == home.id))).scalars().all())
    lacking += [n for n in (RETIREMENT, RHEA_GOAL, DEV_GOAL) if n not in goals]
    vivek = (await s.execute(select(Person.id).where(Person.household_id == home.id, Person.full_name == india_mehta.VIVEK))).first()
    if lacking or vivek is None:
        return skip(f"the household lacks {', '.join(lacking) or india_mehta.VIVEK}")

    lines = (await s.execute(select(HeldAwayHolding).where(
        HeldAwayHolding.firm_id == firm.id, HeldAwayHolding.household_id == home.id, HeldAwayHolding.status == "current")
        .order_by(HeldAwayHolding.institution, HeldAwayHolding.account_label, HeldAwayHolding.instrument_name))).scalars().all()

    def keys(chosen) -> list[str]:
        return list(dict.fromkeys(f"line:{consolidation.holding_key(line)}" for line in lines if chosen(line)))

    def folios(labels) -> list[str]:
        return keys(lambda line: line.account_label in labels)

    account = lambda name, share=None: f"account:{accounts[name].id}" + (f" {share}" if share else "")  # noqa: E731
    portfolios = [
        {"goal": RETIREMENT, "targets": RETIREMENT_TARGETS,
         "assigned": [account(his), account(joint), account(theirs, RETIREMENT_OF_ANJALI), *folios(RETIREMENT_FOLIOS),
                      *keys(lambda line: (line.attributes or {}).get("savings_kind") in RETIREMENT_SAVINGS)]},
        {"goal": RHEA_GOAL, "targets": DEBT_ONLY, "assigned": folios(RHEA_FOLIOS)},
        {"goal": DEV_GOAL, "targets": DEBT_ONLY, "assigned": [account(theirs, 100 - RETIREMENT_OF_ANJALI), *folios(DEV_FOLIOS)]},
        {"liquidity_base": True, "targets": DEBT_ONLY, "assigned": folios((india_mehta.LIQUID[1],))},
    ]
    try:
        async with s.begin_nested():
            await household_policy.record(
                s, firm, UserRole.ADVISER, by=BY, household_id=home.id, accepted_on=firm_time.today(firm), document=DOCUMENT,
                targets=TARGETS, drift_band=BAND, portfolios=portfolios, preferred_equity=[f"{india_mehta.VIVEK} {VIVEK_PREFERS}"])
    except household_policy.PolicyError as exc:
        return skip(exc)
    return 1
