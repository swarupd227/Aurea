"""The surveillance scenario book: what each scenario's values are, and how they change (B-568).

A scenario is registered here with the values it runs on and the function that runs it. Another module adds one with
`register(Scenario(key, label, values, run))`: `run(data, values)` takes one household's `Data` and the values in force
and returns `(alerts, not_run)`, each alert `{"scenario": key, "moves": [{"id", "on", ...}], "figures": {...}}`. What a
scenario needs beyond money movements goes in `Data.extra`, filled by the monitoring loader (`txn_monitoring.inputs`).
The queue, the preview, the cases and the substantiation figures then read it with no further change.

A value nobody changed is the product's own, as built, and says so: it is not calibrated and not a legal figure (the cash
reporting line is the law's and is not changed here). Compliance proposes new values with a reason, after seeing what they
would raise on the movements held; a second person, in compliance or a branch leader, approves or rejects. Each is a row,
added and never edited. Approving closes nothing: an open alert the new values would no longer raise is carried and stays
open until a person decides it.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, markets
from app.models.enums import UserRole
from app.models.surveillance_cases import ScenarioChange, ScenarioDecision
from app.models.tenant import Firm
from app.provenance import ledger

PROPOSERS = (UserRole.COMPLIANCE,)
APPROVERS = (UserRole.COMPLIANCE, UserRole.BRANCH_LEADER)
NAMED_READERS = (UserRole.COMPLIANCE, UserRole.OPERATIONS)     # who sees which household a preview is about
PRODUCT_DEFAULT = "Product default, not calibrated"
QA = "qa_sampling"


class ScenarioError(ValueError):
    """This cannot be recorded, with the reason."""


@dataclass(frozen=True)
class Value:
    key: str
    label: str
    default: float
    low: float
    high: float
    unit: str                      # percent | days | count | times (times may be a fraction; the rest are whole)


@dataclass
class Data:
    """What a scenario reads about one household."""
    moves: list[dict]
    baseline: dict | None
    threshold: float
    today: date
    extra: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Scenario:
    key: str
    label: str
    values: tuple[Value, ...] = ()
    run: Callable[[Data, dict], tuple[list[dict], list[str]]] | None = None     # None: values only, nothing is run
    market: str | None = None      # None: every market; else the only market whose book lists it


REGISTRY: dict[str, Scenario] = {}


def register(scenario: Scenario) -> Scenario:
    REGISTRY[scenario.key] = scenario
    return scenario


register(Scenario(QA, "Quality checks on case outcomes", (
    Value("one_in", "One outcome of not substantiated in this many is checked", 10, 1, 100, "count"),)))


def _book() -> dict[str, Scenario]:
    from app.aurea_core import txn_monitoring  # noqa: F401  - registers its scenarios

    return REGISTRY


def _elsewhere(s: Scenario, firm: Firm) -> bool:
    return s.market is not None and s.market != markets.code(firm.jurisdiction)


def label(key: str) -> str:
    s = _book().get(key)
    return s.label if s else key.replace("_", " ").capitalize()


def defaults(key: str) -> dict:
    return {v.key: v.default for v in _book()[key].values}


def run_all(data: Data, values: dict[str, dict] | None = None) -> tuple[list[dict], list[str]]:
    """Every registered scenario over one household, on the values given or the product's own."""
    alerts, not_run = [], []
    for s in _book().values():
        if s.run is None:
            continue
        found, skipped = s.run(data, {**defaults(s.key), **((values or {}).get(s.key) or {})})
        alerts += found
        not_run += skipped
    return alerts, not_run


async def _rows(session: AsyncSession, firm_id: uuid.UUID) -> list[tuple[ScenarioChange, ScenarioDecision | None]]:
    changes = (await session.execute(select(ScenarioChange).where(ScenarioChange.firm_id == firm_id)
                                     .order_by(ScenarioChange.scenario, ScenarioChange.number))).scalars().all()
    decided = {d.change_id: d for d in (await session.execute(
        select(ScenarioDecision).where(ScenarioDecision.firm_id == firm_id))).scalars().all()}
    return [(c, decided.get(c.id)) for c in changes]


def _standing(rows) -> dict[str, tuple[ScenarioChange, ScenarioDecision]]:
    out = {}
    for c, d in rows:                      # in version order: the last approved wins
        if d is not None and d.decision == "approved":
            out[c.scenario] = (c, d)
    return out


async def in_force(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, dict]:
    """Each scenario's values today, with the version and who approved it (version None: the product's own)."""
    standing = _standing(await _rows(session, firm_id))
    out = {}
    for key in _book():
        got = standing.get(key)
        out[key] = {"values": {**defaults(key), **(got[0].values if got else {})}, "version": got[0].number if got else None,
                    "approved_by": got[1].decided_by if got else None, "approved_on": got[1].decided_on.isoformat() if got else None}
    return out


