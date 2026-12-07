"""Category checks and the expense ratio slab: what a scheme's category asks of it, and what its holders pay (B-544, India L200-6 section 2).

Three readings, all from what a person recorded and a figure the document states, none estimated:

  - **A category's minimum holdings.** The L200-6 India edition gives one in a number: a "large and mid cap" scheme holds at least 35 percent in each
    of large and mid caps (`law_figures` `in_mf_large_mid_min_share`, assumed and unreviewed). The scheme's latest recorded disclosure split is read
    against it. A scheme in any other segment has no category minimum on file; a disclosure that states no split, or states one share and not the
    other, leaves that share "not stated", never nothing.
  - **A scheme's expense ratio against the cap for its assets.** The document says the cap declines as assets grow and states no figure, and the B-30
    allowance "has been through revisions: verify current status". So no cap row is held (`in_mf_expense_slab_rule`, `in_mf_b30_status_rule` are rules
    with no value), and a recorded ratio reads "no cap on file". If a row for a cap by assets is ever added under `CAP_KEY` (a `bands` row, each
    band's upper bound of assets in rupees and the cap in percent, the top band's bound None), the ratio is read against the band its recorded assets
    fall in; no recorded assets or no recorded ratio is "not assessed". The B-30 allowance is never applied.
  - **The client-weighted expense ratio against the category's lowest.** What holders pay: each fund's recorded ratio weighted by the value held at a
    real price, shown beside the lowest ratio recorded for any scheme of the same AMFI category and plan on this firm's shelf. A holding with no
    recorded ratio, no recorded plan or no real price is left out and counted, never given a ratio. "Lowest recorded" is the firm's own shelf, not the
    category's: it is a reading of the shelf, not of the market, and says so.

Reads only. Nothing here changes a shelf decision, a holding, an order or a mandate, and nothing says a scheme complies with a limit: the figures are
assumed and counsel has not reviewed them (`counsel_review`).

    reading(inst, standing, ters, portfolios, today)   one scheme's three readings, pure (the scheme screen carries it)
    weigh(items, ters, shelf)                          the client-weighted ratio of [{instrument, value, real}], pure
    view(session, firm, role=, symbol=None)            the firm's shelf, and for the roles that read the firm's book the weighted ratio
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, law_figures, scheme_facts
from app.models.enums import UserRole
from app.models.india_batch_c import SchemeTer
from app.models.tenant import Firm

MIN_KEY = "in_mf_large_mid_min_share"
SLAB_KEY = "in_mf_expense_slab_rule"
B30_KEY = "in_mf_b30_status_rule"
CAP_KEY = "in_mf_expense_cap_by_assets"     # no row exists: see the module note
FIGURE_KEYS = (MIN_KEY, SLAB_KEY, B30_KEY)
READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE, UserRole.OPERATIONS,
                     UserRole.BRANCH_LEADER, UserRole.RESEARCH_CIO, UserRole.ADMIN})
# An adviser or paraplanner reads their own clients' book on the construction scoreboard, not the firm's here.
FIRM_BOOK = frozenset({UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE, UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.RESEARCH_CIO,
                       UserRole.ADMIN})
REFUSED = "Category checks are read by staff."
NOT_INDIA = "Category checks are kept for an Indian firm."
NO_CAP = "no cap on file"
NOT_ASSESSED = "not assessed"
NO_CATEGORY = "Category not recorded"
NO_FUND = "no mutual fund is held on the managed book"
NONE_WEIGHABLE = "no fund held at a real price has a recorded plan and expense ratio"
OWN_CLIENTS = "an adviser's weighted ratio is on the construction scoreboard, for their own clients"
NOTE = ("Figures are assumed from a learning document and counsel has not reviewed them. No expense cap is held, so no scheme is read against one, and the "
        "B-30 allowance is not applied. The lowest ratio is the lowest on this firm's own shelf, not the market's. Nothing here changes a holding or a decision.")
NOT_MODELLED = [
    "Any expense cap by assets: the document states the shape of the slab and no figure",
    "The B-30 allowance, and any other additional expense, whose status is unconfirmed",
    "Other category minimums: only the large and mid cap share is stated in a number",
    "A scheme's ratio on a day other than the date of its recorded document",
]
SEGMENT_LARGE_MID = "large_and_mid"
BUCKETS = (("large", "Large cap"), ("mid", "Mid cap"))


class CategoryError(ValueError):
    """A reading that cannot be made, with the reason."""


def applies(firm: Firm | None) -> bool:
    return scheme_facts.applies(firm)


# -- The figures ----------------------------------------------------------------------------------------------------------

def figures(today: date) -> list[dict]:
    """The rows this module reads, each with its source and as-of date, and that none is reviewed by counsel."""
    return [{**law_figures.get(k, today).view(today), "assumed": True, "reviewed": False} for k in FIGURE_KEYS]


def category_minimum(today: date) -> float:
    return float(law_figures.get(MIN_KEY, today).value)


def expense_cap(aum: float | None, today: date) -> dict:
    """The cap for a scheme with these assets (rupees). Without a row, "no cap on file"; the document states none."""
    if CAP_KEY not in law_figures.VERSIONS:
        return {"state": "no_cap", "cap_pct": None, "reason": f"{NO_CAP}: the document states the slab's shape and no figure"}
    figure = law_figures.get(CAP_KEY, today)
    if figure.unit != "bands" or not figure.value:
        return {"state": "no_cap", "cap_pct": None, "reason": f"{NO_CAP}: the row states no figure"}
    if aum is None:
        return {"state": "not_assessed", "cap_pct": None, "reason": "the scheme's assets are not recorded, so its band is unknown"}
    for bound, cap in figure.value:
        if bound is None or aum <= bound:
            return {"state": "capped", "cap_pct": float(cap), "band_upper": bound, "source": figure.source, "as_of": figure.as_of.isoformat()}
    return {"state": "no_cap", "cap_pct": None, "reason": f"{NO_CAP}: no band covers these assets"}


# -- Reading one scheme ---------------------------------------------------------------------------------------------------

def latest_ters(ters: list[SchemeTer]) -> dict[tuple[str, str], SchemeTer]:
    """The ratio standing for each scheme name and plan: the latest by its document's date, then by when it was recorded."""
    standing: dict = {}
    for row in sorted(ters, key=lambda r: (r.as_of, r.created_at, str(r.id))):
        standing[(row.scheme.lower(), row.plan)] = row
    return standing


