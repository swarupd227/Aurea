"""What a mandate's restrictions have made of its model on past prices: the measured historical tracking difference
between the restricted mix and the unrestricted model (B-443, India L200-3 sections 6 and 7).

Both mixes are `values_overlay.restricted_mix`'s, every price is `price_history.read_series`'s (real prices the product
holds and history a person loaded from a file) and a month-end is the scheme screen's. Writes nothing.

  - A side's return in a month is the sum, over its lines, of the line's weight times its price return between two
    month-ends held next to each other: today's weights, held every month, with no cost, tax or exit load.
  - The window is the latest unbroken run of month-ends that every line of both sides holds, with at least MIN_MONTHS
    monthly returns. Nothing is interpolated, carried forward or stepped over.
  - The difference is the restricted mix less the unrestricted model. The dispersion is the standard deviation of the
    monthly differences times the square root of 12. All of it is what happened to these weights on past prices:
    **never a forward tracking error**.
  - **Not assessed**, naming what is missing, where a line is not filled or names no instrument (cash among them), is
    priced in another currency than the firm's, or holds too few month-ends, or the lines share no long enough run.
  - Where the two mixes are the same there is no difference by construction, and no history is read.

Read API (firm_id is keyword-only):
    restriction_cost(session, mandate_id, firm_id=...)   None where the mandate is not this firm's
    compare(model, restricted, held)                     pure: the figures over the window the month-ends give
"""
from __future__ import annotations

import uuid
from datetime import date
from math import prod, sqrt
from statistics import mean, stdev

from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, price_history, scheme_screen, values_overlay
from app.models.tenant import Firm

MIN_MONTHS = 12            # monthly returns, so one more month-end
MONTHS_SHOWN = 24
METHOD = [
    "Today's restricted mix and unrestricted model, each line's weight held every month",
    f"Monthly price returns between month-ends every line holds; the latest unbroken run of at least {MIN_MONTHS}",
    "Difference: restricted less model. Dispersion: standard deviation of the monthly differences, annualised",
    f"A month-end is the last value held in a finished month, within {scheme_screen.MONTH_END_DAYS} days of its end",
]
NOT_MODELLED = [
    "A forward tracking error or any forecast: this is what happened on past prices",
    "What the mandate held, or was restricted from, at the time: today's mixes are read back over the window",
    "Costs, tax, exit loads and trading; a distribution paid out is not added back",
    "A benchmark or total return index: no index series is held",
]
STATUSES = {"measured": "Measured", "same_mix": "Same mix", "not_assessed": "Not assessed"}


def _runs(keys) -> list[list[int]]:
    """Consecutive months, oldest first."""
    runs: list[list[int]] = []
    for k in sorted(keys):
        if runs and runs[-1][-1] == k - 1:
            runs[-1].append(k)
        else:
            runs.append([k])
    return runs


def compare(model: dict, restricted: dict, held: dict) -> dict:
    """The two sides over the latest long enough run. `model` and `restricted` are {line: weight}, each adding up to 1;
    `held` is {line: scheme_screen.month_ends}. Pure."""
    lines = set(model) | set(restricted)
    common = set.intersection(*(set(held.get(i) or {}) for i in lines)) if lines else set()
    runs = _runs(common)
    long_enough = [r for r in runs if len(r) > MIN_MONTHS]
    if not long_enough:
        longest = max(runs, key=lambda r: (len(r), r[-1]), default=[])
        span = (f", the longest {scheme_screen._month(longest[0])} to {scheme_screen._month(longest[-1])}" if longest else "")
        return {"status": "not_assessed", "shared_month_ends": len(longest),
                "reason": f"Every line holds {len(longest)} month-end(s) in a row{span}; {MIN_MONTHS + 1} are needed."}
    keys = long_enough[-1]

    def monthly(mix: dict) -> list[float]:
        return [sum(w * (held[i][k][1] / held[i][k - 1][1] - 1) for i, w in mix.items()) for k in keys[1:]]

    theirs, mine = monthly(model), monthly(restricted)
    gaps = [r - m for r, m in zip(mine, theirs)]
    n = len(gaps)
    total = lambda moves: prod(1 + x for x in moves) - 1  # noqa: E731
    yearly = lambda moves: (1 + total(moves)) ** (12 / n) - 1  # noqa: E731
    r6 = lambda x: round(x, 6)  # noqa: E731
    # Every line holds both ends; the dates shown are the latest any line's value stands on in that month.
    on = lambda k: max(held[i][k][0] for i in lines).isoformat()  # noqa: E731
    return {
        "status": "measured", "reason": None, "shared_month_ends": len(keys),
        "window": {"months": n, "from_month": scheme_screen._month(keys[0]), "to_month": scheme_screen._month(keys[-1]),
                   "from_on": on(keys[0]), "to_on": on(keys[-1]),
                   # Months every line holds that sit outside the window, beyond a gap.
                   "left_out": len(common) - len(keys)},
        "model_return_annual": r6(yearly(theirs)), "restricted_return_annual": r6(yearly(mine)),
        "difference_annual": r6(yearly(mine) - yearly(theirs)), "difference_total": r6(total(mine) - total(theirs)),
        "difference_month_mean": r6(mean(gaps)), "dispersion_annual": r6(stdev(gaps) * sqrt(12)),
        "worst_month": r6(min(gaps)), "best_month": r6(max(gaps)), "months_behind": sum(1 for g in gaps if g < -1e-9),
        "months": [{"month": scheme_screen._month(k), "model": r6(m), "restricted": r6(r), "difference": r6(r - m)}
                   for k, m, r in zip(keys[1:], theirs, mine)][-MONTHS_SHOWN:],
    }


