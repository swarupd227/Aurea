"""New money first (B-435, India L200-3 sections 5, 6 and 10): drift closed by free cash and registered SIP flow before
any trim sale, with a suggested SIP redirection a person must act on.

For an Indian firm's household taxed in India, the rebalancer reads a drifted mandate in this order:

  1. Free cash (never cash held back for a withdrawal or phased in, nor under the IPS floor) buys the classes under their
     bands, and only the sales the IPS or an exclusion requires are made.
  2. The SIPs on the mandate's accounts are read from their registrations: each instalment on its date, stepped up only
     as registered. A SIP whose last instalment was missed, whose debit mandate would fail it, whose fund the shelf bars
     or whose licence places no order is not counted, and is named. At today's prices held flat, and with each instalment
     read as new money from the client, the months until every class is inside its band are worked twice: with the SIPs
     as registered, and with the same flow redirected to the classes under target that a mutual fund here can fill.
  3. Trim sales are held back only where an adviser has recorded on the mandate how many months it may wait
     (`constraints["new_money_first"]`, with a reason, no default) and the flow closes the drift within what is left of
     them. The months run from the first day the mandate was seen outside a band (`band_observation`), else from today.
     With none recorded, none left, equity above its capacity ceiling or cash under the IPS floor, the sales are
     proposed as before and the figures are shown beside them.

A SIP is the client's standing instruction (`sip.py`). Nothing here changes, redirects, ends or places one. A redirection
is a suggestion, and approving the proposal that carries it adds one task: a new registration is recorded by a person
from the client's signed one (`record_sip`, `end_sip`).

`flows` and `window` read the database; `assess` is pure; `raise_follow_up` writes a task and nothing else.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, licences, markets, sip, sip_mandates, sip_step_up
from app.aurea_core.rebalancing import Position, band_side
from app.core.security import UserRole
from app.models.construction_scoreboard import BandObservation
from app.models.engagement import Task
from app.models.enums import AgentKey, RecommendationStatus, TaskStatus
from app.models.governance import Recommendation
from app.models.graph import Account, Mandate
from app.models.portfolio import Instrument
from app.models.sip import Sip
from app.models.tenant import Firm
from app.provenance import ledger

KEY = "new_money_first"            # on mandate.constraints
MAX_MONTHS = 36                    # the longest wait that can be recorded, and as far as the months are searched
SHOWN_MONTHS = 12                  # where nothing else fixes the month the weights are shown at
SETTERS = (UserRole.ADVISER,)
REFUSED_SET = "An adviser records how many months a mandate may wait for new money."
TASK_SOURCE = "new_money_sip"
FOLLOW_UP_DAYS = 7
BASIS = ("Today's prices held flat. Each SIP instalment is read as new money from the client, bought on its date as "
         "registered. A SIP is the client's instruction: nothing here changes one.")


class NewMoneyError(ValueError):
    """This cannot be read or recorded, with the reason."""


def record(mandate: Mandate) -> dict | None:
    """What an adviser recorded for the mandate, or None where nothing was: there is no default."""
    found = (mandate.constraints or {}).get(KEY)
    return found if isinstance(found, dict) else None


def _add_months(day: date, months: int) -> date:
    total = day.month - 1 + months
    return date(day.year + total // 12, total % 12 + 1, min(day.day, 28))


def month_of(on: date, today: date) -> int:
    """Which month from today an instalment falls in: 1 for the first twelfth of the year ahead."""
    return (on.year - today.year) * 12 + on.month - today.month + (1 if on.day >= today.day else 0)


# -- The SIP flow -----------------------------------------------------------------------------------------------------

async def flows(session: AsyncSession, firm: Firm, mandate: Mandate, *, barred: dict, today: date) -> dict:
    """The SIPs on the mandate's accounts as they would buy over the coming months: what is counted, instalment by
    instalment, and what is not, with why."""
    accounts = {a.id: a for a in (await session.execute(select(Account).where(Account.mandate_id == mandate.id))).scalars().all()}
    rows = (await session.execute(select(Sip).where(
        Sip.firm_id == firm.id, Sip.account_id.in_(list(accounts) or [uuid.uuid4()]), Sip.ended_on.is_(None))
        .order_by(Sip.starts_on, Sip.created_at, Sip.id))).scalars().all()
    licence = licences.track_for(firm, mandate)
    debits = await sip_mandates.standing(session, firm.id, list(accounts)) if sip_mandates.applies(firm) and accounts else []
    counted: list[dict] = []
    left_out: list[dict] = []
    held = await sip.pauses(session, firm.id, [r.id for r in rows])      # a pause the client asked for buys nothing (B-465)
    for row in rows:
        if row.ends_on is not None and row.ends_on < today:
            continue
        inst = await session.get(Instrument, row.instrument_id)
        account = accounts[row.account_id]
        terms = sip_step_up.terms(row)
        base = {"sip_id": str(row.id), "fund": inst.name, "symbol": inst.symbol, "instrument_id": str(inst.id),
                "asset_class": str(inst.asset_class), "account": account.name,
                "amount": sip.amount_due(row, today)}
        last = (row.history or [])[-1] if row.history else None
        why = None
        if (account.status or "active") != "active":
            why = "its account is closed"
        elif licence is not None and not licence.may_execute:
            why = f"the {licence.name} licence places no order"
        elif row.instrument_id in barred:
            why = f"its fund is {barred[row.instrument_id]}"
        elif last and last.get("status") == "missed":
            why = f"its last instalment was missed on {firm_time.spoken(date.fromisoformat(last['on']))}: {last.get('reason')}"
        if why:
            left_out.append({**base, "why": why})
            continue
        mine = [d for d in debits if d.account_id == row.account_id]
        schedule: list[dict] = []
        unfit: list[str] = []
        paused = 0
        on = sip.next_instalment(row.day_of_month, row.starts_on, today, row.last_month)
        while month_of(on, today) <= MAX_MONTHS and (row.ends_on is None or on <= row.ends_on):
            if sip.paused_by(held.get(row.id), on) is not None:
                paused += 1
                on = _add_months(on, 1)
                continue
            amount = sip_step_up.amount_on(terms, on)
            reason = None
            if mine:     # as the worker reads it on the day: the mandate nearest to paying, then whether it would
                best = sorted(mine, key=lambda d: (sip_mandates.ORDER.index(sip_mandates.state_of(d, on)),
                                                   -(d.expires_on.toordinal() if d.expires_on else 10 ** 7)))[0]
                reason = sip_mandates.reason_unfit(best, amount, on)
            if reason:
                unfit.append(reason)
            else:
                schedule.append({"month": month_of(on, today), "on": on.isoformat(), "amount": amount})
            on = _add_months(on, 1)
        if not schedule:
            left_out.append({**base, "why": unfit[0] if unfit else "it is paused on the client's instruction" if paused
                             else "no instalment falls due in the months read"})
            continue
        notes = []
        if unfit:
            notes.append(f"{len(unfit)} instalment(s) not counted: {unfit[0]}")
        if paused:
            notes.append(f"{paused} instalment(s) paused on the client's instruction")
        if sip_mandates.applies(firm) and not mine:
            notes.append("debit mandate not on file")
        counted.append({**base, "amount": schedule[0]["amount"], "schedule": schedule, "note": "; ".join(notes) or None,
                        "step_up": sip_step_up.label(terms, markets.money_for(firm))})
    return {"counted": counted, "left_out": left_out}


async def window(session: AsyncSession, firm: Firm, mandate: Mandate, *, today: date) -> dict | None:
    """The months an adviser recorded and what is left of them, counted from the first day the mandate was seen outside
    a band. None where nothing is recorded."""
    found = record(mandate)
    if not found or not found.get("months"):
        return None
    seen = (await session.execute(select(BandObservation.first_seen).where(
        BandObservation.firm_id == firm.id, BandObservation.mandate_id == mandate.id, BandObservation.closed_on.is_(None))
        .order_by(BandObservation.first_seen).limit(1))).scalar_one_or_none()
    since = seen or today
    elapsed = max(0, (today.year - since.year) * 12 + today.month - since.month - (1 if today.day < since.day else 0))
    return {"months": int(found["months"]), "since": since.isoformat(), "observed": seen is not None,
            "left": max(0, int(found["months"]) - elapsed)}


# -- What a SIP could buy ----------------------------------------------------------------------------------------------

async def fillable(session: AsyncSession, firm: Firm, mandate: Mandate, *, positions: list[dict], picks: list[dict],
                   lines: list[dict] | None, exclusions: set[str], barred: dict, restricted: list[str],
                   max_position: float | None, cash: float) -> dict[str, list[dict]]:
    """The mutual funds a SIP could be registered into for this mandate, by class: on a governed model its scheme lines,
    each or else its recorded substitute; elsewhere the model's pick and then what is held, largest first. Never one the
    shelf bars, the mandate excludes, the IPS restricts or holds at its position limit, and none where the licence places
    no order."""
    from app.aurea_core import ips

    licence = licences.track_for(firm, mandate)
    if licence is not None and not licence.may_execute:
        return {}
    held: dict[str, float] = {}
    for p in positions:
        held[p["instrument_id"]] = held.get(p["instrument_id"], 0.0) + p["market_value"]
    book = sum(held.values()) + cash
    diversified = {p["instrument_id"] for p in positions if p.get("diversified")}
    out: dict[str, list[dict]] = {}

    async def offer(asset_class: str, instrument_id: str, **extra) -> bool:
        inst = await session.get(Instrument, uuid.UUID(instrument_id))
        tags = (inst.values_tags or {}) if inst else {}
        if inst is None or not tags.get("amfi_code") or str(inst.asset_class) != asset_class or inst.id in barred:
            return False
        if tags.get("sin") or ips.restricted_by(inst, exclusions) or (restricted and ips.restricted_by(inst, restricted)):
            return False
        if (max_position is not None and instrument_id not in diversified and book > 0
                and held.get(instrument_id, 0.0) >= max_position * book):
            return False
        if not any(r["instrument_id"] == instrument_id for r in out.get(asset_class, [])):
            out.setdefault(asset_class, []).append({"instrument_id": instrument_id, "symbol": inst.symbol, "name": inst.name, **extra})
        return True

    if lines is not None:
        for row in lines:
            for choice in (row["line"], row.get("substitute")):
                if choice and choice.get("instrument_id") and not choice.get("bar") \
                        and await offer(row["asset_class"], choice["instrument_id"], line=row["line"]["symbol"]):
                    break
        return out
    for pick in picks:
        await offer(pick["asset_class"], pick["instrument_id"])
    for p in sorted(positions, key=lambda p: (-p["market_value"], p["symbol"])):
        if not p.get("excluded"):
            await offer(p["asset_class"], p["instrument_id"])
    return out


async def sensed(session: AsyncSession, firm: Firm, mandate: Mandate, *, today: date, **book) -> dict:
    """Everything a run reads for new money, JSON-able."""
    return {"as_of": today.isoformat(), "record": record(mandate), "window": await window(session, firm, mandate, today=today),
            "flows": await flows(session, firm, mandate, barred=book["barred"], today=today),
            "fillable": await fillable(session, firm, mandate, **book)}


def within_limits(read: dict, limits, orders) -> dict[str, list[dict]]:
    """The fillable funds, less any a purchase of which would take an IPS sleeve limit or the credit floor further outside."""
    if limits is None:
        return read["fillable"]
    amount = max(1.0, sum(flow_by(read["flows"]["counted"], 1).values()))

    def open_(asset_class: str, f: dict) -> bool:
        position = Position(holding_id="", instrument_id=f["instrument_id"], symbol=f["symbol"], name=f["name"],
                            asset_class=asset_class, market_value=0.0, price=1.0, cost_basis=0.0, account_id="", custodian="")
        room, term = limits.room(position, amount, orders)
        return not (term and room < 1.0)

    return {c: [f for f in rows if open_(c, f)] for c, rows in read["fillable"].items()}


# -- Working it (pure) ------------------------------------------------------------------------------------------------

def flow_by(counted: list[dict], months: int) -> dict[str, float]:
    """What the counted SIPs buy within `months` months, by the class of the fund each is registered into."""
    out: dict[str, float] = {}
    for s in counted:
        total = sum(i["amount"] for i in s["schedule"] if i["month"] <= months)
        if total:
            out[s["asset_class"]] = out.get(s["asset_class"], 0.0) + total
    return out


def redirected(values: dict[str, float], targets: dict[str, float], flow: float, fillable: set[str]) -> dict[str, float] | None:
    """`flow` placed in the classes under target that can be filled, in proportion to what each is short of its target on
    the book as the flow leaves it. What is left once each is filled stays with those classes, in target proportions: none
    of it goes to a class at or over its target. None where no class that can be filled is under its target."""
    total = sum(values.values()) + max(flow, 0.0)
    gaps = {c: targets[c] * total - values.get(c, 0.0) for c in sorted(fillable) if c != "cash" and targets.get(c, 0.0) > 0}
    gaps = {c: g for c, g in gaps.items() if g > 1e-6}
    if not gaps:
        return None
    if flow <= 0:
        return {}
    need = sum(gaps.values())
    if need >= flow:
        return {c: flow * g / need for c, g in gaps.items()}
    whole = sum(targets[c] for c in gaps)
    return {c: g + (flow - need) * targets[c] / whole for c, g in gaps.items()}


def values_after(result) -> dict[str, float]:
    """Each class's value once the result's orders are on the book, fees left out."""
    total = result.total_value
    out = {c: w * total for c, w in result.current_weights.items()}
    for o in result.orders:
        signed = o.est_value if o.side == "buy" else -o.est_value
        out[o.asset_class] = out.get(o.asset_class, 0.0) + signed
        out["cash"] = out.get("cash", 0.0) - signed
    return out


def assess(*, read: dict, base, drifted: bool, drift_band: float, class_bands: dict | None, cash: float, held_back: float,
           min_cash: float | None, equity_max: float | None, fillable: dict[str, list[dict]], today: date) -> dict:
    """New money against one mandate's drift. `read` is what was sensed (record, window, flows), `base` the optimiser's
    result with no trim sale, `fillable` the mutual funds a SIP could buy in each class. Says whether the trim sales are
    held back (`deferred`), why not where they are not, the months to inside the bands, and the suggested redirection."""
    targets = base.target_weights
    start = values_after(base)
    counted = read["flows"]["counted"]
    skip = set(base.cannot_fill) | {"cash"}
    classes = sorted(set(start) | set(targets), key=lambda c: (c == "cash", -float(targets.get(c, 0.0)), c))

    def weights(extra: dict[str, float]) -> dict[str, float]:
        total = base.total_value + sum(extra.values())
        return {c: (start.get(c, 0.0) + extra.get(c, 0.0)) / total for c in {*classes, *extra}}

    def outside(extra: dict[str, float]) -> list[str]:
        w = weights(extra)
        return sorted(c for c in w if c not in skip and band_side(c, w[c] - targets.get(c, 0.0), targets, drift_band, class_bands))

    can = {c for c, rows in fillable.items() if rows}

    def registered_at(k: int) -> dict[str, float]:
        return flow_by(counted, k)

    def redirected_at(k: int) -> dict[str, float] | None:
        return redirected(start, targets, sum(flow_by(counted, k).values()), can)

    def months_until(at) -> int | None:
        for k in range(0, MAX_MONTHS + 1):
            extra = at(k)
            if extra is not None and not outside(extra):
                return k
        return None

    registered = months_until(registered_at)
    moved = months_until(redirected_at) if counted else (0 if not outside({}) else None)
    inside_now = not outside({})
    if inside_now:
        registered = moved = 0
    held = read.get("window")
    found = read.get("record")
    free = max(0.0, cash - held_back - (min_cash or 0.0) * base.total_value)
    spent = sum(o.quantity * o.est_price for o in base.orders if o.side == "buy")

    # Why the trim sales are not held back, first reason first.
    why = None
    equity = base.current_weights.get("equity", 0.0)
    if found is None or not found.get("months"):
        why = ("no waiting months are recorded on this mandate" if found is None
               else "the mandate records that sales are not to wait for new money")
    elif held["left"] <= 0:
        why = (f"outside a band since {firm_time.spoken(date.fromisoformat(held['since']))}: the "
               f"{held['months']} month(s) recorded have passed")
    elif equity_max is not None and equity > equity_max + 1e-4:
        why = f"equity is {equity:.0%} today, above the {equity_max:.0%} capacity ceiling"
    elif min_cash and cash < min_cash * base.total_value - 1.0:
        why = "cash is under the floor in the IPS"

    basis = None
    if not drifted:
        basis, why = "inside_band", None
    elif inside_now:
        basis, why = "free_cash", None
    elif why is None:
        if registered is not None and registered <= held["left"]:
            basis = "as_registered"
        elif moved is not None and moved <= held["left"]:
            basis = "redirected"
        elif not counted:
            why = "no SIP flow is counted on this mandate"
        else:
            still = redirected_at(held["left"])
            left = outside(still if still is not None else registered_at(held["left"]))
            why = (f"SIP flow does not bring {', '.join(c.replace('_', ' ') for c in left)} inside the band within the "
                   f"{held['left']} month(s) left")
    deferred = basis in ("as_registered", "redirected")

    # The month the weights and the suggested split are shown at.
    if basis == "as_registered":
        at = registered
    elif basis == "redirected":
        at = moved
    else:
        known = [k for k in (moved, registered) if k]
        at = min(known) if known else (held["left"] if held and held["left"] else SHOWN_MONTHS)
    reg, red = registered_at(at), redirected_at(at)
    month_one = sum(flow_by(counted, 1).values())
    flowing = sum(reg.values())
    monthly = month_one or (flowing / at if at else 0.0)

    split = []
    if counted and red and flowing > 0 and drifted and not inside_now and basis != "as_registered":
        first = flow_by(counted, 1) if month_one else {c: v / at for c, v in reg.items()}
        order = {c: i for i, c in enumerate(classes)}
        for c in sorted(set(first) | set(red), key=lambda c: (order.get(c, 99), c)):
            share = red.get(c, 0.0) / flowing
            suggested = round(share * monthly, 2)
            split.append({"asset_class": c, "now_monthly": round(first.get(c, 0.0), 2), "suggested_monthly": suggested,
                          "share": round(share, 4),
                          "schemes": _schemes(base, c, fillable.get(c) or [], suggested, base.total_value + flowing)})

    after_cash, w_reg, w_red = weights({}), weights(reg), weights(red) if red is not None else None
    rows = []
    for c in classes:
        band = (class_bands or {}).get(c)
        rows.append({"asset_class": c, "now": round(base.current_weights.get(c, 0.0), 4),
                     "target": round(targets[c], 4) if c in targets else None,
                     "low": round(band[0], 4) if band else None, "high": round(band[1], 4) if band else None,
                     "after_new_money": round(after_cash.get(c, 0.0), 4), "as_registered": round(w_reg.get(c, 0.0), 4),
                     "redirected": round(w_red.get(c, 0.0), 4) if w_red is not None else None})
    short = sorted(c for c in targets if c not in skip and c not in can
                   and band_side(c, after_cash.get(c, 0.0) - targets[c], targets, drift_band, class_bands) < 0)

    follow = None
    if deferred:
        redirect = basis == "redirected"
        check_by = _add_months(today, at)
        follow = {"kind": "redirect" if redirect else "watch", "check_by": check_by.isoformat(),
                  "due": (today + timedelta(days=FOLLOW_UP_DAYS) if redirect else check_by).isoformat()}
    return {
        "as_of": today.isoformat(), "record": found, "window": held, "basis": basis, "deferred": deferred, "why_sales": why,
        "free_cash": round(free, 2), "free_cash_used": round(min(free, spent), 2),
        "months": {"as_registered": registered, "redirected": moved, "searched": MAX_MONTHS},
        "at_month": at, "monthly": round(monthly, 2), "flow_to_month": round(flowing, 2),
        "classes": rows, "split": split, "no_fund_for": short,
        "sips": [{**{k: s[k] for k in ("sip_id", "fund", "symbol", "asset_class", "account", "amount", "note", "step_up")},
                  "within": round(sum(i["amount"] for i in s["schedule"] if i["month"] <= at), 2)} for s in counted],
        "left_out": read["flows"]["left_out"], "follow_up": follow, "basis_note": BASIS,
    }


def _schemes(base, asset_class: str, funds: list[dict], monthly: float, total_then: float) -> list[dict]:
    """The scheme or schemes a class's suggested amount would go to. On a governed model, its lines by what each is short
    of its target; elsewhere the first fund that can be bought."""
    if monthly <= 0 or not funds:
        return []
    lines = {r["symbol"]: r for r in base.schemes if r["asset_class"] == asset_class and r["symbol"] and not r["off_model"]}
    named = [f for f in funds if f.get("line") in lines]
    if not named:
        f = funds[0]
        return [{"symbol": f["symbol"], "name": f["name"], "monthly": monthly}]
    gaps = [max(0.0, lines[f["line"]]["target"] * total_then - lines[f["line"]]["after"] * base.total_value) for f in named]
    if sum(gaps) <= 0:
        gaps = [lines[f["line"]]["target"] or 1.0 for f in named]
    return [{"symbol": f["symbol"], "name": f["name"], "monthly": round(monthly * g / sum(gaps), 2),
             **({"in_place_of": f["line"]} if f["line"] != f["symbol"] else {})}
            for f, g in zip(named, gaps) if g > 0]


def worth_showing(found: dict) -> bool:
    return bool(found["sips"] or found["left_out"] or found["record"] or found["free_cash_used"])


# -- Said in figures --------------------------------------------------------------------------------------------------

def _months(k: int | None) -> str:
    return f"not within {MAX_MONTHS} months" if k is None else "now" if k == 0 else f"{k} month(s)"


def outcome(found: dict) -> str:
    """One line: whether a trim sale is held back, and on what."""
    if found["basis"] == "inside_band":
        return "Inside its bands today"
    if found["basis"] == "free_cash":
        return "Free cash and the sales required bring every class inside its band"
    if found["basis"] == "as_registered":
        return f"No trim sale: the SIPs as registered bring every class inside its band in {_months(found['months']['as_registered'])}"
    if found["basis"] == "redirected":
        return (f"No trim sale: the SIP flow, redirected, brings every class inside its band in "
                f"{_months(found['months']['redirected'])}")
    return f"Sales as before: {found['why_sales']}"


def figures(found: dict, money) -> str:
    """The figures behind it, for the conversation and a task."""
    parts = [f"Free cash used {money(found['free_cash_used'])} of {money(found['free_cash'])}.",
             f"SIP flow counted {money(found['monthly'])} a month ({len(found['sips'])} SIP(s)"
             + (f", {len(found['left_out'])} not counted" if found["left_out"] else "") + ").",
             f"Inside the bands at flat prices: as registered {_months(found['months']['as_registered'])}, "
             f"redirected {_months(found['months']['redirected'])}."]
    moves = [f"{r['asset_class'].replace('_', ' ')} {money(r['now_monthly'])} to {money(r['suggested_monthly'])}"
             + (f" ({', '.join(s['symbol'] for s in r['schemes'])})" if r["schemes"] else "") for r in found["split"]]
    if moves:
        parts.append(f"Suggested a month: {'; '.join(moves)}.")
    return " ".join(parts)


def card_rows(payload: dict, money, *, with_approval: bool) -> list[tuple[str, str]]:
    """What an approval card says of new money on a proposal."""
    found = (payload or {}).get("new_money")
    if not found:
        return []
    rows = [("New money first", f"{outcome(found)}. {figures(found, money)}")]
    if with_approval and found.get("follow_up"):
        rows.append(("On approval", approval_words(found)))
    return rows


def approval_words(found: dict) -> str:
    follow = found.get("follow_up")
    if not follow:
        return "No task is added; no SIP changes"
    if follow["kind"] == "redirect":
        return ("A task for the household's adviser to take the suggested SIP redirection to the client; no SIP is changed, "
                "ended or placed")
    return (f"A task for the household's adviser to check by {firm_time.spoken(date.fromisoformat(follow['check_by']))} "
            "that the SIP flow has closed the drift; no SIP is changed")


# -- The task approval raises -----------------------------------------------------------------------------------------

def _titles(mandate_name: str) -> dict[str, str]:
    return {"redirect": f"Redirect SIPs: {mandate_name}"[:280], "watch": f"Watch SIP flow: {mandate_name}"[:280]}


async def open_follow_up(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID | None, mandate_name: str) -> Task | None:
    return (await session.execute(select(Task).where(
        Task.firm_id == firm_id, Task.source == TASK_SOURCE, Task.status == TaskStatus.OPEN,
        Task.household_id == household_id if household_id else Task.household_id.is_(None),
        Task.title.in_(list(_titles(mandate_name).values()))).limit(1))).scalars().first()


async def follow_up_stands(session: AsyncSession, firm_id: uuid.UUID, mandate_id: uuid.UUID) -> bool:
    """Whether this mandate's SIP task is still open and no rebalance proposal is waiting to be brought up to date."""
    from app.aurea_core import wash_sale

    mandate = await session.get(Mandate, mandate_id)
    waiting = (await session.execute(select(Recommendation.id).where(
        Recommendation.firm_id == firm_id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING,
        Recommendation.subject_id == mandate_id, Recommendation.status == RecommendationStatus.PROPOSED).limit(1))).first()
    if waiting:
        return False
    return await open_follow_up(session, firm_id, await wash_sale.household_of(session, mandate), mandate.name) is not None


