"""Insurance product facts a person records from a document (B-538, L200-6 gap analysis item 5).

What a client holds is recorded, and nothing is sold: no firm is assumed to distribute insurance. Every fact is what a person
read off a policy, a statement, a quote or the IRDAI handbook, with the document named; none is worked out, and a fact not on file reads
"not recorded", never "none". This module holds:

  claim-settlement ratio  an insurer's ratio with its fiscal year and source (`record_claim_ratio`), added and never edited; for
                          one insurer and line the latest year recorded stands. There is no feed. Shown beside a policy only
                          where the policy's insurer is named the same way.
  commercial annuity      a quote an insurer gave a person: variant, whether the purchase price returns, whether it is joint-life,
                          the quoted rate (`retirement_stack.record_commercial_annuity`). Kept apart from the retirement stack:
                          no projection reads it, and no rate is supplied for it.
  the household's reading `for_household` gathers these with a unit-linked policy's charge lines and the 2021 premium line
                          (`policy_values.py`) and a health policy's restoration, no-claim bonus and port (`health_cover.py`).

The 2021 premium line and the fund management charge cap are `law_figures` rows, assumed and not reviewed until counsel
records an opinion. Nothing here recommends a product, a surrender or a switch.
"""
from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, law_figures, markets
from app.models.health_cover import InsurerClaimRatio
from app.models.tenant import Firm
from app.provenance import ledger

READERS = ("adviser", "paraplanner", "portfolio_team", "compliance", "operations", "branch_leader", "admin")
RECORDERS = ("adviser", "paraplanner", "operations")
LINES = ("life", "health")
_YEAR = re.compile(r"^(\d{4})-(\d{2})$")
NOT_MODELLED = ["tax_on_a_policy_or_an_annuity", "whether_a_claim_would_be_paid", "restoration_and_bonus_added_to_cover",
                "continuity_credit_netted_against_waiting_periods", "annuity_payments_beyond_the_quote"]


class InsuranceFactsError(ValueError):
    """This cannot be recorded, with the reason."""


def applies(firm: Firm | None, values: dict | None = None) -> bool:
    market = markets.of_household(firm, values) if firm else None
    return market is not None and market.code == "IN"


def _name(text: Any) -> str:
    return " ".join(str(text or "").lower().split())


# ── claim-settlement ratio ────────────────────────────────────────────────────

def _view(row: InsurerClaimRatio) -> dict:
    return {"id": str(row.id), "insurer": row.insurer, "line": row.line, "ratio_percent": float(row.ratio_percent),
            "fiscal_year": row.fiscal_year, "source_document": row.source_document, "recorded_by": row.recorded_by,
            "as_of": row.as_of.isoformat()}


async def latest_ratios(session: AsyncSession, firm_id: uuid.UUID) -> dict[tuple[str, str], dict]:
    """For each insurer and line, the latest year recorded; within a year the latest recorded stands."""
    rows = (await session.execute(select(InsurerClaimRatio).where(InsurerClaimRatio.firm_id == firm_id)
                                  .order_by(InsurerClaimRatio.fiscal_year, InsurerClaimRatio.created_at, InsurerClaimRatio.id))).scalars().all()
    out: dict[tuple[str, str], dict] = {}
    for r in rows:
        out[(_name(r.insurer), r.line)] = _view(r)
    return out


def ratio_for(ratios: dict, provider: str | None, line: str) -> dict:
    """The recorded ratio beside a policy's insurer, or "not recorded". A name that differs is not matched by guesswork."""
    found = ratios.get((_name(provider), line))
    return found if found else {"status": "not_recorded"}


