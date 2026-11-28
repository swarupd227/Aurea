"""Model portfolios as versioned, committee-approved products (B-431).

A model starts ungoverned and keeps its direct edits (`platform_admin.set_model_targets`). Research or the portfolio
team may propose a version: the schemes it buys with their weights, its band, the planning assumptions it was built on
and the pack put to the committee. A different person of those roles approves it from the minutes
(`decision_rights.MODEL_GOVERNORS`). Approving writes the lines through to `target_allocation` and marks the model
governed: from then it changes only through another approved version, and cannot be deleted.

  - Versions and events are added and never edited. One version waits for a decision at a time.
  - The change class is worked from what differs from what stood, never typed.
  - A scheme the shelf has closed (or suspended, or not approved while only approved products are bought) cannot be a
    new line. A version that would put a follower over its capacity ceiling is refused, as a direct retarget is.
  - The vintage is the one on the assumption version named. None on file is said, never filled in.
  - A review is what a person recorded, with the figures as they stood; the next is due a quarter later.
  - Retiring records the plan and gives each follower's adviser a task. A different person records it retired, and not
    while any mandate follows it. Retiring moves no mandate, places no order and contacts no client: an adviser moves
    each follower (`move_mandate`, B-437).
  - The client's IPS still outranks any model (the rebalancer reads both).

Read API, for the code that works from approved versions (B-432, B-436, B-437, B-448):

  in_force(session, firm_id=, model_id=)          -> Approved | None   the version that stands
  for_mandate(session, firm_id=, mandate=)        -> Approved | None   the one a mandate is managed to
  approved_versions(session, firm_id=, model_id=) -> list[Approved]    oldest first
  approved_version(session, firm_id=, version_id=) -> Approved | None  by id (a campaign keeps this)
  followers(session, firm_id=, model_id=)         -> list[Mandate]     active, household still a client
  resolve_lines(session, firm, mandate, approved) -> list[Resolved]    each line in the plan the mandate's licence buys
  stamp(approved) / moved_on(session, firm_id=, mandate=, stamped=)    what a proposal carries, and why it is stale
  closed_to_new(session, firm_id=)                -> set[model id]     retiring or retired: no new follower
  coverage(session, firm)                         -> dict              assets inside approved versions, and the rest
  move_mandate(session, firm, actor, ...)         -> dict              an adviser puts one mandate on another model

An Approved carries its lines and the lines it replaced (`previous_lines`), and `class_weights_changed` and
`schemes_changed`, so a caller knows what moved without working it out again. The rebalancer buys a line's `substitute`
where the line cannot be bought (`scheme_lines.py`, B-432); a line's `band` is recorded and not acted on yet.
An approved version is put to its followers as a consented campaign by `model_campaign.py` (B-437).
"""
from __future__ import annotations

import calendar
import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.core.decision_rights import MODEL_GOVERNORS
from app.models.assumptions import AssumptionSetVersion
from app.models.engagement import Task
from app.models.governance import Recommendation
from app.models.enums import AgentKey, AssetClass, RecommendationStatus, TaskStatus, UserRole
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.identity import User
from app.models.model_governance import ModelVersion, ModelVersionEvent
from app.models.portfolio import Holding, Instrument, ModelPortfolio, TargetAllocation
from app.models.tenant import Firm
from app.provenance import ledger

REVIEW_MONTHS = 3                       # quarterly monitoring
REVIEW_TASK_SOURCE = "model_review"
RETIRE_TASK_SOURCE = "model_retirement"
DECISIONS = ("approve", "reject")
OUTCOMES = {"no_change": "No change", "change_needed": "Change needed"}
STEPS = ("retiring", "retired", "withdraw")
CHANGE_CLASSES = {"first_version": "First version", "allocation": "Asset allocation", "scheme": "Scheme change",
                  "terms": "Band, benchmark, role or substitute", "restatement": "Restated, nothing moved"}
RETIREMENT_KINDS = ("retiring", "retirement_withdrawn", "retired")
NOT_ENFORCED = ["A line's own band is recorded; the rebalancer works to the model's band."]
ROLE_MAX, PACK_MIN, PACK_MAX, DOCUMENT_MAX, REASON_MAX, LABEL_MAX = 40, 20, 4000, 300, 500, 24
WEIGHT_PLACES = 5                       # target_allocation holds five


class ModelError(ValueError):
    """This cannot be done to a model, with the reason."""


class NotAllowed(ModelError):
    """This person may not do it."""


# -- What a caller reads ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Line:
    asset_class: str
    target_weight: float
    instrument_id: uuid.UUID | None
    symbol: str | None
    name: str | None = None
    role: str | None = None
    substitute_id: uuid.UUID | None = None
    substitute_symbol: str | None = None
    band: float | None = None


@dataclass(frozen=True)
class Approved:
    model_id: uuid.UUID
    model_name: str
    version_id: uuid.UUID
    version: int
    label: str
    change_class: str
    class_weights_changed: bool
    schemes_changed: bool
    lines: tuple[Line, ...]
    previous_lines: tuple[Line, ...]
    drift_band: float
    benchmark_symbol: str | None
    assumption_version: int | None
    vintage: str | None
    approved_on: date
    approved_by: str
    proposed_by: str
    minutes_document: str
    demonstration: bool
    retiring: bool

    def class_weights(self) -> dict[str, float]:
        return _by_class(self.lines)


@dataclass(frozen=True)
class Resolved:
    """A line as one mandate buys it: the plan of the scheme its licence allows. None where no such plan is on file."""
    line: Line
    instrument_id: uuid.UUID | None
    symbol: str | None
    substitute_id: uuid.UUID | None
    substitute_symbol: str | None
    note: str | None = None


def _line(d: dict) -> Line:
    return Line(asset_class=d["asset_class"], target_weight=float(d["target_weight"]),
                instrument_id=uuid.UUID(d["instrument_id"]) if d.get("instrument_id") else None, symbol=d.get("symbol"),
                name=d.get("name"), role=d.get("role"),
                substitute_id=uuid.UUID(d["substitute_id"]) if d.get("substitute_id") else None,
                substitute_symbol=d.get("substitute_symbol"), band=d.get("band"))


def _by_class(lines) -> dict[str, float]:
    out: dict[str, float] = {}
    for l in lines:
        cls, w = (l.asset_class, l.target_weight) if isinstance(l, Line) else (l["asset_class"], l["target_weight"])
        out[cls] = round(out.get(cls, 0.0) + float(w), WEIGHT_PLACES)
    return out


def _add_months(day: date, months: int) -> date:
    y, m = divmod(day.month - 1 + months, 12)
    year, month = day.year + y, m + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _words(value, limit: int, what: str, *, least: int = 0) -> str | None:
    said = str(value or "").strip()
    if len(said) > limit:
        raise ModelError(f"Keep the {what} to {limit} characters.")
    if least and len(said) < least:
        raise ModelError(f"Give the {what} (at least {least} characters).")
    return said or None


def _day(value, what: str, today: date) -> date:
    if value in (None, ""):
        return today
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise ModelError(f"Give the {what} as YYYY-MM-DD.") from None


def _may_govern(actor: User, what: str) -> None:
    if actor.role not in MODEL_GOVERNORS:
        raise NotAllowed(f"The portfolio team or research {what} a model. No other role does, an administrator included.")


# -- Reading the record -----------------------------------------------------------------------------------------------

async def _model(session: AsyncSession, firm_id: uuid.UUID, model_id: uuid.UUID) -> ModelPortfolio:
    model = await session.get(ModelPortfolio, model_id)
    if model is None or model.firm_id != firm_id:
        raise ModelError("That model is not on this firm's books.")
    return model


async def find(session: AsyncSession, *, firm_id: uuid.UUID, ref) -> ModelPortfolio:
    """A model by its id or its name, when exactly one matches."""
    said = " ".join(str(ref or "").split())
    if not said:
        raise ModelError("Name the model.")
    rows = list((await session.execute(select(ModelPortfolio).where(ModelPortfolio.firm_id == firm_id)
                                       .order_by(ModelPortfolio.name))).scalars().all())
    hits = [m for m in rows if str(m.id) == said] or [m for m in rows if m.name.lower() == said.lower()] \
        or [m for m in rows if said.lower() in m.name.lower()]
    if len(hits) == 1:
        return hits[0]
    names = ", ".join(m.name for m in (hits or rows)[:8]) or "none"
    raise ModelError(f"'{said}' {'names more than one model' if hits else 'is no model here'}. Models: {names}.")


async def _versions(session: AsyncSession, firm_id: uuid.UUID, model_id: uuid.UUID) -> list[ModelVersion]:
    return list((await session.execute(select(ModelVersion).where(
        ModelVersion.firm_id == firm_id, ModelVersion.model_id == model_id).order_by(ModelVersion.version))).scalars().all())