async def raise_follow_up(session: AsyncSession, firm: Firm, rec) -> dict | None:
    """One task for the redirection or the check a proposal carries, for the household's recorded adviser; the open one
    is brought up to date instead of adding another. Changes no SIP, order or figure. None where there is nothing to do."""
    from app.aurea_core import advisers, wash_sale

    found = (rec.payload or {}).get("new_money")
    if not found or not found.get("follow_up"):
        return None
    mandate = await session.get(Mandate, rec.subject_id)
    household_id = await wash_sale.household_of(session, mandate)
    name, follow, money = mandate.name, found["follow_up"], markets.money_for(firm)
    title = _titles(name)[follow["kind"]]
    sips = "; ".join(f"{s['symbol']} {money(s['amount'])} ({s['account']})" for s in found["sips"])
    detail = (f"{outcome(found)}. {figures(found, money)} SIPs counted: {sips or 'none'}. "
              + ("A SIP changes only when the client signs a new registration: record it with record_sip, and end the old "
                 "one with end_sip on the client's instruction. " if follow["kind"] == "redirect" else "")
              + f"Check the bands by {firm_time.spoken(date.fromisoformat(follow['check_by']))}. Nothing was changed.")
    due = date.fromisoformat(follow["due"])
    existing = await open_follow_up(session, firm.id, household_id, name)
    if existing:
        existing.title, existing.detail, existing.due_date = title, detail, due
        await session.flush()
        return {"task_id": str(existing.id), "added": False, "note": f"'{title}' was already open, and now says what was found this time."}
    adviser = await advisers.adviser_of(session, firm.id, household_id) if household_id else None
    adviser = adviser if adviser is not None and adviser.is_active else None
    household = None
    if household_id:
        from app.models.graph import Household

        household = await session.get(Household, household_id)
    task = Task(firm_id=firm.id, household_id=household_id, title=title, detail=detail, status=TaskStatus.OPEN,
                source=TASK_SOURCE, subject_label=(household.name if household else name)[:200], due_date=due,
                assigned_to=adviser.id if adviser else None, assigned_by=rec.decided_by if adviser else None)
    session.add(task)
    await session.flush()
    who = adviser.full_name if adviser else "whoever picks it up; no adviser is recorded for this household"
    return {"task_id": str(task.id), "added": True,
            "note": f"Added '{title}' for {who}, due {firm_time.spoken(due)}. No SIP was changed."}


