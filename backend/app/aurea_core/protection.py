"""Protection planning: what happens to a household if an earner dies or cannot work.

For each earner this works out two gaps, in today's money, by the income-replacement method:

  death       what the survivors would need - a share of the household's income, less what the
              survivors still earn, to the earner's retirement, plus goals other than retirement
              that fall due before then - against life cover and the household's assets.
  disability  a share of the earner's own income to their retirement, against income protection
              paid to that age, total and permanent disablement cover and the household's assets.

It only works from what is on file. Income is never estimated: the planners' fallback of 5% of the
portfolio is a guess about a retirement goal, and a protection figure built on it would look exact.
With no income or date of birth the person is "not assessed", and saying so is the result.

Assets are the managed book, what is held away, cash, and pensions and savings accounts, all at full
value, so a wealthy household reads as self-insured. That is the honest reading of the sum, but it spends
the retirement pot on the claim: the need, the cover and the assets are all reported so an adviser can
see which of them closed the gap. A home or a business is not among them, because neither can pay a claim.

Debts on file add to what survivors would need, the earner's own and the household's joint ones. They do
not add to the disability need, because the income benefit is what keeps paying them. With no debts on file
the need is what it is and the result says none are on file, which does not mean there are none.

Employer group cover ends with the job, so it is not counted as permanent cover: the gap is the gap without it, the
cover is shown apart, and what the gap would be with it stands beside it (B-393).

The retirement age and the discount rate come from the firm's assumption set (`planning.assumption_set`): the firm's
own figure, else a firm's older protection setting, else the market's suggestion or the platform's default (for the
discount rate, the cash return in the same set), and each says which. A goal's target is read on its own price basis:
one recorded in today's money grows with its index to its date before it is discounted (`goal_tradeoff.grown_target`).

Long-term care is a third question, asked of anyone over the firm's care age, retired or not: a year's care
for so many years, against care cover and the same assets. The cost is the firm's figure, set by a person
from a source, because it depends on the place and the kind of care and nothing on file says what it is. With
none set, care is "not assessed". What the state pays towards care is not modelled, and the result says so.

How the household means to pay for care is a decision, recorded by its adviser or paraplanner with a reason (B-186):
self-funding with an amount earmarked, care insurance, a hybrid, Medicaid planning (a US household's), or undecided.
Decisions are added and never edited; the latest stands. None on file reads "no decision on file", never self-fund,
and a decision moves no figure: the need, the cover and the gap are what they were.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.aurea_core import balance_sheet, firm_time, planning
from app.aurea_core.balance_sheet import income_of, retirement_accounts_of  # noqa: F401  - read from here elsewhere
from app.aurea_core.goal_tradeoff import grown_target, human_capital_pv
from app.aurea_core.graph import household_brain, list_households
from app.core.db import utcnow
from app.models.graph import Household, Person
from app.models.protection import CARE_FUNDING_CHOICES, COVER_BASES, POLICY_KINDS, CareFundingDecision, ProtectionPolicy
from app.models.tenant import Firm
from app.provenance import ledger

DEFAULTS = {
    "death_replacement": 0.70,       # of household income, what the survivors need to live on
    "disability_replacement": 0.75,  # of the earner's income, the usual ceiling on an income benefit
    "retirement_age": 65,            # when no retirement goal states one
    "discount_rate": 0.04,           # the risk-free rate the human-capital figure already uses
    "care_from_age": 55,             # younger than this, care is not yet the question
}
# Goals a death does not make more urgent: the earner's own retirement is covered by replacing the
# income, and a legacy is what is left, not a need.
_NOT_A_NEED = ("retirement", "legacy")
# Paid yearly, so they carry an annual benefit and no sum insured.
_YEARLY_KINDS = ("income_protection", "long_term_care")
SCENARIOS = ("death", "disability", "care")
CARE_YEARS_MAX = 40


class ProtectionError(Exception):
    """The record was refused. Carries a reason fit to show the user."""


# The two figures the assumption set holds; the rest are protection's own and stay in settings["protection"].
FROM_THE_SET = ("retirement_age", "discount_rate")


def assumptions(firm: Firm | None) -> dict:
    """What the gaps are worked on. `sources` says whose the retirement age and the discount rate are: "firm" (the
    assumption set), "protection_setting" (a firm's older setting, used only where the set has no figure of the
    firm's), "market", "platform", or "cash_return" (the cash return in the set)."""
    cfg = ((firm.settings or {}).get("protection") or {}) if firm else {}
    aset = planning.assumption_set(firm.settings if firm else None, firm.jurisdiction if firm else None)
    out = {k: type(v)(cfg.get(k, v)) for k, v in DEFAULTS.items()}
    sources = {}
    for key in FROM_THE_SET:
        whose, value = aset["sources"][key], aset[key]
        if whose != "firm" and cfg.get(key) not in (None, ""):
            whose, value = "protection_setting", cfg[key]
        out[key], sources[key] = type(DEFAULTS[key])(value), whose
    return {**out, "sources": sources}


def care_basis(firm: Firm | None) -> dict | None:
    """The firm's stated cost of care, with who set it and from what, or None if nobody has."""
    care = (((firm.settings or {}).get("protection") or {}).get("care")) if firm else None
    return care if care and care.get("annual_cost") else None


def not_modelled(basis: dict | None) -> list[str]:
    return [*([] if basis else ["long_term_care"]), "state_care_funding", "funeral_and_final_costs"]


def age_on(dob: date | None, today: date) -> int | None:
    if dob is None:
        return None
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def _status(gap: float) -> str:
    return "gap" if gap > 0.005 else "no_gap"


def assess(
    *, age: int | None, income: float | None, other_income: float, has_dependants: bool, retirement_age: int,
    goals_due: float, assets: float, life: float = 0.0, tpd: float = 0.0, income_benefits: list[tuple[float, int | None]] = (),
    rules: dict | None = None, retirement_stated: bool = True, debts: float = 0.0,
    group_life: float = 0.0, group_tpd: float = 0.0, group_income_benefits: list[tuple[float, int | None]] = (),
) -> dict:
    """The two gaps for one earner. Pure. `income_benefits` is [(annual benefit, paid to age)].
    `retirement_stated` says the retirement age came from the client's own goal, not the default.
    `debts` are what survivors would have to repay; with nobody left behind they are not a need.
    The `group_` figures are an employer's cover: shown apart, never in `cover` or `gap`."""
    rules = {**DEFAULTS, **(rules or {})}
    missing = [name for name, v in (("income", income), ("date_of_birth", age)) if v is None]
    if missing:
        blank = {"status": "not_assessed", "missing": missing}
        return {"years": None, "death": blank, "disability": blank}
    years = max(0, retirement_age - age)
    if years == 0:
        # Past the default age with an income is someone who has not retired, not someone with
        # nothing to protect. How long the earnings run is unknown, so it is not assessed.
        if income > 0 and not retirement_stated:
            blank = {"status": "not_assessed", "missing": ["retirement_date"]}
            return {"years": None, "death": blank, "disability": blank}
        done = {"status": "past_retirement"}
        return {"years": 0, "death": done, "disability": done}

    pv = lambda annual, to_age=retirement_age: human_capital_pv(
        age, min(to_age, retirement_age), annual, discount_rate=rules["discount_rate"])

    survivors_need = (max(0.0, rules["death_replacement"] * (income + other_income) - other_income)
                      if has_dependants else 0.0)
    income_need = pv(survivors_need)
    owed = debts if has_dependants else 0.0
    need = income_need + goals_due + owed
    death_gap = max(0.0, need - life - assets)

    own_need = pv(rules["disability_replacement"] * income)
    benefits = sum(pv(b, to if to is not None else retirement_age) for b, to in income_benefits)
    disability_gap = max(0.0, own_need - benefits - tpd - assets)
    employer = sum(pv(b, to if to is not None else retirement_age) for b, to in group_income_benefits) + group_tpd

    return {
        "years": years,
        "death": {
            "status": _status(death_gap), "need": round(need, 2), "income_need": round(income_need, 2),
            "goals_need": round(goals_due, 2), "debts": round(owed, 2), "annual_need": round(survivors_need, 2),
            "cover": round(life, 2),
            "assets": round(assets, 2), "gap": round(death_gap, 2),
            "gap_before_assets": round(max(0.0, need - life), 2),
            "group_cover": round(group_life, 2), "gap_with_group_cover": round(max(0.0, need - life - group_life - assets), 2),
        },
        "disability": {
            "status": _status(disability_gap), "need": round(own_need, 2),
            "annual_need": round(rules["disability_replacement"] * income, 2),
            "cover": round(benefits + tpd, 2), "income_benefit_value": round(benefits, 2), "lump_sum": round(tpd, 2),
            "assets": round(assets, 2), "gap": round(disability_gap, 2),
            "gap_before_assets": round(max(0.0, own_need - benefits - tpd), 2),
            "group_cover": round(employer, 2),
            "gap_with_group_cover": round(max(0.0, own_need - benefits - tpd - employer - assets), 2),
        },
    }


def assess_care(*, age: int | None, basis: dict | None, assets: float, benefits: list[tuple[float, int | None]] = (),
                from_age: int = DEFAULTS["care_from_age"]) -> dict:
    """One person's care, in today's money. Pure. `benefits` is [(annual benefit, years paid)], None
    meaning for as long as care lasts. Each person is read alone against the same assets, so two
    people's gaps are not a household's: the assets can only be spent once."""
    if age is None:
        return {"status": "not_assessed", "missing": ["date_of_birth"]}
    if age < from_age:
        return {"status": "not_yet"}
    if basis is None:
        return {"status": "not_assessed", "missing": ["care_cost"]}
    annual, years = float(basis["annual_cost"]), int(basis["years"])
    need = annual * years
    cover = sum(b * min(years, y if y is not None else years) for b, y in benefits)
    gap = max(0.0, need - cover - assets)
    return {"status": _status(gap), "need": round(need, 2), "annual_need": round(annual, 2), "years": years,
            "cover": round(cover, 2), "assets": round(assets, 2), "gap": round(gap, 2),
            "gap_before_assets": round(max(0.0, need - cover), 2)}


def _retirement_for(age: int | None, goals: list[dict], *, today: date, default: int) -> tuple[int, str]:
    """(retirement age, where it came from): the age the retirement goal states, else the age this
    person reaches on the goal's date, else the firm's default."""
    for g in goals:
        if g.get("kind") != "retirement":
            continue
        stated = (g.get("assumptions") or {}).get("retirement_age")
        if stated:
            return int(stated), "goal_age"
        if age is not None and g.get("target_date"):
            years = (date.fromisoformat(g["target_date"]) - today).days / 365.25
            if years > 0:
                return age + max(1, round(years)), "goal_date"
    return default, "assumed"


def _goals_due(goals: list[dict], *, today: date, years: int, rate: float, planning_set: dict | None = None) -> float:
    """Goals other than retirement that fall due before the earner would have retired, in today's money: each target in
    the money of its date (one recorded in today's money, or an education goal with a yearly cost, grows with its
    index), then discounted back."""
    total = 0.0
    for g in goals:
        if g.get("kind") in _NOT_A_NEED or not g.get("target_date"):
            continue
        due = (date.fromisoformat(g["target_date"]) - today).days / 365.25
        if 0 < due <= years:
            target = grown_target(g, float(g.get("target_amount") or 0), due, today, planning_set)["target"]
            total += target / ((1 + rate) ** due)
    return total


# A nominee on a life policy who is the insured's parent, spouse or child is beneficially entitled to the money
# (Insurance Act 1938, s.39(7)); any other nominee receives it for the legal heirs. Indian law: shown only there.
BENEFICIAL_NOMINEES = {"spouse", "wife", "husband", "child", "son", "daughter", "parent", "mother", "father"}


def payee_of(p: ProtectionPolicy, market: str | None) -> dict:
    """Who is paid, as the policy says, and what that means where the law is known. Nothing is inferred."""
    if p.mwp:
        return {"to": "Married Women's Property Act trust", "means": "outside the estate, for the spouse and children"}
    if not p.nominee:
        return {"to": None, "means": "no nominee on file"}
    rel = (p.nominee_relationship or "").strip().lower()
    means = None
    if market == "IN" and p.kind == "life":
        means = ("beneficially entitled (Insurance Act s.39(7))" if rel in BENEFICIAL_NOMINEES
                 else "receives it for the legal heirs: nomination is not inheritance")
    return {"to": p.nominee, "relationship": p.nominee_relationship, "means": means}


def not_counted_for(kind: str, cover_basis: str | None) -> str | None:
    """Why cover in force does not count against a gap. The gaps are for death and disability of any cause, and
    for income: accident-only cover pays on some of those events and not others, and no critical-illness need is
    modelled, so they are listed and never added."""
    if kind == "critical_illness":
        return "critical illness: no need is modelled for it"
    if kind == "waiver_of_premium":
        return "waiver of premium: it keeps a policy paid and pays no claim of its own, and no need is modelled for it"
    if kind in ("umbrella", "property"):
        return f"{kind} cover protects what a household owns, not an earner's life or income, so it is listed and not counted against a gap"
    if kind == "personal_accident" or (cover_basis or "any_cause") == "accident_only":
        return "accident only, so it is not counted against a gap for any cause"
    return None


GROUP_NOT_COUNTED = "employer group cover: it ends with the job, so it is shown apart and not counted as permanent cover"


def not_counted(p: ProtectionPolicy) -> str | None:
    return not_counted_for(p.kind, p.cover_basis) or (GROUP_NOT_COUNTED if p.group_cover else None)


def _policy_row(p: ProtectionPolicy, names: dict, today: date, market: str | None = None) -> dict:
    lapsed = p.expires_on is not None and p.expires_on < today
    return {
        "id": str(p.id), "person_id": str(p.person_id), "person": names.get(p.person_id), "kind": p.kind,
        "provider": p.provider, "policy_number": p.policy_number,
        "sum_insured": float(p.sum_insured) if p.sum_insured is not None else None,
        "annual_benefit": float(p.annual_benefit) if p.annual_benefit is not None else None,
        "benefit_to_age": p.benefit_to_age, "benefit_years": p.benefit_years, "currency": p.currency,
        "annual_premium": float(p.annual_premium) if p.annual_premium is not None else None,
        "expires_on": p.expires_on.isoformat() if p.expires_on else None,
        "status": "expired" if p.status == "in_force" and lapsed else str(p.status),
        "counted": p.status == "in_force" and not lapsed and not_counted(p) is None,
        "not_counted": not_counted(p), "source_document": p.source_document,
        "recorded_by": p.recorded_by, "cover_basis": p.cover_basis or "any_cause",
        "rider_of": str(p.rider_of) if p.rider_of else None, "group_cover": bool(p.group_cover),
        "payee": payee_of(p, market), "terms_stated": p.terms_stated,
        # The day it is dated (B-182); a row from before that was kept reads the day it was created.
        "as_of": d.isoformat() if (d := p.as_of or (p.created_at.date() if p.created_at else None)) else None,
    }


async def for_household(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID,
                        today: date | None = None) -> dict | None:
    """Every earner's gaps for one household, or None if it is not in this firm."""
    today = today or await firm_time.today_of(session, firm_id)
    brain = await household_brain(session, household_id, firm_id=firm_id)
    if brain is None:
        return None
    firm = await session.get(Firm, firm_id)
    rules, care = assumptions(firm), care_basis(firm)
    persons = (await session.execute(select(Person).where(Person.household_id == household_id, Person.deceased_on.is_(None)))).scalars().all()
    policies = (await session.execute(
        select(ProtectionPolicy).where(ProtectionPolicy.household_id == household_id, ProtectionPolicy.firm_id == firm_id)
    )).scalars().all()
    names = {p.id: p.full_name for p in persons}
    from app.aurea_core import markets

    market = markets.of_household(firm, (brain.get("household") or {}).get("values"))
    rows = [_policy_row(p, names, today, market.code if market else None) for p in policies]
    # An insurer's claim-settlement ratio, only where a person recorded one for that insurer (B-538).
    from app.aurea_core import insurance_facts

    ratios = await insurance_facts.latest_ratios(session, firm_id)
    for r in rows:
        r["insurer_ratio"] = insurance_facts.ratio_for(ratios, r["provider"], "life")
    # A rider is listed under the base policy it is attached to, as a figure and a kind, never as a policy of its own to count twice.
    by_id = {r["id"]: r for r in rows}
    for r in rows:
        r["riders"] = []
    for r in rows:
        if r["rider_of"] in by_id:
            by_id[r["rider_of"]]["riders"].append({"id": r["id"], "kind": r["kind"], "sum_insured": r["sum_insured"], "annual_benefit": r["annual_benefit"],
                                                   "status": r["status"], "counted": r["counted"], "terms_stated": r["terms_stated"]})
    in_force = [p for p, r in zip(policies, rows) if r["counted"]]
    # An employer's cover that would count if it were the person's own: shown apart (B-393).
    employer = [p for p, r in zip(policies, rows)
                if p.group_cover and r["status"] == "in_force" and not not_counted_for(p.kind, p.cover_basis)]

    managed = float(brain["totals"]["total_value"])
    usable, _ = balance_sheet.in_currency(await balance_sheet.current_items(session, household_id, firm_id=firm_id), firm, brain["currency"])
    lines, _ = await balance_sheet.held_away_lines(session, household_id, firm=firm, currency=brain["currency"])
    outside = balance_sheet.assets_on_file(persons, usable, lines)
    assets = managed + balance_sheet.liquid_of(outside)
    has_people = len(persons) > 1

    people = []
    for p in persons:
        income = income_of(p)
        if p.is_next_gen and income is None:
            continue   # a child on the household's record is someone protected, not an earner to assess
        others = [o for o in persons if o.id != p.id]
        other_income = sum(income_of(o) or 0.0 for o in others)
        age = age_on(p.date_of_birth, today)
        mine = [x for x in in_force if x.person_id == p.id]
        theirs = [x for x in employer if x.person_id == p.id]
        retirement_age, basis = _retirement_for(age, brain["goals"], today=today, default=rules["retirement_age"])
        years = max(0, retirement_age - age) if age is not None else 0
        result = assess(
            age=age, income=income, other_income=other_income, has_dependants=has_people,
            retirement_age=retirement_age, retirement_stated=basis != "assumed", assets=assets, rules=rules,
            goals_due=_goals_due(brain["goals"], today=today, years=years, rate=rules["discount_rate"],
                                 planning_set=brain.get("planning")),
            debts=balance_sheet.debts_of(usable, p.id),
            life=sum(float(x.sum_insured or 0) for x in mine if x.kind == "life"),
            tpd=sum(float(x.sum_insured or 0) for x in mine if x.kind == "tpd"),
            income_benefits=[(float(x.annual_benefit or 0), x.benefit_to_age) for x in mine if x.kind == "income_protection"],
            group_life=sum(float(x.sum_insured or 0) for x in theirs if x.kind == "life"),
            group_tpd=sum(float(x.sum_insured or 0) for x in theirs if x.kind == "tpd"),
            group_income_benefits=[(float(x.annual_benefit or 0), x.benefit_to_age) for x in theirs
                                   if x.kind == "income_protection"],
        )
        people.append({
            "person_id": str(p.id), "name": p.full_name, "age": age, "income": income,
            "retirement_age": retirement_age, "retirement_basis": basis, "years_to_retirement": result["years"],
            # A survivor whose income is unknown is counted as earning nothing, which overstates the need.
            "other_income_missing": any(income_of(o) is None and not o.is_next_gen for o in others),
            "death": result["death"], "disability": result["disability"],
            "care": assess_care(age=age, basis=care, assets=assets, from_age=rules["care_from_age"],
                                benefits=[(float(x.annual_benefit or 0), x.benefit_years) for x in mine
                                          if x.kind == "long_term_care"]),
        })

    funding = await care_funding_of(session, household_id, firm_id=firm_id)
    statuses = [s for r in people for s in (r["death"]["status"], r["disability"]["status"], r["care"]["status"])]
    gaps = [r[k]["gap"] for r in people for k in SCENARIOS if r[k].get("gap")]
    return {
        "household_id": str(household_id), "household": brain["household"]["name"],
        "currency": brain["currency"], "currency_source": brain["currency_source"], "people": people, "policies": rows,
        "assets": {"managed": round(managed, 2), "held_away": round(outside["held_away"], 2),
                   "retirement_accounts": round(outside["retirement_accounts"], 2), "cash": round(outside["cash"], 2),
                   "total": round(assets, 2)},
        # No debt on file is not no debt, so the count travels with the figures.
        "debts_on_file": sum(1 for i in usable if i.side == "liability"),
        "assumptions": rules, "assumptions_version": planning.version_of(brain), "care_basis": care,
        "not_modelled": not_modelled(care), "care_funding": funding,
        "summary": {"people": len(people), "gaps": statuses.count("gap"), "largest_gap": max(gaps, default=0.0),
                    "not_assessed": sum(1 for r in people if r["death"]["status"] == "not_assessed"),
                    "assessed": sum(1 for r in people if r["death"]["status"] in ("gap", "no_gap")),
                    "policies_counted": len(in_force), "employer_policies": len(employer)},
    }


async def for_firm(session: AsyncSession, firm_id: uuid.UUID, *, today: date | None = None) -> dict:
    """Every household, those with a gap first, then the ones nobody can assess yet."""
    firm = await session.get(Firm, firm_id)
    today = today or firm_time.today(firm)
    rows = []
    for h in await list_households(session, firm_id):
        view = await for_household(session, uuid.UUID(h["id"]), firm_id=firm_id, today=today)
        if view:
            rows.append(view)
    rows.sort(key=lambda r: (-r["summary"]["largest_gap"], -r["summary"]["not_assessed"], r["household"]))
    # Clear means someone was measured and came up covered. A household nobody could be measured in
    # is not clear: it has no one to assess, however it got there.
    gap = [r for r in rows if r["summary"]["gaps"]]
    unknown = [r for r in rows if not r["summary"]["gaps"] and r["summary"]["not_assessed"]]
    clear = [r for r in rows if not r["summary"]["gaps"] and not r["summary"]["not_assessed"] and r["summary"]["assessed"]]
    care = care_basis(firm)
    return {
        "households": rows, "assumptions": assumptions(firm), "care_basis": care, "not_modelled": not_modelled(care),
        "currency": firm.base_currency if firm else None,
        "summary": {
            "households": len(rows),
            "with_gap": len(gap), "not_assessed": len(unknown), "clear": len(clear),
            "no_people": len(rows) - len(gap) - len(unknown) - len(clear),
            "people_not_assessed": sum(r["summary"]["not_assessed"] for r in rows),
        },
    }


def gaps_of(view: dict) -> list[dict]:
    """Each measured gap in a household's result, largest first."""
    found = [{"person_id": p["person_id"], "person": p["name"], "scenario": scenario, "gap": p[scenario]["gap"],
              "need": p[scenario]["need"], "cover": p[scenario]["cover"], "assets": p[scenario]["assets"],
              "group_cover": p[scenario].get("group_cover", 0.0),
              "gap_with_group_cover": p[scenario].get("gap_with_group_cover", p[scenario]["gap"]),
              "partner_income_unknown": scenario == "death" and p["other_income_missing"],
              "retirement_assumed": scenario != "care" and p["retirement_basis"] == "assumed"}
             for p in view["people"] for scenario in SCENARIOS if p[scenario]["status"] == "gap"]
    return sorted(found, key=lambda g: -g["gap"])


def _money(value, label: str) -> float | None:
    if value in (None, ""):
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise ProtectionError(f"{label} must be a number.")
    if amount < 0:
        raise ProtectionError(f"{label} cannot be negative.")
    return amount


def _years(value, label: str) -> int:
    try:
        years = int(value)
    except (TypeError, ValueError):
        raise ProtectionError(f"{label} must be a whole number of years.")
    if not 1 <= years <= CARE_YEARS_MAX:
        raise ProtectionError(f"{label} must be between 1 and {CARE_YEARS_MAX} years.")
    return years


def _source(document: str | None) -> str:
    if len((document or "").strip()) < 3:
        raise ProtectionError("Say which document this comes from - its name, date and provider. "
                              "A figure with no source cannot be taken to a client.")
    return document.strip()[:255]


async def _person(session: AsyncSession, firm_id: uuid.UUID, person_id: uuid.UUID) -> Person:
    person = await session.get(Person, person_id)
    if person is None or person.firm_id != firm_id:
        raise ProtectionError("That person is not in this firm.")
    return person


async def prepare_policy(
    session: AsyncSession, firm_id: uuid.UUID, *, person_id: uuid.UUID, kind: str, provider: str,
    source_document: str, sum_insured=None, annual_benefit=None, benefit_to_age=None, benefit_years=None,
    annual_premium=None, expires_on: date | None = None, today: date | None = None,
    cover_basis: str | None = None, rider_of: uuid.UUID | None = None, group_cover: bool = False,
    nominee: str | None = None, nominee_relationship: str | None = None, mwp: bool = False, terms_stated: str | None = None,
) -> dict:
    """Everything recording a policy would refuse, refused without writing, so a Confirm card that
    would only fail is not shown. Returns what would be written."""
    today = today or await firm_time.today_of(session, firm_id)
    person = await _person(session, firm_id, person_id)
    if person.household_id is None:
        raise ProtectionError("That person is not in a household, so the cover has nowhere to count.")
    if kind not in POLICY_KINDS:
        raise ProtectionError(f"Unknown policy kind '{kind}'. Choose one of: {', '.join(POLICY_KINDS)}.")
    if len((provider or "").strip()) < 2:
        raise ProtectionError("Name the provider.")
    source = _source(source_document)
    lump, benefit = _money(sum_insured, "The sum insured"), _money(annual_benefit, "The annual benefit")
    premium = _money(annual_premium, "The annual premium")
    if kind in _YEARLY_KINDS:
        if not benefit:
            raise ProtectionError("Income protection needs its annual benefit." if kind == "income_protection"
                                  else "Long-term care cover needs its annual benefit.")
        lump = None
    elif kind == "waiver_of_premium":
        if not rider_of:
            raise ProtectionError("A waiver of premium is a rider: give the policy whose premiums it waives.")
        if lump or benefit:
            raise ProtectionError("A waiver of premium has no sum insured or benefit of its own: record what it waives in the terms.")
        lump, benefit, benefit_to_age = None, None, None
    else:
        if not lump:
            raise ProtectionError("This cover needs its sum insured.")
        benefit, benefit_to_age = None, None
    if kind != "income_protection":
        benefit_to_age = None
    paid_for = _years(benefit_years, "The benefit period") if kind == "long_term_care" and benefit_years not in (None, "") else None
    if expires_on is not None and expires_on < today:
        raise ProtectionError(f"This policy expired on {expires_on.isoformat()}, so it is not cover.")
    basis = "accident_only" if kind == "personal_accident" else (cover_basis or "any_cause").strip().lower()
    if basis not in COVER_BASES:
        raise ProtectionError("Say whether it pays on any cause or on an accident only.")
    parent = None
    if rider_of:
        parent = await session.get(ProtectionPolicy, rider_of)
        if parent is None or parent.firm_id != firm_id or parent.person_id != person.id or parent.status != "in_force":
            raise ProtectionError("A rider attaches to a policy in force on the same person's life.")
        if kind == "life" or parent.rider_of:
            raise ProtectionError("A rider is a benefit added to a base policy, not a policy of its own.")
    if mwp and kind != "life":
        raise ProtectionError("Only a policy on the insured's own life is written under the Married Women's Property Act.")
    named = (nominee or "").strip()[:200] or None
    return {"person": person, "kind": kind, "provider": provider.strip()[:120], "source": source, "sum_insured": lump,
            "annual_benefit": benefit, "benefit_to_age": int(benefit_to_age) if benefit_to_age else None,
            "benefit_years": paid_for, "annual_premium": premium, "expires_on": expires_on,
            "cover_basis": basis, "rider_of": parent, "group_cover": bool(group_cover), "nominee": named,
            "nominee_relationship": (nominee_relationship or "").strip()[:40] or None if named else None, "mwp": bool(mwp),
            "terms_stated": (terms_stated or "").strip()[:500] or None}


async def record_policy(
    session: AsyncSession, firm_id: uuid.UUID, *, person_id: uuid.UUID, kind: str, provider: str,
    source_document: str, recorded_by: str, sum_insured=None, annual_benefit=None, benefit_to_age=None,
    benefit_years=None, annual_premium=None, policy_number: str | None = None, expires_on: date | None = None,
    currency: str | None = None, today: date | None = None, **india,
) -> dict:
    ready = await prepare_policy(session, firm_id, person_id=person_id, kind=kind, provider=provider,
                                 source_document=source_document, sum_insured=sum_insured, annual_benefit=annual_benefit,
                                 benefit_to_age=benefit_to_age, benefit_years=benefit_years, annual_premium=annual_premium,
                                 expires_on=expires_on, today=today, **india)
    person = ready["person"]
    firm = await session.get(Firm, firm_id)
    row = ProtectionPolicy(
        firm_id=firm_id, household_id=person.household_id, person_id=person.id, kind=kind,
        provider=ready["provider"], policy_number=(policy_number or "").strip()[:64] or None,
        sum_insured=ready["sum_insured"], annual_benefit=ready["annual_benefit"], benefit_to_age=ready["benefit_to_age"],
        benefit_years=ready["benefit_years"],
        annual_premium=ready["annual_premium"], currency=(currency or firm.base_currency or "INR").upper()[:3],
        expires_on=expires_on, status="in_force", source_document=ready["source"], recorded_by=recorded_by,
        as_of=today or firm_time.today(firm),
        cover_basis=ready["cover_basis"], rider_of=ready["rider_of"].id if ready["rider_of"] else None,
        group_cover=ready["group_cover"], nominee=ready["nominee"], nominee_relationship=ready["nominee_relationship"],
        mwp=ready["mwp"], terms_stated=ready["terms_stated"],
    )
    session.add(row)
    await session.flush()
    return {"policy_id": str(row.id), "person": person.full_name, "household_id": str(person.household_id),
            "kind": kind, "provider": row.provider, "sum_insured": ready["sum_insured"],
            "annual_benefit": ready["annual_benefit"]}


async def prepare_end(session: AsyncSession, firm_id: uuid.UUID, policy_id: uuid.UUID, *, reason: str) -> dict:
    """What ending would refuse, refused without writing, and the policy it would end."""
    if len((reason or "").strip()) < 3:
        raise ProtectionError("Say why this cover ended - lapsed, cancelled, claimed, replaced.")
    row = await session.get(ProtectionPolicy, policy_id)
    if row is None or row.firm_id != firm_id:
        raise ProtectionError("That policy was not found.")
    if row.status != "in_force":
        raise ProtectionError("This policy has already ended.")
    return {"policy": row, "person": await session.get(Person, row.person_id), "reason": reason.strip()[:255]}


async def end_policy(session: AsyncSession, firm_id: uuid.UUID, policy_id: uuid.UUID, *, reason: str, by: str,
                     today: date | None = None) -> dict:
    """Mark a policy as no longer in force. Kept, with why, rather than deleted. The row is locked and
    its status re-read, so two people ending it cannot both record a reason."""
    if len((reason or "").strip()) < 3:
        raise ProtectionError("Say why this cover ended - lapsed, cancelled, claimed, replaced.")
    row = (await session.execute(
        select(ProtectionPolicy).where(ProtectionPolicy.id == policy_id, ProtectionPolicy.firm_id == firm_id)
        .with_for_update().execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if row is None:
        raise ProtectionError("That policy was not found.")
    if row.status != "in_force":
        raise ProtectionError("This policy has already ended.")
    row.status, row.ended_on, row.ended_by, row.ended_reason = "ended", today or await firm_time.today_of(session, firm_id), by, reason.strip()[:255]
    await session.flush()
    return {"policy_id": str(row.id), "status": "ended", "provider": row.provider, "kind": row.kind}


async def prepare_care(session: AsyncSession, firm_id: uuid.UUID, *, annual_cost, years, source_document: str) -> dict:
    """What setting the firm's care cost would refuse, refused without writing, and what it replaces."""
    amount = _money(annual_cost, "The yearly cost of care")
    if not amount:
        raise ProtectionError("Give the yearly cost of care.")
    return {"annual_cost": amount, "years": _years(years, "The length of care"), "source": _source(source_document),
            "previous": care_basis(await session.get(Firm, firm_id))}


async def set_care(session: AsyncSession, firm_id: uuid.UUID, *, annual_cost, years, source_document: str, set_by: str) -> dict:
    """State the firm's cost of care. It moves every client's care figure at once, so it names its
    source, and what it replaced goes on the ledger with who changed it."""
    ready = await prepare_care(session, firm_id, annual_cost=annual_cost, years=years, source_document=source_document)
    firm = await session.get(Firm, firm_id)
    basis = {"annual_cost": ready["annual_cost"], "years": ready["years"], "source": ready["source"],
             "set_by": set_by, "set_at": utcnow().isoformat()}
    settings = dict(firm.settings or {})
    settings["protection"] = {**(settings.get("protection") or {}), "care": basis}
    firm.settings = settings
    flag_modified(firm, "settings")
    await ledger.append_entry(session, firm_id=firm_id, event_type="protection_care_basis", actor=set_by,
                              content={"care": basis, "replaced": ready["previous"]})
    await session.flush()
    return {**basis, "previous": ready["previous"]}


async def prepare_income(session: AsyncSession, firm_id: uuid.UUID, *, person_id: uuid.UUID, annual_income,
                         source_document: str) -> dict:
    """What recording an income would refuse, refused without writing, and what it would replace."""
    person = await _person(session, firm_id, person_id)
    amount = _money(annual_income, "The annual income")
    if amount is None:
        raise ProtectionError("Give the annual income.")
    return {"person": person, "amount": amount, "source": _source(source_document), "previous": income_of(person)}


async def record_income(session: AsyncSession, firm_id: uuid.UUID, *, person_id: uuid.UUID, annual_income,
                        source_document: str, recorded_by: str) -> dict:
    """Record a person's income where the tax modules already read it, with where it came from."""
    ready = await prepare_income(session, firm_id, person_id=person_id, annual_income=annual_income,
                                 source_document=source_document)
    person, amount, source = ready["person"], ready["amount"], ready["source"]
    profile = dict(person.profile or {})
    tax = dict(profile.get("tax") or {})
    previous = tax.get("annual_income")
    tax["annual_income"] = amount
    tax["income_source"] = {"document": source, "recorded_by": recorded_by, "recorded_at": utcnow().isoformat()}
    # The day the figure is dated, on the firm's calendar, beside each tax field that carries one (B-182).
    tax["as_of"] = {**(tax.get("as_of") or {}), "annual_income": (await firm_time.today_of(session, firm_id)).isoformat()}
    profile["tax"] = tax
    person.profile = profile
    flag_modified(person, "profile")
    await session.flush()
    return {"person_id": str(person.id), "person": person.full_name, "annual_income": amount, "previous": previous}


# ── How care will be paid (B-186) ─────────────────────────────────────────────
# Only those who advise a household record how it means to pay for care: the reason is theirs.
CARE_FUNDING_RECORDERS = ("adviser", "paraplanner")
_EARMARKED = ("self_fund", "hybrid")
CARE_FUNDING_TEXT = {"self_fund": "Self-fund", "care_insurance": "Care insurance", "hybrid": "Hybrid",
                     "medicaid_planning": "Medicaid planning", "undecided": "Undecided"}


def _funding_row(row: CareFundingDecision) -> dict:
    return {"status": "decided", "id": str(row.id), "choice": row.choice,
            "earmark_amount": float(row.earmark_amount) if row.earmark_amount is not None else None, "currency": row.currency,
            "reason": row.reason, "decided_on": row.decided_on.isoformat(), "recorded_by": row.recorded_by}


async def care_funding_of(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict:
    """The decision that stands, with how many came before it. None recorded is "no_decision", never self-fund."""
    rows = (await session.execute(select(CareFundingDecision).where(
        CareFundingDecision.household_id == household_id, CareFundingDecision.firm_id == firm_id)
        .order_by(CareFundingDecision.decided_on, CareFundingDecision.created_at))).scalars().all()
    if not rows:
        return {"status": "no_decision", "choice": None, "earmark_amount": None, "superseded": 0}
    return {**_funding_row(rows[-1]), "superseded": len(rows) - 1}


async def prepare_care_funding(session: AsyncSession, firm_id: uuid.UUID, *, household_id: uuid.UUID, choice: str | None,
                               reason: str | None, earmark_amount=None, role: str | None = None) -> dict:
    """What recording a care-funding decision would refuse, refused without writing, and the decision it supersedes."""
    from app.aurea_core import markets

    if role is not None and str(role) not in CARE_FUNDING_RECORDERS:
        raise ProtectionError("How a household pays for care is recorded by its adviser or paraplanner.")
    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        raise ProtectionError("That household is not in this firm.")
    choice = (choice or "").strip().lower()
    if choice not in CARE_FUNDING_CHOICES:
        raise ProtectionError(f"Choose one of: {', '.join(CARE_FUNDING_CHOICES)}.")
    firm = await session.get(Firm, firm_id)
    market = markets.of_household(firm, household.values)
    if choice == "medicaid_planning" and (market is None or market.code != "US"):
        raise ProtectionError("Medicaid is a US programme, and this household is not taxed in the US.")
    amount = _money(earmark_amount, "The earmark")
    if choice == "self_fund" and not amount:
        raise ProtectionError("Self-funding names what is earmarked for care: give the amount.")
    if amount and choice not in _EARMARKED:
        raise ProtectionError("An earmark goes with self-funding or a hybrid.")
    why = (reason or "").strip()
    if len(why) < 10:
        raise ProtectionError("Give the adviser's reason for this choice.")
    return {"household": household, "choice": choice, "earmark_amount": amount or None, "reason": why[:2000],
            "currency": (firm.base_currency if firm else None) or "INR",
            "previous": await care_funding_of(session, household_id, firm_id=firm_id)}


async def record_care_funding(session: AsyncSession, firm_id: uuid.UUID, *, household_id: uuid.UUID, choice: str | None,
                              reason: str | None, recorded_by: str, role: str, earmark_amount=None) -> dict:
    """Add a decision. It supersedes the last and edits nothing; the ledger keeps what it replaced."""
    ready = await prepare_care_funding(session, firm_id, household_id=household_id, choice=choice, reason=reason,
                                       earmark_amount=earmark_amount, role=role)
    row = CareFundingDecision(firm_id=firm_id, household_id=household_id, choice=ready["choice"], earmark_amount=ready["earmark_amount"],
                              currency=ready["currency"], reason=ready["reason"], decided_on=await firm_time.today_of(session, firm_id),
                              recorded_by=recorded_by)
    session.add(row)
    await session.flush()
    previous = ready["previous"]
    await ledger.append_entry(session, firm_id=firm_id, event_type="care_funding_recorded", actor=recorded_by, content={
        "household_id": str(household_id), "choice": row.choice, "earmark_amount": ready["earmark_amount"],
        "supersedes": previous.get("id")})
    return {**_funding_row(row), "household_id": str(household_id), "household": ready["household"].name,
            "superseded": previous.get("choice")}