async def _events(session: AsyncSession, firm_id: uuid.UUID, model_id: uuid.UUID) -> list[ModelVersionEvent]:
    return list((await session.execute(select(ModelVersionEvent).where(
        ModelVersionEvent.firm_id == firm_id, ModelVersionEvent.model_id == model_id)
        .order_by(ModelVersionEvent.seq))).scalars().all())


def _decisions(events) -> dict[uuid.UUID, ModelVersionEvent]:
    return {e.version_id: e for e in events if e.kind in ("approved", "rejected")}


def _pending(versions, events) -> ModelVersion | None:
    decided = _decisions(events)
    return next((v for v in reversed(versions) if v.id not in decided), None)


def _standing(versions, events) -> tuple[ModelVersion, ModelVersionEvent] | None:
    decided = _decisions(events)
    for v in reversed(versions):
        if v.id in decided and decided[v.id].kind == "approved":
            return v, decided[v.id]
    return None


def _retirement(events) -> ModelVersionEvent | None:
    """The retirement plan that stands: the last retirement step, where it is a plan and not withdrawn or completed."""
    last = next((e for e in reversed(events) if e.kind in RETIREMENT_KINDS), None)
    return last if last is not None and last.kind == "retiring" else None


def _state(model: ModelPortfolio, events) -> str:
    if model.retired_on:
        return "retired"
    if _retirement(events):
        return "retiring"
    return "governed" if model.governed else "ungoverned"


def _approved(model: ModelPortfolio, v: ModelVersion, decided: ModelVersionEvent, events) -> Approved:
    return Approved(
        model_id=model.id, model_name=model.name, version_id=v.id, version=v.version, label=v.label, change_class=v.change_class,
        class_weights_changed=bool((v.changes or {}).get("class_weights")), schemes_changed=bool((v.changes or {}).get("schemes")),
        lines=tuple(_line(l) for l in v.lines or []), previous_lines=tuple(_line(l) for l in v.previous_lines or []),
        drift_band=float(v.drift_band), benchmark_symbol=v.benchmark_symbol, assumption_version=v.assumption_version,
        vintage=v.vintage, approved_on=decided.happened_on, approved_by=decided.by_name, proposed_by=v.proposed_by_name,
        minutes_document=decided.document or "", demonstration=v.demonstration, retiring=_retirement(events) is not None)


async def approved_versions(session: AsyncSession, *, firm_id: uuid.UUID, model_id: uuid.UUID) -> list[Approved]:
    """Every approved version of a model, oldest first."""
    model = await _model(session, firm_id, model_id)
    versions, events = await _versions(session, firm_id, model_id), await _events(session, firm_id, model_id)
    decided = _decisions(events)
    return [_approved(model, v, decided[v.id], events) for v in versions if v.id in decided and decided[v.id].kind == "approved"]


async def in_force(session: AsyncSession, *, firm_id: uuid.UUID, model_id: uuid.UUID) -> Approved | None:
    """The approved version that stands, or None for an ungoverned model."""
    model = await session.get(ModelPortfolio, model_id)
    if model is None or model.firm_id != firm_id or not model.governed:
        return None
    got = await approved_versions(session, firm_id=firm_id, model_id=model_id)
    return got[-1] if got else None


async def approved_version(session: AsyncSession, *, firm_id: uuid.UUID, version_id: uuid.UUID) -> Approved | None:
    row = await session.get(ModelVersion, version_id)
    if row is None or row.firm_id != firm_id:
        return None
    return next((a for a in await approved_versions(session, firm_id=firm_id, model_id=row.model_id) if a.version_id == version_id), None)


async def for_mandate(session: AsyncSession, *, firm_id: uuid.UUID, mandate: Mandate) -> Approved | None:
    if mandate is None or mandate.firm_id != firm_id or mandate.model_portfolio_id is None:
        return None
    return await in_force(session, firm_id=firm_id, model_id=mandate.model_portfolio_id)


async def _households(session: AsyncSession, firm_id: uuid.UUID, mandates: list[Mandate]) -> dict[uuid.UUID, Household]:
    """Mandate id -> the household that owns it."""
    people = {i: h for i, h in (await session.execute(select(Person.id, Person.household_id).where(Person.firm_id == firm_id))).all()}
    entities = {i: h for i, h in (await session.execute(select(LegalEntity.id, LegalEntity.household_id).where(
        LegalEntity.firm_id == firm_id))).all()}
    homes = {h.id: h for h in (await session.execute(select(Household).where(Household.firm_id == firm_id))).scalars().all()}
    out = {}
    for m in mandates:
        owner = people.get(m.person_id) if m.person_id else entities.get(m.entity_id)
        if owner in homes:
            out[m.id] = homes[owner]
    return out


async def _clients_mandates(session: AsyncSession, firm_id: uuid.UUID) -> tuple[list[Mandate], dict]:
    """Every active mandate of a household that is still a client, with its household."""
    rows = list((await session.execute(select(Mandate).where(Mandate.firm_id == firm_id, Mandate.is_active.is_(True))
                                       .order_by(Mandate.name))).scalars().all())
    homes = await _households(session, firm_id, rows)
    return [m for m in rows if not (m.id in homes and homes[m.id].left_on)], homes


async def followers(session: AsyncSession, *, firm_id: uuid.UUID, model_id: uuid.UUID) -> list[Mandate]:
    """The active mandates managed to a model, of households that are still clients."""
    return [m for m in (await _clients_mandates(session, firm_id))[0] if m.model_portfolio_id == model_id]


async def closed_to_new(session: AsyncSession, *, firm_id: uuid.UUID) -> set[uuid.UUID]:
    """The models no new mandate is put on: retired, or with a retirement plan standing."""
    rows = (await session.execute(select(ModelVersionEvent).where(
        ModelVersionEvent.firm_id == firm_id, ModelVersionEvent.kind.in_(RETIREMENT_KINDS))
        .order_by(ModelVersionEvent.seq))).scalars().all()
    last = {e.model_id: e.kind for e in rows}
    retired = (await session.execute(select(ModelPortfolio.id).where(
        ModelPortfolio.firm_id == firm_id, ModelPortfolio.retired_on.is_not(None)))).scalars().all()
    return {m for m, kind in last.items() if kind == "retiring"} | set(retired)


def stamp(approved: Approved | None) -> dict | None:
    """What a proposal carries, so it says which version it was worked to and approving it can tell whether that moved."""
    if approved is None:
        return None
    return {"model_id": str(approved.model_id), "model": approved.model_name, "version_id": str(approved.version_id),
            "version": approved.version, "label": approved.label, "vintage": approved.vintage,
            "approved_on": approved.approved_on.isoformat(), "demonstration": approved.demonstration}


async def moved_on(session: AsyncSession, *, firm_id: uuid.UUID, mandate: Mandate, stamped: dict | None) -> str | None:
    """Why a proposal's model version is no longer the one the mandate is managed to. None where it still is, and
    where the model was ungoverned then and is now."""
    now = await for_mandate(session, firm_id=firm_id, mandate=mandate)
    was = (stamped or {}).get("version_id")
    if (str(now.version_id) if now else None) == was:
        return None
    if now is None:
        return (f"the mandate is no longer managed to {(stamped or {}).get('model')} {(stamped or {}).get('label')}, "
                "which this was proposed on")
    worked = f"{stamped.get('model')} {stamped.get('label')}" if stamped else "no approved version"
    return f"the mandate is now managed to {now.model_name} {now.label}, and this was worked to {worked}"


async def refusal(session: AsyncSession, firm: Firm, rec) -> str | None:
    """Why a rebalancing proposal may not be approved: its model version has moved since it was worked out."""
    if str(rec.agent_key) != AgentKey.DRIFT_REBALANCING.value or rec.subject_type != "mandate" or not rec.subject_id:
        return None
    if not (rec.payload or {}).get("order_set"):
        return None
    mandate = await session.get(Mandate, rec.subject_id)
    if mandate is None or mandate.firm_id != firm.id:
        return None
    why = await moved_on(session, firm_id=firm.id, mandate=mandate, stamped=(rec.payload or {}).get("model_version"))
    return f"Nothing was approved: {why}. Run the rebalancer again for a fresh set." if why else None


# -- The plan a mandate buys ------------------------------------------------------------------------------------------

def option_of(instrument: Instrument) -> str | None:
    """Growth or IDCW, where the scheme's name says."""
    name = (instrument.name or "").lower()
    return "idcw" if "idcw" in name or "dividend" in name else "growth" if "growth" in name else None