async def prepare_claim_ratio(session: AsyncSession, firm_id: uuid.UUID, *, role: Any, insurer: Any, line: Any, ratio_percent: Any,
                              fiscal_year: Any, source_document: Any, today: date | None = None) -> dict:
    """Everything recording a ratio would refuse, refused without writing, and what it replaces."""
    if str(role) not in RECORDERS:
        raise InsuranceFactsError("A claim-settlement ratio is recorded by an adviser, a paraplanner or operations, from its document.")
    firm = await session.get(Firm, firm_id)
    if not applies(firm):
        raise InsuranceFactsError("Claim-settlement ratios are recorded for an Indian firm.")
    today = today or firm_time.today(firm)
    who = str(insurer or "").strip()
    if len(who) < 2:
        raise InsuranceFactsError("Name the insurer, as its policies on file name it.")
    kind = str(line or "").strip().lower()
    if kind not in LINES:
        raise InsuranceFactsError("The line is life or health: the ratio an insurer publishes for each is a different one.")
    try:
        ratio = float(str(ratio_percent).replace("%", "").replace(",", "").strip())
    except (TypeError, ValueError):
        raise InsuranceFactsError("Give the ratio as a percentage, as the document states it.")
    if not 0 < ratio <= 100:
        raise InsuranceFactsError("A claim-settlement ratio is a percentage above 0 and at most 100.")
    found = _YEAR.match(str(fiscal_year or "").strip())
    if not found or (int(found.group(1)) + 1) % 100 != int(found.group(2)):
        raise InsuranceFactsError("Give the fiscal year the ratio is for as two consecutive years, such as 2024-25.")
    if int(found.group(1)) > today.year:
        raise InsuranceFactsError("That fiscal year has not begun.")
    document = str(source_document or "").strip()
    if len(document) < 5:
        raise InsuranceFactsError("Say where the ratio is read from: the IRDAI handbook or the insurer's disclosure, with its year.")
    year = f"{found.group(1)}-{found.group(2)}"
    before = (await latest_ratios(session, firm_id)).get((_name(who), kind))
    return {"insurer": who[:120], "line": kind, "ratio_percent": round(ratio, 2), "fiscal_year": year, "document": document[:255],
            "previous": before, "stands": before is None or year >= before["fiscal_year"]}


async def record_claim_ratio(session: AsyncSession, firm_id: uuid.UUID, *, recorded_by: str, **terms) -> dict:
    ready = await prepare_claim_ratio(session, firm_id, **terms)
    firm = await session.get(Firm, firm_id)
    row = InsurerClaimRatio(firm_id=firm_id, insurer=ready["insurer"], line=ready["line"], ratio_percent=ready["ratio_percent"],
                            fiscal_year=ready["fiscal_year"], source_document=ready["document"], recorded_by=recorded_by[:200],
                            as_of=terms.get("today") or firm_time.today(firm))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="insurer_claim_ratio_recorded", actor=recorded_by, content={
        "ratio_id": str(row.id), "insurer": row.insurer, "line": row.line, "ratio_percent": float(row.ratio_percent),
        "fiscal_year": row.fiscal_year, "document": row.source_document})
    return {**_view(row), "stands": ready["stands"], "previous": ready["previous"]}


# ── what a household holds ────────────────────────────────────────────────────

def _annuity(row, names: dict) -> dict:
    """A quote as recorded. The income is the quoted rate and the price the quote states; nothing is worked out from them."""
    a = row.attributes or {}
    return {"id": str(row.id), "person_id": str(row.person_id), "person": names.get(row.person_id), "insurer": a.get("insurer"),
            "variant": a.get("variant"), "return_of_purchase_price": a.get("return_of_purchase_price"), "joint_life": a.get("joint_life"),
            "joint_with": a.get("joint_with"), "purchase_price": a.get("purchase_price"), "quoted_rate": float(row.annuity_rate),
            "quoted_on": row.stated_on.isoformat(), "source_document": row.source_document, "recorded_by": row.recorded_by}


