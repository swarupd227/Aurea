"""The workings behind the planning returns: component build-up, valuation sensitivity, a named vintage, its
methodology note and cross-checks (B-428, L200-3 India section 2).

All of it sits on the one versioned record (`aurea_core/assumptions.py`): a version carries the components, the note
and the cross-checks as they stood, and may name itself a vintage. Nothing here supplies a figure. Every component,
multiple and cross-check is a person's, with its source and its date; with none recorded there is none.

  - Equity is nominal GDP growth captured by listed earnings + dividend yield + valuation change a year. Debt is
    portfolio yield to maturity - expenses - expected credit losses. A class's return is that arithmetic only while
    every component is on file; until then the return already in use stands, and a read says which it is. While a
    build-up is complete its return moves by a component, never typed over.
  - The valuation sensitivity runs the exit multiples a person states (none is supplied) against a starting multiple,
    recorded or stated, over a stated number of years, and on request each goal's likelihood
    (`goal_tradeoff.likelihoods`, the one answer). It saves nothing.
  - A vintage is a name a person gives one version, dated, with a methodology note on file, and unique in the firm.
  - A cross-check is somebody else's figure beside the firm's. It is shown and never used by any projection.

Read API for whatever is built on a vintage (a model version, say), all keyed by `firm_id`:
  `standing_vintage` - the version in use now and the vintage its figures are, or none;
  `vintage(label=...)` - one vintage, frozen as it was recorded;
  `vintages` - every vintage the firm has named, newest first.
Keep a vintage's label and `version`; either finds the same frozen record.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.assumptions import AssumptionSetVersion
from app.models.enums import UserRole
from app.models.tenant import Firm

# class -> (component, label, unit, low, high, sign in the sum; 0 = used by the sensitivity, not by the return)
COMPONENTS: dict[str, tuple] = {
    "equity": (
        ("gdp_growth", "Nominal GDP growth captured by listed earnings", "rate", -0.1, 0.3, 1),
        ("dividend_yield", "Dividend yield", "rate", 0.0, 0.2, 1),
        ("valuation_change", "Valuation change, a year", "rate", -0.3, 0.3, 1),
        ("starting_multiple", "Starting valuation multiple", "multiple", 0.1, 500.0, 0),
    ),
    "fixed_income": (
        ("yield_to_maturity", "Portfolio yield to maturity", "rate", -0.02, 0.4, 1),
        ("expenses", "Expenses", "rate", 0.0, 0.1, -1),
        ("credit_losses", "Expected credit losses", "rate", 0.0, 0.2, -1),
    ),
}
CLASS_LABELS = {"equity": "Equity", "fixed_income": "Fixed income"}
ARITHMETIC = {"equity": "growth + dividend yield + valuation change",
              "fixed_income": "yield to maturity - expenses - credit losses"}
SOURCE_MAX = 300
VINTAGE_MAX = 24
METHODOLOGY_MAX = 4000
MAX_EXIT_MULTIPLES = 8
BUILT_SETTING = "assumption_built"      # written through with each version: the classes whose return is built
# Who may ask the sensitivity what it does to one household's goals: those who read that household's plan.
HOUSEHOLD_READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                               UserRole.OPERATIONS, UserRole.BRANCH_LEADER})
# Markets whose platform defaults are not theirs, and are said to be so; the class that carries their gold.
NOT_LOCAL_MARKETS = {"IN": "Indian"}
GOLD_CLASS = {"IN": "commodity"}


def _error(message: str):
    from app.aurea_core.assumptions import AssumptionError

    return AssumptionError(message)


def local_flags(jurisdiction: str | None, key: str, whose: str) -> dict:
    """What a figure must say about itself in a market the platform's defaults were not made for: a return,
    volatility or inflation rate nobody there has recorded is "platform, not Indian", and gold has no figure of its
    own, so the class that carries it says so. Empty for every other market."""
    market = (jurisdiction or "").upper()
    if market not in NOT_LOCAL_MARKETS or not key.startswith(("return.", "volatility.", "inflation.")):
        return {}
    out: dict = {}
    if whose == "platform":
        out["not_local"] = f"platform, not {NOT_LOCAL_MARKETS[market]}"
    if key.split(".", 1)[1] == GOLD_CLASS.get(market):
        out["carries"] = "gold"
    return out


def _pct(v: float) -> str:
    return f"{v * 100:.4f}".rstrip("0").rstrip(".") + "%"


def shown(unit: str, value) -> str:
    if value is None:
        return "not recorded"
    return _pct(float(value)) if unit == "rate" else f"{float(value):g}x" if unit == "multiple" else f"{float(value):g}"


def _spec(name: str):
    cls, _, part = str(name or "").strip().partition(".")
    for row in COMPONENTS.get(cls, ()):
        if row[0] == part:
            return cls, row
    names = ", ".join(f"{c}.{r[0]}" for c, rows in COMPONENTS.items() for r in rows)
    raise _error(f"There is no return component called '{name}'. Components: {names}.")


def built(components: dict, cls: str) -> tuple[float | None, list[str]]:
    """A class's return from its components, or None with the components still missing."""
    have = (components or {}).get(cls) or {}
    missing = [label for key, label, _u, _lo, _hi, sign in COMPONENTS[cls] if sign and key not in have]
    if missing:
        return None, missing
    return round(sum(sign * float(have[key]["value"]) for key, _l, _u, _lo, _hi, sign in COMPONENTS[cls] if sign), 6), []