async def carried(session: AsyncSession, firm_id: uuid.UUID) -> list[dict]:
    """Alerts that were open when new values were approved, and which those values no longer raise."""
    out: dict[str, dict] = {}
    for _c, d in await _rows(session, firm_id):
        if d is not None:
            for a in d.carried or []:
                out[a["key"]] = a
    return list(out.values())


def _number(v: Value, raw: Any) -> float | int:
    try:
        n = float(str(raw).replace("%", "").strip())
    except ValueError:
        raise ScenarioError(f"{v.label} takes a number.")
    if not v.low <= n <= v.high:
        raise ScenarioError(f"{v.label} is from {v.low:g} to {v.high:g}.")
    if v.unit != "times":
        if n != int(n):
            raise ScenarioError(f"{v.label} takes a whole number.")
        return int(n)
    return n


def parse(key: str, raw: Any) -> dict:
    """The values a person gave, as {value key: number}: a dict, or words like "window_days=10, near_pct=75"."""
    scenario = _book().get(key)
    if scenario is None or not scenario.values:
        raise ScenarioError(f"No scenario {key!r} with values to change. They are: "
                            f"{', '.join(k for k, s in _book().items() if s.values)}.")
    if isinstance(raw, str):
        pairs = {}
        for part in raw.replace(";", ",").split(","):
            if not part.strip():
                continue
            name, sep, value = part.partition("=")
            if not sep:
                raise ScenarioError("Give each value as name=number, comma separated.")
            pairs[name.strip()] = value.strip()
    else:
        pairs = dict(raw or {})
    known = {v.key: v for v in scenario.values}
    unknown = [k for k in pairs if k not in known]
    if unknown:
        raise ScenarioError(f"{scenario.label} has no value {', '.join(unknown)}. It has: {', '.join(known)}.")
    if not pairs:
        raise ScenarioError(f"Say which value changes. {scenario.label} has: {', '.join(known)}.")
    return {k: _number(known[k], v) for k, v in pairs.items()}


async def preview(session: AsyncSession, firm_id: uuid.UUID, *, scenario: str, values: Any) -> dict:
    """What the scenario raises now and what it would raise with these values, on the movements held. Writes nothing."""
    from app.aurea_core import surveillance_cases, txn_monitoring

    given = parse(scenario, values)
    if _elsewhere(_book()[scenario], await session.get(Firm, firm_id)):
        raise ScenarioError(f"{label(scenario)} is not run in this firm's market.")
    now = await in_force(session, firm_id)
    before = now[scenario]["values"]
    after = {**before, **given}
    changed = {k: [before[k], v] for k, v in after.items() if before[k] != v}
    out = {"scenario": scenario, "label": label(scenario), "before": before, "after": after, "changed": changed,
           "since": None, "raises_now": None, "would_raise": None, "new": [], "dropped_open": [], "dropped_decided": 0}
    if _book()[scenario].run is None:
        return out
    data, names, since = await txn_monitoring.inputs(session, firm_id)
    decided = await surveillance_cases.standing_decisions(session, firm_id)

    def raised(vals: dict) -> dict[str, dict]:
        found = {}
        for hid, d in data.items():
            alerts, _ = _book()[scenario].run(d, vals)
            for a in alerts:
                row = txn_monitoring.alert_view(a, hid, names.get(hid), vals)
                found[row["key"]] = row
        return found

    was, would = raised(before), raised(after)
    brief = lambda a: {k: a[k] for k in ("key", "household_id", "household", "figures", "first_on", "last_on")}  # noqa: E731
    out.update({"since": since.isoformat(), "raises_now": len(was), "would_raise": len(would),
                "new": [brief(a) for k, a in would.items() if k not in was and k not in decided],
                "dropped_open": [brief(a) for k, a in was.items() if k not in would and k not in decided],
                "dropped_decided": sum(1 for k in was if k not in would and k in decided),
                "_carry": [a for k, a in was.items() if k not in would and k not in decided]})
    return out


def _reason(reason: str | None, least: int = 15) -> str:
    why = (reason or "").strip()
    if len(why) < least:
        raise ScenarioError("Give the reason, as you would to an examiner.")
    return why[:500]


async def prepare_change(session: AsyncSession, firm: Firm, *, role, scenario: str | None, values: Any, reason: str | None) -> dict:
    if role not in PROPOSERS:
        raise ScenarioError("New scenario values are proposed by compliance.")
    key = (scenario or "").strip().lower()
    shown = await preview(session, firm.id, scenario=key, values=values)
    if not shown["changed"]:
        raise ScenarioError("Those are already the values in force.")
    rows = [r for r in await _rows(session, firm.id) if r[0].scenario == key]
    if any(d is None for _c, d in rows):
        raise ScenarioError("A change to this scenario is already waiting for a decision: approve or reject it first.")
    return {"key": key, "number": len(rows) + 1, "preview": shown, "reason": _reason(reason)}


