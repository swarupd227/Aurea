"""A unit-linked or endowment policy against a term policy plus a fund, in rupees (B-539, L200-6 gap analysis item 6, Figure 2).

The same money can be held as one wrapper (a policy that charges for cover, administration and fund management and pays a
benefit) or as two things (a term policy for the cover and a fund for the rest). This lays the two side by side on **figures
a person stated**, and nothing else:

  the policy     what the insurer's statement on file says (`policy_values`): premium, years left, surrender value, maturity
                 benefit and its basis, the charge lines of a unit-linked policy (`charge_lines`, B-538). A charge stated as a
                 percentage is put in rupees on the premium or the fund value the statement gives; a charge line not recorded
                 is "not recorded", never nil. An endowment states no charge lines, and none is invented for it.
  the term       the yearly premium of a term policy and the cover it quotes, and the yearly fund return, each stated by the
  policy and     adviser from a quote or a note, and labelled "stated by the adviser, not a forecast". No premium, return,
  the fund       rate card or market figure stands in for a missing one: without all three the alternative is "not assessed".
  the result     the surrender value moved to the fund today and the part of each premium the term policy does not cost put in
                 it, grown at the stated return to the policy's maturity date, beside the maturity benefit the statement
                 gives (guaranteed or illustrated as it says). The gap in rupees, the yearly return the policy implies
                 (`policy_values.implied_return`) and the fund return at which the two paths end level are laid out. Premiums
                 are paid yearly in advance, the term premium for as many years as the policy's own.

It recommends neither wrapper and surrenders nothing. Tax on a surrender or a maturity, bonuses not yet declared, the fund's own
charges beyond the stated return, and the cost and underwriting of the term policy are not modelled and said so. A ULIP's 2021
premium line stays where B-538 reads it.

**Surrendered proceeds and a SIP.** The comparison names the surrender value as the proceeds and, where the adviser names a SIP of
the household, how many instalments of its registered amount they would cover and the goal it saves towards. It moves no money and
changes nothing on the SIP: a SIP is linked to a goal with `link_sip_goal` behind its own Confirm card, and money moves on the
custodian's paper.

A comparison kept is added and never edited, with its inputs and the statement it read. It is the adviser's file: no client route
or tool reads it, and no firm is assumed to sell insurance.
"""
from __future__ import annotations

import copy
import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, health_cover, india_after_tax as ia, policy_values
from app.core.db import utcnow
from app.models.graph import Account, Goal, Household
from app.models.portfolio import Instrument
from app.models.protection import ProtectionPolicy
from app.models.sip import Sip
from app.models.tenant import Firm
from app.models.unbundling import UnbundlingComparison
from app.provenance import ledger

READERS = ("adviser", "paraplanner", "portfolio_team", "compliance", "branch_leader")
RECORDERS = ("adviser", "paraplanner")
STATED = "stated by the adviser, not a forecast"
TERM_KEYS = ("household_id", "policy_id", "term_premium", "term_cover", "fund_return_percent", "document", "sip_id")
RETURN_MIN, RETURN_MAX = -50.0, ia.RATE_MAX
NOT_INDIA = "The unbundling comparison is kept for an Indian household."
REFUSED_ROLE = "An unbundling comparison is recorded by an adviser or paraplanner."
REFUSED_READER = "The unbundling comparison is read by advisers, paraplanners, the portfolio team, compliance and branch leaders."
ASSUMPTIONS = [
    "Premiums are paid yearly in advance, for as many years as the policy's own premiums remain",
    "The surrender value moves to the fund today, and each premium less the term premium goes to the fund when it falls due",
    "The stated fund return is the same every year, compounds yearly, and is after the fund's own charges",
    "The term policy's premium stays the same for those years and its cover runs to the policy's maturity date",
]
NOT_MODELLED = [
    "Tax on a surrender, a maturity or the fund's gains",
    "Bonuses not yet declared, and a unit-linked fund's market return: the benefit is as the statement gives it",
    "The cost and underwriting of the term policy, and whether the client can buy it",
    "Cover after the policy's premiums stop, and any benefit the policy pays on death beyond its sum assured",
    "Exit loads, taxes and charges on the fund, beyond what the stated return already carries",
    "Surrender charges beyond the surrender value the statement states, and a policy loan",
]
NOTE = "Figures laid out on what the adviser stated, for a qualified person to check. Nothing here recommends a wrapper, a surrender or a purchase."