def built_source(components: dict, cls: str) -> str:
    parts = []
    for key, label, unit, _lo, _hi, sign in COMPONENTS[cls]:
        if sign:
            lead = ("" if not parts else " - " if sign < 0 else " + ")
            parts.append(f"{lead}{label.lower()} {shown(unit, components[cls][key]['value'])}")
    return "Built from components: " + "".join(parts)


def built_refusal(cls: str) -> str:
    return (f"The {CLASS_LABELS[cls].lower()} return is built from its components ({ARITHMETIC[cls]}). Change a "
            "component, or withdraw one, instead of typing the return over it.")


def carried(recorded: AssumptionSetVersion | None) -> dict:
    """What a new version keeps from the one standing, when it changes none of it. A vintage is never carried: it is
    the name of one version."""
    return {"components": dict((recorded.components if recorded else None) or {}),
            "methodology": recorded.methodology if recorded else None,
            "cross_checks": list((recorded.cross_checks if recorded else None) or [])}


def _date(value, today: date, what: str) -> str:
    try:
        d = date.fromisoformat(str(value or "").strip())
    except ValueError:
        raise _error(f"{what} needs its date, as YYYY-MM-DD.") from None
    if d > today:
        raise _error(f"{what} cannot be dated after today.")
    return d.isoformat()


def _number(value, lo: float, hi: float, unit: str, what: str) -> float:
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError
        v = float(value)
    except (TypeError, ValueError):
        raise _error(f"{what} needs a number.") from None
    if not lo <= v <= hi:
        hint = " as a yearly fraction (0.07 for 7%)" if unit == "rate" else ""
        raise _error(f"{what} must be between {lo:g} and {hi:g}{hint}.")
    return v


