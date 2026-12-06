"""A listed bond's facts and a REIT or InvIT distribution's components, as a person recorded them (B-541, L200-6 sections 6 and 7).

`india_savings.py` holds a listed bond as a held-away line with its value and rate; this adds what a contract note or term sheet states and
the arithmetic that needs no outside figure:

  bond facts     face value, units, coupon, maturity, a stated yield, a rating with its agency and the day it was given, the platform it was
                 bought on and the day. They sit on the held-away line as its details, so a newer statement replaces them and net worth counts
                 the bond once. A rating and a yield are what a person recorded from a document: nothing is fetched, nothing is a feed, and
                 with none on file they read "not assessed". The bond's rating is never worked out from the issuer or the yield, and no yield
                 to maturity is worked here, because it needs a price nobody here quotes. The coupon income is face x units x coupon, and only
                 where all three are recorded. A firm distributes no bond here: this records what a client holds and sells nothing.
  distribution   a REIT or InvIT statement splits one payment into interest, dividend, repayment of capital and other. Each is a rupee
                 figure the statement states, added and never edited; a correction is a new row naming the one it replaces, with a reason.
                 The parts must add to the total the statement states where it states one. How each part is taxed is not worked out here.
  after tax      `india_after_tax.comparison` reads each bond with a stated yield for the taxpayer who holds it: the whole stated yield
                 taken as interest at slab each year. A gain on a sale or redemption away from par is not modelled and said so.

Nothing here recommends a bond, ranks one, or says a rating is safe.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, india_savings, law_figures, markets
from app.core.db import utcnow
from app.models.bonds import ReitDistribution
from app.models.graph import Household, Person
from app.models.tenant import Firm
from app.provenance import ledger

RECORDERS = india_savings.RECORDERS
BOND_DETAILS = ("issuer", "isin", "face_value", "units", "coupon_rate", "stated_yield", "rating", "rating_agency", "rated_on", "platform", "bought_on")
COMPONENTS = {"interest": "Interest", "dividend": "Dividend", "repayment_of_capital": "Repayment of capital", "other": "Other"}
TRUSTS = {"reit": "REIT", "invit": "InvIT"}
RATE_MAX = 30.0
NOT_MODELLED = ["A yield to maturity: it needs a price, and none is quoted here", "A rating's meaning, its outlook or an agency's record of defaults",
                "Whether the bond can be sold, and at what price", "How each part of a distribution is taxed",
                "A gain on a sale or redemption away from par"]
NOTE = "What a person recorded from the contract note, term sheet and statement. A rating and a yield are theirs, with their dates; nothing is fetched or recommended."


class BondError(ValueError):
    """This cannot be recorded, with the reason."""


def _number(value, label: str, *, low: float | None = None, high: float | None = None, above: float | None = None) -> float:
    try:
        n = float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        raise BondError(f"Give {label} as a number, as the document states it.") from None
    if n != n or n in (float("inf"), float("-inf")):
        raise BondError(f"Give {label} as a number, as the document states it.")
    if above is not None and n <= above:
        raise BondError(f"{label.capitalize()} is more than {above:g}.")
    if low is not None and n < low:
        raise BondError(f"{label.capitalize()} is not below {low:g}.")
    if high is not None and n > high:
        raise BondError(f"{label.capitalize()} is not above {high:g}.")
    return n


def _day(value, label: str, today: date) -> date:
    try:
        d = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    except ValueError:
        raise BondError(f"Give {label} as YYYY-MM-DD.") from None
    if d > today:
        raise BondError(f"{label.capitalize()} cannot be ahead of today.")
    return d


def _text(value, label: str, least: int = 1, most: int = 200) -> str:
    out = str(value or "").strip()
    if len(out) < least:
        raise BondError(f"Give {label}.")
    return out[:most]


# ── A bond's facts ───────────────────────────────────────────────────────────

def normalise(details: dict, *, today: date, maturity_on: date | None = None) -> dict:
    """The bond details a document states, checked. A rating comes with its agency and its day, or not at all."""
    out: dict = {}
    for key in ("issuer", "isin", "platform", "rating", "rating_agency"):
        if details.get(key) not in (None, ""):
            out[key] = _text(details[key], key.replace("_", " "), 1, 120)
    if "isin" in out:
        out["isin"] = out["isin"].upper().replace(" ", "")
    if "face_value" in details and details["face_value"] not in (None, ""):
        out["face_value"] = _number(details["face_value"], "the face value", above=0)
    if details.get("units") not in (None, ""):
        out["units"] = _number(details["units"], "the number of bonds", above=0)
    for key, label in (("coupon_rate", "the coupon"), ("stated_yield", "the stated yield")):
        if details.get(key) not in (None, ""):
            out[key] = _number(details[key], label + ", a percentage a year", low=0, high=RATE_MAX)
    for key, label in (("rated_on", "the day the rating was given"), ("bought_on", "the day it was bought")):
        if details.get(key) not in (None, ""):
            out[key] = _day(details[key], label, today).isoformat()
    given = [k for k in ("rating", "rating_agency", "rated_on") if k in out]
    if given and len(given) < 3:
        raise BondError("A rating is recorded with its agency and the day it was given, from the document: give all three or none.")
    if "bought_on" in out and maturity_on is not None and date.fromisoformat(out["bought_on"]) > maturity_on:
        raise BondError("It cannot have been bought after it matured.")
    return out


def reading(details: dict, maturity_on: str | None, value: float, today: date) -> dict:
    """What the facts on a bond line give, and each fact not on file as such. Arithmetic on recorded facts only."""
    d = details or {}
    face, units, coupon = d.get("face_value"), d.get("units"), d.get("coupon_rate")
    out: dict = {"face_value": face, "units": units, "coupon_rate": coupon, "isin": d.get("isin"), "issuer": d.get("issuer"),
                 "platform": d.get("platform"), "bought_on": d.get("bought_on")}
    out["face_total"] = round(face * units, 2) if face is not None and units is not None else None
    out["annual_coupon"] = round(face * units * coupon / 100, 2) if None not in (face, units, coupon) else None
    out["stated_yield"] = d.get("stated_yield")
    out["rating"] = ({"rating": d["rating"], "agency": d["rating_agency"], "rated_on": d["rated_on"],
                      "age_days": (today - date.fromisoformat(d["rated_on"])).days} if d.get("rating") else None)
    out["maturity_on"] = maturity_on
    if maturity_on:
        left = (date.fromisoformat(maturity_on) - today).days
        out["matured"] = left <= 0
        out["days_to_maturity"] = max(left, 0)
    missing = [label for key, label in (("face_value", "face value"), ("coupon_rate", "coupon"), ("stated_yield", "stated yield"), ("rating", "rating"),
                                         ("platform", "platform")) if d.get(key) in (None, "")]
    if not maturity_on:
        missing.append("maturity")
    out["not_assessed"] = missing
    out["note"] = "Not on file: " + ", ".join(missing) + ". No figure stands in for one." if missing else None
    return out


async def prepare_bond(session: AsyncSession, firm: Firm, role, *, household_id, institution=None, value=None, value_on=None, document=None,
                       person_id=None, maturity_on=None, rate=None, account_label=None, **facts) -> dict:
    """The held-away line a listed bond is, with the facts a document states. A bond is told apart by its ISIN or the label the
    statement gives it, so a second bond at one institution is not taken for a newer statement of the first."""
    label = (account_label or "").strip() or str(facts.get("isin") or "").strip().upper().replace(" ", "")
    if not label:
        raise BondError("Give the bond's ISIN or the label the statement gives it, so a second bond at one institution is not taken for a newer statement of the first.")
    try:
        ready = await india_savings.prepare(session, firm, role, household_id=household_id, kind="listed_bond", institution=institution, value=value,
                                            value_on=value_on, document=document, person_id=person_id, rate=rate, maturity_on=maturity_on,
                                            details={k: v for k, v in facts.items() if k in BOND_DETAILS}, account_label=label)
    except india_savings.SavingsError as exc:
        raise BondError(str(exc)) from None
    return {**ready, "account_label": label}


async def record_bond(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_bond(session, firm, role, **terms)
    view = await india_savings.record(session, firm, role, by=by, household_id=p["household"].id, kind="listed_bond", institution=p["institution"],
                                      value=p["value"], value_on=p["value_on"], document=p["source"], person_id=p["person"].id if p["person"] else None,
                                      rate=p["rate"], maturity_on=p["maturity_on"], details=p["details"], account_label=p["account_label"])
    await ledger.append_entry(session, firm_id=firm.id, event_type="bond_facts_recorded", actor=by, content={
        "household_id": str(p["household"].id), "institution": p["institution"], "bond": p["account_label"], "value_on": p["value_on"].isoformat(),
        "rating": p["details"].get("rating"), "rating_agency": p["details"].get("rating_agency"), "stated_yield": p["details"].get("stated_yield")})
    mine = next((h for h in view["holdings"] if h["kind"] == "listed_bond" and h["institution"] == p["institution"]
                 and (h["details"].get("isin") == p["account_label"] or h.get("account_label") == p["account_label"])), None)
    return {"applies": True, "bond": mine, "holdings": view["holdings"], "household_id": str(p["household"].id)}


async def held_bonds(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> list[dict]:
    """The household's current listed bonds with their facts, for the after-tax comparison."""
    today = firm_time.today(firm)
    rows = await india_savings.lines(session, firm.id, household_id)
    return [{"id": str(r.id), "person_id": r.person_id, "institution": r.institution, "label": r.account_label or (r.attributes.get("details") or {}).get("isin"),
             "value": float(r.value), **reading(r.attributes.get("details") or {}, r.attributes.get("maturity_on"), float(r.value), today)}
            for r in rows if r.attributes["savings_kind"] == "listed_bond"]