def _weights(lines: list[dict]) -> dict:
    out: dict = {}
    for x in lines:
        if x["instrument_id"] is not None:
            key = uuid.UUID(x["instrument_id"])
            out[key] = out.get(key, 0.0) + x["weight"]
    return out


def _unfilled(mix: dict) -> list[dict]:
    """The lines with no instrument on either side, once each: nothing says what they returned."""
    found: dict = {}
    for side in ("restricted", "unrestricted"):
        for x in mix[side]:
            if x["instrument_id"] is None:
                key = (x["asset_class"], x["weight"], x["in_place_of"])
                found.setdefault(key, {k: x[k] for k in ("asset_class", "weight", "in_place_of", "why")})
    return list(found.values())


def _unfilled_said(x: dict) -> str:
    cls = x["asset_class"].replace("_", " ")
    if x["in_place_of"]:
        return f"Nothing fills the {x['weight']:.1%} of {cls} in place of {x['in_place_of']}, so it has no return"
    return f"{x['weight']:.1%} {cls}: {x['why']}, so no price history"


async def restriction_cost(session: AsyncSession, mandate_id: uuid.UUID, *, firm_id: uuid.UUID, today: date | None = None) -> dict | None:
    mix = await values_overlay.restricted_mix(session, mandate_id, firm_id=firm_id)
    if mix is None:
        return None
    firm = await session.get(Firm, firm_id)
    today = today or firm_time.today(firm)
    out = {"mandate_id": mix["mandate_id"], "mandate": mix["mandate"], "policy_version": mix["policy_version"],
           "targets_from": mix["targets_from"], "model": mix["model"], "restrictions": mix["restrictions"],
           "differs": mix["differs"], "as_of": today.isoformat(), "status": "not_assessed", "reason": None, "missing": [],
           "window": None, "lines": [], "unfilled": [], "covered": None, "history_stale": False, "method": METHOD, "not_modelled": NOT_MODELLED}
    if mix["reason"]:
        return {**out, "reason": mix["reason"], "missing": [mix["reason"]]}
    if not mix["differs"]:
        why = ("The restrictions rule out no line of the model" if mix["restrictions"] else "No restriction is on file for this mandate")
        return {**out, "status": "same_mix", "reason": f"{why}: the two mixes are the same.", "difference_annual": 0.0,
                "difference_total": 0.0, "dispersion_annual": 0.0}

    model, restricted = _weights(mix["unrestricted"]), _weights(mix["restricted"])
    series = await price_history.read_series(session, set(model) | set(restricted), firm_id=firm_id, end=today)
    held = {i: scheme_screen.month_ends([(p.on, p.value) for p in s.points], today) for i, s in series.items()}
    base = (firm.base_currency or "").upper()
    unfilled = _unfilled(mix)
    missing = [_unfilled_said(x) for x in unfilled]
    lines, usable = [], set()
    for i, s in sorted(series.items(), key=lambda kv: kv[1].symbol):
        months = held[i]
        cover = s.coverage()
        why = None
        if s.currency != base:
            why = f"priced in {s.currency or 'no currency'}, not {base}, and no exchange rate history is read"
        elif not cover["points"]:
            why = "no real price history"
        elif len(months) <= MIN_MONTHS:
            span = f", {scheme_screen._month(min(months))} to {scheme_screen._month(max(months))}" if months else ""
            why = f"{len(months)} month-end(s) held{span}; {MIN_MONTHS + 1} are needed"
        if why:
            missing.append(f"{s.symbol}: {why}")
        else:
            usable.add(i)
        lines.append({"symbol": s.symbol, "name": s.name, "model_weight": round(model.get(i, 0.0), 6),
                      "restricted_weight": round(restricted.get(i, 0.0), 6), "month_ends": len(months),
                      "first": months[min(months)][0].isoformat() if months else None,
                      "last": months[max(months)][0].isoformat() if months else None,
                      "fetched": cover["fetched"], "from_file": cover["from_file"], "missing": why})
    # How much of each side's weight is in lines with enough history of their own.
    covered = {"model": round(sum(w for i, w in model.items() if i in usable), 4),
               "restricted": round(sum(w for i, w in restricted.items() if i in usable), 4)}
    out.update(lines=lines, unfilled=unfilled, covered=covered)
    if missing:
        return {**out, "missing": missing, "reason": "; ".join(missing) + "."}
    found = compare(model, restricted, held)
    if found["status"] != "measured":
        return {**out, **found, "missing": [found["reason"]]}
    stale = (today - date.fromisoformat(found["window"]["to_on"])).days > scheme_screen.STALE_DAYS
    return {**out, **found, "history_stale": stale}


def said(cost: dict) -> str:
    """The result in a clause, for a message. No closing full stop."""
    if cost["status"] == "same_mix":
        return f"tracking difference nil, as {cost['reason'][0].lower()}{cost['reason'][1:]}".rstrip(".")
    if cost["status"] != "measured":
        return f"historical tracking difference not assessed. {cost['reason']}".rstrip(".")
    w = cost["window"]
    return (f"measured over {w['months']} months, {w['from_month']} to {w['to_month']}, at today's weights: the restricted mix returned "
            f"{cost['restricted_return_annual']:.2%} a year and the unrestricted model {cost['model_return_annual']:.2%}, a difference of "
            f"{cost['difference_annual'] * 100:+.2f} points a year, with {cost['dispersion_annual']:.2%} annualised dispersion of the "
            f"monthly differences. Past prices only, not a forecast or a forward tracking error")