async def propose(session: AsyncSession, firm: Firm, *, by: str, **terms) -> dict:
    p = await prepare_change(session, firm, **terms)
    shown = p["preview"]
    session.add(ScenarioChange(
        firm_id=firm.id, scenario=p["key"], number=p["number"], values=shown["after"], reason=p["reason"],
        preview={"since": shown["since"], "raises_now": shown["raises_now"], "would_raise": shown["would_raise"],
                 "new": len(shown["new"]), "dropped_open": len(shown["dropped_open"]), "changed": shown["changed"]},
        proposed_on=firm_time.today(firm), proposed_by=by))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="scenario_values_proposed", actor=by,
                              content={"scenario": p["key"], "version": p["number"], "changed": shown["changed"], "reason": p["reason"]})
    return p


async def prepare_decision(session: AsyncSession, firm: Firm, *, role, by: str, scenario: str | None, decision: str | None,
                           reason: str | None) -> dict:
    if role not in APPROVERS:
        raise ScenarioError("New scenario values are approved by compliance or a branch leader.")
    key = (scenario or "").strip().lower()
    pending = next((c for c, d in await _rows(session, firm.id) if c.scenario == key and d is None), None)
    if pending is None:
        raise ScenarioError("No change to this scenario is waiting for a decision.")
    if pending.proposed_by == by:
        raise ScenarioError("A second person decides a change, not the one who proposed it.")
    decision = {"approve": "approved", "approved": "approved", "reject": "rejected", "rejected": "rejected"}.get((decision or "").strip().lower())
    if decision is None:
        raise ScenarioError("The decision is approve or reject.")
    shown = await preview(session, firm.id, scenario=key, values=pending.values)
    return {"change": pending, "decision": decision, "reason": _reason(reason, 10), "preview": shown}


async def decide(session: AsyncSession, firm: Firm, *, by: str, **terms) -> dict:
    p = await prepare_decision(session, firm, by=by, **terms)
    c = p["change"]
    keep = p["preview"].get("_carry", []) if p["decision"] == "approved" else []
    session.add(ScenarioDecision(firm_id=firm.id, change_id=c.id, decision=p["decision"], reason=p["reason"], carried=keep,
                                 decided_on=firm_time.today(firm), decided_by=by))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="scenario_values_decided", actor=by,
                              content={"scenario": c.scenario, "version": c.number, "decision": p["decision"], "carried": len(keep)})
    return p


def _shown(preview_: dict | None, named: bool) -> dict | None:
    if preview_ is None:
        return None
    out = {k: v for k, v in preview_.items() if k != "_carry"}
    for k in ("new", "dropped_open"):
        rows = out.get(k) or []
        out[f"{k}_count"] = len(rows)
        out[k] = rows if named else []
    return out


async def for_firm(session: AsyncSession, firm: Firm, *, role, scenario: str | None = None, values: Any = None) -> dict:
    """The book: values in force, any change waiting, the history, and a preview when values are given to test."""
    if role not in (*APPROVERS, UserRole.OPERATIONS):
        raise ScenarioError("Scenario values are read by compliance, operations and a branch leader.")
    now = await in_force(session, firm.id)
    rows = await _rows(session, firm.id)
    out = []
    for key, s in _book().items():
        if not s.values or _elsewhere(s, firm):
            continue
        got = now[key]
        history = [{"version": c.number, "values": c.values, "changed": (c.preview or {}).get("changed") or {}, "reason": c.reason,
                    "proposed_by": c.proposed_by, "proposed_on": c.proposed_on.isoformat(), "preview": c.preview,
                    "status": d.decision if d else "waiting", "decided_by": d.decided_by if d else None,
                    "decided_on": d.decided_on.isoformat() if d else None, "decision_reason": d.reason if d else None}
                   for c, d in rows if c.scenario == key]
        out.append({"key": key, "label": s.label, "version": got["version"], "approved_by": got["approved_by"],
                    "approved_on": got["approved_on"], "basis": f"Version {got['version']}" if got["version"] else PRODUCT_DEFAULT,
                    "values": [{"key": v.key, "label": v.label, "value": got["values"][v.key], "default": v.default, "unit": v.unit,
                                "low": v.low, "high": v.high} for v in s.values],
                    "waiting": next((h for h in history if h["status"] == "waiting"), None), "history": history[::-1]})
    shown = None
    if scenario and values not in (None, "", {}):
        shown = _shown(await preview(session, firm.id, scenario=scenario.strip().lower(), values=values), role in NAMED_READERS)
    return {"scenarios": out, "preview": shown, "waiting": sum(1 for s in out if s["waiting"]), "as_of": firm_time.today(firm).isoformat()}