class UnbundlingError(ValueError):
    """A comparison that cannot be worked or recorded, with the reason."""


def _stated(value: Any, label: str, *, least: float, most: float | None = None, strict: bool = True) -> float | None:
    if value in (None, ""):
        return None
    try:
        n = ia._number(value, label)
    except ia.AfterTaxError as exc:
        raise UnbundlingError(str(exc)) from None
    if (n <= least if strict else n < least) or (most is not None and n > most):
        raise UnbundlingError(f"{label[:1].upper()}{label[1:]} must be " + (f"above {least:g}" if most is None else f"from {least:g} to {most:g}") + ".")
    return n


# ── The arithmetic (pure) ─────────────────────────────────────────────────────

def future_value(*, opening: float, invest: float, years_left: int, years: float, rate: float) -> float:
    """`opening` today and `invest` at the start of each of `years_left` years, grown at `rate` to `years` from today."""
    return opening * (1 + rate) ** years + sum(invest * (1 + rate) ** (years - k) for k in range(years_left))


def level_return(*, opening: float, invest: float, years_left: int, years: float, target: float) -> float | None:
    """The yearly return at which the fund path ends at `target`; None where no return between -99% and 100% does it."""
    if opening <= 0 and (invest <= 0 or years_left == 0):
        return None
    low, high = -0.99, 1.0
    grown = lambda r: future_value(opening=opening, invest=invest, years_left=years_left, years=years, rate=r)  # noqa: E731
    if not grown(low) <= target <= grown(high):
        return None
    for _ in range(80):
        middle = (low + high) / 2
        low, high = (middle, high) if grown(middle) < target else (low, middle)
    return round((low + high) / 2, 4)


def charges_in_rupees(statement: dict) -> dict | None:
    """A unit-linked policy's charge lines as a yearly rupee figure where the statement gives what the percentage is of.
    Nothing is invented: a percentage of the fund needs the fund value, a percentage of premium needs the premium."""
    if statement["product"] != "unit_linked":
        return None
    lines = statement.get("charge_lines")
    if not lines:
        return {"status": "not_recorded", "lines": [], "yearly": None, "complete": False, "missing": list(policy_values.CHARGE_KINDS),
                "share_of_premium": None}
    premium, fund = statement.get("annual_premium"), statement.get("fund_value")
    out, needs = [], []
    for l in lines:
        if l["basis"] == "amount_a_year":
            year, on = l["value"], None
        elif l["basis"] == "percent_of_premium":
            year, on = (round(premium * l["value"] / 100, 2) if premium is not None else None), "annual_premium"
        else:
            year, on = (round(fund * l["value"] / 100, 2) if fund is not None else None), "fund_value"
        if year is None:
            needs.append(on)
        out.append({"kind": l["kind"], "label": policy_values.CHARGE_TEXT[l["kind"]], "basis": l["basis"], "stated": l["value"],
                    "yearly": year, "on": on})
    worked = [l["yearly"] for l in out if l["yearly"] is not None]
    missing = [k for k in policy_values.CHARGE_KINDS if not any(l["kind"] == k for l in lines)]
    total = round(sum(worked), 2) if worked else None
    return {"status": "recorded", "lines": out, "yearly": total, "complete": not missing and not needs, "missing": missing,
            "needs": sorted(set(needs)), "share_of_premium": round(total / premium * 100, 2) if total is not None and premium else None,
            "at": "the premium and the fund value the statement gives; later years differ"}