def _ter_of(inst, standing_ters: dict) -> SchemeTer | None:
    ids = scheme_facts.identity(inst)
    if not ids.get("scheme") or ids.get("plan") not in scheme_facts.PLANS:
        return None
    return standing_ters.get((ids["scheme"].lower(), ids["plan"]))


def _minimum(standing, rows: list, today: date) -> dict:
    if standing.cap_segment is None:
        return {"applies": False, "assessed": False, "reason": "the scheme's cap segment is not recorded"}
    if standing.cap_segment != SEGMENT_LARGE_MID:
        return {"applies": False, "assessed": False, "reason": "no category minimum is held for this segment"}
    floor = category_minimum(today)
    split_rows = [r for r in rows if r.cap_split]
    latest = split_rows[-1] if split_rows else None
    lines = []
    for bucket, label in BUCKETS:
        share = latest.cap_split.get(bucket) if latest else None
        state = "not_stated" if share is None else "below" if share < floor - 1e-9 else "within"
        lines.append({"bucket": bucket, "label": label, "minimum": floor, "share": share, "state": state})
    read = [x for x in lines if x["state"] != "not_stated"]
    return {"applies": True, "assessed": bool(read), "minimum": floor, "lines": lines, "as_of": latest.as_of.isoformat() if latest else None,
            "document": latest.document if latest else None, "below": [x["bucket"] for x in lines if x["state"] == "below"],
            "reason": None if read else ("no portfolio split is recorded from a disclosure" if latest is None
                                         else "the latest disclosure states neither share")}


def reading(inst, standing, ters: list[SchemeTer], portfolio_rows: list, today: date, *, standing_ters: dict | None = None) -> dict:
    """One scheme's expense ratio against its cap, and its portfolio against its category's minimum. Pure."""
    row = _ter_of(inst, standing_ters if standing_ters is not None else latest_ters(ters))
    cap = expense_cap(standing.aum, today)
    ter = None if row is None else {"ter_pct": float(row.ter_pct), "as_of": row.as_of.isoformat(), "document": row.source_document}
    if row is None:
        state, why = "not_assessed", "no expense ratio is recorded for this plan of the scheme"
    elif cap["state"] == "no_cap":
        state, why = "no_cap", cap["reason"]
    elif cap["state"] == "not_assessed":
        state, why = "not_assessed", cap["reason"]
    else:
        state = "above" if float(row.ter_pct) > cap["cap_pct"] + 1e-9 else "within"
        why = None
    return {"ter": ter, "aum": standing.aum, "aum_on": standing.aum_on.isoformat() if standing.aum_on else None,
            "cap": {**cap, "state": state, "reason": why}, "minimum": _minimum(standing, portfolio_rows, today)}


