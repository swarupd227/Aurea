"""The scheme screen: the process-driven measures a research desk reads a mutual fund scheme by (B-445, India L200-3).

For one plan of one scheme: rolling returns, drawdown, downside capture, expense trend, assets and inflows, manager
tenure against the record, and style drift. **Measures, not a verdict:** there is no score, no ranking and no
recommendation, and nothing here changes a shelf decision, a holding or an order.

What a figure may stand on, and nothing else:

  - **Returns** come only from `price_history.read_series`: real prices the product holds (an AMFI NAV, a feed's close)
    and history a person loaded from a file. A synthetic or stated price never enters. Nothing is interpolated or filled.
  - A **month-end** is the last value held in a month that is over, within MONTH_END_DAYS of its last day. A month with
    none is not held, and no measure steps over it.
  - **Rolling return**: every N-year window from one held month-end to the month-end N years later, annualised
    (end/start)^(1/N) - 1. It needs MIN_WINDOWS of them.
  - **Drawdown**: the deepest fall from a running high on every date held inside the N years to the latest month-end,
    with every month-end of those years held. A fall between two held dates is not seen.
  - **Downside capture**: over the same N years, the months in which the reference fell: the scheme's geometric mean
    monthly return in those months divided by the reference's. It needs MIN_DOWN_MONTHS such months.
  - A **reference** is an instrument this firm lists, named for the scheme by research or the portfolio team. It is
    never called the benchmark: no index series is held (a licence). With none named, or too little history of it,
    the comparison is not assessed.
  - **Expense trend** is the ratios recorded from documents (`record_scheme_ter`); **assets, inflows and the manager**
    are the scheme facts recorded from documents (`scheme_facts`). A strategy capacity figure is not on file.
  - **Style drift** is a recorded disclosure's portfolio read against limits recorded from the scheme document. With no
    limit recorded nothing is flagged; a share the disclosure does not state is "not stated", never nothing.
  - A window that starts before the recorded manager took over is flagged.

Too little history is "not assessed", with the reason.

**Read API** (what B-446's research file and watch triggers read; writes nothing; plain JSON-ready values; returns,
shares and ratios are fractions; firm_id is keyword-only):

    await screens(session, firm_id=..., instrument_ids=None, today=None)   {instrument_id: screen} for the firm's schemes
    await screen_of(session, firm_id=..., instrument_id=..., today=None)   one screen, or None if not this firm's scheme
    await references(session, firm_id=...)                                 {instrument_id: the reference Instrument}

    screen["history"]    month_ends, first, last, latest_on, months_missing, sources, from_file, files
    screen["reference"]  {symbol, name, document, as_of, month_ends} or None
    screen["windows"]    for 1, 3 and 5 years: rolling {assessed, reason, windows, median, low, high, negative, latest,
                         under_manager, against: {assessed, windows, median, reference_median, ahead}},
                         drawdown {assessed, depth, peak_on, trough_on, recovered_on, month_end, reference_month_end},
                         capture {assessed, capture, down_months, scheme_down, reference_down}, predates_manager
    screen["manager"]    {recorded, name, since, years, history: [{name, since, as_of, document}]}   (manager exit)
    screen["expense"]    {assessed, latest, series, change_points}
    screen["capacity"]   {aum, aum_change, inflow_status, inflows}                                    (asset surge)
    screen["drift"]      {assessed, limits, split, outside: [{bucket, bound, limit, share, since}]}    (style drift)
    screen["category"]   {ter, aum, cap: {state, cap_pct, reason}, minimum: {applies, assessed, lines}}      (B-544, category_checks)
"""
from __future__ import annotations

import calendar
import re
import uuid
from collections import Counter
from datetime import date, timedelta
from statistics import median

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import category_checks, firm_time, markets, price_history, scheme_facts
from app.core.db import utcnow
from app.models.enums import MarketType
from app.models.india_batch_c import SchemeTer
from app.models.portfolio import Instrument
from app.models.scheme_screen import SchemePortfolio, SchemeScreenBasis
from app.models.tenant import Firm
from app.provenance import ledger

# Who records what the screen reads: the people who keep the shelf. Reading is for staff.
RECORDERS = scheme_facts.RECORDERS

WINDOWS = (1, 3, 5)             # years
MONTH_END_DAYS = 7
MIN_WINDOWS = 12
MIN_DOWN_MONTHS = 3
STALE_DAYS = 45
DISCLOSURES_SHOWN = 12
MAX_HOLDINGS = 50
BUCKETS = {"large": "Large cap", "mid": "Mid cap", "small": "Small cap", "international": "International", "equity": "All equity",
           "debt": "Debt", "cash": "Cash", "other": "Other"}