def alternative(statement: dict, *, term_premium: float | None, term_cover: float | None, fund_return: float | None,
                sum_assured: float | None) -> dict:
    """The term-plus-fund path against the policy's own, on the statement and the adviser's stated figures. Pure."""
    asked = {"term_premium": term_premium, "term_cover": term_cover, "fund_return_percent": fund_return}
    left = statement["premium_years_left"]
    have = {"surrender_value": statement["surrender_value"], "annual_premium": statement["annual_premium"],
            "premium_years_left": left, "maturity_value": statement["maturity_value"], "maturity_on": statement["maturity_on"]}
    missing = [k for k, v in {**asked, **have}.items() if v is None]
    if left == 0:
        missing = [m for m in missing if m != "annual_premium"]
    base = {"stated": {**{k: v for k, v in asked.items() if v is not None}, "label": STATED}}
    if left == 0 and not missing:
        return {**base, "state": "not_assessed", "missing": ["premium_years_left_above_zero"],
                "short": "No premium is left to redirect: the statement says the premiums are all paid."}
    if missing:
        return {**base, "state": "not_assessed", "missing": missing,
                "short": "Not assessed: " + ", ".join(m.replace("_", " ") for m in missing) + " not on file or not stated."}
    premium = statement["annual_premium"]
    if term_premium > premium:
        raise UnbundlingError(f"The term premium is more than the policy's premium of {premium:,.0f}: nothing is left to put in the fund. "
                              "State a term premium at or under the policy's.")
    years = (date.fromisoformat(statement["maturity_on"]) - date.fromisoformat(statement["statement_date"])).days / 365.25
    if years <= 0 or left - 1 >= years:
        return {**base, "state": "not_assessed", "missing": ["figures_that_fit_the_term"],
                "short": "Not assessed: the premium years left do not fit the years to maturity."}
    invest, rate = premium - term_premium, fund_return / 100
    opening = statement["surrender_value"]
    value = round(future_value(opening=opening, invest=invest, years_left=left, years=years, rate=rate), 2)
    benefit = statement["maturity_value"]
    policy_rate = policy_values.implied_return(surrender=opening, premium=premium, years_left=left, maturity=benefit, years=years)
    level = level_return(opening=opening, invest=invest, years_left=left, years=years, target=benefit)
    cover = None
    if sum_assured is not None:
        cover = {"policy": sum_assured, "term": term_cover, "term_minus_policy": round(term_cover - sum_assured, 2),
                 "reading": "level" if term_cover == sum_assured else ("term cover lower" if term_cover < sum_assured else "term cover higher")}
    return {**base, "state": "assessed", "missing": [], "years": round(years, 2), "premium_years": left,
            "yearly": {"policy_premium": premium, "term_premium": term_premium, "to_the_fund": round(invest, 2)},
            "put_in": {"surrender_moved": opening, "premiums_to_the_fund": round(invest * left, 2), "term_premiums": round(term_premium * left, 2)},
            "policy_benefit": {"amount": benefit, "basis": statement["maturity_basis"], "on": statement["maturity_on"]},
            "fund_value_at_maturity": value, "gap": round(value - benefit, 2),
            "gap_reading": "fund path ends higher" if value > benefit else ("fund path ends lower" if value < benefit else "level"),
            "policy_return": policy_rate, "stated_return": round(fund_return / 100, 4), "level_return": level, "cover": cover}


# ── Reading ───────────────────────────────────────────────────────────────────

async def _household(session: AsyncSession, firm: Firm, household_id: Any) -> Household:
    try:
        hid = household_id if isinstance(household_id, uuid.UUID) else uuid.UUID(str(household_id))
    except (TypeError, ValueError):
        raise UnbundlingError("household_id must be an id from a read tool.") from None
    household = await session.get(Household, hid)
    if household is None or household.firm_id != firm.id:
        raise UnbundlingError("That household is not in this firm.")
    if not health_cover.applies(firm, household.values):
        raise UnbundlingError(NOT_INDIA)
    return household


async def _sips(session: AsyncSession, firm: Firm, household_id: uuid.UUID) -> list[dict]:
    from app.aurea_core.performance import household_account_ids

    ids = await household_account_ids(session, household_id, firm_id=firm.id) or []
    if not ids:
        return []
    rows = (await session.execute(select(Sip).where(Sip.firm_id == firm.id, Sip.account_id.in_(ids), Sip.ended_on.is_(None))
                                  .order_by(Sip.starts_on, Sip.id))).scalars().all()
    out = []
    for r in rows:
        inst, goal = await session.get(Instrument, r.instrument_id), (await session.get(Goal, r.goal_id) if r.goal_id else None)
        out.append({"id": str(r.id), "fund": inst.name if inst else None, "amount": float(r.amount), "day_of_month": r.day_of_month,
                    "goal_id": str(r.goal_id) if r.goal_id else None, "goal": goal.name if goal else None})
    return out