async def withdraw_follow_up(session: AsyncSession, rec) -> str | None:
    """A rolled-back decision takes its task off the list while it is still open."""
    stamp = (rec.payload or {}).get("follow_up_task")
    if not stamp or not stamp.get("added"):
        return None
    task = await session.get(Task, uuid.UUID(stamp["task_id"]))
    if task is None or str(task.status) != TaskStatus.OPEN.value:
        return "The SIP task has already been dealt with, so it stays."
    task.status = TaskStatus.DISMISSED
    await session.flush()
    return f"'{task.title}' was taken off the list."


# -- Recording the months ---------------------------------------------------------------------------------------------

async def prepare_months(session: AsyncSession, firm: Firm, role, *, mandate_id=None, months=None, reason: str | None = None) -> dict:
    """Everything recording would refuse, refused without writing."""
    from app.aurea_core import frictions

    if str(role) not in {str(r) for r in SETTERS}:
        raise NewMoneyError(REFUSED_SET)
    try:
        mandate = await frictions.mandate_of(session, firm, mandate_id)
    except frictions.FrictionError as exc:
        raise NewMoneyError(str(exc))
    if not await applies(session, firm, mandate):
        raise NewMoneyError("Waiting for new money is recorded for an Indian firm's household taxed in India.")
    if isinstance(months, bool):
        months = None
    try:
        count = int(str(months).strip())
    except (TypeError, ValueError):
        raise NewMoneyError(f"Give the months as a whole number from 0 to {MAX_MONTHS}. There is no default.")
    if not 0 <= count <= MAX_MONTHS:
        raise NewMoneyError(f"The months are from 0 (sales do not wait) to {MAX_MONTHS}.")
    said = " ".join(str(reason or "").split())
    if not 5 <= len(said) <= 500:
        raise NewMoneyError("Give the reason, in the adviser's words, in 5 to 500 characters.")
    before = record(mandate)
    if before is not None and before.get("months") == count:
        raise NewMoneyError(f"That is already recorded for {mandate.name}: {count} month(s).")
    return {"mandate": mandate, "before": before, "months": count, "reason": said}


async def set_months(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    p = await prepare_months(session, firm, role, **terms)
    mandate = p["mandate"]
    row = {"months": p["months"], "by": by, "set_on": firm_time.today(firm).isoformat(), "reason": p["reason"]}
    mandate.constraints = {**(mandate.constraints or {}), KEY: row}
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="new_money_months_recorded", actor=by,
                              content={"mandate_id": str(mandate.id), "before": p["before"], **row})
    return {"mandate": mandate, **row}


async def applies(session: AsyncSession, firm: Firm, mandate: Mandate) -> bool:
    """An Indian firm's household taxed in India: where SIPs, their debit mandates and band sightings are on file."""
    from app.aurea_core import harvest_guard, wash_sale
    from app.models.graph import Household

    if not sip_mandates.applies(firm):
        return False
    household_id = await wash_sale.household_of(session, mandate)
    household = await session.get(Household, household_id) if household_id else None
    return harvest_guard.applies(firm, household.values if household else None)