TOTALS = ("equity",)            # a bucket that contains others, so it is left out of the 100% check
BOUNDS = {"min": "at least", "max": "at most"}
STATES = {"within": "Within", "below": "Below", "above": "Above", "not_stated": "Not stated"}
METHOD = [
    f"A month-end is the last value held in a finished month, within {MONTH_END_DAYS} days of its end",
    f"Rolling: every N-year month-end window, annualised; at least {MIN_WINDOWS} windows",
    "Drawdown: the deepest fall from a running high on the dates held, every month-end of the window held",
    f"Downside capture: geometric mean month in the reference's falling months, scheme over reference; at least {MIN_DOWN_MONTHS}",
    "NAV or close only: price return; a distribution paid out is not added back",
]
NOT_MODELLED = [
    "A benchmark or total return index: no index series is held, so a reference is an instrument this firm lists",
    "Style read from holdings issue by issue: only the split and holdings a person recorded from a disclosure",
    "A strategy's capacity: no figure for it is on file, so assets are shown and not judged",
    "SEBI's category limits: only limits a person recorded from the scheme document are checked",
    "A score, a rating or a ranking",
]
ENDS_NOTE = "Measures only: no score, no ranking, and nothing is changed"


class ScreenError(ValueError):
    """This cannot be read or recorded, with the reason."""


# -- Pure measures ------------------------------------------------------------------------------------------------------

def _key(day: date) -> int:
    return day.year * 12 + day.month - 1