# ── A REIT or InvIT distribution ─────────────────────────────────────────────

def _guard(firm: Firm, role) -> None:
    if not india_savings.applies(firm):
        raise BondError("A distribution is recorded for an Indian firm.")
    if role not in RECORDERS:
        raise BondError("An adviser, paraplanner or operations records a distribution, from its statement.")


def _uuid(value, label: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise BondError(f"Give {label} as an id from the client's page.") from None


async def _standing(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID | None = None) -> list[ReitDistribution]:
    stmt = select(ReitDistribution).where(ReitDistribution.firm_id == firm_id)
    if household_id is not None:
        stmt = stmt.where(ReitDistribution.household_id == household_id)
    rows = (await session.execute(stmt.order_by(ReitDistribution.paid_on, ReitDistribution.created_at, ReitDistribution.id))).scalars().all()
    replaced = {r.corrects_id for r in rows if r.corrects_id}
    return [r for r in rows if r.id not in replaced]


async def prepare_distribution(session: AsyncSession, firm: Firm, role, *, household_id, trust_kind=None, unit_name=None, paid_on=None, document=None,
                               person_id=None, interest=None, dividend=None, repayment_of_capital=None, other=None, stated_total=None,
                               corrects_id=None, reason=None) -> dict:
    _guard(firm, role)
    today = firm_time.today(firm)
    household = await session.get(Household, _uuid(household_id, "the household"))
    if household is None or household.firm_id != firm.id:
        raise BondError("Household not found in this firm.")
    person = None
    if person_id not in (None, ""):
        person = await session.get(Person, _uuid(person_id, "the unitholder"))
        if person is None or person.firm_id != firm.id or person.household_id != household.id:
            raise BondError("The unitholder is not in this household.")
    kind = str(trust_kind or "").strip().lower()
    if kind not in TRUSTS:
        raise BondError("The trust is a reit or an invit.")
    unit = _text(unit_name, "the REIT or InvIT as the statement names it", 3)
    day = _day(paid_on, "the day the distribution was paid", today)
    source = _text(document, "the distribution statement, and where it is filed", 5, 300)
    parts = {}
    for key, given in (("interest", interest), ("dividend", dividend), ("repayment_of_capital", repayment_of_capital), ("other", other)):
        parts[key] = 0.0 if given in (None, "") else round(_number(given, f"the {COMPONENTS[key].lower()} part", low=0), 2)
    total = round(sum(parts.values()), 2)
    if total <= 0:
        raise BondError("Give the parts the statement splits the distribution into; at least one is more than nothing. A part the statement does not show is left out, not guessed.")
    stated = None
    if stated_total not in (None, ""):
        stated = round(_number(stated_total, "the total the statement states", above=0), 2)
        if abs(stated - total) > 0.01:
            raise BondError(f"The parts add to {total:,.2f} and the statement states {stated:,.2f}: check each part against the statement.")
    corrects, why = None, (reason or "").strip() or None
    standing = await _standing(session, firm.id, household.id)
    if corrects_id not in (None, ""):
        corrects = next((r for r in standing if r.id == _uuid(corrects_id, "the distribution to correct")), None)
        if corrects is None:
            raise BondError("That distribution is not on file for this household, or has already been corrected.")
        if why is None or len(why) < 5:
            raise BondError("Say why the distribution is corrected.")
    for r in standing:
        if corrects is not None and r.id == corrects.id:
            continue
        if r.unit_name.lower() == unit.lower() and r.paid_on == day and r.person_id == (person.id if person else None):
            raise BondError("A distribution for these units on that day is already on file: to change it, name it as the one corrected, with the reason.")
    market = markets.for_firm(firm)
    return {"household": household, "person": person, "trust_kind": kind, "unit_name": unit, "paid_on": day, "parts": parts, "total": total, "stated_total": stated,
            "document": source, "corrects": corrects, "reason": why, "tax_year": markets.tax_year(market, day)["label"] if market else None}


def _row_view(r: ReitDistribution, people: dict) -> dict:
    parts = {k: float(getattr(r, k)) for k in COMPONENTS}
    total = round(sum(parts.values()), 2)
    return {"id": str(r.id), "household_id": str(r.household_id), "trust_kind": r.trust_kind, "trust": TRUSTS.get(r.trust_kind, r.trust_kind), "unit_name": r.unit_name,
            "owner": people.get(r.person_id), "paid_on": r.paid_on.isoformat(), "parts": parts, "total": total,
            "shares": {k: round(v / total * 100, 1) for k, v in parts.items()} if total else {}, "document": r.source_document,
            "corrects_id": str(r.corrects_id) if r.corrects_id else None, "reason": r.reason, "recorded_by": r.recorded_by}


async def record_distribution(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_distribution(session, firm, role, **terms)
    row = ReitDistribution(created_at=utcnow(), firm_id=firm.id, household_id=p["household"].id, person_id=p["person"].id if p["person"] else None,
                           trust_kind=p["trust_kind"], unit_name=p["unit_name"], paid_on=p["paid_on"], stated_total=p["stated_total"],
                           corrects_id=p["corrects"].id if p["corrects"] else None, source_document=p["document"], reason=p["reason"], recorded_by=by[:200],
                           **p["parts"])
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="reit_distribution_recorded", actor=by, content={
        "distribution_id": str(row.id), "household_id": str(row.household_id), "unit": row.unit_name, "paid_on": row.paid_on.isoformat(), "total": p["total"],
        "corrects": str(row.corrects_id) if row.corrects_id else None})
    out = await distributions(session, firm, p["household"].id)
    return {**out, "recorded": _row_view(row, {p["person"].id: p["person"].full_name} if p["person"] else {})}


async def distributions(session: AsyncSession, firm: Firm, household_id: uuid.UUID | None = None) -> dict:
    today = firm_time.today(firm)
    if not india_savings.applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "rows": [], "years": []}
    rows = await _standing(session, firm.id, household_id)
    people = {p.id: p.full_name for p in (await session.execute(select(Person).where(
        Person.id.in_({r.person_id for r in rows if r.person_id} or [uuid.uuid4()])))).scalars().all()}
    market = markets.for_firm(firm)
    views = [_row_view(r, people) for r in rows]
    years: dict[str, dict] = {}
    for v in views:
        label = markets.tax_year(market, date.fromisoformat(v["paid_on"]))["label"] if market else "all"
        y = years.setdefault(label, {"label": label, "parts": {k: 0.0 for k in COMPONENTS}, "total": 0.0})
        for k, amount in v["parts"].items():
            y["parts"][k] = round(y["parts"][k] + amount, 2)
        y["total"] = round(y["total"] + v["total"], 2)
    return {"applies": True, "as_of": today.isoformat(), "rows": list(reversed(views)), "years": sorted(years.values(), key=lambda y: y["label"], reverse=True),
            "components": COMPONENTS, "figure": law_figures.cited(["in_reit_invit_rule"], today), "not_modelled": NOT_MODELLED, "note": NOTE,
            "not_on_file": "No distribution recorded does not mean none was paid."}


