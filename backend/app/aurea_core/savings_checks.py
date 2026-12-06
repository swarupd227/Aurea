"""Small-savings caps, Sukanya eligibility and the deposit insurer's limit, read against what a person recorded (B-540, L200-6 section 6).

`india_savings.py` lays out each scheme with its rule; this reads the rule against the household's own records:

  caps         a deposit into a PPF, Sukanya or SCSS account is recorded from its passbook (`record_contribution`). PPF is read per person
               per financial year, Sukanya per account per financial year, SCSS across every account of one person (a total, not a year).
               NSC has no limit. A year with no deposit recorded is "not assessed": no record does not mean no deposit was made.
  Sukanya      the age condition is read from the child's recorded date of birth (a girl child, account opened before ten). The girl-child
               condition is a fact a person states from the birth certificate; nothing here works it out, and with none stated it is "not assessed".
               A check that failed is recorded as such (`record_ssy_consideration`), and the latest record for a child stands.
  deposit insurer  bank deposits recorded as held-away lines are grouped per bank and per depositor (a person's own capacity, or the joint one)
               and read against the insurer's limit (a `law_figures` row, assumed and not reviewed). A joint account's shares are not recorded, so
               the joint capacity is shown as a total only. Banks are matched on the name as recorded, case and spaces ignored.

Nothing here moves money, changes a holding or recommends where to put it. A figure over a cap is shown, because the deposit was made:
what the scheme does with the excess is the passbook's to say.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, india_savings, law_figures, markets
from app.models.graph import Household, Person
from app.models.held_away import HeldAwayHolding
from app.models.savings_checks import SavingsContribution, SsyConsideration
from app.models.tenant import Firm
from app.core.db import utcnow
from app.provenance import ledger

RECORDERS = india_savings.RECORDERS
SSY_AGE = 10
# kind: (cap's law figure, how it is counted). NSC has no cap in the scheme's rules as laid out here.
CAPS = {"ppf": ("in_ppf_annual_cap", "person_year"), "ssy": ("in_ssy_annual_cap", "account_year"), "scss": ("in_scss_deposit_cap", "person_total")}
LABELS = {"ppf": "Public Provident Fund", "ssy": "Sukanya Samriddhi Account", "scss": "Senior Citizens' Savings Scheme"}
BASIS = {"person_year": "per person, per financial year", "account_year": "per account, per financial year", "person_total": "per person, across every account"}
OUTCOMES = {"ineligible": "Considered and ineligible", "not_opened": "Considered and not opened", "opened": "Opened"}
NOT_ON_FILE = "No deposit recorded does not mean none was made."
NOT_MODELLED = ["a minor's account counted with the guardian's PPF limit", "a deposit refunded for being over the limit",
                "which institutions the deposit insurer covers and how a merged bank's deposits add", "a joint account's shares"]


class CheckError(ValueError):
    """This cannot be recorded, with the reason."""


def _uuid(value, label: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise CheckError(f"Give {label} as an id from the client's page.")


def _day(value, label: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (ValueError, TypeError):
        raise CheckError(f"Give {label} as YYYY-MM-DD.")


def _add_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


def _text(value, label: str, least: int = 1) -> str:
    out = str(value or "").strip()
    if len(out) < least:
        raise CheckError(f"Give {label}.")
    return out


def _year_of(firm: Firm, day: date) -> dict:
    return markets.tax_year(markets.for_firm(firm), day)


def _guard(firm: Firm, role) -> None:
    if not india_savings.applies(firm):
        raise CheckError("These checks are made for an Indian firm.")
    if role not in RECORDERS:
        raise CheckError("An adviser, paraplanner or operations records this, from the passbook or the document.")


async def _household(session: AsyncSession, firm: Firm, household_id) -> Household:
    h = await session.get(Household, _uuid(household_id, "the household"))
    if h is None or h.firm_id != firm.id:
        raise CheckError("Household not found in this firm.")
    return h


async def _person(session: AsyncSession, firm: Firm, household: Household, person_id, label: str) -> Person:
    p = await session.get(Person, _uuid(person_id, label))
    if p is None or p.firm_id != firm.id or p.household_id != household.id:
        raise CheckError(f"{label.capitalize()} is not in this household.")
    return p


# ── Caps ────────────────────────────────────────────────────────────────────

async def _entries(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID | None = None) -> list[SavingsContribution]:
    stmt = select(SavingsContribution).where(SavingsContribution.firm_id == firm_id)
    if household_id is not None:
        stmt = stmt.where(SavingsContribution.household_id == household_id)
    rows = list((await session.execute(stmt.order_by(SavingsContribution.paid_on, SavingsContribution.created_at))).scalars().all())
    reversed_ids = {r.reverses_id for r in rows if r.reverses_id}
    return [r for r in rows if r.reverses_id is None and r.id not in reversed_ids]


def _count_key(entry: SavingsContribution, how: str, firm: Firm) -> tuple:
    year = _year_of(firm, entry.paid_on)["label"]
    if how == "person_year":
        return (entry.person_id, year)
    if how == "account_year":
        return (entry.person_id, (entry.account_label or "").strip().lower(), entry.beneficiary_id, year)
    return (entry.person_id,)


def _standing(entries: list[SavingsContribution], kind: str, firm: Firm, key: tuple) -> float:
    how = CAPS[kind][1]
    return round(sum(float(e.amount) for e in entries if e.kind == kind and _count_key(e, how, firm) == key), 2)


def _cap_row(firm: Firm, today: date, kind: str, total: float, key_label: str, who: str, detail: dict) -> dict:
    cap = law_figures.value(CAPS[kind][0])
    return {"kind": kind, "label": LABELS[kind], "who": who, "scope": key_label, "basis": BASIS[CAPS[kind][1]], "recorded": total, "cap": cap,
            "headroom": round(max(cap - total, 0), 2), "over_by": round(max(total - cap, 0), 2), "state": "over" if total > cap + 0.005 else "within", **detail}


async def prepare_contribution(session: AsyncSession, firm: Firm, role, *, household_id, person_id, document, kind=None, paid_on=None, amount=None,
                               account_label=None, beneficiary_id=None, reverses_id=None, reason=None) -> dict:
    _guard(firm, role)
    k = str(kind or "").strip().lower()
    if k == "nsc":
        raise CheckError("A National Savings Certificate has no yearly limit here, so there is no deposit to read against one.")
    if k not in CAPS:
        raise CheckError(f"The scheme is one of: {', '.join(CAPS)}.")
    household = await _household(session, firm, household_id)
    person = await _person(session, firm, household, person_id, "the depositor")
    today = firm_time.today(firm)
    source = _text(document, "the passbook or statement and where it is filed", 5)
    label = (account_label or "").strip() or None
    beneficiary = None
    if k == "ssy":
        if not label:
            raise CheckError("Give the account as the passbook labels it: a Sukanya limit is read for each account.")
        if beneficiary_id in (None, ""):
            raise CheckError("Give the child the Sukanya account is in the name of.")
        beneficiary = await _person(session, firm, household, beneficiary_id, "the child")
    reverses = None
    if reverses_id not in (None, ""):
        reverses = await session.get(SavingsContribution, _uuid(reverses_id, "the deposit to reverse"))
        if reverses is None or reverses.firm_id != firm.id or reverses.household_id != household.id:
            raise CheckError("That deposit is not on file for this household.")
        if reverses.reverses_id is not None:
            raise CheckError("That entry is itself a reversal.")
        if any(e.reverses_id == reverses.id for e in (await session.execute(
                select(SavingsContribution).where(SavingsContribution.reverses_id == reverses.id))).scalars().all()):
            raise CheckError("That deposit has already been reversed.")
        the_reason = _text(reason, "why the deposit is reversed", 5)
        value, paid, k = float(reverses.amount), reverses.paid_on, reverses.kind
        person = await session.get(Person, reverses.person_id)
        label, beneficiary = reverses.account_label, (await session.get(Person, reverses.beneficiary_id) if reverses.beneficiary_id else None)
    else:
        the_reason = (reason or "").strip() or None
        try:
            value = float(str(amount).replace(",", ""))
        except (ValueError, TypeError):
            raise CheckError("The amount is a number, as the passbook states it.")
        if value <= 0:
            raise CheckError("The amount is above zero. To take a deposit back out, reverse it with the reason.")
        paid = _day(paid_on, "the day the deposit was made")
        if paid > today:
            raise CheckError("A deposit that has not been made yet is not recorded.")
    entries = await _entries(session, firm.id, household.id)
    # The reading after this entry: a reversal leaves its original out, a deposit joins the rest.
    others = [e for e in entries if reverses is None or e.id != reverses.id]
    probe = SavingsContribution(firm_id=firm.id, household_id=household.id, person_id=person.id, beneficiary_id=beneficiary.id if beneficiary else None,
                                kind=k, account_label=label, paid_on=paid, amount=0 if reverses else value, source_document=source, recorded_by="")
    pool = others + ([] if reverses else [probe])
    key = _count_key(probe, CAPS[k][1], firm)
    total = _standing(pool, k, firm, key)
    year = _year_of(firm, paid)["label"]
    after = _cap_row(firm, today, k, total, year if CAPS[k][1] != "person_total" else "all years", person.full_name, {"account": label})
    return {"household": household, "person": person, "beneficiary": beneficiary, "kind": k, "label": LABELS[k], "paid_on": paid, "amount": value,
            "account_label": label, "document": source, "reverses": reverses, "reason": the_reason, "after": after, "year": year}


async def record_contribution(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_contribution(session, firm, role, **terms)
    row = SavingsContribution(firm_id=firm.id, household_id=p["household"].id, person_id=p["person"].id, beneficiary_id=p["beneficiary"].id if p["beneficiary"] else None,
                              kind=p["kind"], account_label=p["account_label"], paid_on=p["paid_on"], amount=p["amount"], created_at=utcnow(),
                              reverses_id=p["reverses"].id if p["reverses"] else None, source_document=p["document"], reason=p["reason"], recorded_by=by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="savings_contribution_recorded", actor=by, content={
        "contribution_id": str(row.id), "household_id": str(row.household_id), "kind": row.kind, "amount": float(row.amount),
        "paid_on": row.paid_on.isoformat(), "reverses": str(row.reverses_id) if row.reverses_id else None})
    return {"id": str(row.id), "reversal": row.reverses_id is not None, "after": p["after"], "kind": row.kind, "label": p["label"],
            "household_id": str(row.household_id), "person": p["person"].full_name, "amount": float(row.amount), "paid_on": row.paid_on.isoformat()}


# ── Sukanya Samriddhi ───────────────────────────────────────────────────────

async def _considerations(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID | None = None) -> dict[uuid.UUID, SsyConsideration]:
    stmt = select(SsyConsideration).where(SsyConsideration.firm_id == firm_id)
    if household_id is not None:
        stmt = stmt.where(SsyConsideration.household_id == household_id)
    rows = (await session.execute(stmt.order_by(SsyConsideration.created_at))).scalars().all()
    return {r.person_id: r for r in rows}      # the latest row for a child stands


def ssy_check(person: Person, today: date, *, stated_girl: bool | None) -> dict:
    """Whether a child may open a Sukanya account, on the facts on file. `stated_girl` is what a person stated; never worked out."""
    law = law_figures.cited(["in_ssy_rule"], today)
    out = {"person_id": str(person.id), "person": person.full_name, "girl_child": stated_girl, "law": law,
           "rule": f"A girl child, with the account opened before the tenth birthday (law figure in_ssy_rule, assumed and not reviewed)."}
    if person.date_of_birth is None:
        return {**out, "status": "not_assessed", "date_of_birth": None, "age_condition": "not_assessed", "girl_condition": _girl(stated_girl),
                "said": "Not assessed: the child's date of birth is not on file, so the age condition cannot be read."}
    tenth = _add_years(person.date_of_birth, SSY_AGE)
    last_day = tenth - timedelta(days=1)
    age_met = today <= last_day
    out.update({"date_of_birth": person.date_of_birth.isoformat(), "tenth_birthday": tenth.isoformat(), "last_day_to_open": last_day.isoformat(),
                "age_condition": "met" if age_met else "not_met", "girl_condition": _girl(stated_girl)})
    if not age_met:
        return {**out, "status": "ineligible", "said": f"Ineligible: the child turned {SSY_AGE} on {tenth.isoformat()}, and an account is opened before that day."}
    if stated_girl is False:
        return {**out, "status": "ineligible", "said": "Ineligible: the child is stated not to be a girl child."}
    if stated_girl is True:
        return {**out, "status": "eligible", "said": f"Eligible on the facts stated: a girl child, and an account may be opened until {last_day.isoformat()}."}
    return {**out, "status": "age_met_girl_not_assessed",
            "said": f"The age condition is met until {last_day.isoformat()}. Whether this is a girl child is not on file: not assessed."}


def _girl(stated) -> str:
    return "not_assessed" if stated is None else ("stated_yes" if stated else "stated_no")


async def ssy_view(session: AsyncSession, firm: Firm, household_id: uuid.UUID, today: date) -> list[dict]:
    """Every member of a household under eighteen on file, or a next-gen member with no date of birth, with the check and the latest record."""
    people = (await session.execute(select(Person).where(Person.household_id == household_id, Person.firm_id == firm.id).order_by(Person.full_name))).scalars().all()
    considered = await _considerations(session, firm.id, household_id)
    out = []
    for p in people:
        record = considered.get(p.id)
        child = _add_years(p.date_of_birth, 18) > today if p.date_of_birth is not None else bool(p.is_next_gen)    # with no date, only a next-gen member
        if not child and record is None:
            continue
        check = ssy_check(p, today, stated_girl=record.girl_child if record else None)
        out.append({**check, "record": None if record is None else {
            "id": str(record.id), "outcome": record.outcome, "label": OUTCOMES[record.outcome], "document": record.source_document, "reason": record.reason,
            "recorded_by": record.recorded_by, "recorded_on": record.created_at.date().isoformat() if record.created_at else None,
            "check_then": record.check_result.get("status")}})
    return out


async def prepare_consideration(session: AsyncSession, firm: Firm, role, *, household_id, person_id, outcome, document, girl_child=None, reason=None) -> dict:
    _guard(firm, role)
    household = await _household(session, firm, household_id)
    child = await _person(session, firm, household, person_id, "the child")
    o = str(outcome or "").strip().lower()
    if o not in OUTCOMES:
        raise CheckError(f"The outcome is one of: {', '.join(OUTCOMES)}.")
    source = _text(document, "the birth certificate, application or note it rests on, and where it is filed", 5)
    if girl_child in (None, ""):
        stated = None
    elif isinstance(girl_child, bool):
        stated = girl_child
    else:
        word = str(girl_child).strip().lower()
        if word not in ("true", "false", "yes", "no"):
            raise CheckError("Say whether the child is a girl child, as the birth certificate states it: yes or no.")
        stated = word in ("true", "yes")
    previous = (await _considerations(session, firm.id, household.id)).get(child.id)
    if stated is None and previous is not None:
        stated = previous.girl_child      # a fact once stated stands until another is stated
    today = firm_time.today(firm)
    check = ssy_check(child, today, stated_girl=stated)
    why = (reason or "").strip() or None
    if o == "ineligible" and check["status"] != "ineligible":
        raise CheckError(f"The check does not say ineligible on these facts ({check['said']}). Record it as not opened, with the reason, or state the fact that makes it so.")
    if o == "opened" and check["status"] == "ineligible":
        raise CheckError(f"An account is not recorded as opened for a child the check finds ineligible: {check['said']}")
    if o in ("ineligible", "not_opened") and why is None:
        raise CheckError("Give the reason it was considered and not opened.")
    return {"household": household, "child": child, "outcome": o, "label": OUTCOMES[o], "girl_child": stated, "check": check, "document": source, "reason": why,
            "previous": previous}


async def record_consideration(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_consideration(session, firm, role, **terms)
    row = SsyConsideration(firm_id=firm.id, household_id=p["household"].id, person_id=p["child"].id, girl_child=p["girl_child"], outcome=p["outcome"],
                           created_at=utcnow(), check_result={k: v for k, v in p["check"].items() if k != "law"}, source_document=p["document"], reason=p["reason"], recorded_by=by)
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="ssy_consideration_recorded", actor=by, content={
        "consideration_id": str(row.id), "household_id": str(row.household_id), "person_id": str(row.person_id), "outcome": row.outcome,
        "check": p["check"]["status"]})
    return {"id": str(row.id), "household_id": str(row.household_id), "person": p["child"].full_name, "outcome": row.outcome, "label": p["label"],
            "check": {k: v for k, v in p["check"].items() if k != "law"}}


# ── The deposit insurer ─────────────────────────────────────────────────────

def _bank_key(name: str) -> str:
    return " ".join((name or "").lower().split())


async def deposit_insurance(session: AsyncSession, firm: Firm, household_id: uuid.UUID | None, today: date) -> dict:
    """Bank deposits recorded as held-away lines, per bank and depositor, read against the insurer's limit."""
    limit = law_figures.value("in_dicgc_limit")
    stmt = select(HeldAwayHolding).where(HeldAwayHolding.firm_id == firm.id, HeldAwayHolding.status == "current")
    if household_id is not None:
        stmt = stmt.where(HeldAwayHolding.household_id == household_id)
    rows = [r for r in (await session.execute(stmt)).scalars().all() if (r.attributes or {}).get("savings_kind") == "bank_deposit"]
    currency = firm.base_currency or "INR"
    left_out = [{"institution": r.institution, "account": r.account_label, "currency": r.currency, "value": float(r.value)} for r in rows if r.currency != currency]
    rows = [r for r in rows if r.currency == currency]
    people = {p.id: p for p in (await session.execute(select(Person).where(Person.id.in_({r.person_id for r in rows if r.person_id} or [uuid.uuid4()])))).scalars().all()}
    groups: dict[tuple, dict] = {}
    for r in rows:
        key = (r.household_id, _bank_key(r.institution), r.person_id)
        g = groups.setdefault(key, {"household_id": str(r.household_id), "bank": r.institution.strip(), "person_id": str(r.person_id) if r.person_id else None,
                                    "depositor": people[r.person_id].full_name if r.person_id in people else None, "accounts": [], "total": 0.0})
        g["accounts"].append({"account": r.account_label, "value": float(r.value), "value_on": r.value_on.isoformat(), "document": r.source_document})
        g["total"] = round(g["total"] + float(r.value), 2)
    readings = []
    for g in groups.values():
        joint = g["person_id"] is None
        over = round(max(g["total"] - limit, 0), 2)
        readings.append({**g, "capacity": "joint" if joint else "single", "limit": limit, "over_by": over, "headroom": round(max(limit - g["total"], 0), 2),
                         "state": "not_assessed" if joint and over else ("over" if over else "within"),
                         "said": ("Joint accounts: the holders' shares are not recorded, so what each is insured for is not assessed." if joint and over else None)})
    readings.sort(key=lambda r: (-r["total"], r["bank"]))
    by_bank: dict[tuple, float] = {}
    for g in groups.values():
        k = (g["household_id"], _bank_key(g["bank"]))
        by_bank[k] = by_bank.get(k, 0.0) + g["total"]
    all_deposits = sum(by_bank.values())
    banks = [{"household_id": hid, "bank": next(g["bank"] for g in groups.values() if (g["household_id"], _bank_key(g["bank"])) == (hid, b)),
              "total": round(v, 2), "share": round(v / all_deposits, 4) if all_deposits else None}
             for (hid, b), v in sorted(by_bank.items(), key=lambda kv: -kv[1])]
    return {"limit": limit, "law": law_figures.cited(["in_dicgc_limit"], today), "readings": readings, "banks": banks, "total": round(all_deposits, 2),
            "over": sum(1 for r in readings if r["state"] == "over"), "left_out": left_out,
            "note": "No bank deposit on file does not mean none is held. Banks are matched on the name as recorded; the figure is as the statement states it, interest to its date.",
            "not_modelled": NOT_MODELLED[2:]}