def _month(key: int) -> str:
    return date(key // 12, key % 12 + 1, 1).strftime("%b %Y")


def _end_of(key: int) -> date:
    year, month = key // 12, key % 12 + 1
    return date(year, month, calendar.monthrange(year, month)[1])


def month_ends(points: list[tuple[date, float]], today: date) -> dict[int, tuple[date, float]]:
    """{month: (date, value)} for each finished month whose last held value is close enough to its end."""
    last: dict[int, tuple[date, float]] = {}
    for day, value in sorted(points):
        if value > 0:
            last[_key(day)] = (day, value)
    return {k: v for k, v in last.items() if _end_of(k) < today and (_end_of(k) - v[0]).days <= MONTH_END_DAYS}


def _annual(start: float, end: float, years: int) -> float:
    return (end / start) ** (1 / years) - 1


def rolling(held: dict, years: int, reference: dict | None = None, since: date | None = None) -> dict:
    """Every window of `years` between two held month-ends; the reference over exactly the same months."""
    n = 12 * years
    pairs = [(k - n, k) for k in sorted(held) if k - n in held]
    out: dict = {"assessed": len(pairs) >= MIN_WINDOWS, "windows": len(pairs), "reason": None, "against": None}
    if not out["assessed"]:
        span = f"{len(held)} month-end(s) held, {_month(min(held))} to {_month(max(held))}" if held else "no month-end is held"
        out["reason"] = f"{len(pairs)} of the {MIN_WINDOWS} {years}-year windows needed: {span}"
        return out
    values = [_annual(held[a][1], held[b][1], years) for a, b in pairs]
    first, final = pairs[0], pairs[-1]
    out.update(
        possible=max(0, max(held) - min(held) - n + 1), from_on=held[first[0]][0].isoformat(), to_on=held[final[1]][0].isoformat(),
        median=round(median(values), 4), low=round(min(values), 4), high=round(max(values), 4),
        negative=sum(1 for v in values if v < 0),
        latest={"from_on": held[final[0]][0].isoformat(), "to_on": held[final[1]][0].isoformat(), "return": round(values[-1], 4)},
        predates_manager=None if since is None else held[first[0]][0] < since,
        under_manager=None if since is None else sum(1 for a, _ in pairs if held[a][0] >= since))
    if reference is not None:
        both = [((a, b), v) for (a, b), v in zip(pairs, values) if a in reference and b in reference]
        if len(both) < MIN_WINDOWS:
            out["against"] = {"assessed": False, "windows": len(both),
                              "reason": f"the reference covers {len(both)} of the same windows; {MIN_WINDOWS} are needed"}
        else:
            theirs = [_annual(reference[a][1], reference[b][1], years) for (a, b), _ in both]
            mine = [v for _, v in both]
            out["against"] = {"assessed": True, "windows": len(both), "reason": None, "median": round(median(mine), 4),
                              "reference_median": round(median(theirs), 4), "ahead": sum(1 for m, t in zip(mine, theirs) if m > t),
                              "latest_reference": round(theirs[-1], 4) if both[-1][0] == final else None}
    return out


def _trailing(held: dict, years: int) -> tuple[list[int] | None, str | None]:
    """The month keys of the `years` to the latest held month-end, or why they cannot be read."""
    if not held:
        return None, "no month-end is held"
    end = max(held)
    keys = list(range(end - 12 * years, end + 1))
    if min(held) > keys[0]:
        return None, f"history starts {_month(min(held))}: shorter than {years} year(s) to {_month(end)}"
    missing = [k for k in keys if k not in held]
    if missing:
        named = ", ".join(_month(k) for k in missing[:3]) + (" and more" if len(missing) > 3 else "")
        return None, f"{len(missing)} of {len(keys)} month-ends not held: {named}"
    return keys, None


def _fall(points: list[tuple[date, float]]) -> tuple[float, date | None, date | None, float | None]:
    """(depth at or below nothing, the high's date, the low's date, the high) over dated values in order."""
    high = high_on = None
    worst, peak_on, trough_on, peak = 0.0, None, None, None
    for day, value in points:
        if high is None or value >= high:
            high, high_on = value, day
        elif value / high - 1 < worst:
            worst, peak_on, trough_on, peak = value / high - 1, high_on, day, high
    return worst, peak_on, trough_on, peak


def drawdown(points: list[tuple[date, float]], held: dict, years: int, reference: dict | None = None) -> dict:
    keys, why = _trailing(held, years)
    if keys is None:
        return {"assessed": False, "reason": why}
    start, end = held[keys[0]][0], held[keys[-1]][0]
    inside = sorted((d, v) for d, v in points if start <= d <= end and v > 0)
    depth, peak_on, trough_on, peak = _fall(inside)
    back = None if peak is None else next((d for d, v in sorted(points) if d > trough_on and v >= peak), None)
    out = {"assessed": True, "reason": None, "from_on": start.isoformat(), "to_on": end.isoformat(), "dates": len(inside),
           "depth": round(depth, 4), "peak_on": peak_on.isoformat() if peak_on else None,
           "trough_on": trough_on.isoformat() if trough_on else None, "recovered_on": back.isoformat() if back else None,
           "month_end": round(_fall([held[k] for k in keys])[0], 4), "reference_month_end": None, "reference_reason": None}
    if reference is not None:
        gaps = sum(1 for k in keys if k not in reference)
        if gaps:
            out["reference_reason"] = f"the reference lacks {gaps} of {len(keys)} month-ends"
        else:
            out["reference_month_end"] = round(_fall([reference[k] for k in keys])[0], 4)
    return out


def _geometric(returns: list[float]) -> float:
    grown = 1.0
    for r in returns:
        grown *= 1 + r
    return grown ** (1 / len(returns)) - 1


def downside_capture(held: dict, reference: dict | None, years: int) -> dict:
    if reference is None:
        return {"assessed": False, "reason": "no reference is named for this scheme"}
    keys, why = _trailing(held, years)
    if keys is None:
        return {"assessed": False, "reason": why}
    gaps = sum(1 for k in keys if k not in reference)
    if gaps:
        return {"assessed": False, "reason": f"the reference lacks {gaps} of {len(keys)} month-ends"}
    moves = [(held[k][1] / held[k - 1][1] - 1, reference[k][1] / reference[k - 1][1] - 1) for k in keys[1:]]
    down = [(s, r) for s, r in moves if r < 0]
    if len(down) < MIN_DOWN_MONTHS:
        return {"assessed": False, "down_months": len(down),
                "reason": f"the reference fell in {len(down)} of {len(moves)} months; {MIN_DOWN_MONTHS} are needed"}
    mine, theirs = _geometric([s for s, _ in down]), _geometric([r for _, r in down])
    return {"assessed": True, "reason": None, "capture": round(mine / theirs, 4), "down_months": len(down), "months": len(moves),
            "scheme_down": round(mine, 4), "reference_down": round(theirs, 4), "from_on": held[keys[0]][0].isoformat(),
            "to_on": held[keys[-1]][0].isoformat()}


# -- Reading what is on file --------------------------------------------------------------------------------------------

async def _bases(session: AsyncSession, firm_id: uuid.UUID) -> list[SchemeScreenBasis]:
    """Every basis record, the one that stands last."""
    return list((await session.execute(select(SchemeScreenBasis).where(SchemeScreenBasis.firm_id == firm_id).order_by(
        SchemeScreenBasis.as_of, SchemeScreenBasis.created_at, SchemeScreenBasis.id))).scalars().all())


def _standing_basis(rows: list[SchemeScreenBasis]) -> tuple[dict, dict]:
    """({instrument: the row naming its reference}, {instrument: the row stating its limits}), the standing ones only."""
    named: dict = {}
    limits: dict = {}
    for row in rows:
        if row.states_reference:
            named[row.instrument_id] = row
        if row.limits is not None:
            limits[row.instrument_id] = row
    return ({i: r for i, r in named.items() if r.reference_instrument_id is not None},
            {i: r for i, r in limits.items() if r.limits})


async def references(session: AsyncSession, *, firm_id: uuid.UUID) -> dict[uuid.UUID, Instrument]:
    """The reference standing for each scheme that has one named."""
    named, _ = _standing_basis(await _bases(session, firm_id))
    if not named:
        return {}
    found = {i.id: i for i in (await session.execute(select(Instrument).where(
        Instrument.firm_id == firm_id, Instrument.id.in_([r.reference_instrument_id for r in named.values()])))).scalars().all()}
    return {i: found[r.reference_instrument_id] for i, r in named.items() if r.reference_instrument_id in found}


async def portfolios(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID | None = None) -> list[SchemePortfolio]:
    """The portfolio standing for each scheme and date: a later record of the same date stands over an earlier one."""
    stmt = select(SchemePortfolio).where(SchemePortfolio.firm_id == firm_id)
    if instrument_id is not None:
        stmt = stmt.where(SchemePortfolio.instrument_id == instrument_id)
    rows = (await session.execute(stmt.order_by(SchemePortfolio.as_of, SchemePortfolio.created_at, SchemePortfolio.id))).scalars().all()
    return list({(r.instrument_id, r.as_of): r for r in rows}.values())


def _manager(facts: list, standing, today: date) -> dict:
    changes: list[dict] = []
    for row in facts:       # oldest document first
        if row.manager_name is None:
            continue
        said = {"name": row.manager_name, "since": row.manager_since.isoformat() if row.manager_since else None,
                "as_of": row.as_of.isoformat(), "document": row.document}
        if changes and changes[-1]["name"].lower() == said["name"].lower() and said["since"] in (None, changes[-1]["since"]):
            continue
        changes.append(said)
    name, since = standing.manager_name, standing.manager_since
    source = standing.sources.get("manager_name")
    return {"recorded": name is not None, "name": name, "since": since.isoformat() if since else None,
            "years": round((today - since).days / 365.25, 1) if since else None,
            "document": source.document if source else None, "as_of": source.as_of.isoformat() if source else None,
            "reason": "no manager is recorded" if name is None else (None if since else "the date they took over is not recorded"),
            "history": list(reversed(changes))}


def _expense(rows: list[SchemeTer], ids: dict) -> dict:
    if not ids.get("scheme") or not ids.get("plan"):
        return {"assessed": False, "reason": "the fund carries no scheme name and plan to read a ratio by", "series": [], "latest": None}
    mine = {r.as_of: r for r in rows if r.scheme.lower() == ids["scheme"].lower() and r.plan == ids["plan"]}  # later record stands
    series = [{"as_of": d.isoformat(), "ter_pct": float(mine[d].ter_pct), "document": mine[d].source_document} for d in sorted(mine)]
    out = {"assessed": len(series) >= 2, "series": series, "latest": series[-1] if series else None, "plan": ids["plan"],
           "reason": None if len(series) >= 2 else ("one ratio is on file, so there is no trend" if series else "no expense ratio is recorded")}
    if out["assessed"]:
        out.update(change_points=round(series[-1]["ter_pct"] - series[0]["ter_pct"], 3), from_on=series[0]["as_of"], to_on=series[-1]["as_of"])
    return out


def _capacity(facts: list, standing, say) -> dict:
    assets = {r.aum_on: r for r in facts if r.aum is not None}     # later document stands for the same date
    series = [{"on": d.isoformat(), "aum": float(assets[d].aum), "shown": say(float(assets[d].aum)), "document": assets[d].document}
              for d in sorted(assets)]
    inflows = [{"as_of": r.as_of.isoformat(), "status": r.inflow_status, "note": r.inflow_note, "document": r.document}
               for r in facts if r.inflow_status is not None]
    out = {"aum": series, "aum_change": None, "inflow_status": standing.inflow_status, "inflows": list(reversed(inflows)),
           "aum_reason": None if len(series) >= 2 else ("one assets figure is on file, so there is no change" if series else
                                                        "no assets figure is recorded"),
           "limit": "no strategy capacity figure is on file"}
    if len(series) >= 2:
        out.update(aum_change=round(series[-1]["aum"] / series[0]["aum"] - 1, 4), from_on=series[0]["on"], to_on=series[-1]["on"])
    return out


def _state(split: dict, limit: dict) -> str:
    share = split.get(limit["bucket"])
    if share is None:
        return "not_stated"
    if limit["bound"] == "min":
        return "below" if share < limit["share"] - 1e-9 else "within"
    return "above" if share > limit["share"] + 1e-9 else "within"


def _holding_key(h: dict, by_isin: bool) -> str:
    return h["isin"] if by_isin and h.get("isin") else h["name"].lower()


def _holdings(rows: list[SchemePortfolio]) -> dict | None:
    stated = [r for r in rows if r.holdings]
    if not stated:
        return None
    now = stated[-1]
    before = stated[-2] if len(stated) > 1 else None
    listed = [{**h, "change": None, "new": False} for h in now.holdings]
    left: list[dict] = []
    if before is not None:
        by_isin = all(h.get("isin") for h in now.holdings + before.holdings)
        was = {_holding_key(h, by_isin): h for h in before.holdings}
        for h in listed:
            old = was.pop(_holding_key(h, by_isin), None)
            h["new"], h["change"] = old is None, None if old is None else round(h["weight"] - old["weight"], 4)
        left = list(was.values())
    return {"as_of": now.as_of.isoformat(), "document": now.document, "previous_as_of": before.as_of.isoformat() if before else None,
            "listed": listed, "listed_share": round(sum(h["weight"] for h in listed), 4), "not_in_list_now": left}


def drift(rows: list[SchemePortfolio], basis: SchemeScreenBasis | None) -> dict:
    """The recorded disclosures against the limits recorded from the scheme document, oldest first in `rows`."""
    limits = list(basis.limits) if basis else []
    split_rows = [r for r in rows if r.cap_split]
    latest = split_rows[-1] if split_rows else None
    out: dict = {
        "limits_document": basis.document if basis else None, "limits_as_of": basis.as_of.isoformat() if basis else None,
        "as_of": latest.as_of.isoformat() if latest else None, "document": latest.document if latest else None,
        "split": latest.cap_split if latest else None, "limits": [], "outside": [], "holdings": _holdings(rows),
        "disclosures": [{"as_of": r.as_of.isoformat(), "document": r.document, "split": r.cap_split,
                         "states": [_state(r.cap_split, x) for x in limits]} for r in split_rows[-DISCLOSURES_SHOWN:]],
    }
    for limit in limits:
        state = _state(latest.cap_split, limit) if latest else "not_stated"
        share = latest.cap_split.get(limit["bucket"]) if latest else None
        out["limits"].append({"bucket": limit["bucket"], "bound": limit["bound"], "limit": limit["share"], "share": share, "state": state})
        if state in ("below", "above"):
            since = latest.as_of
            for r in reversed(split_rows):      # the unbroken run of disclosures outside it
                if _state(r.cap_split, limit) != state:
                    break
                since = r.as_of
            out["outside"].append({"bucket": limit["bucket"], "bound": limit["bound"], "limit": limit["share"], "share": share,
                                   "state": state, "as_of": latest.as_of.isoformat(), "since": since.isoformat()})
    read = sum(1 for x in out["limits"] if x["state"] != "not_stated")
    out["assessed"] = read > 0
    out["reason"] = (None if read else "no limit is recorded from the scheme document" if not limits else
                     "no portfolio split is recorded from a disclosure" if latest is None else
                     "the latest disclosure states none of the shares the limits name")
    out["not_stated"] = sum(1 for x in out["limits"] if x["state"] == "not_stated")
    return out


def _history(series: price_history.Series, held: dict) -> dict:
    points = series.points
    missing = [] if not held else [_month(k) for k in range(min(held), max(held) + 1) if k not in held]
    cover = series.coverage()
    return {"month_ends": len(held), "first": held[min(held)][0].isoformat() if held else None,
            "last": held[max(held)][0].isoformat() if held else None, "dates": cover["points"], "first_on": cover["first"],
            "latest_on": cover["last"], "fetched": cover["fetched"], "from_file": cover["from_file"],
            "sources": dict(Counter(p.source for p in points)), "months_missing": len(missing), "missing": missing[:12],
            "differences": len(series.differences),
            "files": [{"file_name": f["file_name"], "source_note": f["source_note"], "loaded_on": f["loaded_on"],
                       "loaded_by": f["loaded_by"]} for f in series.imports.values()]}


def _pairs(series: price_history.Series | None) -> list[tuple[date, float]]:
    return [(p.on, p.value) for p in series.points] if series else []


async def screens(session: AsyncSession, *, firm_id: uuid.UUID, instrument_ids=None, today: date | None = None) -> dict[uuid.UUID, dict]:
    """Every measure for the firm's schemes asked for (all of them with no ids). Writes nothing."""
    firm = await session.get(Firm, firm_id)
    today = today or firm_time.today(firm)
    wanted = None if instrument_ids is None else set(instrument_ids)
    schemes = [i for i in await scheme_facts.schemes(session, firm_id=firm_id) if wanted is None or i.id in wanted]
    if not schemes:
        return {}
    named_rows, limit_rows = _standing_basis(await _bases(session, firm_id))
    named = await references(session, firm_id=firm_id)
    ids = {i.id for i in schemes} | {named[i.id].id for i in schemes if i.id in named}
    series = await price_history.read_series(session, ids, firm_id=firm_id, end=today)
    facts: dict = {}
    for row in await scheme_facts.history(session, firm_id=firm_id):
        facts.setdefault(row.instrument_id, []).append(row)
    ters = list((await session.execute(select(SchemeTer).where(SchemeTer.firm_id == firm_id).order_by(
        SchemeTer.as_of, SchemeTer.created_at, SchemeTer.id))).scalars().all())
    disclosed: dict = {}
    for row in await portfolios(session, firm_id=firm_id):
        disclosed.setdefault(row.instrument_id, []).append(row)
    standing_facts = await scheme_facts.standing(session, firm_id=firm_id)
    say = markets.money_for(firm)
    standing_ters = category_checks.latest_ters(ters)

    out: dict = {}
    for inst in schemes:
        ids_of = scheme_facts.identity(inst)
        standing = standing_facts.get(inst.id) or scheme_facts.SchemeFacts(inst.id)
        manager = _manager(facts.get(inst.id, []), standing, today)
        since = standing.manager_since
        points = _pairs(series.get(inst.id))
        held = month_ends(points, today)
        ref = named.get(inst.id)
        ref_held = month_ends(_pairs(series.get(ref.id)), today) if ref else None
        windows = []
        for years in WINDOWS:
            keys, _ = _trailing(held, years)
            if since is None:
                predates = None
            elif keys is not None:
                predates = held[keys[0]][0] < since
            else:
                predates = (today - since).days < 365.25 * years
            windows.append({"years": years, "rolling": rolling(held, years, ref_held, since),
                            "drawdown": drawdown(points, held, years, ref_held), "capture": downside_capture(held, ref_held, years),
                            "predates_manager": predates})
        history = _history(series[inst.id], held)
        history["stale"] = bool(history["latest_on"]) and (today - date.fromisoformat(history["latest_on"])).days > STALE_DAYS
        basis = named_rows.get(inst.id)
        out[inst.id] = {
            "symbol": inst.symbol, "name": inst.name, "asset_class": str(inst.asset_class), "plan": ids_of["plan"],
            "scheme": ids_of["scheme"], "as_of": today.isoformat(), "history": history,
            "reference": None if ref is None else {
                "symbol": ref.symbol, "name": ref.name, "document": basis.document, "as_of": basis.as_of.isoformat(),
                "month_ends": len(ref_held), "sources": dict(Counter(p.source for p in series[ref.id].points))},
            "document_benchmark": standing.benchmark_name, "windows": windows, "manager": manager,
            "expense": _expense(ters, ids_of), "capacity": _capacity(facts.get(inst.id, []), standing, say),
            "drift": drift(disclosed.get(inst.id, []), limit_rows.get(inst.id)),
            # B-544: the recorded ratio against the cap for its assets (none is on file), and the category's minimum holdings.
            "category": category_checks.reading(inst, standing, ters, disclosed.get(inst.id, []), today, standing_ters=standing_ters),
        }
    return out


async def screen_of(session: AsyncSession, *, firm_id: uuid.UUID, instrument_id: uuid.UUID, today: date | None = None) -> dict | None:
    return (await screens(session, firm_id=firm_id, instrument_ids=[instrument_id], today=today)).get(instrument_id)


# -- Views ----------------------------------------------------------------------------------------------------------------

def _frame(firm: Firm | None) -> dict:
    return {"applies": scheme_facts.applies(firm), "today": firm_time.today(firm).isoformat(), "method": METHOD,
            "not_modelled": NOT_MODELLED, "note": ENDS_NOTE}


async def view(session: AsyncSession, firm: Firm, inst: Instrument) -> dict:
    from app.aurea_core import etf_facts      # B-542: an exchange-traded product's recorded screen, beside the measures
    screen = await screen_of(session, firm_id=firm.id, instrument_id=inst.id)
    return {**_frame(firm), **screen, "etf": await etf_facts.of_instrument(session, firm, inst)}


async def overview(session: AsyncSession, firm: Firm) -> dict:
    """What can be read for each scheme, by symbol. No return is listed side by side: that would be a ranking."""
    if not scheme_facts.applies(firm):
        return {**_frame(firm), "schemes": []}
    rows = []
    for s in (await screens(session, firm_id=firm.id)).values():
        d = s["drift"]
        rows.append({
            "symbol": s["symbol"], "name": s["name"], "plan": s["plan"], "month_ends": s["history"]["month_ends"],
            "first": s["history"]["first"], "last": s["history"]["last"],
            "rolling_years": [w["years"] for w in s["windows"] if w["rolling"]["assessed"]],
            "reference": s["reference"]["symbol"] if s["reference"] else None,
            "manager_since": s["manager"]["since"], "manager": s["manager"]["name"],
            "ter_pct": s["expense"]["latest"]["ter_pct"] if s["expense"]["latest"] else None,
            "portfolio_as_of": d["as_of"], "limits": len(d["limits"]), "outside": len(d["outside"]),
            "inflow_status": s["capacity"]["inflow_status"]})
    rows.sort(key=lambda r: r["symbol"])
    return {**_frame(firm), "schemes": rows, "windows": list(WINDOWS),
            "with_history": sum(1 for r in rows if r["month_ends"]), "outside": sum(1 for r in rows if r["outside"])}


# -- Parsing what a person gave -------------------------------------------------------------------------------------------

_BUCKET_NAMES = {**{k: k for k in BUCKETS}, "large_cap": "large", "mid_cap": "mid", "small_cap": "small", "all_equity": "equity",
                 "total_equity": "equity", "foreign": "international", "overseas": "international"}
_SHARE = re.compile(r"^([A-Za-z_ \-]+?)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%$")
_HOLDING = re.compile(r"^(.*?)\s*(?:\(([A-Z]{2}[A-Z0-9]{9}\d)\))?\s*[:=]?\s+(\d+(?:\.\d+)?)\s*%$")
_LIMIT = re.compile(r"^([A-Za-z_ \-]+?)\s*[:=]?\s+(min|minimum|at least|max|maximum|at most)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%$", re.IGNORECASE)


def _parts(value, separators: str) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [" ".join(str(v).split()) for v in value if str(v).strip()]
    return [" ".join(p.split()) for p in re.split(separators, str(value or "")) if p.strip()]


def _bucket(said: str) -> str | None:
    return _BUCKET_NAMES.get(said.strip().lower().replace("-", "_").replace(" ", "_"))


def parse_split(value) -> dict | None:
    """Shares of the portfolio in percent as the disclosure gives them, stored as fractions. What it leaves out stays unstated."""
    shares: dict[str, float] = {}
    for part in _parts(value, r"[;,\n]"):
        found = _SHARE.match(part)
        key = _bucket(found.group(1)) if found else None
        if key is None or key in shares:
            raise ScreenError(f'Give each share once, for example "large 62%; mid 14%; cash 4%". The shares are: {", ".join(BUCKETS)}.')
        shares[key] = float(found.group(2))
    if not shares:
        return None
    if any(v > 100 for v in shares.values()) or sum(v for k, v in shares.items() if k not in TOTALS) > 100.5:
        raise ScreenError("The shares add to more than 100%: check the disclosure.")
    return {k: round(shares[k] / 100, 6) for k in BUCKETS if k in shares}


def parse_holdings(value) -> list[dict] | None:
    """The holdings listed, each "name 8.2%" with an ISIN in brackets where the disclosure gives it."""
    out: list[dict] = []
    seen: set = set()
    for part in _parts(value, r"[;\n]"):
        found = _HOLDING.match(part)
        name = found.group(1).strip(" ,:-") if found else ""
        if not name or len(name) > 120:
            raise ScreenError('Give each holding as the disclosure lists it, separated by semicolons, for example '
                              '"Alpha Bank Ltd 8.2%; Beta Motors Ltd (INE000X01010) 6.1%".')
        if name.lower() in seen:
            raise ScreenError(f"{name} is listed twice: check the disclosure.")
        seen.add(name.lower())
        weight = float(found.group(3))
        if not 0 < weight <= 100:
            raise ScreenError(f"{name}: a holding's share is above 0% and not above 100%.")
        out.append({"name": name, "isin": found.group(2), "weight": round(weight / 100, 6)})
    if not out:
        return None
    if len(out) > MAX_HOLDINGS:
        raise ScreenError(f"Record at most {MAX_HOLDINGS} holdings: the largest ones.")
    if sum(h["weight"] for h in out) > 1.005:
        raise ScreenError("The holdings add to more than 100%: check the disclosure.")
    return sorted(out, key=lambda h: (-h["weight"], h["name"]))


def parse_limits(value) -> list[dict] | None:
    """None where nothing was given; [] only for the word "none"; else the limits as the scheme document states them."""
    if isinstance(value, str) and value.strip().lower() in ("none", "nil"):
        return []
    out: dict[tuple[str, str], float] = {}
    for part in _parts(value, r"[;,\n]"):
        found = _LIMIT.match(part)
        key = _bucket(found.group(1)) if found else None
        bound = None if not found else ("min" if found.group(2).lower() in ("min", "minimum", "at least") else "max")
        if key is None or (key, bound) in out or float(found.group(3)) > 100:
            raise ScreenError(f'Give each limit once as the scheme document states it, for example "large min 80%; international max 35%", '
                              f'or "none". The shares are: {", ".join(BUCKETS)}.')
        out[(key, bound)] = float(found.group(3))
    if not out:
        return None
    for (key, bound), share in out.items():
        if bound == "min" and out.get((key, "max"), 100) < share:
            raise ScreenError(f"The {BUCKETS[key].lower()} minimum is above its maximum: check the document.")
    return [{"bucket": k, "bound": b, "share": round(out[(k, b)] / 100, 6)} for k in BUCKETS for b in BOUNDS if (k, b) in out]


def say_split(split: dict) -> str:
    return ", ".join(f"{BUCKETS[k]} {round(v * 100, 2):g}%" for k, v in split.items())


def say_limits(limits: list) -> str:
    return "; ".join(f"{BUCKETS[x['bucket']]} {BOUNDS[x['bound']]} {round(x['share'] * 100, 2):g}%" for x in limits) or "No limit"


# -- Recording ------------------------------------------------------------------------------------------------------------

def _may_record(firm: Firm, role) -> None:
    if not scheme_facts.applies(firm):
        raise ScreenError("The scheme screen is read and recorded for an Indian firm.")
    if role not in RECORDERS:
        raise ScreenError("The research team or the portfolio team records what the scheme screen reads, from the scheme's documents.")


async def find_scheme(session: AsyncSession, *, firm_id: uuid.UUID, ref) -> Instrument:
    try:
        return await scheme_facts.find(session, firm_id=firm_id, ref=ref)
    except scheme_facts.SchemeError as exc:
        raise ScreenError(str(exc))


def _from_document(document, as_of, today: date) -> tuple[str, date]:
    named = " ".join(str(document or "").split())
    if not 5 <= len(named) <= 300:
        raise ScreenError("Name the document this is read from, in 5 to 300 characters.")
    if as_of in (None, ""):
        raise ScreenError("Give the date it is stated for, YYYY-MM-DD.")
    try:
        day = as_of if isinstance(as_of, date) else date.fromisoformat(str(as_of))
    except ValueError:
        raise ScreenError("Give the date as YYYY-MM-DD.")
    if day > today:
        raise ScreenError("The date cannot be ahead.")
    return named, day


async def prepare_portfolio(session: AsyncSession, firm: Firm, role, *, symbol=None, document=None, as_of=None, cap_split=None,
                            holdings=None) -> dict:
    """Everything recording would refuse, refused without writing."""
    _may_record(firm, role)
    inst = await find_scheme(session, firm_id=firm.id, ref=symbol)
    named, day = _from_document(document, as_of, firm_time.today(firm))
    split, listed = parse_split(cap_split), parse_holdings(holdings)
    if split is None and listed is None:
        raise ScreenError("Give the portfolio split, the holdings, or both, as the disclosure states them.")
    rows = await portfolios(session, firm_id=firm.id, instrument_id=inst.id)
    same = next((r for r in rows if r.as_of == day), None)
    if same is not None:        # a correction stands for the whole date, so what it leaves out is not carried over unseen
        dropped = [w for w, old, new in (("split", same.cap_split, split), ("holdings", same.holdings, listed)) if old and new is None]
        if dropped:
            raise ScreenError(f"A record for {firm_time.spoken(day)} already states the {' and '.join(dropped)}. A new record of that date "
                              "stands for all of it, so give them again.")
    _, limits = _standing_basis(await _bases(session, firm.id))
    basis = limits.get(inst.id)
    checked = [{**x, "state": _state(split or {}, x)} for x in (basis.limits if basis else [])]
    return {"instrument": inst, "document": named, "as_of": day, "cap_split": split, "holdings": listed, "replaces": same,
            "against": checked}


async def record_portfolio(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    ready = await prepare_portfolio(session, firm, role, **terms)
    inst = ready["instrument"]
    session.add(SchemePortfolio(created_at=utcnow(), firm_id=firm.id, instrument_id=inst.id, as_of=ready["as_of"], document=ready["document"],
                                cap_split=ready["cap_split"], holdings=ready["holdings"], recorded_by=by, recorded_by_role=str(role)))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="scheme_portfolio_recorded", actor=by, content={
        "symbol": inst.symbol, "document": ready["document"], "as_of": ready["as_of"].isoformat(), "cap_split": ready["cap_split"],
        "holdings": ready["holdings"]})
    return ready


async def _find_reference(session: AsyncSession, firm_id: uuid.UUID, said: str) -> Instrument:
    here = list((await session.execute(select(Instrument).where(Instrument.firm_id == firm_id).order_by(Instrument.symbol))).scalars().all())
    upper = said.upper()
    hits = ([i for i in here if i.symbol.upper() == upper]
            or [i for i in here if str((i.values_tags or {}).get("amfi_code") or "") == said or (i.market_symbol or "").upper() == upper]
            or [i for i in here if all(w in i.name.lower() for w in said.lower().replace("-", " ").split())])
    if len(hits) > 1:
        raise ScreenError(f"'{said}' names more than one: {', '.join(f'{i.symbol} ({i.name})' for i in hits[:6])}.")
    if not hits:
        raise ScreenError(f"No instrument here is called {said}. A reference is an instrument this firm lists and prices.")
    return hits[0]


async def prepare_basis(session: AsyncSession, firm: Firm, role, *, symbol=None, document=None, as_of=None, reference=None,
                        limits=None) -> dict:
    _may_record(firm, role)
    inst = await find_scheme(session, firm_id=firm.id, ref=symbol)
    today = firm_time.today(firm)
    named, day = _from_document(document, as_of, today)
    said = " ".join(str(reference or "").split())
    parsed = parse_limits(limits)
    states = bool(said)
    if not states and parsed is None:
        raise ScreenError("Name a reference instrument, give the limits the scheme document states, or both.")
    ref = None
    if states and said.lower() not in ("none", "nil"):
        ref = await _find_reference(session, firm.id, said)
        if ref.id == inst.id:
            raise ScreenError("A scheme cannot be its own reference.")
        if str(ref.market_type) == str(MarketType.PRIVATE):
            raise ScreenError(f"{ref.symbol} is a private holding valued by its statement, so nothing is measured against it.")
        if (ref.currency or "").upper() != (inst.currency or "").upper():
            raise ScreenError(f"{ref.symbol} is in {ref.currency} and {inst.symbol} in {inst.currency}: no currency effect is modelled.")
        if str(ref.asset_class) != str(inst.asset_class):
            raise ScreenError(f"{ref.symbol} is {str(ref.asset_class).replace('_', ' ')} and {inst.symbol} "
                              f"{str(inst.asset_class).replace('_', ' ')}: a reference is in the same asset class.")
    rows = await _bases(session, firm.id)
    _, now_limits = _standing_basis(rows)
    before_ref = (await references(session, firm_id=firm.id)).get(inst.id)
    mine = [r for r in rows if r.instrument_id == inst.id]
    # A later document already states it, so this one is kept on record and does not stand.
    outranked = [what for what, touched, later in (
        ("reference", states, any(r.states_reference and r.as_of > day for r in mine)),
        ("limits", parsed is not None, any(r.limits is not None and r.as_of > day for r in mine))) if touched and later]
    real = None
    if ref is not None:
        held = (await price_history.read_series(session, [ref.id], firm_id=firm.id, end=today))[ref.id]
        real = len(month_ends(_pairs(held), today))
    return {"instrument": inst, "document": named, "as_of": day, "states_reference": states, "reference": ref, "limits": parsed,
            "before_reference": before_ref, "before_limits": now_limits[inst.id].limits if inst.id in now_limits else None,
            "outranked": outranked, "reference_month_ends": real}


async def record_basis(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    ready = await prepare_basis(session, firm, role, **terms)
    inst, ref = ready["instrument"], ready["reference"]
    session.add(SchemeScreenBasis(created_at=utcnow(), firm_id=firm.id, instrument_id=inst.id, as_of=ready["as_of"], document=ready["document"],
                                  states_reference=ready["states_reference"], reference_instrument_id=ref.id if ref else None,
                                  limits=ready["limits"], recorded_by=by, recorded_by_role=str(role)))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="scheme_screen_basis_recorded", actor=by, content={
        "symbol": inst.symbol, "document": ready["document"], "as_of": ready["as_of"].isoformat(),
        **({"reference": ref.symbol if ref else None} if ready["states_reference"] else {}),
        **({"limits": ready["limits"]} if ready["limits"] is not None else {})})
    return ready
