"""What the New Zealand tax report reads about a person, as a person recorded it from a document (B-714).

The report (`tax_intelligence._nz_tax_report`) reads a prescribed investor rate, a KiwiSaver contribution rate, an
employer's rate and each property's dates off `person.profile`. Until now only a seed could write them. Here an adviser
or paraplanner records them, each from a document they name:

    pir                            10.5%, 17.5% or 28% (law_figures nz_pir_rates). Not worked out from income: the rate
                                   is tested on the two prior years, and that is the client's own figure to give.
    kiwisaver_rate                 one of the member rates in force on the firm's date (nz_ks_member_rates); 3% only
                                   with kiwisaver_temporary_reduction, which Inland Revenue grants for 3 to 12 months
    employer_contribution_rate     the employment agreement's
    properties                     each by its address: title_registered_on (the bright-line start date), main_home
                                   (whether the main home exclusion applies, as the person read it: more than half the
                                   land and more than half the period), value

A figure not given is left as it stands. A property is matched by its address and the facts given replace what was
there; nothing is removed. Every recording is kept in `profile["nz_tax_inputs"]` with who, when, the document and what
changed, and goes on the audit log. Nothing here works a rate out, and nothing is recorded for a household taxed
outside New Zealand.

It also holds what the report and the rebalancer say about share gains, in one place: a New Zealand taxpayer's gain or
loss on shares held on capital account is neither taxed nor deductible (Inland Revenue IS 24/10), so no gain budget
applies and no saving is shown on a loss. Whether shares are on revenue account is a fact nobody can record here yet
(B-760), so both are off for every New Zealand taxpayer.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, law_figures, markets
from app.models.enums import UserRole
from app.models.graph import Household, Person
from app.models.identity import AuditEvent
from app.models.tenant import Firm

RECORDERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER})
REFUSED_ROLE = "New Zealand tax inputs are recorded by an adviser or paraplanner, from the document that states them."
FACTS = ("pir", "kiwisaver_rate", "kiwisaver_temporary_reduction", "employer_contribution_rate", "properties")

SHARE_GAINS_SOURCE = "Inland Revenue IS 24/10 'Income tax - Share investments' (18 December 2024), read 26 Dec 2026"
# Why the rebalancer carries no gain budget for a New Zealand taxpayer, and the report shows no saving on a loss.
GAIN_BUDGET_OFF = {
    "basis": "capital_account",
    "label": "No gain budget: share gains are taxed only on revenue account",
    "source": SHARE_GAINS_SOURCE,
}
LOSS_NOT_DEDUCTIBLE = {
    "basis": "capital_account",
    "label": "No saving shown: a capital-account loss is not deductible",
    "source": SHARE_GAINS_SOURCE,
}

# Named, not worked: what the New Zealand report leaves out. It travels with every report, as India's does.
NOT_MODELLED = [
    "Whether shares are held on revenue account (bought for disposal, in a dealing business or a profit-making scheme): no gain is taxed and no loss deducted here",
    "Foreign investment fund (FIF) income: the cost threshold, the fair dividend rate and comparative value methods",
    "Resident withholding tax (RWT) on interest and dividends, and non-resident withholding tax",
    "Imputation credits on dividends",
    "The trustee rate, estates and beneficiary income: a trust is its own taxpayer and is not worked here",
    "Provisional tax, terminal tax and use-of-money interest",
    "Income tax on salary, wages and other income, and the year-end PIE square-up",
    "Whether a prescribed investor rate on file is the right one: it is tested on the two prior years' income",
    "Employer superannuation contribution tax (ESCT) on an employer's KiwiSaver contribution",
    "Bright-line: rollover relief, inherited land, a main home held in a trust, the periods for a sale agreed before 1 July 2024, and the other land rules (bought for resale, dealers, developers), which can tax a sale outside the period",
    "Tax on a withdrawal, and the order in which to draw: the order shown is an assumed one",
    "Foreign superannuation transfers and transitional residence",
    "GST on fees",
]

# KiwiSaver savings are available at the age of eligibility for NZ Superannuation, and earlier on these grounds.
# Inland Revenue 'KiwiSaver benefits' and 'Getting my KiwiSaver savings early' pages, read 26 Dec 2026.
KIWISAVER_ACCESS_SOURCE = ("Inland Revenue 'Getting my KiwiSaver savings when I retire' and 'Getting my KiwiSaver savings early' "
                           "pages, read 26 Dec 2026")
KIWISAVER_EARLY_ACCESS = [
    "First home, after {years} years of membership",
    "Significant financial hardship",
    "Serious illness",
    "A life-shortening congenital condition",
    "Living overseas for a year, outside Australia",
    "Transfer to an Australian scheme on moving there",
    "A court order (bankruptcy, relationship property) or a tax liability",
]


class NzTaxInputError(ValueError):
    """These cannot be recorded, with the reason."""


def capital_gains_taxed(jurisdiction: str | None) -> bool:
    """Whether a gain on shares is taxed, and a loss set against one, as a matter of course in this market. Not in New
    Zealand: both happen only where the shares are held on revenue account, and nothing here records that."""
    return markets.code(jurisdiction) != "NZ"


def gain_budget_applies(jurisdiction: str | None) -> bool:
    """Whether a realised-gain budget means anything for a household taxed in this market (B-704)."""
    return capital_gains_taxed(jurisdiction)


def early_access(today: date | None = None) -> list[str]:
    years = int(law_figures.value("nz_ks_first_home_years", today))
    return [g.format(years=years) for g in KIWISAVER_EARLY_ACCESS]


def _pct(rate) -> str:
    return f"{round(float(rate) * 100, 2):g}%"


def _rate(value, what: str) -> float:
    try:
        rate = float(value)
    except (TypeError, ValueError):
        raise NzTaxInputError(f"The {what} is a rate, such as 0.28 for 28%.")
    if rate > 1:      # "28" for 28%
        rate = rate / 100
    if not 0 <= rate <= 1:
        raise NzTaxInputError(f"The {what} is a rate between 0% and 100%.")
    return round(rate, 4)


def _day(value, what: str, today: date) -> str:
    try:
        day = date.fromisoformat(str(value).strip())
    except ValueError:
        raise NzTaxInputError(f"The {what} is a date, YYYY-MM-DD.")
    if day > today:
        raise NzTaxInputError(f"The {what} is in the future: a title is recorded once it is registered.")
    return day.isoformat()


def _yes(value, what: str) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "y", "1"):
        return True
    if text in ("false", "no", "n", "0"):
        return False
    raise NzTaxInputError(f"Whether {what} is yes or no.")


def _properties(given, today: date) -> list[dict]:
    if not isinstance(given, list) or not given:
        raise NzTaxInputError("Properties are a list, each with its address.")
    out = []
    for raw in given:
        if not isinstance(raw, dict) or not str(raw.get("address") or "").strip():
            raise NzTaxInputError("Each property needs its address, which is how it is found again.")
        row = {"address": str(raw["address"]).strip()[:200]}
        if raw.get("title_registered_on") not in (None, ""):
            row["title_registered_on"] = _day(raw["title_registered_on"], "title registration date", today)
        if raw.get("main_home") not in (None, ""):
            row["main_home"] = _yes(raw["main_home"], "it is the main home")
        if raw.get("value") not in (None, ""):
            try:
                row["value"] = float(raw["value"])
            except (TypeError, ValueError):
                raise NzTaxInputError("A property's value is a number.")
            if row["value"] < 0:
                raise NzTaxInputError("A property's value is not negative.")
        if len(row) == 1:
            raise NzTaxInputError(f"Nothing to record for {row['address']}: give its title registration date, whether it is the main home, or its value.")
        out.append(row)
    return out


async def _person(session: AsyncSession, firm: Firm, person_id) -> tuple[Person, Household | None]:
    try:
        pid = person_id if isinstance(person_id, uuid.UUID) else uuid.UUID(str(person_id))
    except (TypeError, ValueError):
        raise NzTaxInputError("person_id is the person's id, from read_household.")
    person = await session.get(Person, pid)
    if person is None or person.firm_id != firm.id:
        raise NzTaxInputError("That person is not in this firm.")
    household = await session.get(Household, person.household_id) if person.household_id else None
    return person, household


async def prepare(session: AsyncSession, firm: Firm, role, *, person_id, pir=None, kiwisaver_rate=None,
                  kiwisaver_temporary_reduction=None, employer_contribution_rate=None, properties=None,
                  source_document: str | None = None) -> dict:
    """What recording would change, checked as recording checks it. Writes nothing."""
    if role not in RECORDERS:
        raise NzTaxInputError(REFUSED_ROLE)
    person, household = await _person(session, firm, person_id)
    market = markets.of_household(firm, household.values if household else None)
    if market is None or market.code != "NZ":
        raise NzTaxInputError(f"These are New Zealand tax inputs, and {person.full_name}'s household is taxed in "
                              f"{market.name if market else 'a country with no market here'}.")
    document = (source_document or "").strip()
    if not document:
        raise NzTaxInputError("Say which document these are read from.")
    today = firm_time.today(firm)
    changes: dict = {}
    if pir not in (None, ""):
        rate = _rate(pir, "prescribed investor rate")
        allowed = law_figures.rates("nz_pir_rates", today)
        if rate not in allowed:
            raise NzTaxInputError("A prescribed investor rate is " + ", ".join(_pct(r) for r in allowed[:-1]) + f" or {_pct(allowed[-1])}.")
        changes["pir"] = rate
    temporary = None if kiwisaver_temporary_reduction in (None, "") else _yes(kiwisaver_temporary_reduction, "a temporary rate reduction is in place")
    if kiwisaver_rate not in (None, ""):
        rate = _rate(kiwisaver_rate, "KiwiSaver rate")
        allowed = law_figures.rates("nz_ks_member_rates", today)
        reduced = law_figures.value("nz_ks_temp_reduction_rate", today)
        if rate == reduced:
            if not temporary:
                raise NzTaxInputError(f"{_pct(reduced)} is available only as a temporary rate reduction granted by Inland Revenue: "
                                      "record it with kiwisaver_temporary_reduction, from the letter that grants it.")
        elif rate not in allowed:
            raise NzTaxInputError("A KiwiSaver member rate is " + ", ".join(_pct(r) for r in allowed[:-1]) + f" or {_pct(allowed[-1])}.")
        elif temporary:
            raise NzTaxInputError(f"A temporary rate reduction is to {_pct(reduced)}.")
        changes["kiwisaver_rate"] = rate
        changes["kiwisaver_temporary_reduction"] = bool(temporary)
    elif temporary is not None:
        raise NzTaxInputError("Give the KiwiSaver rate the temporary reduction goes with.")
    if employer_contribution_rate not in (None, ""):
        changes["employer_contribution_rate"] = _rate(employer_contribution_rate, "employer contribution rate")
    if properties not in (None, "", []):
        changes["properties"] = _properties(properties, today)
    if not changes:
        raise NzTaxInputError("Nothing to record: give a prescribed investor rate, a KiwiSaver rate, an employer rate or a property.")
    return {"person": person, "household": household, "changes": changes, "document": document, "today": today}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, actor=None, **terms) -> dict:
    ready = await prepare(session, firm, role, **terms)
    person, changes = ready["person"], ready["changes"]
    profile = dict(person.profile or {})
    tax = dict(profile.get("tax") or {})
    for key in ("pir", "kiwisaver_rate", "kiwisaver_temporary_reduction", "employer_contribution_rate"):
        if key in changes:
            tax[key] = changes[key]
    profile["tax"] = tax
    if "properties" in changes:
        held = [dict(p) for p in (profile.get("properties") or [])]
        for new in changes["properties"]:
            match = next((p for p in held if str(p.get("address") or "").strip().lower() == new["address"].lower()), None)
            if match is None:
                held.append({**new, "document": ready["document"]})
            else:
                match.update({**new, "document": ready["document"]})
        profile["properties"] = held
    profile["nz_tax_inputs"] = [*(profile.get("nz_tax_inputs") or []),
                                {"on": ready["today"].isoformat(), "by": by, "document": ready["document"], "changes": changes}]
    person.profile = profile
    session.add(AuditEvent(firm_id=firm.id, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None) or by,
                           event_type="nz_tax_inputs.recorded", subject=person.full_name[:200],
                           detail={"person_id": str(person.id), "document": ready["document"], "changes": changes}))
    await session.flush()
    return view(person, today=ready["today"])


def view(person: Person, *, today: date | None = None) -> dict:
    """What is on file for one person, as figures: nothing worked out, and a figure not on file is None."""
    profile = person.profile or {}
    tax = profile.get("tax") or {}
    history = profile.get("nz_tax_inputs") or []

    def pct(key):
        return round(float(tax[key]) * 100, 2) if tax.get(key) is not None else None

    return {
        "person_id": str(person.id), "person": person.full_name,
        "household_id": str(person.household_id) if person.household_id else None,
        "pir_pct": pct("pir"), "kiwisaver_rate_pct": pct("kiwisaver_rate"),
        "kiwisaver_temporary_reduction": bool(tax.get("kiwisaver_temporary_reduction")),
        "employer_rate_pct": pct("employer_contribution_rate"),
        "properties": [{"address": p.get("address"), "title_registered_on": p.get("title_registered_on"),
                        "main_home": p.get("main_home"), "value": p.get("value")} for p in (profile.get("properties") or [])],
        "document": history[-1]["document"] if history else None,
        "recorded_by": history[-1]["by"] if history else None,
        "recorded_on": history[-1]["on"] if history else None,
        "law": law_figures.cited(("nz_pir_rates", "nz_ks_member_rates", "nz_ks_temp_reduction_rate", "nz_bright_line_years"),
                                 today) if today else [],
    }