def proceeds_link(surrender: float | None, sips: list[dict], sip_id: Any) -> dict | None:
    """The surrender value as proceeds, and the household's SIP they are meant for. Pure; moves nothing."""
    if sip_id in (None, ""):
        return None
    sip = next((s for s in sips if s["id"] == str(sip_id)), None)
    if sip is None:
        raise UnbundlingError("That SIP is not one of this household's running SIPs: read it from read_sips. A SIP that has ended takes nothing.")
    if surrender is None:
        return {"state": "not_assessed", "missing": ["surrender_value"], "sip": sip}
    return {"state": "linked", "proceeds": surrender, "sip": sip, "instalments_covered": int(surrender // sip["amount"]),
            "goal_linked": sip["goal_id"] is not None,
            "next": None if sip["goal_id"] else "The SIP saves towards no goal: link_sip_goal records one, behind its own Confirm card.",
            "says": "The proceeds are the statement's surrender value, before tax and charges not stated, with nothing earned between "
                    "instalments. No money moves and the SIP is unchanged."}


def kept_view(row: UnbundlingComparison) -> dict:
    return {"id": str(row.id), "policy_id": str(row.policy_id), "version": row.version, "recorded_on": row.recorded_on.isoformat(),
            "term_premium": float(row.term_premium), "term_cover": float(row.term_cover), "fund_return_percent": float(row.fund_return_percent),
            "document": row.document, "sip_id": str(row.sip_id) if row.sip_id else None, "recorded_by": row.recorded_by,
            "comparison": copy.deepcopy(row.comparison)}


async def _kept(session: AsyncSession, firm_id: uuid.UUID, *, policy_id: uuid.UUID | None = None,
                household_id: uuid.UUID | None = None) -> list[UnbundlingComparison]:
    query = select(UnbundlingComparison).where(UnbundlingComparison.firm_id == firm_id)
    if policy_id is not None:
        query = query.where(UnbundlingComparison.policy_id == policy_id)
    if household_id is not None:
        query = query.where(UnbundlingComparison.household_id == household_id)
    return list((await session.execute(query.order_by(UnbundlingComparison.version.desc(), UnbundlingComparison.created_at.desc(),
                                                      UnbundlingComparison.id))).scalars().all())


async def _policy(session: AsyncSession, firm: Firm, household: Household, policy_id: Any) -> dict:
    try:
        pid = str(uuid.UUID(str(policy_id)))
    except (TypeError, ValueError):
        raise UnbundlingError("policy_id must be an id from read_policy_values.") from None
    view = await policy_values.for_household(session, household.id, firm_id=firm.id)
    found = next((p for p in (view or {}).get("policies", []) if p["policy_id"] == pid), None)
    if found is None:
        raise UnbundlingError("That policy has no statement of values on file for this household: record one with record_policy_values first.")
    if found["status"] != "in_force":
        raise UnbundlingError("That policy has ended.")
    if found["product"] not in ("unit_linked", "endowment"):
        raise UnbundlingError("The unbundling comparison is for a unit-linked or endowment policy.")
    return found


async def comparison(session: AsyncSession, firm_id: uuid.UUID, *, household_id: Any = None, policy_id: Any = None, term_premium: Any = None,
                     term_cover: Any = None, fund_return_percent: Any = None, document: Any = None, sip_id: Any = None) -> dict:
    """One policy against a term policy plus a fund, on what the adviser stated; or, without a policy, the household's candidates and
    what is kept. Writes nothing."""
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    if not health_cover.applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "message": NOT_INDIA}
    household = await _household(session, firm, household_id)
    sips = await _sips(session, firm, household.id)
    premium = _stated(term_premium, "the term policy's yearly premium", least=0.0)
    cover = _stated(term_cover, "the cover the term policy quotes", least=0.0)
    rate = _stated(fund_return_percent, "the yearly fund return, in percent", least=RETURN_MIN, most=RETURN_MAX, strict=False)
    base = {"applies": True, "as_of": today.isoformat(), "household_id": str(household.id), "household": household.name,
            "currency": firm.base_currency, "sips": sips, "assumptions": ASSUMPTIONS, "not_modelled": NOT_MODELLED, "note": NOTE,
            "recommends": "nothing", "can_record": False}
    kept_all = await _kept(session, firm_id, household_id=household.id)
    if policy_id in (None, ""):
        view = await policy_values.for_household(session, household.id, firm_id=firm_id, today=today)
        cands = [{"policy_id": p["policy_id"], "person": p["person"], "provider": p["provider"], "product": p["product"],
                  "product_label": p["product_label"], "surrender_value": p["statement"]["surrender_value"],
                  "annual_premium": p["statement"]["annual_premium"], "sum_assured": p["sum_assured"]}
                 for p in (view or {}).get("policies", []) if p["status"] == "in_force" and p["product"] in ("unit_linked", "endowment")]
        return {**base, "policy": None, "candidates": cands, "recorded": [kept_view(r) for r in kept_all[:10]],
                "message": (f"{household.name}: {len(cands)} unit-linked or endowment polic{'y' if len(cands) == 1 else 'ies'} with a statement on file. "
                            "Name one, and state the term premium, the cover it quotes and the yearly fund return (the adviser's own assumptions, "
                            "not a forecast) to lay out the two paths.")}
    found = await _policy(session, firm, household, policy_id)
    st = found["statement"]
    alt = alternative(st, term_premium=premium, term_cover=cover, fund_return=rate, sum_assured=found["sum_assured"])
    link = proceeds_link(st["surrender_value"], sips, sip_id)
    kept = [r for r in kept_all if str(r.policy_id) == found["policy_id"]]
    out = {**base, "candidates": [], "policy": {
        "policy_id": found["policy_id"], "person": found["person"], "provider": found["provider"], "product": found["product"],
        "product_label": found["product_label"], "sum_assured": found["sum_assured"], "statement_id": st["id"],
        "statement_date": st["statement_date"], "source_document": st["source_document"], "annual_premium": st["annual_premium"],
        "premium_years_left": st["premium_years_left"], "surrender_value": st["surrender_value"], "fund_value": st["fund_value"],
        "maturity_value": st["maturity_value"], "maturity_basis": st["maturity_basis"], "maturity_on": st["maturity_on"],
        "premiums_paid": st["premiums_paid"], "charges": charges_in_rupees(st), "continuing_return": found["continuing_return"]},
        "alternative": alt, "proceeds": link, "document": str(document).strip()[:300] if document else None,
        "recorded": [kept_view(r) for r in kept[:10]]}
    out["message"] = _message(out, markets_money(firm))
    return out