# -- The client-weighted ratio --------------------------------------------------------------------------------------------

def weigh(items: list[dict], ters: list[SchemeTer], shelf: list) -> dict:
    """The expense ratio holders pay. `items` are [{instrument, value, real}] for funds held; `shelf` the firm's scheme instruments.

    Each category and plan is read beside the lowest ratio recorded for any scheme on the shelf in the same AMFI category and plan."""
    standing_ters = latest_ters(ters)
    floors: dict = {}
    for inst in shelf:
        ids = scheme_facts.identity(inst)
        row = _ter_of(inst, standing_ters)
        if row is None or not ids["category"]:
            continue
        key = (ids["category"], ids["plan"])
        cur = floors.get(key)
        if cur is None or float(row.ter_pct) < cur["ter_pct"]:
            floors[key] = {"symbol": inst.symbol, "ter_pct": float(row.ter_pct), "of": 0}
        floors[key]["of"] = floors[key].get("of", 0) + 1
    left = {"no_ratio": 0, "no_price": 0, "no_plan": 0}
    groups: dict = {}
    for it in items:
        inst = it["instrument"]
        ids = scheme_facts.identity(inst)
        if ids["plan"] not in scheme_facts.PLANS:
            left["no_plan"] += 1
            continue
        if not it["real"]:
            left["no_price"] += 1
            continue
        row = _ter_of(inst, standing_ters)
        if row is None:
            left["no_ratio"] += 1
            continue
        g = groups.setdefault((ids["category"] or NO_CATEGORY, ids["plan"]), {"value": 0.0, "cost": 0.0, "schemes": set()})
        g["value"] += it["value"]
        g["cost"] += it["value"] * float(row.ter_pct) / 100
        g["schemes"].add(inst.symbol)
    rows = []
    for (category, plan), g in sorted(groups.items(), key=lambda kv: (-kv[1]["value"], kv[0])):
        weighted = round(100 * g["cost"] / g["value"], 3) if g["value"] else None
        floor = floors.get((category, plan))
        gap = None if floor is None or weighted is None else round(weighted - floor["ter_pct"], 3)
        rows.append({"category": category, "plan": plan, "value": round(g["value"], 2), "annual_cost": round(g["cost"], 2),
                     "weighted_ter_pct": weighted, "schemes": sorted(g["schemes"]),
                     "lowest": None if floor is None else {"symbol": floor["symbol"], "ter_pct": floor["ter_pct"], "schemes_compared": floor["of"]},
                     "gap_points": gap,
                     "excess_cost": None if gap is None else round(g["value"] * gap / 100, 2),
                     "reason": None if floor is not None else ("the category is not recorded on these schemes" if category == NO_CATEGORY
                                                                  else "no scheme of this category and plan has a recorded ratio")})
    total, cost = sum(g["value"] for g in groups.values()), sum(g["cost"] for g in groups.values())
    return {"assessed": total > 0, "value": round(total, 2), "annual_cost": round(cost, 2),
            "weighted_ter_pct": round(100 * cost / total, 3) if total else None, "categories": rows, "left_out": left,
            "reason": None if total else NONE_WEIGHABLE if items else NO_FUND}


# -- Reading the shelf ----------------------------------------------------------------------------------------------------

async def _held(session: AsyncSession, firm_id: uuid.UUID) -> list[dict]:
    """The managed book's funds, one row a fund: value at the latest price, and whether that price is real."""
    from app.aurea_core.construction_scoreboard import _measurable
    from app.models.graph import Account
    from app.models.portfolio import Holding, Instrument

    real = await _measurable(session, firm_id)
    rows = (await session.execute(select(Holding.instrument_id, Holding.market_value).join(Account, Holding.account_id == Account.id)
                                  .where(Holding.firm_id == firm_id, Account.mandate_id.is_not(None), Holding.quantity > 0))).all()
    value: dict = {}
    for instrument_id, v in rows:
        value[instrument_id] = value.get(instrument_id, 0.0) + float(v or 0)
    if not value:
        return []
    found = {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.id.in_(list(value))))).scalars().all()}
    return [{"instrument": found[i], "value": v, "real": real(i)} for i, v in value.items() if scheme_facts.is_scheme(found[i])]