# ── The whole reading ───────────────────────────────────────────────────────

async def reading(session: AsyncSession, firm: Firm, household_id: uuid.UUID | None = None) -> dict:
    today = firm_time.today(firm)
    if not india_savings.applies(firm):
        return {"applies": False, "as_of": today.isoformat()}
    year = _year_of(firm, today)
    entries = await _entries(session, firm.id, household_id)
    people = {p.id: p for p in (await session.execute(select(Person).where(Person.id.in_({x for e in entries for x in (e.person_id, e.beneficiary_id) if x} or [uuid.uuid4()])))).scalars().all()}
    held = [l for l in await india_savings.lines(session, firm.id, household_id) if l.attributes["savings_kind"] in CAPS]
    held_people = {p.id: p for p in (await session.execute(select(Person).where(Person.id.in_({l.person_id for l in held if l.person_id} or [uuid.uuid4()])))).scalars().all()}
    caps: list[dict] = []
    seen: set[tuple] = set()
    for e in entries:
        how = CAPS[e.kind][1]
        key = (e.kind,) + _count_key(e, how, firm)
        if key in seen:
            continue
        seen.add(key)
        total = _standing(entries, e.kind, firm, key[1:])
        scope = "all years" if how == "person_total" else key[-1]
        who = people[e.person_id].full_name if e.person_id in people else "Someone not on file"
        caps.append(_cap_row(firm, today, e.kind, total, scope, who, {
            "household_id": str(e.household_id), "person_id": str(e.person_id), "account": e.account_label,
            "child": people[e.beneficiary_id].full_name if e.beneficiary_id in people else None, "this_year": scope == year["label"] or how == "person_total"}))
    # A scheme the household holds with no deposit on file for the year is said so, never read as zero.
    unassessed = []
    for l in held:
        kind = l.attributes["savings_kind"]
        how = CAPS[kind][1]
        has = any(e.kind == kind and e.person_id == l.person_id and (how == "person_total" or _year_of(firm, e.paid_on)["label"] == year["label"]) for e in entries)
        row = {"household_id": str(l.household_id), "kind": kind, "label": LABELS[kind], "institution": l.institution, "owner": held_people[l.person_id].full_name if l.person_id in held_people else None,
               "balance": float(l.value), "balance_on": l.value_on.isoformat()}
        if kind == "scss":
            cap = law_figures.value("in_scss_deposit_cap")
            if float(l.value) > cap:
                row["balance_note"] = ("The recorded balance is above the deposit limit. A balance includes interest and the limit is on deposits, "
                                       "so this is a prompt to read the passbook, not a finding.")
        if not has:
            row["state"] = "not_assessed"
            row["said"] = f"Not assessed: no deposit is recorded for {'this holder' if how == 'person_total' else 'the year ' + year['label']}. {NOT_ON_FILE}"
            unassessed.append(row)
        elif row.get("balance_note"):
            unassessed.append({**row, "state": "prompt"})
    ssy: list[dict] = []
    households = {household_id} if household_id else {l.household_id for l in held} | {e.household_id for e in entries}
    if household_id:
        ssy = await ssy_view(session, firm, household_id, today)
    return {"applies": True, "as_of": today.isoformat(), "year": year["label"], "year_ends": year["end"].isoformat(),
            "caps": caps, "cap_figures": law_figures.cited([v[0] for v in CAPS.values()], today), "no_limit": ["nsc"],
            "not_assessed": unassessed, "ssy": ssy, "deposit_insurance": await deposit_insurance(session, firm, household_id, today),
            "households": len(households), "not_on_file": NOT_ON_FILE, "not_modelled": NOT_MODELLED[:2],
            "note": "Read from what a person recorded from a passbook or a statement. A figure over a limit is shown, never corrected; nothing moves money."}