def plan_of_scheme(instrument: Instrument, licence, instruments) -> tuple[Instrument | None, str | None]:
    """The plan of this line's scheme the licence buys: the line's own where it may, else the one sibling plan on file
    with the same scheme and option. None, with why, where there is not exactly one."""
    tags = instrument.values_tags or {}
    plan = tags.get("fund_plan")
    if licence is None or not plan or plan in licence.fund_plans:
        return instrument, None
    wanted = " or ".join(licence.fund_plans)
    scheme = str(tags.get("scheme") or "").strip().lower()
    same = [i for i in instruments if i.id != instrument.id and scheme
            and str((i.values_tags or {}).get("scheme") or "").strip().lower() == scheme
            and (i.values_tags or {}).get("fund_plan") in licence.fund_plans and str(i.asset_class) == str(instrument.asset_class)]
    if len(same) > 1:
        same = [i for i in same if option_of(i) == option_of(instrument)]
    if len(same) == 1:
        return same[0], f"the {(same[0].values_tags or {}).get('fund_plan')} plan, which the {licence.name} licence buys"
    return None, f"no single {wanted} plan of this scheme is on file for the {licence.name} licence"


async def resolve_lines(session: AsyncSession, firm: Firm, mandate: Mandate, approved: Approved) -> list[Resolved]:
    """Each line of an approved version as this mandate would buy it."""
    from app.aurea_core import licences

    licence = licences.track_for(firm, mandate)
    instruments = list((await session.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all())
    by_id = {i.id: i for i in instruments}
    out = []
    for line in approved.lines:
        got, note = plan_of_scheme(by_id[line.instrument_id], licence, instruments) if line.instrument_id in by_id else (None, None)
        sub, _ = plan_of_scheme(by_id[line.substitute_id], licence, instruments) if line.substitute_id in by_id else (None, None)
        out.append(Resolved(line=line, instrument_id=got.id if got else None, symbol=got.symbol if got else None,
                            substitute_id=sub.id if sub else None, substitute_symbol=sub.symbol if sub else None, note=note))
    return out


# -- Direct edits ------------------------------------------------------------------------------------------------------

async def edit_refusal(session: AsyncSession, model: ModelPortfolio) -> str | None:
    """Why a governed model may not be edited directly. None for an ungoverned one, which keeps its direct edits."""
    if not model.governed:
        return None
    stands = await in_force(session, firm_id=model.firm_id, model_id=model.id)
    return (f"{model.name} is a governed model ({stands.label if stands else 'approved'}). It changes only through a new version "
            "that the portfolio team or research proposes and a different person of those roles approves.")


async def delete_refusal(session: AsyncSession, model: ModelPortfolio) -> str | None:
    """A model with any version on record is not deleted: deleting it would delete the record."""
    if not await _versions(session, model.firm_id, model.id):
        return None
    return (f"{model.name} has versions and minutes on record, so it is not deleted. A governed model is retired instead.")


# -- Lines a person proposes -------------------------------------------------------------------------------------------

async def _live_lines(session: AsyncSession, model: ModelPortfolio) -> list[dict]:
    rows = (await session.execute(select(TargetAllocation).where(TargetAllocation.model_id == model.id))).scalars().all()
    ids = [r.instrument_id for r in rows if r.instrument_id]
    named = {i.id: i for i in (await session.execute(select(Instrument).where(
        Instrument.firm_id == model.firm_id, Instrument.id.in_(ids)))).scalars().all()} if ids else {}
    out = [{"asset_class": str(r.asset_class), "target_weight": round(float(r.target_weight), WEIGHT_PLACES),
            "instrument_id": str(r.instrument_id) if r.instrument_id else None,
            "symbol": named[r.instrument_id].symbol if r.instrument_id in named else None,
            "name": named[r.instrument_id].name if r.instrument_id in named else None,
            "role": None, "substitute_id": None, "substitute_symbol": None, "band": None} for r in rows]
    return _ordered(out)


def _ordered(lines: list[dict]) -> list[dict]:
    return sorted(lines, key=lambda l: (l["asset_class"], -l["target_weight"], l.get("symbol") or ""))


def _fraction(value, what: str) -> float:
    try:
        got = float(value)
    except (TypeError, ValueError):
        raise ModelError(f"The {what} is a fraction, like 0.05 for 5%.") from None
    if not 0 < got <= 1:
        raise ModelError(f"The {what} is a fraction above 0 and at most 1 (0.05 for 5%).")
    return round(got, WEIGHT_PLACES)


def _same_key(line: dict) -> tuple:
    return line["asset_class"], line.get("instrument_id")


async def _lines(session: AsyncSession, firm: Firm, raw: list | None, previous: list[dict]) -> list[dict]:
    """The lines a version would hold. With none given, what stands. A line names the scheme it buys (cash alone may
    name none). A role, substitute or band left out is carried from the same scheme's line that stands; "none" clears it."""
    classes = {a.value for a in AssetClass}
    instruments = list((await session.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all())
    by_symbol = {i.symbol.upper(): i for i in instruments}
    by_id = {str(i.id): i for i in instruments}

    def instrument(symbol: str) -> Instrument:
        got = by_symbol.get(symbol.upper())
        if got is None:
            raise ModelError(f"No instrument with the symbol {symbol} is on this firm's books.")
        return got

    if raw is None:
        raw = [{"asset_class": l["asset_class"], "target_weight": l["target_weight"],
                "symbol": by_id[l["instrument_id"]].symbol if l.get("instrument_id") in by_id else None} for l in previous]
    if not raw:
        raise ModelError("A version has at least one line: the scheme, and its weight.")
    kept = {_same_key(l): l for l in previous}
    out: list[dict] = []
    seen: set = set()
    for t in raw:
        if not isinstance(t, dict):
            raise ModelError("Each line is {symbol, target_weight} with an optional asset_class, role, substitute and band.")
        symbol = str(t.get("symbol") or "").strip()
        cls = str(t.get("asset_class") or "").strip().lower()
        inst = instrument(symbol) if symbol else None
        if inst is not None:
            if cls and cls != str(inst.asset_class):
                raise ModelError(f"{inst.symbol} is {str(inst.asset_class).replace('_', ' ')} on file, not {cls.replace('_', ' ')}.")
            cls = str(inst.asset_class)
        if cls not in classes:
            raise ModelError(f"'{cls}' is not an asset class. Classes: {', '.join(sorted(classes))}.")
        if inst is None and cls != "cash":
            raise ModelError(f"Name the scheme the {cls.replace('_', ' ')} line buys. Only a cash line may name none.")
        weight = _fraction(t.get("target_weight"), "target weight")
        key = (cls, str(inst.id) if inst else None)
        if key[1] in seen or (key[1] is None and key in {_same_key(l) for l in out}):
            raise ModelError(f"{inst.symbol if inst else cls} is given twice. Give one line per scheme.")
        if key[1]:
            seen.add(key[1])
        before = kept.get(key) or {}
        said_role = t.get("role")
        role = before.get("role") if said_role in (None, "") else None if str(said_role).strip().lower() == "none" \
            else _words(said_role, ROLE_MAX, "role")
        said_sub = str(t.get("substitute") or "").strip()
        if not said_sub:
            sub = by_id.get(before.get("substitute_id") or "")
        elif said_sub.lower() == "none":
            sub = None
        else:
            sub = instrument(said_sub)
        if sub is not None:
            if inst is None or sub.id == inst.id:
                raise ModelError(f"A substitute is another scheme for the line it stands behind: {said_sub or sub.symbol} is not.")
            if str(sub.asset_class) != cls:
                raise ModelError(f"The substitute {sub.symbol} is {str(sub.asset_class).replace('_', ' ')} on file, not "
                                 f"{cls.replace('_', ' ')} like its line.")
        said_band = t.get("band")
        band = before.get("band") if said_band in (None, "") else None if str(said_band).strip().lower() == "none" \
            else _fraction(said_band, "line's band")
        out.append({"asset_class": cls, "target_weight": weight, "instrument_id": str(inst.id) if inst else None,
                    "symbol": inst.symbol if inst else None, "name": inst.name if inst else None, "role": role,
                    "substitute_id": str(sub.id) if sub else None, "substitute_symbol": sub.symbol if sub else None, "band": band})
    total = sum(l["target_weight"] for l in out)
    if not 0.995 <= total <= 1.005:
        raise ModelError(f"Weights must sum to 1.0 (got {total:.4f}).")
    return _ordered(out)


async def _shelf_view(session: AsyncSession, firm: Firm) -> dict[str, dict]:
    """Instrument id -> what the shelf says of it today: its status, and why it takes no new money, if it does not."""
    from app.aurea_core import scheme_facts, shelf

    decided = await shelf.decisions(session, firm.id)
    suspended = await scheme_facts.bars(session, firm_id=firm.id)
    out: dict[str, dict] = {}
    for i in (await session.execute(select(Instrument.id).where(Instrument.firm_id == firm.id))).scalars().all():
        row = decided.get(i)
        closed = ("closed to new money by the research team" if row is not None and row.status == "closed"
                  else suspended.get(i) or ("not on the approved list" if row is None and shelf.enforced(firm) else None))
        out[str(i)] = {"status": row.status if row is not None else "not_reviewed", "suspended": i in suspended, "barred": closed}
    return out


def _named(lines: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for l in lines:
        if l.get("instrument_id"):
            out[l["instrument_id"]] = l.get("symbol") or "?"
        if l.get("substitute_id"):
            out[l["substitute_id"]] = l.get("substitute_symbol") or "?"
    return out


async def _check_lines(session: AsyncSession, firm: Firm, model: ModelPortfolio, lines: list[dict], previous: list[dict]) -> None:
    """What the shelf and the capacity ceiling refuse, at proposal and again at approval."""
    from app.aurea_core import platform_admin
    from app.aurea_core.risk_profile import CAPACITY_EQUITY_MAX, on_file

    on_shelf = await _shelf_view(session, firm)
    new, was = _named(lines), _named(previous)
    gone = [symbol for i, symbol in new.items() if i not in on_shelf]
    if gone:
        raise ModelError(f"{', '.join(gone)} is no longer on this firm's books.")
    barred = [f"{symbol} is {on_shelf[i]['barred']}" for i, symbol in new.items() if i not in was and on_shelf[i]["barred"]]
    if barred:
        raise ModelError(f"A scheme that takes no new money cannot be a new line or substitute: {'; '.join(barred)}.")
    after, now = _by_class(lines).get("equity", 0.0), _by_class(previous).get("equity", 0.0)
    following = await platform_admin.mandates_following(session, firm.id, model.id)
    over = [m for m in following
            if (ceiling := CAPACITY_EQUITY_MAX.get(on_file(m.suitability)[1] or "")) is not None and after > ceiling]
    # The same line a direct retarget, a risk profile and an IPS are held to: a mandate over its ceiling pauses the
    # rebalancer for the whole firm.
    if over and after > now + 1e-9:
        raise ModelError(f"{len(over)} mandate(s) following this model would hold more equity than their client's capacity "
                         f"allows ({', '.join(m.name for m in over[:3])}). Move them to another model first.")


def _changes(lines: list[dict], previous: list[dict], *, band: float, was_band: float, benchmark, was_benchmark,
             first: bool) -> tuple[str, dict]:
    classes = _by_class(lines) != _by_class(previous)
    weights = lambda rows: {_same_key(l): round(l["target_weight"], WEIGHT_PLACES) for l in rows}  # noqa: E731
    schemes = weights(lines) != weights(previous)
    before = {_same_key(l): l for l in previous}
    terms = (round(band, WEIGHT_PLACES) != round(was_band, WEIGHT_PLACES) or (benchmark or None) != (was_benchmark or None)
             or any((l.get("role"), l.get("substitute_id"), l.get("band")) != (b.get("role"), b.get("substitute_id"), b.get("band"))
                    for l in lines if (b := before.get(_same_key(l))) is not None))
    kind = ("first_version" if first else "allocation" if classes else "scheme" if schemes else "terms" if terms else "restatement")
    return kind, {"class_weights": classes, "schemes": schemes, "terms": terms}


# -- Valuing what follows ----------------------------------------------------------------------------------------------

async def _books(session: AsyncSession, firm: Firm, mandates: list[Mandate]) -> tuple[dict, int]:
    """Mandate id -> {value, by_class, by_instrument} in the firm's currency, and the accounts left out as another's."""
    ids = [m.id for m in mandates]
    accounts = list((await session.execute(select(Account).where(
        Account.firm_id == firm.id, Account.mandate_id.in_(ids)))).scalars().all()) if ids else []
    kept = {a.id: a for a in accounts if (a.currency or firm.base_currency) == firm.base_currency}
    books = {m.id: {"value": 0.0, "by_class": {}, "by_instrument": {}} for m in mandates}
    for a in kept.values():
        book = books[a.mandate_id]
        cash = float(a.cash_balance or 0)
        book["value"] += cash
        book["by_class"]["cash"] = book["by_class"].get("cash", 0.0) + cash
    if kept:
        rows = (await session.execute(select(Holding, Instrument.asset_class).join(Instrument, Instrument.id == Holding.instrument_id)
                                      .where(Holding.firm_id == firm.id, Holding.account_id.in_(list(kept))))).all()
        for holding, cls in rows:
            book = books[kept[holding.account_id].mandate_id]
            value = float(holding.market_value or 0)
            book["value"] += value
            book["by_class"][str(cls)] = book["by_class"].get(str(cls), 0.0) + value
            key = str(holding.instrument_id)
            book["by_instrument"][key] = book["by_instrument"].get(key, 0.0) + value
    return books, len(accounts) - len(kept)


async def coverage(session: AsyncSession, firm: Firm, *, mandate_ids: set[uuid.UUID] | None = None) -> dict:
    """The share of managed assets inside approved versions of models that are not retired, and the rest by name.
    Managed holdings and cash in the firm's currency; nothing held away, and nothing converted. `mandate_ids` reads
    those mandates only (the construction scoreboard: one adviser's, and none valued on a synthetic price)."""
    mandates, homes = await _clients_mandates(session, firm.id)
    if mandate_ids is not None:
        mandates = [m for m in mandates if m.id in mandate_ids]
    books, left_out = await _books(session, firm, mandates)
    models = {m.id: m for m in (await session.execute(select(ModelPortfolio).where(ModelPortfolio.firm_id == firm.id))).scalars().all()}
    stands = {i: await in_force(session, firm_id=firm.id, model_id=i) for i, m in models.items() if m.governed and not m.retired_on}
    total = covered = 0.0
    inside, residue = 0, []
    for m in mandates:
        value = books[m.id]["value"]
        total += value
        model = models.get(m.model_portfolio_id)
        if model is not None and stands.get(model.id) is not None:
            covered += value
            inside += 1
            continue
        why = "no model" if model is None else "model retired" if model.retired_on else "model not governed"
        home = homes.get(m.id)
        residue.append({"mandate_id": str(m.id), "mandate": m.name, "household": home.name if home else None,
                        "model": model.name if model else None, "why": why, "value": round(value, 2)})
    residue.sort(key=lambda r: (-r["value"], r["mandate"]))
    return {"covered_value": round(covered, 2), "total_value": round(total, 2), "share": round(covered / total, 4) if total > 0 else None,
            "covered_mandates": inside, "mandates": len(mandates), "left_out_accounts": left_out, "residue": residue,
            "currency": firm.base_currency}


async def monitoring(session: AsyncSession, firm: Firm, model: ModelPortfolio, lines: list[dict], band: float) -> dict:
    """The quarterly figures: each follower against its IPS where one is in force, else the model; each line's shelf
    standing and what the followers hold of it. Worked at today's recorded values."""
    from app.aurea_core import ips

    mandates, homes = await _clients_mandates(session, firm.id)
    mine = [m for m in mandates if m.model_portfolio_id == model.id]
    books, left_out = await _books(session, firm, mine)
    targets = _by_class(lines)
    rows, held, total = [], {}, 0.0
    for m in mine:
        book = books[m.id]
        value = book["value"]
        total += value
        for i, v in book["by_instrument"].items():
            held[i] = held.get(i, 0.0) + v
        policy = await ips.in_force(session, m.id)
        aim, line_band = ({c: float(w) for c, w in (policy.targets or {}).items()}, float(policy.drift_band)) if policy else (targets, band)
        drift = max((abs(book["by_class"].get(c, 0.0) / value - aim.get(c, 0.0))
                     for c in set(book["by_class"]) | set(aim) if c != "cash"), default=0.0) if value > 0 else None
        home = homes.get(m.id)
        rows.append({"mandate_id": str(m.id), "mandate": m.name, "household": home.name if home else None, "value": round(value, 2),
                     "measured_against": "ips" if policy else "model", "max_drift": round(drift, 4) if drift is not None else None,
                     "band": line_band, "outside": drift > line_band if drift is not None else None})
    on_shelf = await _shelf_view(session, firm)
    named = {l["instrument_id"] for l in lines if l.get("instrument_id")}
    off = sum(v for i, v in held.items() if i not in named)
    rows.sort(key=lambda r: (not r["outside"], -(r["max_drift"] or 0), r["mandate"]))
    return {"as_of": firm_time.today(firm).isoformat(), "followers": len(rows), "value": round(total, 2),
            "outside_band": sum(1 for r in rows if r["outside"]), "under_ips": sum(1 for r in rows if r["measured_against"] == "ips"),
            "not_valued": sum(1 for r in rows if r["max_drift"] is None), "left_out_accounts": left_out, "mandates": rows,
            "lines": [{"symbol": l.get("symbol"), "asset_class": l["asset_class"], "target_weight": l["target_weight"],
                       "held_weight": round(held.get(l.get("instrument_id"), 0.0) / total, 4) if total > 0 and l.get("instrument_id") else None,
                       "shelf": (on_shelf.get(l.get("instrument_id")) or {}).get("status"),
                       "barred": (on_shelf.get(l.get("instrument_id")) or {}).get("barred")} for l in lines],
            "off_model_value": round(off, 2), "off_model_share": round(off / total, 4) if total > 0 else None}


# -- Proposing ---------------------------------------------------------------------------------------------------------

async def _vintage(session: AsyncSession, firm_id: uuid.UUID, said) -> tuple[int | None, str | None]:
    """The assumption version a model is built on and its vintage name. Named, or the one in force; never filled in."""
    rows = list((await session.execute(select(AssumptionSetVersion).where(AssumptionSetVersion.firm_id == firm_id)
                                       .order_by(AssumptionSetVersion.version.desc()))).scalars().all())
    named = " ".join(str(said or "").split())
    if not named:
        return (rows[0].version, rows[0].vintage) if rows else (None, None)
    hit = next((r for r in rows if (r.vintage or "").lower() == named.lower()), None)
    if hit is None:
        on = ", ".join(r.vintage for r in rows if r.vintage) or "none"
        raise ModelError(f"No planning assumption version carries the vintage {named}. Vintages on file: {on}. "
                         "Research records one with the assumption set.")
    return hit.version, hit.vintage


async def _pack_figures(session: AsyncSession, firm: Firm, model: ModelPortfolio, lines: list[dict], previous: list[dict]) -> dict:
    """The figures the committee decides on, as they stand when proposed."""
    from app.aurea_core.risk_profile import CAPACITY_EQUITY_MAX, on_file

    watched = await monitoring(session, firm, model, previous, float(model.drift_band))
    on_shelf = await _shelf_view(session, firm)
    before, after = _by_class(previous), _by_class(lines)
    was = {_same_key(l): l for l in previous}
    new = {_same_key(l): l for l in lines}
    moves = []
    for key in sorted(set(was) | set(new), key=lambda k: (k[0], (new.get(k) or was.get(k)).get("symbol") or "")):
        a, b = was.get(key), new.get(key)
        line = b or a
        shelf = on_shelf.get(line.get("instrument_id")) or {}
        moves.append({"asset_class": key[0], "symbol": line.get("symbol"), "name": line.get("name"),
                      "from": a["target_weight"] if a else None, "to": b["target_weight"] if b else None,
                      "role": line.get("role"), "substitute": line.get("substitute_symbol"), "band": line.get("band"),
                      "shelf": shelf.get("status"), "barred": shelf.get("barred")})
    ceilings = [CAPACITY_EQUITY_MAX[c] for m in await followers(session, firm_id=firm.id, model_id=model.id)
                if (c := on_file(m.suitability)[1] or "") in CAPACITY_EQUITY_MAX]
    return {"classes": [{"asset_class": c, "from": before.get(c), "to": after.get(c)} for c in sorted(set(before) | set(after))],
            "lines": moves, "followers": watched["followers"], "followers_under_ips": watched["under_ips"],
            "value": watched["value"], "outside_band": watched["outside_band"], "equity": after.get("equity", 0.0),
            "lowest_equity_ceiling": min(ceilings) if ceilings else None}


async def prepare_proposal(session: AsyncSession, firm: Firm, actor: User, *, model, lines: list | None = None, pack: str | None = None,
                           pack_document: str | None = None, label: str | None = None, vintage: str | None = None,
                           drift_band=None, benchmark_symbol: str | None = None) -> dict:
    """Everything proposing would refuse, refused without writing."""
    _may_govern(actor, "proposes a version of")
    mp = await find(session, firm_id=firm.id, ref=model)
    versions, events = await _versions(session, firm.id, mp.id), await _events(session, firm.id, mp.id)
    state = _state(mp, events)
    if state in ("retiring", "retired"):
        raise ModelError(f"{mp.name} is {state}. No new version of it is proposed"
                         + (" unless the retirement plan is withdrawn." if state == "retiring" else "."))
    waiting = _pending(versions, events)
    if waiting is not None:
        raise ModelError(f"{mp.name} {waiting.label}, proposed by {waiting.proposed_by_name}, is waiting for a decision. "
                         "Approve or reject it before proposing another.")
    stands = _standing(versions, events)
    previous = [dict(l) for l in stands[0].lines] if stands else await _live_lines(session, mp)
    new = await _lines(session, firm, lines, previous)
    case = _words(pack, PACK_MAX, "case for the version", least=PACK_MIN)
    document = _words(pack_document, DOCUMENT_MAX, "proposal pack's name", least=5)
    number = (versions[-1].version if versions else 0) + 1
    name = _words(label, LABEL_MAX, "version label") or f"v{number}"
    decided = _decisions(events)
    if any(v.label.lower() == name.lower() and (v.id not in decided or decided[v.id].kind == "approved") for v in versions):
        raise ModelError(f"{mp.name} already has a version labelled {name}.")
    band = _fraction(drift_band, "drift band") if drift_band not in (None, "") else float(mp.drift_band)
    said = str(benchmark_symbol or "").strip()
    benchmark = (None if said.lower() == "none" else _words(said, 32, "benchmark symbol")) if said else mp.benchmark_symbol
    assumption_version, named = await _vintage(session, firm.id, vintage)
    await _check_lines(session, firm, mp, new, previous)
    kind, changes = _changes(new, previous, band=band, was_band=float(mp.drift_band), benchmark=benchmark,
                             was_benchmark=mp.benchmark_symbol, first=stands is None)
    return {"model": mp, "version": number, "label": name, "lines": new, "previous": previous, "drift_band": band,
            "previous_drift_band": float(mp.drift_band), "benchmark": benchmark, "previous_benchmark": mp.benchmark_symbol,
            "assumption_version": assumption_version, "vintage": named, "pack": case, "pack_document": document,
            "change_class": kind, "changes": changes, "figures": await _pack_figures(session, firm, mp, new, previous),
            "proposed_on": firm_time.today(firm)}


async def _add_event(session: AsyncSession, firm: Firm, mp: ModelPortfolio, actor: User, kind: str, *, on: date,
                     version: ModelVersion | None = None, document: str | None = None, reason: str | None = None,
                     detail: dict | None = None, ledger_type: str, label: str | None = None) -> ModelVersionEvent:
    from app.aurea_core.platform_admin import audit

    events = await _events(session, firm.id, mp.id)
    by = actor.full_name or actor.email
    row = ModelVersionEvent(firm_id=firm.id, model_id=mp.id, version_id=version.id if version else None,
                            seq=(events[-1].seq if events else 0) + 1, kind=kind, happened_on=on, by_id=actor.id, by_name=by,
                            by_role=actor.role.value if isinstance(actor.role, UserRole) else str(actor.role),
                            document=document, reason=reason, detail=detail or {})
    session.add(row)
    await session.flush()
    named = label or (version.label if version else None)
    content = {"model_id": str(mp.id), "model": mp.name, "version": named, "on": on.isoformat(), "document": document, "reason": reason}
    audit(session, firm.id, actor, f"model_portfolio.{kind}", subject=mp.name, detail=content)
    await ledger.append_entry(session, firm_id=firm.id, event_type=ledger_type, actor=by, content=content)
    return row


async def _locked(session: AsyncSession, mp: ModelPortfolio) -> ModelPortfolio:
    """The model row held for the rest of the transaction, so two decisions on it never both stand."""
    return (await session.execute(select(ModelPortfolio).where(ModelPortfolio.id == mp.id).with_for_update()
                                  .execution_options(populate_existing=True))).scalar_one()


async def propose(session: AsyncSession, firm: Firm, actor: User, *, demonstration: bool = False, **terms) -> ModelVersion:
    """Add a version waiting for a second person's decision. The model itself is not changed."""
    first = await prepare_proposal(session, firm, actor, **terms)
    await _locked(session, first["model"])
    p = await prepare_proposal(session, firm, actor, **{**terms, "model": str(first["model"].id)})
    mp = p["model"]
    row = ModelVersion(
        firm_id=firm.id, model_id=mp.id, version=p["version"], label=p["label"], change_class=p["change_class"],
        changes=p["changes"], lines=p["lines"], previous_lines=p["previous"], drift_band=p["drift_band"],
        previous_drift_band=p["previous_drift_band"], benchmark_symbol=p["benchmark"],
        previous_benchmark_symbol=p["previous_benchmark"], assumption_version=p["assumption_version"], vintage=p["vintage"],
        pack=p["pack"], pack_document=p["pack_document"], figures=p["figures"], proposed_on=p["proposed_on"],
        proposed_by=actor.id, proposed_by_name=actor.full_name or actor.email,
        proposed_by_role=actor.role.value if isinstance(actor.role, UserRole) else str(actor.role), demonstration=demonstration)
    session.add(row)
    await session.flush()
    await _add_event(session, firm, mp, actor, "proposed", on=p["proposed_on"], version=row, document=row.pack_document,
                     ledger_type="model_version_proposed")
    return row


# -- Deciding ----------------------------------------------------------------------------------------------------------

def _held(lines: list[dict]) -> set:
    return {(l["asset_class"], l.get("instrument_id"), round(l["target_weight"], WEIGHT_PLACES)) for l in lines}


async def prepare_decision(session: AsyncSession, firm: Firm, actor: User, *, model, decision: str | None = None,
                           minutes_document: str | None = None, meeting_on=None, reason: str | None = None) -> dict:
    _may_govern(actor, "decides a version of")
    mp = await find(session, firm_id=firm.id, ref=model)
    versions, events = await _versions(session, firm.id, mp.id), await _events(session, firm.id, mp.id)
    v = _pending(versions, events)
    if v is None:
        raise ModelError(f"No version of {mp.name} is waiting for a decision.")
    said = str(decision or "").strip().lower()
    if said not in DECISIONS:
        raise ModelError("The decision is approve or reject.")
    today = firm_time.today(firm)
    on = _day(meeting_on, "meeting date", today)
    why = _words(reason, REASON_MAX, "reason")
    minutes = _words(minutes_document, DOCUMENT_MAX, "minutes' name")
    if on > today:
        raise ModelError("A meeting cannot be dated in the future.")
    if said == "approve":
        if v.proposed_by == actor.id:
            raise NotAllowed(f"You proposed {mp.name} {v.label}. A different person of the portfolio team or research approves it.")
        if not minutes or len(minutes) < 5:
            raise ModelError("Name the committee minutes that record the approval.")
        if on < v.proposed_on:
            raise ModelError(f"{v.label} was proposed on {firm_time.spoken(v.proposed_on)}, so it was not approved before that.")
        state = _state(mp, events)
        if state in ("retiring", "retired"):
            raise ModelError(f"{mp.name} is {state}, so no version of it is approved.")
        live = await _live_lines(session, mp)
        if (_held(live) != _held(v.previous_lines) or abs(float(mp.drift_band) - float(v.previous_drift_band)) > 1e-9
                or (mp.benchmark_symbol or None) != (v.previous_benchmark_symbol or None)):
            raise ModelError(f"{mp.name} has changed since {v.label} was proposed. Reject it and propose the version again.")
        await _check_lines(session, firm, mp, v.lines, v.previous_lines)
    elif not why:
        raise ModelError("Say why the version is rejected.")
    following = await followers(session, firm_id=firm.id, model_id=mp.id)
    return {"model": mp, "version": v, "decision": said, "minutes": minutes, "on": on, "reason": why, "followers": len(following),
            "review_due": _add_months(on, REVIEW_MONTHS) if said == "approve" else None}


async def _close_tasks(session: AsyncSession, firm_id: uuid.UUID, events, *, key: str, status: TaskStatus) -> None:
    """The open tasks this module raised under `key` in an event's detail."""
    ids = []
    for e in events:
        got = (e.detail or {}).get(key)
        ids += got if isinstance(got, list) else [got] if got else []
    for task_id in ids:
        task = await session.get(Task, uuid.UUID(task_id))
        if task is not None and task.firm_id == firm_id and str(task.status) == TaskStatus.OPEN.value:
            task.status = status


async def _review_task(session: AsyncSession, firm: Firm, mp: ModelPortfolio, label: str, due: date, owner_id, actor: User) -> str:
    from app.aurea_core import tasks

    owner = await session.get(User, owner_id) if owner_id else None
    if owner is None or not owner.is_active or owner.role not in MODEL_GOVERNORS:
        owner = actor
    task = tasks.new(firm.id, f"Quarterly review of the {mp.name} model, {label}"[:tasks.TITLE_MAX], household=None, due_date=due,
                     assignee=owner, by=actor.id)
    task.source, task.subject_label = REVIEW_TASK_SOURCE, mp.name
    session.add(task)
    await session.flush()
    return str(task.id)


async def decide(session: AsyncSession, firm: Firm, actor: User, **terms) -> dict:
    """Approve or reject the version waiting. Approving writes it through to the model, once."""
    from app.aurea_core import composites

    first = await prepare_decision(session, firm, actor, **terms)
    await _locked(session, first["model"])
    p = await prepare_decision(session, firm, actor, **{**terms, "model": str(first["model"].id)})
    mp, v = p["model"], p["version"]
    if p["decision"] == "reject":
        await _add_event(session, firm, mp, actor, "rejected", on=p["on"], version=v, document=p["minutes"], reason=p["reason"],
                         ledger_type="model_version_rejected")
        return p
    for row in (await session.execute(select(TargetAllocation).where(TargetAllocation.model_id == mp.id))).scalars().all():
        await session.delete(row)
    for line in v.lines:
        session.add(TargetAllocation(firm_id=firm.id, model_id=mp.id, asset_class=line["asset_class"],
                                     instrument_id=uuid.UUID(line["instrument_id"]) if line.get("instrument_id") else None,
                                     target_weight=line["target_weight"]))
    mp.drift_band = v.drift_band
    mp.governed = True
    # A benchmark change goes on the ledger, because a composite on the model discloses it.
    await composites.record_benchmark_change(session, mp, to=v.benchmark_symbol, actor=actor.full_name or actor.email,
                                             reason=f"Approved in version {v.label}: {p['minutes']}"[:REASON_MAX])
    events = await _events(session, firm.id, mp.id)
    await _close_tasks(session, firm.id, events, key="review_task_id", status=TaskStatus.DISMISSED)
    task_id = await _review_task(session, firm, mp, v.label, p["review_due"], v.proposed_by, actor)
    await _add_event(session, firm, mp, actor, "approved", on=p["on"], version=v, document=p["minutes"], reason=p["reason"],
                     detail={"review_task_id": task_id}, ledger_type="model_version_approved")
    await session.flush()
    return p


# -- Reviewing ---------------------------------------------------------------------------------------------------------

def _review_state(firm: Firm, versions, events) -> dict | None:
    stands = _standing(versions, events)
    if stands is None:
        return None
    reviews = [e for e in events if e.kind == "reviewed"]
    last = max(reviews, key=lambda e: (e.happened_on, e.seq)) if reviews else None
    since = max([stands[1].happened_on, *([last.happened_on] if last else [])])
    due = _add_months(since, REVIEW_MONTHS)
    return {"months": REVIEW_MONTHS, "last_on": last.happened_on.isoformat() if last else None, "last_by": last.by_name if last else None,
            "outcome": (last.detail or {}).get("outcome") if last else None, "next_due": due.isoformat(),
            "overdue": due < firm_time.today(firm), "count": len(reviews)}


async def prepare_review(session: AsyncSession, firm: Firm, actor: User, *, model, document: str | None = None,
                         outcome: str | None = None, reviewed_on=None, note: str | None = None) -> dict:
    _may_govern(actor, "records a review of")
    mp = await find(session, firm_id=firm.id, ref=model)
    versions, events = await _versions(session, firm.id, mp.id), await _events(session, firm.id, mp.id)
    stands = _standing(versions, events)
    if stands is None or mp.retired_on:
        raise ModelError(f"{mp.name} is {'retired' if mp.retired_on else 'not governed'}: a review is recorded of an approved "
                         "version in force.")
    said = str(outcome or "").strip().lower().replace(" ", "_")
    if said not in OUTCOMES:
        raise ModelError("The outcome is no_change or change_needed.")
    paper = _words(document, DOCUMENT_MAX, "review pack or minutes", least=5)
    why = _words(note, REASON_MAX, "note")
    if said == "change_needed" and not why:
        raise ModelError("Say what needs to change.")
    today = firm_time.today(firm)
    on = _day(reviewed_on, "review date", today)
    if on > today:
        raise ModelError("A review cannot be dated in the future.")
    earliest = max([stands[1].happened_on, *[e.happened_on for e in events if e.kind == "reviewed"]])
    if on < earliest:
        raise ModelError(f"The last approval or review of {mp.name} was on {firm_time.spoken(earliest)}; a review recorded now "
                         "is not dated before it.")
    figures = await monitoring(session, firm, mp, stands[0].lines, float(stands[0].drift_band))
    return {"model": mp, "version": stands[0], "document": paper, "outcome": said, "on": on, "note": why, "figures": figures,
            "next_due": _add_months(on, REVIEW_MONTHS)}


async def record_review(session: AsyncSession, firm: Firm, actor: User, **terms) -> dict:
    """A review a person held, with the figures as they stand when it is recorded."""
    first = await prepare_review(session, firm, actor, **terms)
    await _locked(session, first["model"])
    p = await prepare_review(session, firm, actor, **{**terms, "model": str(first["model"].id)})
    mp, v = p["model"], p["version"]
    events = await _events(session, firm.id, mp.id)
    await _close_tasks(session, firm.id, events, key="review_task_id", status=TaskStatus.DONE)
    task_id = await _review_task(session, firm, mp, v.label, p["next_due"], v.proposed_by, actor)
    figures = {k: p["figures"][k] for k in ("as_of", "followers", "value", "outside_band", "under_ips", "not_valued",
                                            "off_model_value", "off_model_share", "lines")}
    await _add_event(session, firm, mp, actor, "reviewed", on=p["on"], version=v, document=p["document"], reason=p["note"],
                     detail={"outcome": p["outcome"], "figures": figures, "review_task_id": task_id}, ledger_type="model_reviewed")
    return p


# -- Retiring ----------------------------------------------------------------------------------------------------------

async def prepare_retirement(session: AsyncSession, firm: Firm, actor: User, *, model, step: str | None = None,
                             document: str | None = None, reason: str | None = None, move_by=None, successor=None) -> dict:
    _may_govern(actor, "retires")
    mp = await find(session, firm_id=firm.id, ref=model)
    versions, events = await _versions(session, firm.id, mp.id), await _events(session, firm.id, mp.id)
    said = str(step or "").strip().lower()
    if said not in STEPS:
        raise ModelError("The step is retiring (record the plan), retired (complete it) or withdraw (take the plan back).")
    if not mp.governed:
        raise ModelError(f"{mp.name} is not governed. An ungoverned model that no mandate follows is deleted instead.")
    if mp.retired_on:
        raise ModelError(f"{mp.name} was retired on {firm_time.spoken(mp.retired_on)}.")
    plan = _retirement(events)
    if said == "retiring" and plan is not None:
        raise ModelError(f"{mp.name} already has a retirement plan, recorded by {plan.by_name}.")
    if said != "retiring" and plan is None:
        raise ModelError(f"No retirement plan stands for {mp.name}. Record one first (step retiring).")
    paper = _words(document, DOCUMENT_MAX, "minutes' name", least=5)
    why = _words(reason, REASON_MAX, "reason", least=5)
    today = firm_time.today(firm)
    following = await followers(session, firm_id=firm.id, model_id=mp.id)
    out = {"model": mp, "step": said, "document": paper, "reason": why, "on": today, "followers": following, "plan": plan,
           "move_by": None, "successor": None}
    if said == "retiring":
        waiting = _pending(versions, events)
        if waiting is not None:
            raise ModelError(f"{waiting.label} of {mp.name} is waiting for a decision. Reject it before retiring the model.")
        if move_by not in (None, ""):
            by = _day(move_by, "date to move followers by", today)
            if by < today:
                raise ModelError("The date to move followers by cannot be past.")
            out["move_by"] = by
        if successor not in (None, ""):
            other = await find(session, firm_id=firm.id, ref=successor)
            if other.id == mp.id:
                raise ModelError("A model does not succeed itself.")
            if not other.governed or other.id in await closed_to_new(session, firm_id=firm.id):
                raise ModelError(f"{other.name} is not a governed model open to new mandates, so it is not named as the successor.")
            out["successor"] = other
    if said == "retired":
        if plan.by_id == actor.id:
            raise NotAllowed("You recorded the retirement plan. A different person of the portfolio team or research completes it.")
        if following:
            raise ModelError(f"{len(following)} mandate(s) still follow {mp.name} ({', '.join(m.name for m in following[:3])}). "
                             "It is retired once none does.")
    return out


async def record_retirement(session: AsyncSession, firm: Firm, actor: User, **terms) -> dict:
    from app.aurea_core import advisers, tasks

    first = await prepare_retirement(session, firm, actor, **terms)
    await _locked(session, first["model"])
    p = await prepare_retirement(session, firm, actor, **{**terms, "model": str(first["model"].id)})
    mp, step = p["model"], p["step"]
    events = await _events(session, firm.id, mp.id)
    stands = _standing(await _versions(session, firm.id, mp.id), events)
    label = stands[0].label if stands else None
    detail: dict = {}
    if step == "retiring":
        homes = await _households(session, firm.id, p["followers"])
        raised = []
        for m in p["followers"]:
            home = homes.get(m.id)
            adviser = await advisers.adviser_of(session, firm.id, home.id) if home else None
            until = f" by {p['move_by'].day} {p['move_by']:%b %Y}" if p["move_by"] else ""
            task = tasks.new(firm.id, f"{mp.name} is retiring: move {m.name} to another model{until}"[:tasks.TITLE_MAX],
                             household=home, due_date=p["move_by"], assignee=adviser, by=actor.id)
            task.source = RETIRE_TASK_SOURCE
            task.detail = (f"Successor named: {p['successor'].name}. " if p["successor"] else "") + p["reason"]
            session.add(task)
            await session.flush()
            raised.append(str(task.id))
        detail = {"move_by": p["move_by"].isoformat() if p["move_by"] else None,
                  "successor_id": str(p["successor"].id) if p["successor"] else None,
                  "successor": p["successor"].name if p["successor"] else None, "followers": len(p["followers"]),
                  "retire_task_ids": raised}
        p["tasks"] = len(raised)
    else:
        await _close_tasks(session, firm.id, events, key="retire_task_ids", status=TaskStatus.DISMISSED)
    if step == "retired":
        await _close_tasks(session, firm.id, events, key="review_task_id", status=TaskStatus.DISMISSED)
        mp.retired_on = p["on"]
    kind = "retirement_withdrawn" if step == "withdraw" else step
    ledger_type = {"retiring": "model_retiring", "withdraw": "model_retirement_withdrawn", "retired": "model_retired"}[step]
    await _add_event(session, firm, mp, actor, kind, on=p["on"], document=p["document"], reason=p["reason"], detail=detail,
                     ledger_type=ledger_type, label=label)
    await session.flush()
    return p


# -- The views a card and a page read ----------------------------------------------------------------------------------

def _version_view(v: ModelVersion, decided: dict, standing_id) -> dict:
    event = decided.get(v.id)
    status = ("pending" if event is None else "rejected" if event.kind == "rejected"
              else "approved" if v.id == standing_id else "superseded")
    return {"version_id": str(v.id), "version": v.version, "label": v.label, "status": status, "change_class": v.change_class,
            "change_label": CHANGE_CLASSES[v.change_class], "changes": v.changes or {}, "drift_band": float(v.drift_band),
            "previous_drift_band": float(v.previous_drift_band), "benchmark_symbol": v.benchmark_symbol,
            "previous_benchmark_symbol": v.previous_benchmark_symbol, "assumption_version": v.assumption_version,
            "vintage": v.vintage, "pack": v.pack, "pack_document": v.pack_document, "proposed_on": v.proposed_on.isoformat(),
            "proposed_by": v.proposed_by_name, "decided_on": event.happened_on.isoformat() if event else None,
            "decided_by": event.by_name if event else None, "minutes": event.document if event else None,
            "reason": event.reason if event else None, "demonstration": v.demonstration}


async def view(session: AsyncSession, firm: Firm, mp: ModelPortfolio) -> dict:
    """One model: what stands, what waits, every version and event, and the monitoring figures."""
    versions, events = await _versions(session, firm.id, mp.id), await _events(session, firm.id, mp.id)
    decided, stands, waiting = _decisions(events), _standing(versions, events), _pending(versions, events)
    standing_id = stands[0].id if stands else None
    in_force_view = _version_view(stands[0], decided, standing_id) if stands else None
    lines = [dict(l) for l in stands[0].lines] if stands else await _live_lines(session, mp)
    watched = await monitoring(session, firm, mp, lines, float(mp.drift_band))
    shelf_now = {(l["asset_class"], l["symbol"]): l for l in watched["lines"]}
    for l in lines:
        now = shelf_now.get((l["asset_class"], l.get("symbol"))) or {}
        l.update({"shelf": now.get("shelf"), "barred": now.get("barred"), "held_weight": now.get("held_weight")})
    latest = (await session.execute(select(AssumptionSetVersion).where(AssumptionSetVersion.firm_id == firm.id)
                                    .order_by(AssumptionSetVersion.version.desc()).limit(1))).scalars().first()
    built_on = stands[0].assumption_version if stands else None
    plan = _retirement(events)
    waiting_view = None
    if waiting is not None:
        waiting_view = {**_version_view(waiting, decided, standing_id), "figures": waiting.figures or {}, "lines": waiting.lines}
    return {
        "applies": True, "kind": "model", "model_id": str(mp.id), "name": mp.name, "description": mp.description,
        "state": _state(mp, events), "as_of": firm_time.today(firm).isoformat(), "currency": firm.base_currency,
        "drift_band": float(mp.drift_band), "benchmark_symbol": mp.benchmark_symbol,
        "retired_on": mp.retired_on.isoformat() if mp.retired_on else None, "in_force": in_force_view, "lines": lines,
        "pending": waiting_view,
        "versions": [_version_view(v, decided, standing_id) for v in reversed(versions)],
        "vintage": {"built_on": stands[0].vintage if stands else None, "built_on_version": built_on,
                    "latest_version": latest.version if latest else None, "latest_vintage": latest.vintage if latest else None,
                    "moved_on": bool(stands and latest and latest.version != built_on)},
        "review": _review_state(firm, versions, events),
        "reviews": [{"on": e.happened_on.isoformat(), "by": e.by_name, "document": e.document, "note": e.reason,
                     "outcome": (e.detail or {}).get("outcome"), "figures": (e.detail or {}).get("figures") or {}}
                    for e in reversed(events) if e.kind == "reviewed"],
        "retirement": {"on": plan.happened_on.isoformat(), "by": plan.by_name, "document": plan.document, "reason": plan.reason,
                       "move_by": (plan.detail or {}).get("move_by"), "successor": (plan.detail or {}).get("successor")}
        if plan else None,
        "events": [{"kind": e.kind, "on": e.happened_on.isoformat(), "by": e.by_name, "document": e.document, "reason": e.reason}
                   for e in reversed(events)],
        "monitoring": watched, "not_enforced": NOT_ENFORCED if any(l.get("band") for l in [
            *lines, *((waiting.lines if waiting else []))]) else []}


async def overview(session: AsyncSession, firm: Firm) -> dict:
    """Every model, with its state, and the share of managed assets inside approved versions."""
    models = list((await session.execute(select(ModelPortfolio).where(ModelPortfolio.firm_id == firm.id)
                                         .order_by(ModelPortfolio.name))).scalars().all())
    mandates, _ = await _clients_mandates(session, firm.id)
    books, _ = await _books(session, firm, mandates)
    rows = []
    for mp in models:
        versions, events = await _versions(session, firm.id, mp.id), await _events(session, firm.id, mp.id)
        stands, waiting = _standing(versions, events), _pending(versions, events)
        mine = [m for m in mandates if m.model_portfolio_id == mp.id]
        review = None if mp.retired_on else _review_state(firm, versions, events)
        v = stands[0] if stands else None
        rows.append({"model_id": str(mp.id), "name": mp.name, "state": _state(mp, events), "drift_band": float(mp.drift_band),
                     "label": v.label if v else None, "approved_on": stands[1].happened_on.isoformat() if stands else None,
                     "vintage": v.vintage if v else None, "assumption_version": v.assumption_version if v else None,
                     "demonstration": bool(v and v.demonstration),
                     "pending": {"label": waiting.label, "change_label": CHANGE_CLASSES[waiting.change_class],
                                 "proposed_by": waiting.proposed_by_name} if waiting else None,
                     "followers": len(mine), "value": round(sum(books[m.id]["value"] for m in mine), 2),
                     "review_due": review["next_due"] if review else None, "review_overdue": bool(review and review["overdue"])})
    return {"applies": True, "kind": "models", "as_of": firm_time.today(firm).isoformat(), "currency": firm.base_currency,
            "models": rows, "coverage": await coverage(session, firm)}


# -- Moving a mandate to another model (B-437) -------------------------------------------------------------------------

async def prepare_move(session: AsyncSession, firm: Firm, actor: User, *, mandate_id=None, model=None, reason: str | None = None) -> dict:
    """Everything moving a mandate would refuse, refused without writing. The mandate's adviser moves it: only a person
    moves a mandate, and its capacity ceiling holds."""
    from app.aurea_core import advisers, consent, ips
    from app.aurea_core.risk_profile import CAPACITY_EQUITY_MAX, on_file

    if actor.role != UserRole.ADVISER:
        raise NotAllowed("An adviser moves a client's mandate to another model. No other role does, an administrator included.")
    try:
        mandate = await session.get(Mandate, uuid.UUID(str(mandate_id)))
    except ValueError:
        raise ModelError("Give the mandate by its id, as a tool returned it.") from None
    if mandate is None or mandate.firm_id != firm.id or not mandate.is_active:
        raise ModelError("That is not an active mandate on this firm's books.")
    home = (await _households(session, firm.id, [mandate])).get(mandate.id)
    if home is None or home.left_on:
        raise ModelError("That mandate's household is not a client of this firm.")
    adviser = await advisers.adviser_of(session, firm.id, home.id)
    if adviser is not None and adviser.id != actor.id:
        raise NotAllowed(f"{home.name}'s recorded adviser is {adviser.full_name}, who moves this mandate.")
    target = await find(session, firm_id=firm.id, ref=model)
    if target.id == mandate.model_portfolio_id:
        raise ModelError(f"{mandate.name} already follows {target.name}.")
    if target.id in await closed_to_new(session, firm_id=firm.id):
        raise ModelError(f"{target.name} is retiring or retired, so no mandate is moved to it.")
    if mandate.exit_hold:
        raise ModelError(f"{mandate.name} is on hold while its client leaves or an estate settles.")
    if await consent.waiting_on_mandate(session, mandate.id):
        raise ModelError(f"An approved proposal on {mandate.name} is waiting for the client's consent. Record the answer first.")
    why = _words(reason, REASON_MAX, "reason", least=5)
    lines = await _live_lines(session, target)
    if not lines:
        raise ModelError(f"{target.name} names no weights, so it is not a model a mandate can follow.")
    equity = _by_class(lines).get("equity", 0.0)
    capacity = on_file(mandate.suitability)[1] or ""
    ceiling = CAPACITY_EQUITY_MAX.get(capacity)
    if ceiling is not None and equity > ceiling + 1e-9:
        raise ModelError(f"{target.name} holds {equity:.0%} equity, over the {ceiling:.0%} that {mandate.name}'s {capacity} "
                         "capacity for loss allows.")
    was = await session.get(ModelPortfolio, mandate.model_portfolio_id) if mandate.model_portfolio_id else None
    stale = list((await session.execute(select(Recommendation).where(
        Recommendation.firm_id == firm.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
        Recommendation.subject_type == "mandate", Recommendation.subject_id == mandate.id,
        Recommendation.status == RecommendationStatus.PROPOSED))).scalars().all())
    return {"mandate": mandate, "household": home, "from": was, "to": target, "reason": why, "equity": equity,
            "ceiling": ceiling, "policy": await ips.in_force(session, mandate.id), "open_proposals": stale,
            "approved": await in_force(session, firm_id=firm.id, model_id=target.id)}


async def move_mandate(session: AsyncSession, firm: Firm, actor: User, **terms) -> dict:
    """Put a mandate on another model. Open rebalances worked to the old one are closed. No order is placed."""
    from app.atlas import proposals
    from app.aurea_core.platform_admin import audit

    first = await prepare_move(session, firm, actor, **terms)
    await _locked(session, first["to"])
    p = await prepare_move(session, firm, actor, **terms)
    mandate, was, to = p["mandate"], p["from"], p["to"]
    mandate.model_portfolio_id = to.id
    for rec in p["open_proposals"]:
        await proposals.expire(session, rec, run_id=None, reason=f"{mandate.name} was moved to the {to.name} model.")
    if was is not None:      # the task a retirement plan raised for this mandate is done
        for task in (await session.execute(select(Task).where(
                Task.firm_id == firm.id, Task.source == RETIRE_TASK_SOURCE, Task.household_id == p["household"].id,
                Task.status == TaskStatus.OPEN))).scalars().all():
            if task.title.startswith(f"{was.name} is retiring: move {mandate.name} to"[:200]):
                task.status = TaskStatus.DONE
    by = actor.full_name or actor.email
    content = {"mandate_id": str(mandate.id), "mandate": mandate.name, "from": was.name if was else None, "to": to.name,
               "reason": p["reason"], "closed_proposals": len(p["open_proposals"])}
    audit(session, firm.id, actor, "mandate.model_moved", subject=mandate.name, detail=content)
    await ledger.append_entry(session, firm_id=firm.id, event_type="mandate_model_moved", actor=by, content=content)
    await session.flush()
    return p