async def for_household(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID, today: date | None = None) -> dict | None:
    """Every insurance fact on file for one household, or None if it is not in this firm."""
    from app.aurea_core import health_cover, policy_values, retirement_stack
    from app.models.graph import Household, Person

    household = await session.get(Household, household_id)
    if household is None or household.firm_id != firm_id:
        return None
    firm = await session.get(Firm, firm_id)
    today = today or firm_time.today(firm)
    base = {"household_id": str(household_id), "household": household.name, "currency": firm.base_currency, "as_of": today.isoformat()}
    if not applies(firm, household.values):
        return {**base, "applies": False, "why": "Insurance product facts are recorded for an Indian household."}
    values = await policy_values.for_household(session, household_id, firm_id=firm_id, today=today)
    health = await health_cover.for_household(session, household_id, firm_id=firm_id, today=today)
    names = {p.id: p.full_name for p in (await session.execute(select(Person).where(Person.household_id == household_id))).scalars().all()}
    annuities = [_annuity(r, names) for r in await retirement_stack.commercial_annuities(session, firm_id, household_id)]
    ulips = [p for p in (values or {}).get("policies", []) if p["product"] == "unit_linked"]
    live = [p for p in ulips if p["status"] == "in_force"]
    covers = [h for h in (health or {}).get("policies", []) if h["status"] != "ended"]
    facts = [h for h in covers if h["restoration"] or h["no_claim_bonus_percent"] is not None or h["ported_from"]]
    figures = [policy_values.TAX_LINE, policy_values.FMC_CAP] if live else []
    return {
        **base, "applies": True, "unit_linked": ulips, "annuities": annuities, "health": covers,
        "summary": {"unit_linked": len(live),
                    "charges_not_recorded": sum(1 for p in live if p["charges"]["status"] == "not_recorded"),
                    "above_cap": sum(1 for p in live if p["charges"]["above_cap"]),
                    "above_tax_line": sum(1 for p in live if p["ulip_tax"]["status"] == "above"),
                    "tax_line_not_assessed": sum(1 for p in live if p["ulip_tax"]["status"] == "not_assessed"),
                    "annuity_quotes": len(annuities), "health_policies": len(covers), "health_with_facts": len(facts),
                    "health_without_facts": len(covers) - len(facts)},
        "law": law_figures.cited(figures, today), "not_modelled": NOT_MODELLED + policy_values.NOT_MODELLED, "recommends": "nothing"}


async def for_firm(session: AsyncSession, firm_id: uuid.UUID, *, today: date | None = None) -> dict:
    """The claim-settlement ratios on file and each household's insurance facts that need a look."""
    from app.models.graph import Household

    firm = await session.get(Firm, firm_id)
    today = today or firm_time.today(firm)
    ratios = sorted((await latest_ratios(session, firm_id)).values(), key=lambda r: (r["insurer"].lower(), r["line"]))
    households = (await session.execute(select(Household).where(Household.firm_id == firm_id, Household.left_on.is_(None))
                                         .order_by(Household.name))).scalars().all()
    views = []
    for h in households:
        if not applies(firm, h.values):
            continue
        v = await for_household(session, h.id, firm_id=firm_id, today=today)
        if v and v["applies"] and (v["unit_linked"] or v["annuities"] or v["summary"]["health_with_facts"]):
            views.append(v)
    s = lambda key: sum(v["summary"][key] for v in views)  # noqa: E731
    return {"applies": applies(firm), "currency": firm.base_currency, "as_of": today.isoformat(), "ratios": ratios, "households": views,
            "summary": {"households": len(views), "unit_linked": s("unit_linked"), "above_cap": s("above_cap"),
                        "above_tax_line": s("above_tax_line"), "tax_line_not_assessed": s("tax_line_not_assessed"),
                        "charges_not_recorded": s("charges_not_recorded"), "annuity_quotes": s("annuity_quotes"),
                        "health_with_facts": s("health_with_facts"), "ratios": len(ratios)},
            "not_modelled": NOT_MODELLED, "recommends": "nothing"}