def markets_money(firm: Firm):
    from app.aurea_core import markets

    return markets.money_for(firm)


def _message(v: dict, say) -> str:
    p, a = v["policy"], v["alternative"]
    head = f"{p['person']}'s {p['product_label'].lower()} policy with {p['provider']}"
    c = p["charges"]
    if c is None:
        charges = "an endowment states no charge lines here"
    elif c["status"] == "not_recorded":
        charges = "its charge lines are not recorded"
    else:
        charges = (f"its stated charges come to {say(c['yearly'])} a year on the premium and fund value the statement gives"
                   if c["yearly"] is not None else "its charges cannot be put in rupees from what is on file")
        if not c["complete"]:
            charges += ", not every charge stated is worked or recorded"
    if a["state"] != "assessed":
        return f"{head}: {charges}. The term-plus-fund path is not assessed: {a['short']} The term premium and the fund return are the adviser's own, {STATED}."
    stated = a["stated"]
    lvl = f"{a['level_return'] * 100:.2f}%" if a["level_return"] is not None else "not found"
    return (f"{head}: {charges}. A term policy at {say(stated['term_premium'])} a year with the rest in a fund at {stated['fund_return_percent']:g}% "
            f"({STATED}) ends at {say(a['fund_value_at_maturity'])} on {a['policy_benefit']['on']}, against the policy's {a['policy_benefit']['basis']} "
            f"benefit of {say(a['policy_benefit']['amount'])}: {a['gap_reading']} by {say(abs(a['gap']))}. The fund return at which they end level is {lvl}. "
            "Tax is not worked out and nothing is recommended.")


