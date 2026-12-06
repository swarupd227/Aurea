"""A debt scheme's maturity, modified duration and yield, and a goal's date laid against the funds that mature near it (B-545, India L200-6).

`scheme_facts.py` holds a scheme's debt kind and credit profile; this adds three facts a factsheet states and a person records, added and
never edited, each standing on its own (the latest document that states it, by the document's date and then by when it was recorded):

  maturity        the day the scheme or its portfolio matures. Nothing is read from a name ("Bharat Bond 2030"), a debt kind or a category.
  modified duration  in years, as the factsheet states it. Never worked out from a maturity or a credit profile.
  yield           a percent a year as the factsheet states it, with the document's own name for it. No yield to maturity is worked here,
                  because it needs a price and a portfolio nobody here quotes; the figure is the document's and is labelled so.

The ladder takes each goal's recorded date and lists the schemes with a maturity on file, nearest first, with the days between, whether the
scheme matures before or after the goal, and the recorded facts beside it. It is laid out and not advised on: it names a scheme only as a
product already on the firm's shelf, ranks nothing by return, picks nothing, and carries no likelihood (a goal's likelihood is only
`goal_tradeoff.likelihoods`). A goal with no date on file is "not assessed", and a scheme with no maturity on file is not on the ladder and is
counted. Whether holding to maturity fits a goal is a person's judgement: the ladder does not say it does, and it does not model the price
path or the tax of a sale before maturity.

Read API (firm_id is keyword-only where there is one):
    facts_of(session, firm_id=..., instrument_id=...)    DebtFacts, every fact None where nothing is on file
    standing(session, firm_id=...)                       {instrument_id: DebtFacts}
    ladder(session, firm, goals, held)                   the ladder for goals as the brain carries them
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets, scheme_facts
from app.core.db import utcnow
from app.models.debt_facts import DebtFact
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from app.provenance import ledger

LABELS = {"maturity_on": "Maturity", "modified_duration": "Modified duration", "stated_yield": "Stated yield"}
GROUPS = {"maturity_on": ("maturity_on",), "modified_duration": ("modified_duration",), "stated_yield": ("stated_yield", "yield_basis")}
DURATION_MAX, YIELD_MAX = 30.0, 30.0
NEAREST = 5          # how many schemes a goal lists: a display count, not a rule about what suits
NOT_MODELLED = [
    "A yield to maturity: it needs a price and a portfolio, and none is quoted here. The yield shown is the document's own figure",
    "A duration or a yield worked out from a maturity, a debt kind or a credit profile",
    "The price of a unit sold before maturity, and the tax on it",
    "Whether holding to maturity suits a goal: a person's judgement, under their licence",
    "A scheme data feed: a fact changes only when a person records a later document",
]
NOTE = "Laid out from what a person recorded, not advice: nothing is picked, ranked or worked out"


class DebtError(ValueError):
    """This cannot be recorded, with the reason."""


@dataclass(frozen=True)
class DebtFacts:
    instrument_id: uuid.UUID
    maturity_on: date | None = None
    modified_duration: float | None = None
    stated_yield: float | None = None
    yield_basis: str | None = None
    sources: dict = field(default_factory=dict)


async def history(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID | None = None) -> list[DebtFact]:
    stmt = select(DebtFact).where(DebtFact.firm_id == firm_id)
    if instrument_id is not None:
        stmt = stmt.where(DebtFact.instrument_id == instrument_id)
    return list((await session.execute(stmt.order_by(DebtFact.as_of, DebtFact.created_at, DebtFact.id))).scalars().all())


def _stand(instrument_id: uuid.UUID, rows: list[DebtFact]) -> DebtFacts:
    values: dict = {}
    sources: dict = {}
    for row in rows:        # oldest document first, so a later one that states a fact stands over it
        for lead, columns in GROUPS.items():
            if getattr(row, lead) is None:
                continue
            for column in columns:
                value = getattr(row, column)
                values[column] = float(value) if column in ("modified_duration", "stated_yield") and value is not None else value
            sources[lead] = scheme_facts.Source(row.document, row.as_of, row.recorded_by)
    return DebtFacts(instrument_id=instrument_id, sources=sources, **values)


async def standing(session: AsyncSession, *, firm_id: uuid.UUID) -> dict[uuid.UUID, DebtFacts]:
    grouped: dict[uuid.UUID, list[DebtFact]] = {}
    for row in await history(session, firm_id=firm_id):
        grouped.setdefault(row.instrument_id, []).append(row)
    return {i: _stand(i, rows) for i, rows in grouped.items()}


async def facts_of(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID) -> DebtFacts:
    return _stand(instrument_id, await history(session, firm_id=firm_id, instrument_id=instrument_id))


# -- Recording ---------------------------------------------------------------------------------------------------------

def _number(value, what: str, top: float, unit: str) -> float | None:
    if value in (None, ""):
        return None
    try:
        figure = float(str(value).replace(",", "").rstrip("%"))
    except ValueError:
        raise DebtError(f"Give the {what} as a number, {unit}, as the document states it.")
    if not 0 < figure <= top:
        raise DebtError(f"The {what} is above nothing and not above {top:g} {unit}: check the document and its unit.")
    return round(figure, 3)


def _day(value, what: str) -> date | None:
    if value in (None, ""):
        return None
    try:
        return value if isinstance(value, date) else date.fromisoformat(str(value))
    except ValueError:
        raise DebtError(f"Give the {what} as YYYY-MM-DD.")


async def prepare_facts(session: AsyncSession, firm: Firm, role, *, symbol: str | None = None, document: str | None = None, as_of=None,
                        maturity_on=None, modified_duration=None, stated_yield=None, yield_basis=None) -> dict:
    """Everything recording would refuse, refused without writing, and which facts would stand."""
    try:
        scheme_facts._may_record(firm, role)
        inst = await scheme_facts.find(session, firm_id=firm.id, ref=symbol)
        named = scheme_facts._document(document)
        today = firm_time.today(firm)
        day = scheme_facts._date(as_of, "document's date", today)
    except scheme_facts.SchemeError as exc:
        raise DebtError(str(exc))
    if day is None:
        raise DebtError("Give the document's date, YYYY-MM-DD.")
    if str(inst.asset_class) not in ("fixed_income", "cash", "multi_asset"):
        raise DebtError(f"{inst.symbol} is {str(inst.asset_class).replace('_', ' ')}, so it takes no maturity, duration or yield here.")
    values = {"maturity_on": _day(maturity_on, "maturity day"),
              "modified_duration": _number(modified_duration, "modified duration", DURATION_MAX, "years"),
              "stated_yield": _number(stated_yield, "stated yield", YIELD_MAX, "percent a year"),
              "yield_basis": scheme_facts._text(yield_basis, 120, "yield's name")}
    if values["maturity_on"] is not None and values["maturity_on"] <= day:
        raise DebtError("The maturity day is after the document's date: a scheme that has matured is not laid against a goal.")
    if values["yield_basis"] and values["stated_yield"] is None:
        raise DebtError("The yield's name goes with the yield figure: give both.")
    if values["stated_yield"] is not None and not values["yield_basis"]:
        raise DebtError("Name the yield as the document does (for example 'yield to maturity' or 'annualised portfolio YTM'): "
                        "nothing here works out which one it is.")
    facts = {k: v for k, v in values.items() if v is not None}
    if not any(k in facts for k in LABELS):
        raise DebtError("Record at least one fact the document states: a maturity day, a modified duration or a yield.")
    rows = await history(session, firm_id=firm.id, instrument_id=inst.id)
    before = _stand(inst.id, rows)
    outranked = [LABELS[k] for k in LABELS if k in facts and k in before.sources and before.sources[k].as_of > day]
    changes = [LABELS[k] for k in LABELS if k in facts and getattr(before, k) is not None and getattr(before, k) != facts[k]]
    return {"instrument": inst, "document": named, "as_of": day, "facts": facts, "before": before, "outranked": outranked, "changes": changes}


async def record_facts(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    ready = await prepare_facts(session, firm, role, **terms)
    inst, facts = ready["instrument"], ready["facts"]
    session.add(DebtFact(created_at=utcnow(), firm_id=firm.id, instrument_id=inst.id, as_of=ready["as_of"], document=ready["document"],
                         recorded_by=by, recorded_by_role=str(role), **facts))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="debt_facts_recorded", actor=by, content={
        "symbol": inst.symbol, "document": ready["document"], "as_of": ready["as_of"].isoformat(),
        **{k: v.isoformat() if isinstance(v, date) else v for k, v in facts.items()}})
    return ready


# -- Reading -------------------------------------------------------------------------------------------------------------

def _row(inst: Instrument, debt: DebtFacts | None, scheme: scheme_facts.SchemeFacts | None, today: date) -> dict:
    debt = debt or DebtFacts(inst.id)
    kind = scheme.debt_kind if scheme else None
    left = (debt.maturity_on - today).days if debt.maturity_on else None

    def src(key):
        s = debt.sources.get(key)
        return {"document": s.document, "as_of": s.as_of.isoformat()} if s else None

    return {"symbol": inst.symbol, "name": inst.name, "plan": scheme_facts.identity(inst)["plan"],
            "debt_kind": scheme_facts.DEBT_KINDS.get(kind) if kind else None,
            "maturity_on": debt.maturity_on.isoformat() if debt.maturity_on else None, "days_to_maturity": left,
            "matured": left is not None and left <= 0,
            "modified_duration": debt.modified_duration, "stated_yield": debt.stated_yield, "yield_basis": debt.yield_basis,
            "sources": {k: src(k) for k in LABELS}, "not_assessed": [LABELS[k] for k in LABELS if getattr(debt, k) is None],
            "suspended": bool(scheme and scheme.suspended)}


async def overview(session: AsyncSession, firm: Firm, symbol: str | None = None) -> dict:
    """The schemes with a debt fact on file, or one scheme, and the debt schemes with none."""
    today = firm_time.today(firm)
    if not scheme_facts.applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "schemes": []}
    debt, general = await standing(session, firm_id=firm.id), await scheme_facts.standing(session, firm_id=firm.id)
    if symbol:
        try:
            chosen = [await scheme_facts.find(session, firm_id=firm.id, ref=symbol)]
        except scheme_facts.SchemeError as exc:
            raise DebtError(str(exc))
    else:
        chosen = [i for i in await scheme_facts.schemes(session, firm_id=firm.id)
                  if i.id in debt or (general.get(i.id) and general[i.id].debt_kind == "target_maturity")]
    rows = [_row(i, debt.get(i.id), general.get(i.id), today) for i in chosen]
    return {"applies": True, "as_of": today.isoformat(), "schemes": rows, "no_maturity": sum(1 for r in rows if r["maturity_on"] is None),
            "not_modelled": NOT_MODELLED, "note": NOTE,
            "not_on_file": "A fact not recorded reads not assessed: it does not mean the document states none."}


def _goal_date(goal: dict) -> date | None:
    raw = goal.get("target_date")
    return date.fromisoformat(str(raw)[:10]) if raw else None


async def ladder(session: AsyncSession, firm: Firm, goals: list[dict], held: set[str]) -> dict:
    """Each goal's recorded date against the schemes with a maturity on file. No likelihood and no choice is made here."""
    today = firm_time.today(firm)
    if not scheme_facts.applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "goals": []}
    debt, general = await standing(session, firm_id=firm.id), await scheme_facts.standing(session, firm_id=firm.id)
    shelf = {i.id: i for i in await scheme_facts.schemes(session, firm_id=firm.id)}
    live = [_row(shelf[i], d, general.get(i), today) for i, d in debt.items() if i in shelf and d.maturity_on and d.maturity_on > today]
    matured = sum(1 for i, d in debt.items() if i in shelf and d.maturity_on and d.maturity_on <= today)
    out = []
    for goal in goals:
        day = _goal_date(goal)
        base = {"goal_id": goal.get("id"), "name": goal.get("name"), "kind": goal.get("kind"), "target_date": day.isoformat() if day else None}
        if day is None:
            out.append({**base, "status": "not_assessed", "why": "no_date", "funds": []})
            continue
        near = sorted(live, key=lambda r: abs((date.fromisoformat(r["maturity_on"]) - day).days))[:NEAREST]
        funds = []
        for r in near:
            gap = (date.fromisoformat(r["maturity_on"]) - day).days
            funds.append({**r, "gap_days": gap, "side": "on_date" if gap == 0 else "after_goal" if gap > 0 else "before_goal", "held": r["symbol"] in held})
        out.append({**base, "status": "assessed" if funds else "no_scheme", "funds": funds})
    return {"applies": True, "as_of": today.isoformat(), "goals": out, "matured_not_listed": matured, "nearest": NEAREST,
            "not_modelled": NOT_MODELLED, "note": NOTE}


async def ladder_of_household(session: AsyncSession, firm: Firm, household_id: uuid.UUID, goal_id: str | None = None) -> dict | None:
    from app.aurea_core.graph import household_brain

    brain = await household_brain(session, household_id, firm_id=firm.id)
    if brain is None:
        return None
    goals = [g for g in brain.get("goals", []) if not goal_id or str(g["id"]) == str(goal_id)]
    if goal_id and not goals:
        raise DebtError("That goal is not this household's.")
    held = {p["instrument"] for a in brain.get("accounts", []) for p in a.get("positions", [])}
    return {"household_id": str(household_id), "household": brain["household"]["name"], **await ladder(session, firm, goals, held)}