async def view(session: AsyncSession, firm: Firm, *, role, symbol: str | None = None) -> dict:
    if role is None or str(role) not in {str(r) for r in READERS}:
        raise CategoryError(REFUSED)
    today = firm_time.today(firm)
    frame = {"applies": applies(firm), "today": today.isoformat(), "note": NOTE, "not_modelled": NOT_MODELLED,
             "figures": figures(today) if applies(firm) else []}
    if not frame["applies"]:
        return {**frame, "schemes": [], "cost_position": None, "message": NOT_INDIA}
    from app.aurea_core import scheme_screen

    shelf = await scheme_facts.schemes(session, firm_id=firm.id)
    if symbol:
        try:
            shelf_one = [await scheme_facts.find(session, firm_id=firm.id, ref=symbol)]
        except scheme_facts.SchemeError as exc:
            raise CategoryError(str(exc))
    else:
        shelf_one = shelf
    ters = list((await session.execute(select(SchemeTer).where(SchemeTer.firm_id == firm.id))).scalars().all())
    standing_ters = latest_ters(ters)
    standing = await scheme_facts.standing(session, firm_id=firm.id)
    disclosed: dict = {}
    for r in await scheme_screen.portfolios(session, firm_id=firm.id):
        disclosed.setdefault(r.instrument_id, []).append(r)
    rows = []
    for inst in shelf_one:
        facts = standing.get(inst.id) or scheme_facts.SchemeFacts(inst.id)
        ids = scheme_facts.identity(inst)
        rows.append({"symbol": inst.symbol, "name": inst.name, "plan": ids["plan"], "category": ids["category"], "cap_segment": facts.cap_segment,
                     **reading(inst, facts, ters, disclosed.get(inst.id, []), today, standing_ters=standing_ters)})
    rows.sort(key=lambda r: r["symbol"])
    counts = {"schemes": len(rows), "no_ratio": sum(1 for r in rows if r["ter"] is None),
              "no_cap": sum(1 for r in rows if r["cap"]["state"] == "no_cap"), "above_cap": sum(1 for r in rows if r["cap"]["state"] == "above"),
              "minimum_below": sum(1 for r in rows if r["minimum"].get("below")),
              "minimum_read": sum(1 for r in rows if r["minimum"]["assessed"])}
    if str(role) in {str(r) for r in FIRM_BOOK}:
        cost = weigh(await _held(session, firm.id), ters, shelf)
    else:
        # Not a gap in the data: this role does not read the firm's book here. The card says so and names where theirs is.
        cost = {"assessed": False, "own_clients_only": True, "reason": OWN_CLIENTS}
    return {**frame, "schemes": rows, "counts": counts, "cost_position": cost}


def said(result: dict) -> str:
    """The reading in a few sentences for the conversation. Every figure is one a person recorded or the document stated."""
    if not result.get("applies"):
        return NOT_INDIA
    c = result["counts"]
    out = [f"{c['schemes']} scheme(s) read. {c['no_ratio']} have no recorded expense ratio, so are not assessed against a cap. "
           f"No expense cap is on file ({SLAB_KEY} states the slab's shape and no figure), so no scheme is read against one"
           + (f"; {c['above_cap']} above a cap." if c["above_cap"] else ".")]
    out.append(f"Category minimum (large and mid cap schemes, {round(category_minimum(date.fromisoformat(result['today'])) * 100):g}% in each of large and mid "
               f"caps, assumed and unreviewed): {c['minimum_read']} read, {c['minimum_below']} below.")
    cost = result.get("cost_position") or {}
    if cost.get("assessed"):
        out.append(f"Client-weighted expense ratio {cost['weighted_ter_pct']:g}% on {cost['value']:,.0f} held at a real price"
                   + "".join(f"; {r['category']} ({r['plan']}) {r['weighted_ter_pct']:g}% against the lowest recorded on the shelf {r['lowest']['ter_pct']:g}% "
                             f"({r['lowest']['symbol']})" for r in cost["categories"] if r["lowest"]) + ".")
    else:
        out.append(f"Client-weighted expense ratio {NOT_ASSESSED}: {cost.get('reason')}.")
    out.append("The B-30 allowance is not applied and counsel has not reviewed any of these figures.")
    return " ".join(out)