# ── Recording ─────────────────────────────────────────────────────────────────

async def prepare(session: AsyncSession, firm_id: uuid.UUID, *, role: str | None, **terms) -> dict:
    """Everything recording would refuse, refused without writing."""
    if role is None or str(role) not in RECORDERS:
        raise UnbundlingError(REFUSED_ROLE)
    firm = await session.get(Firm, firm_id)
    if not health_cover.applies(firm):
        raise UnbundlingError(NOT_INDIA)
    if terms.get("policy_id") in (None, ""):
        raise UnbundlingError("Name the policy, from read_policy_values.")
    missing = [label for key, label in (("term_premium", "the term policy's yearly premium"), ("term_cover", "the cover it quotes"),
                                        ("fund_return_percent", "the yearly fund return")) if terms.get(key) in (None, "")]
    if missing:
        raise UnbundlingError("State " + ", ".join(missing) + ": each is the adviser's own, from a quote or a note, and none is supplied here.")
    source = str(terms.get("document") or "").strip()
    if len(source) < 5:
        raise UnbundlingError("Say what the term quote and the fund return come from: the quote, the note or the factsheet.")
    view = await comparison(session, firm_id, **{k: terms.get(k) for k in TERM_KEYS})
    if view["alternative"]["state"] != "assessed":
        raise UnbundlingError(view["alternative"]["short"] + " Nothing is kept until the comparison can be worked.")
    prior = (await _kept(session, firm_id, policy_id=uuid.UUID(view["policy"]["policy_id"])))[:1]
    view["document"] = source[:300]
    return {"view": view, "firm": firm, "document": source[:300], "today": firm_time.today(firm),
            "version": (prior[0].version if prior else 0) + 1}


async def record(session: AsyncSession, firm_id: uuid.UUID, *, recorded_by: str, role: str | None, **terms) -> dict:
    """Keep the comparison with its inputs. Edits nothing, moves no money, changes no SIP and sends nothing."""
    ready = await prepare(session, firm_id, role=role, **terms)
    view = ready["view"]
    shown = {k: v for k, v in view.items() if k not in ("recorded", "can_record", "sips", "candidates")}
    a = view["alternative"]["stated"]
    row = UnbundlingComparison(
        created_at=utcnow(), firm_id=firm_id, household_id=uuid.UUID(view["household_id"]), policy_id=uuid.UUID(view["policy"]["policy_id"]),
        statement_id=uuid.UUID(view["policy"]["statement_id"]), version=ready["version"], recorded_on=ready["today"],
        term_premium=a["term_premium"], term_cover=a["term_cover"], fund_return_percent=a["fund_return_percent"], document=ready["document"],
        sip_id=uuid.UUID(str(terms["sip_id"])) if terms.get("sip_id") not in (None, "") else None, comparison=shown, recorded_by=recorded_by[:200], recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="unbundling_comparison_recorded", actor=recorded_by, content={
        "comparison_id": str(row.id), "policy_id": str(row.policy_id), "statement_id": str(row.statement_id), "version": row.version,
        "term_premium": float(row.term_premium), "fund_return_percent": float(row.fund_return_percent), "label": STATED,
        "gap": view["alternative"]["gap"], "sip_id": str(row.sip_id) if row.sip_id else None, "document": row.document})
    return kept_view(row)


async def kept_for_firm(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """What is kept across the firm, newest first, for the staff view."""
    firm = await session.get(Firm, firm_id)
    rows = await _kept(session, firm_id)
    return {"applies": health_cover.applies(firm), "currency": firm.base_currency, "as_of": firm_time.today(firm).isoformat(),
            "recorded": [{**kept_view(r), "household_id": str(r.household_id)} for r in rows[:50]], "recommends": "nothing"}