async def overview(session: AsyncSession, firm: Firm, household_id: uuid.UUID | None = None) -> dict:
    """Every listed bond with its facts and every distribution on file, for the read tool and the page."""
    today = firm_time.today(firm)
    if not india_savings.applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "bonds": [], "distributions": []}
    if household_id is not None:
        household = await session.get(Household, household_id)
        if household is None or household.firm_id != firm.id:
            raise BondError("Household not found in this firm.")
    lines = await india_savings.lines(session, firm.id, household_id)
    people = {p.id: p.full_name for p in (await session.execute(select(Person).where(
        Person.id.in_({r.person_id for r in lines if r.person_id} or [uuid.uuid4()])))).scalars().all()}
    bonds = [{"id": str(r.id), "household_id": str(r.household_id), "institution": r.institution, "owner": people.get(r.person_id), "value": float(r.value),
              "value_on": r.value_on.isoformat(), "document": r.source_document, "label": r.account_label,
              **reading(r.attributes.get("details") or {}, r.attributes.get("maturity_on"), float(r.value), today)}
             for r in lines if r.attributes["savings_kind"] == "listed_bond"]
    dist = await distributions(session, firm, household_id)
    return {"applies": True, "as_of": today.isoformat(), "bonds": bonds, "distributions": dist["rows"], "years": dist["years"], "components": COMPONENTS,
            "not_modelled": NOT_MODELLED, "note": NOTE, "figure": dist["figure"],
            "not_on_file": "No bond or distribution recorded does not mean none is held."}