def _source(value, what: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise _error(f"{what} needs its source: where the figure comes from.")
    if len(text) > SOURCE_MAX:
        raise _error(f"A source is at most {SOURCE_MAX} characters.")
    return text


def plan(recorded: AssumptionSetVersion | None, now: dict[str, dict], today: date, *, taken: list[str],
         direct: set[str], components: list | None = None, vintage: str | None = None, vintage_on: str | None = None,
         methodology: str | None = None, cross_checks: list | None = None) -> dict:
    """The workings a new version would carry, checked, and the class returns they would build. `now` is every figure
    as it stands, `direct` the figures the same version changes by hand, `taken` the vintage labels already used."""
    from app.aurea_core.assumptions import FIGURES

    was = carried(recorded)
    new = {cls: dict(parts) for cls, parts in was["components"].items()}
    changes, touched, seen = [], set(), set()
    for c in components or []:
        c = c or {}
        cls, (key, label, unit, lo, hi, sign) = _spec(c.get("component"))
        name = f"{cls}.{key}"
        what = f"{CLASS_LABELS[cls]}, {label[0].lower()}{label[1:]}"
        if name in seen:
            raise _error(f"{what} is named twice.")
        seen.add(name)
        before = (new.get(cls) or {}).get(key)
        if c.get("withdraw"):
            if before is None:
                raise _error(f"{what} is not on file, so there is nothing to withdraw.")
            new[cls] = {k: v for k, v in new[cls].items() if k != key}
            after = None
        else:
            after = {"value": _number(c.get("value"), lo, hi, unit, what), "source": _source(c.get("source"), what),
                     "as_of": _date(c.get("as_of"), today, what)}
            if before == after:
                raise _error(f"{what} is already recorded with that value, source and date.")
            new[cls] = {**(new.get(cls) or {}), key: after}
        if sign:
            touched.add(cls)
        changes.append({"key": name, "class": cls, "label": what, "unit": unit,
                        "before": before["value"] if before else None, "after": after["value"] if after else None,
                        "source": after["source"] if after else None, "as_of": after["as_of"] if after else None,
                        "withdrawn": after is None})
    new = {cls: parts for cls, parts in new.items() if parts}

    derived, overrides, incomplete, complete = [], {}, [], []
    for cls in COMPONENTS:
        value, missing = built(new, cls)
        figure = f"return.{cls}"
        if value is not None:
            complete.append(cls)
            if figure in direct:
                raise _error(built_refusal(cls))
            if cls in touched:
                spec = FIGURES[figure]
                if not spec.lo <= value <= spec.hi:
                    raise _error(f"These components give a {CLASS_LABELS[cls].lower()} return of {_pct(value)}, outside "
                                 f"{_pct(spec.lo)} to {_pct(spec.hi)}.")
                derived.append({"key": figure, "label": spec.label, "unit": spec.unit, "before": now[figure]["value"],
                                "before_whose": now[figure]["whose"], "after": value,
                                "source": built_source(new, cls), "built": True})
        elif cls in touched:
            if built(was["components"], cls)[0] is not None and figure not in direct:
                # The return stays as last built; its source must not go on claiming components that are not all there.
                overrides[figure] = (f"Last built from components in version {recorded.version}; a component has since "
                                     "been withdrawn and the figure stands as it was")
            if new.get(cls):
                incomplete.append({"class": cls, "label": CLASS_LABELS[cls], "missing": missing})

    note = was["methodology"]
    note_changed = False
    if methodology is not None and str(methodology).strip():
        text = str(methodology).strip()
        if len(text) > METHODOLOGY_MAX:
            raise _error(f"A methodology note is at most {METHODOLOGY_MAX} characters.")
        if text == note:
            raise _error("That methodology note is already the one on file.")
        note, note_changed = text, True

    checks = [dict(x) for x in was["cross_checks"]]
    check_changes, seen_checks = [], set()
    for c in cross_checks or []:
        c = c or {}
        figure = str(c.get("figure") or "").strip()
        spec = FIGURES.get(figure)
        if spec is None:
            raise _error(f"There is no planning figure called '{figure}' to cross-check.")
        what = f"Cross-check of {spec.label[0].lower()}{spec.label[1:]}"
        source = _source(c.get("source"), what)
        identity = (figure, source.casefold())
        if identity in seen_checks:
            raise _error(f"{what} from that source is named twice.")
        seen_checks.add(identity)
        before = next((x for x in checks if (x["figure"], x["source"].casefold()) == identity), None)
        if c.get("withdraw"):
            if before is None:
                raise _error(f"{what} from that source is not on file.")
            checks.remove(before)
            after = None
        else:
            after = {"figure": figure, "value": _number(c.get("value"), spec.lo, spec.hi, spec.unit, what),
                     "source": source, "as_of": _date(c.get("as_of"), today, what)}
            if before == after:
                raise _error(f"{what} is already recorded with that value, source and date.")
            if before is not None:
                checks[checks.index(before)] = after
            else:
                checks.append(after)
        check_changes.append({"figure": figure, "label": spec.label, "unit": spec.unit, "source": source,
                              "before": before["value"] if before else None, "after": after["value"] if after else None,
                              "as_of": after["as_of"] if after else None, "in_use": now[figure]["value"],
                              "withdrawn": after is None})

    label = str(vintage or "").strip() or None
    dated = None
    if label:
        if len(label) > VINTAGE_MAX:
            raise _error(f"A vintage's name is at most {VINTAGE_MAX} characters.")
        if label.casefold() in {t.casefold() for t in taken}:
            raise _error(f"The firm already has a vintage called {label}. A vintage names one version.")
        dated = _date(vintage_on, today, f"Vintage {label}")
        if not note:
            raise _error("A vintage needs a methodology note: say how these figures were arrived at.")
    elif str(vintage_on or "").strip():
        raise _error("A vintage date needs the vintage's name.")

    return {"components": new, "component_changes": changes, "derived": derived, "source_overrides": overrides,
            "built": complete, "incomplete": incomplete, "methodology": note, "methodology_changed": note_changed,
            "cross_checks": checks, "cross_check_changes": check_changes, "vintage": label, "vintage_on": dated}


# ── Reading ──────────────────────────────────────────────────────────────────────────────────────────────────

def build_up_view(recorded: AssumptionSetVersion | None, figures: dict[str, dict]) -> list[dict]:
    """Each class that can be built: its components as recorded, what is missing, and which the return in use is."""
    on_file = (recorded.components if recorded else None) or {}
    out = []
    for cls, rows in COMPONENTS.items():
        value, missing = built(on_file, cls)
        figure = figures[f"return.{cls}"]
        uses = "components" if value is not None and abs(float(figure["value"]) - value) < 1e-9 else "existing figure"
        have = on_file.get(cls) or {}
        out.append({"class": cls, "label": CLASS_LABELS[cls], "arithmetic": ARITHMETIC[cls], "recorded": bool(have),
                    "complete": value is not None, "missing": missing, "built": value, "uses": uses,
                    "in_use": figure["value"], "whose": figure["whose"], "source": figure["source"],
                    "components": [{"component": f"{cls}.{key}", "label": label, "unit": unit, "in_sum": bool(sign),
                                    "sign": sign, **(have.get(key) or {"value": None, "source": None, "as_of": None})}
                                   for key, label, unit, _lo, _hi, sign in rows]})
    return out


def cross_check_view(recorded: AssumptionSetVersion | None, figures: dict[str, dict]) -> list[dict]:
    out = []
    for c in (recorded.cross_checks if recorded else None) or []:
        ours = figures.get(c["figure"])
        if ours is None:
            continue
        gap = None if ours["value"] is None else round(float(ours["value"]) - float(c["value"]), 6)
        out.append({**c, "label": ours["label"], "unit": ours["unit"], "in_use": ours["value"], "difference": gap,
                    "used": False})
    return out


async def _versions(session: AsyncSession, firm_id: uuid.UUID) -> list[AssumptionSetVersion]:
    return list((await session.execute(select(AssumptionSetVersion).where(AssumptionSetVersion.firm_id == firm_id)
                                       .order_by(AssumptionSetVersion.version.desc()))).scalars().all())


async def labels_taken(session: AsyncSession, *, firm_id: uuid.UUID) -> list[str]:
    return [v.vintage for v in await _versions(session, firm_id) if v.vintage]


def _same_figures(a: AssumptionSetVersion, b: AssumptionSetVersion) -> bool:
    return (a.figures or {}) == (b.figures or {}) and (a.components or {}) == (b.components or {})


def _frozen(row: AssumptionSetVersion, *, current: bool) -> dict:
    return {"vintage": row.vintage, "vintage_on": row.vintage_on.isoformat() if row.vintage_on else None,
            "version": row.version, "recorded_by": row.made_by_name,
            "recorded_at": row.created_at.isoformat() if row.created_at else None,
            "figures": dict(row.figures or {}), "sources": dict(row.sources or {}),
            "components": dict(row.components or {}), "methodology": row.methodology,
            "cross_checks": list(row.cross_checks or []), "current": current}


def _standing(rows: list[AssumptionSetVersion]) -> dict:
    """`rows` newest first."""
    latest = rows[0] if rows else None
    named = next((v for v in rows if v.vintage), None)
    holds = bool(named and _same_figures(named, latest))
    return {"version": latest.version if latest else None,
            "vintage": named.vintage if holds else None,
            "vintage_on": named.vintage_on.isoformat() if holds and named.vintage_on else None,
            "latest_named": None if named is None else {
                "vintage": named.vintage, "vintage_on": named.vintage_on.isoformat() if named.vintage_on else None,
                "version": named.version}}


async def standing_vintage(session: AsyncSession, *, firm_id: uuid.UUID) -> dict:
    """The version in use, and the vintage its figures and components are: the newest named one, while nothing it
    froze has changed since. After a change, `vintage` is None and `latest_named` still says which came last."""
    return _standing(await _versions(session, firm_id))


async def vintage(session: AsyncSession, *, firm_id: uuid.UUID, label: str) -> dict | None:
    """One vintage as it was recorded, or None where the firm has none of that name."""
    rows = await _versions(session, firm_id)
    row = next((v for v in rows if v.vintage and v.vintage.casefold() == str(label or "").strip().casefold()), None)
    return None if row is None else _frozen(row, current=_standing(rows)["vintage"] == row.vintage)


async def vintages(session: AsyncSession, *, firm_id: uuid.UUID) -> list[dict]:
    """Every vintage the firm has named, newest first."""
    rows = await _versions(session, firm_id)
    stands = _standing(rows)["vintage"]
    return [_frozen(v, current=v.vintage == stands) for v in rows if v.vintage]


def methodology_view(rows: list[AssumptionSetVersion]) -> dict | None:
    """The note on file and the version that first stated it. `rows` newest first."""
    if not rows or not rows[0].methodology:
        return None
    text, since = rows[0].methodology, rows[0].version
    for v in rows[1:]:
        if v.methodology != text:
            break
        since = v.version
    return {"text": text, "stated_in": since}


async def view(session: AsyncSession, firm: Firm, recorded: AssumptionSetVersion | None, figures: dict[str, dict]) -> dict:
    rows = await _versions(session, firm.id)
    return {"build_up": build_up_view(recorded, figures), "cross_checks": cross_check_view(recorded, figures),
            "methodology": methodology_view(rows), "vintage": _standing(rows)}


# ── The valuation sensitivity ────────────────────────────────────────────────────────────────────────────────

async def sensitivity(session: AsyncSession, firm: Firm, *, role: UserRole, exit_multiples: list | None,
                      years=None, starting_multiple=None, household_id: uuid.UUID | None = None) -> dict:
    """The equity return at each exit multiple a person states: growth + dividend yield + the yearly change that
    takes the starting multiple to the exit multiple over the stated years. With a household, each goal's likelihood
    on each of those returns, beside the likelihood on the return in use. Nothing is written."""
    from app.aurea_core import assumptions, firm_time, goal_tradeoff
    from app.aurea_core.graph import household_brain

    if household_id is not None and role not in HOUSEHOLD_READERS:
        raise assumptions.NotOwner("A household's goals are read by its advisers, paraplanners, the portfolio team, "
                                   "operations, compliance and branch leaders. The returns can be run without one.")
    recorded = await assumptions.latest(session, firm.id)
    equity = ((recorded.components if recorded else None) or {}).get("equity") or {}
    absent = [label for key, label, *_ in COMPONENTS["equity"][:2] if key not in equity]
    if absent:
        raise _error(f"Not assessed: no {' or '.join(a[0].lower() + a[1:] for a in absent)} is on file. Research or "
                     "the portfolio team records it with its source (record_assumption_set, components).")
    if not isinstance(exit_multiples, (list, tuple)) or not exit_multiples:
        raise _error("State the exit multiples to test: none is supplied.")
    if len(exit_multiples) > MAX_EXIT_MULTIPLES:
        raise _error(f"At most {MAX_EXIT_MULTIPLES} exit multiples at once.")
    exits = [_number(m, 0.1, 500.0, "multiple", "An exit multiple") for m in exit_multiples]
    if len(set(exits)) != len(exits):
        raise _error("An exit multiple is named twice.")
    if years in (None, ""):
        raise _error("State the number of years over which the multiple moves.")
    span = _number(years, 1, 50, "years", "The number of years")
    if span != int(span):
        raise _error("The number of years is a whole number.")
    span = int(span)
    if starting_multiple not in (None, ""):
        start = {"value": _number(starting_multiple, 0.1, 500.0, "multiple", "The starting multiple"),
                 "basis": "stated", "source": None, "as_of": None}
    elif "starting_multiple" in equity:
        start = {**equity["starting_multiple"], "basis": "recorded"}
    else:
        raise _error("Not assessed: no starting multiple is on file. State it, or have research record it.")

    figures = assumptions.figures_now(firm, recorded)
    in_use = figures["return.equity"]
    growth, dividend = equity["gdp_growth"], equity["dividend_yield"]
    rows = []
    for m in exits:
        change = (m / start["value"]) ** (1 / span) - 1
        expected = growth["value"] + dividend["value"] + change
        rows.append({"exit_multiple": m, "valuation_change": round(change, 6), "return": round(expected, 6),
                     "difference": round(expected - float(in_use["value"]), 6)})

    household = None
    if household_id is not None:
        brain = await household_brain(session, household_id, firm_id=firm.id)
        if not brain:
            raise _error("That household was not found.")
        today = firm_time.today(firm)
        base = goal_tradeoff.likelihoods(brain, today)
        pool = brain["totals"]["total_value"] or 0.0
        held = (brain["totals"]["by_asset_class"] or {}).get("equity") or 0.0
        household = {"id": str(household_id), "name": brain["household"]["name"],
                     "equity_share": round(held / pool, 4) if pool else None,
                     "goals": [{"id": g["id"], "goal": g["name"], "in_use": g["success_probability"]} for g in base["goals"]]}
        cma = brain["planning"]["cma"]
        for row in rows:
            changed = {**brain, "planning": {**brain["planning"],
                                             "cma": {**cma, "equity": [row["return"], cma["equity"][1]]}}}
            got = {g["id"]: g["success_probability"] for g in goal_tradeoff.likelihoods(changed, today)["goals"]}
            row["goals"] = [{"id": g["id"], "goal": g["goal"], "success_probability": got[g["id"]],
                             "change": round(got[g["id"]] - g["in_use"], 3)} for g in household["goals"]]

    standing = await standing_vintage(session, firm_id=firm.id)
    return {"version": standing["version"], "vintage": standing["vintage"], "years": span,
            "arithmetic": "growth + dividend yield + (exit / starting multiple) ^ (1 / years) - 1",
            "growth": growth, "dividend_yield": dividend, "starting_multiple": start,
            "in_use": {"value": in_use["value"], "whose": in_use["whose"], "source": in_use["source"]},
            "rows": rows, "household": household,
            # The engine takes one return, so a goal past the stated years carries the same yearly change throughout.
            "applied": "every year of the projection" if household else None, "saved": False}
