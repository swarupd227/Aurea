"""What a model-change campaign would do before it is opened, and the report it closes on (B-480, India L200-4
sections 9 and 10).

**Impact** (`impact`) is the opening run without the writing: for each follower it asks the same gates, then reads and
optimises exactly as the rebalancer would for the campaign (`DriftRebalancingAgent.sense` and `_optimise`), and keeps
nothing. It raises no proposal, no run, no task and no message, and no model writes any of it. It says who is in scope,
who would trade, who needs nothing and why the rest are not proposed, with the trades under a stated minimum, exit loads,
and what the sales would do to each taxpayer's gain budget. What the opening run also applies and this does not: a hold a
person recorded on the agent.

**Close** (`close`) takes the figures once, after the window has ended, and keeps them. The portfolio team closes
(`decision_rights.CAMPAIGN_OPENERS`); the report is added once and never edited or worked again. It changes no proposal,
consent, order or book. The one thing closing does besides is what the worker would do anyway: a task for the adviser of
each client who has not finished (`model_campaign.chase`).

  - Completion by count is executed within the window over proposed. Completion by assets is the same over what those
    mandates hold, cash included, on the day of the close. A mandate with anything on no real price, or in another
    currency, is left out of both sides and named.
  - Drift after execution is each executed mandate's classes against what the rebalancer works to: its accepted IPS and
    that IPS's bands where one is in force, else the approved version's weights and the model's band.
  - Gains are what the campaign's booked sales realised, per taxpayer, beside that taxpayer's budget for the year. The
    exemption is a figure read; nothing here says a harvest or an exemption was preserved.
  - The residue is every follower that needed to move and was not executed within the window, with its reason and the
    adviser's task where there is one.

SIP money is not read in a campaign (reading it is an owner decision that has not been made).
"""
from __future__ import annotations

import uuid
from statistics import median
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, gain_budget, harvest_guard, markets, model_campaign as mc, model_governance as mg
from app.aurea_core.pricing import price_basis
from app.aurea_core.rebalancing import band_side, counted_gain
from app.aurea_core.valuation import latest_prices
from app.core import decision_rights
from app.core.logging import get_logger
from app.core.security import UserRole
from app.models.engagement import Task
from app.models.enums import OrderStatus
from app.models.governance import Recommendation
from app.models.graph import Account, Household, Mandate
from app.models.identity import User
from app.models.model_campaign import ModelCampaign, ModelCampaignClose
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Transaction
from app.models.tenant import AgentConfig, Firm
from app.models.trading import Order
from app.provenance import ledger

log = get_logger("aurea.campaign_report")

REFUSED_CLOSE = "The portfolio team closes a model-change campaign. No other role does, an administrator included."
SIP_NOT_READ = "SIP money is not read in a campaign: no trade is waited for or replaced by a SIP"
HOLDS_NOT_READ = "A hold a person recorded on the rebalancer is applied at opening and is not read here"
# In the order they are listed.
OUTCOMES = {"trades": "Would trade", "under_minimum": "Every trade under the minimum", "blocked": "No order could be raised",
            "skipped": "Not proposed", "kept": "Already has its proposal or answer", "nothing": "Needs nothing"}


def _pct(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 1) if whole else None


# -- What the mandates hold, on real prices ----------------------------------------------------------------------------

async def values(session: AsyncSession, firm: Firm, mandate_ids: list) -> dict[uuid.UUID, dict]:
    """Each mandate's holdings and cash today in the firm's currency, from real prices only. `value` is None where
    anything it holds has none, or is in another currency, and `unpriced` names it."""
    out = {i: {"value": 0.0, "cash": 0.0, "classes": {}, "instruments": {}, "unpriced": [], "priced_on": None} for i in mandate_ids}
    if not out:
        return out
    accounts = {a.id: a for a in (await session.execute(select(Account).where(
        Account.firm_id == firm.id, Account.mandate_id.in_(list(out))))).scalars().all()}
    for a in accounts.values():
        mine = out[a.mandate_id]
        if (a.currency or firm.base_currency) != firm.base_currency:
            mine["unpriced"].append(f"{a.name} is in {a.currency}")
            continue
        mine["cash"] += float(a.cash_balance or 0)
    holdings = (await session.execute(select(Holding).where(
        Holding.firm_id == firm.id, Holding.account_id.in_(list(accounts)), Holding.quantity > 0))).scalars().all() if accounts else []
    ids = list({h.instrument_id for h in holdings})
    instruments = {i.id: i for i in (await session.execute(
        select(Instrument).where(Instrument.id.in_(ids)))).scalars().all()} if ids else {}
    prices = await latest_prices(session, firm.id)
    for h in holdings:
        mine = out[accounts[h.account_id].mandate_id]
        inst, price = instruments.get(h.instrument_id), prices.get(h.instrument_id)
        symbol = inst.symbol if inst else "?"
        if price is None or price_basis(price.source, price.is_real) == "synthetic":
            mine["unpriced"].append(f"{symbol} has no real price")
            continue
        if (price.currency or firm.base_currency) != firm.base_currency:
            mine["unpriced"].append(f"{symbol} is priced in {price.currency}")
            continue
        value = float(h.quantity) * float(price.close)
        cls = str(inst.asset_class) if inst else "multi_asset"
        mine["classes"][cls] = mine["classes"].get(cls, 0.0) + value
        mine["instruments"][str(h.instrument_id)] = mine["instruments"].get(str(h.instrument_id), 0.0) + value
        mine["priced_on"] = min(filter(None, (mine["priced_on"], price.as_of.isoformat())))
    for mine in out.values():
        mine["unpriced"] = list(dict.fromkeys(mine["unpriced"]))
        mine["value"] = None if mine["unpriced"] else round(mine["cash"] + sum(mine["instruments"].values()), 2)
    return out


# -- Impact: the opening run without the writing -------------------------------------------------------------------------

async def _would(session: AsyncSession, firm: Firm, mandate: Mandate, minimum: float | None, config: dict) -> dict:
    """What a campaign's run of one mandate would raise, worked and not kept."""
    from app.agents.drift_rebalancing import _order_dict
    from app.atlas.base import AgentContext, Subject
    from app.atlas.registry import get_agent

    agent = get_agent(mc.AGENT)
    ctx = AgentContext(session=session, firm=firm, run=SimpleNamespace(context={}), tier=agent.default_tier, guardrails={},
                       config={**config, "overrides": {"campaign_preview": {"minimum_trade": minimum}}},
                       subject=Subject("mandate", mandate.id, mandate.name))
    try:
        async with session.begin_nested():      # nothing is written: a read that fails leaves the others readable
            sensed = await agent.sense(ctx)
        if not sensed.get("applicable"):
            return {"outcome": "skipped", "why": sensed.get("reason") or "The rebalancer does not apply."}
        result, _ = agent._optimise(ctx, {**sensed, "new_money": None})
    except Exception as exc:  # one mandate's failure is that mandate's, and is said
        log.exception("campaign_impact_failed", mandate=str(mandate.id), error=str(exc))
        return {"outcome": "skipped", "why": "The rebalancer could not run for this mandate."}
    orders = [_order_dict(o) for o in result.orders]
    outcome = "trades" if orders else "under_minimum" if result.dropped else "blocked" if result.limitations else "nothing"
    why = None
    if outcome == "blocked":
        why = " ".join(result.limitations)
    elif outcome == "under_minimum":
        why = "; ".join(f"{d['side']} {d['quantity']:.12g} {d['symbol']}" for d in result.dropped)
    return {"outcome": outcome, "why": why, "orders": orders, "dropped": result.dropped, "limitations": result.limitations,
            "realised_gain": result.estimated_realised_gain if orders else 0.0, "load_held": result.load_held}


async def work_out(session: AsyncSession, firm: Firm, plan: list[dict], minimum: float | None) -> dict[uuid.UUID, dict]:
    """What the rebalancer would raise for each follower the plan runs it for. Writes nothing."""
    cfg = (await session.execute(select(AgentConfig).where(
        AgentConfig.firm_id == firm.id, AgentConfig.agent_key == mc.AGENT))).scalar_one_or_none()
    config = dict((cfg.config if cfg else None) or {})
    return {item["mandate"].id: await _would(session, firm, item["mandate"], minimum, config)
            for item in plan if item["action"] == "run"}


def said_would(found: dict, say) -> str:
    """One follower's line on the opening card."""
    if found["outcome"] == "trades":
        sells = [o for o in found["orders"] if o["side"] == "sell"]
        buys = [o for o in found["orders"] if o["side"] == "buy"]
        text = (f"Today it would raise {len(sells)} sell(s) of {say(sum(o['est_value'] for o in sells))} and {len(buys)} buy(s) "
                f"of {say(sum(o['est_value'] for o in buys))}, waiting for a decision")
        return text + (f"; {len(found['dropped'])} trade(s) under the minimum left out" if found["dropped"] else "")
    if found["outcome"] == "nothing":
        return "Rebalancer runs; today it needs nothing"
    return f"{OUTCOMES[found['outcome']]} today: {found['why']}"


async def impact(session: AsyncSession, firm: Firm, *, role: UserRole | str, user_id: uuid.UUID | None, model,
                 minimum_trade=None) -> dict:
    """What a campaign for the model's version in force would do today, as this person may read it. Writes nothing."""
    from app.aurea_core import frictions
    from app.provenance import policy as agent_policy

    if str(role) not in mc.READERS:
        raise mc.NotAllowed(mc.REFUSED_READ)
    try:
        mp = await mg.find(session, firm_id=firm.id, ref=model)
    except mg.ModelError as exc:
        raise mc.CampaignError(str(exc)) from None
    approved = await mg.in_force(session, firm_id=firm.id, model_id=mp.id)
    if approved is None:
        raise mc.CampaignError(f"{mp.name} has no approved version in force, so there is no campaign to preview.")
    if approved.retiring or mp.retired_on:
        raise mc.CampaignError(f"{mp.name} is {'retired' if mp.retired_on else 'retiring'}, so its followers are moved, not "
                               "propagated to.")
    today = firm_time.today(firm)
    row = (await session.execute(select(ModelCampaign).where(
        ModelCampaign.firm_id == firm.id, ModelCampaign.version_id == approved.version_id))).scalars().first()
    minimum = mc.parse_minimum(minimum_trade)
    if row is not None:
        kept = float(row.min_trade) if row.min_trade else None
        if minimum is not None and minimum != kept:
            raise mc.CampaignError("The campaign's minimum trade was stated when it was opened and does not change. Leave "
                                   "minimum_trade out.")
        minimum = kept
    facts = await mc._facts(session, firm.id)
    following = await mg.followers(session, firm_id=firm.id, model_id=mp.id)
    if str(role) == UserRole.ADVISER:
        following = [m for m in following
                     if (home := facts.homes.get(m.id)) is not None and facts.advisers.get(home.id) == user_id]
    plan = await mc.plan_followers(session, firm, approved, row, following, facts)
    worked = await work_out(session, firm, plan, minimum)
    held = await values(session, firm, [m.id for m in following])
    prices = await latest_prices(session, firm.id)

    def real(instrument_id: str) -> bool:
        price = prices.get(uuid.UUID(instrument_id))
        return price is not None and price_basis(price.source, price.is_real) != "synthetic"

    rows, every_order = [], []
    for item in plan:
        mandate, home = item["mandate"], facts.homes.get(item["mandate"].id)
        found = worked.get(mandate.id) or {"outcome": "kept" if item["action"] == "keep" else "skipped", "why": item["why"]}
        orders, dropped = found.get("orders") or [], found.get("dropped") or []
        unpriced = list(dict.fromkeys([*held[mandate.id]["unpriced"],
                                       *(f"{o['symbol']} has no real price" for o in orders if not real(o["instrument_id"]))]))
        priced = not unpriced
        sells = [o for o in orders if o["side"] == "sell"]
        buys = [o for o in orders if o["side"] == "buy"]
        load = await frictions.for_orders(session, firm=firm, orders=orders) if orders else None
        loads = [r for r in (load or {}).get("orders") or [] if r["side"] == "sell"]
        free = [lot["load_free_on"] for r in loads if r["exit_load"]["state"] == "charged"
                for lot in r.get("lots") or [] if lot.get("load_rate") and lot.get("load_free_on")]
        if priced:
            every_order += orders
        rows.append({
            "mandate_id": str(mandate.id), "mandate": mandate.name, "household_id": str(home.id) if home else None,
            "client": item["client"], "adviser": facts.names.get(facts.advisers.get(home.id) if home else None, "Unassigned"),
            "outcome": found["outcome"], "outcome_label": OUTCOMES[found["outcome"]], "why": found.get("why"),
            "sells": len(sells), "buys": len(buys),
            "sell_value": round(sum(o["est_value"] for o in sells), 2) if priced else None,
            "buy_value": round(sum(o["est_value"] for o in buys), 2) if priced else None,
            "realised_gain": found.get("realised_gain") if priced else None,
            "dropped": [{k: d[k] for k in ("side", "symbol", "quantity", "value")} for d in dropped],
            "exit_load": load["totals"]["exit_load"] if load and priced else None,
            "exit_load_not_assessed": load["totals"]["exit_load_not_assessed"] if load else 0,
            "exit_load_free_on": max(free) if free else None,
            "load_held": [{"symbol": h["symbol"], "value": h["value"], "why": h["why"]} for h in found.get("load_held") or []],
            "needs_new_ips": item["needs_new_ips"], "assets": held[mandate.id]["value"], "unpriced": unpriced,
        })
    order = list(OUTCOMES)
    rows.sort(key=lambda r: (order.index(r["outcome"]), r["client"], r["mandate"]))
    taxpayers = [{k: t[k] for k in ("taxpayer", "tax_year", "amount", "basis", "used", "pending", "adds", "left_after",
                                    "gain_not_assessed")} | {"over": bool(t["refused"])}
                 for t in await gain_budget.review_orders(session, firm, every_order, what="this campaign")]
    trading = [r for r in rows if r["outcome"] == "trades"]
    paused, why_paused = await agent_policy.agent_paused(session, firm.id, mc.AGENT)

    def added(key: str, of: list[dict]) -> float | None:
        known = [r[key] for r in of if r[key] is not None]
        return round(sum(known), 2) if known else None

    return {
        "applies": True, "kind": "impact", "model_id": str(mp.id), "model": mp.name, "label": approved.label,
        "version_id": str(approved.version_id), "as_of": today.isoformat(), "currency": firm.base_currency,
        "campaign_id": str(row.id) if row else None, "window_ends": row.window_end.isoformat() if row else None,
        "minimum_trade": minimum, "scope": "yours" if str(role) == UserRole.ADVISER else "firm",
        "class_changes": [{"asset_class": c, "from": a, "to": b} for c, (a, b) in mc.class_changes(approved).items()],
        "counts": {"in_scope": len(rows), **{k: sum(1 for r in rows if r["outcome"] == k) for k in OUTCOMES},
                   "needs_new_ips": sum(1 for r in rows if r["needs_new_ips"])},
        "assets": {"in_scope": added("assets", rows), "trading": added("assets", trading),
                   "unpriced": sum(1 for r in rows if r["assets"] is None)},
        "trades": {"sells": sum(r["sells"] for r in rows), "buys": sum(r["buys"] for r in rows),
                   "sell_value": added("sell_value", trading), "buy_value": added("buy_value", trading),
                   "realised_gain": added("realised_gain", trading), "not_valued": sum(1 for r in trading if r["unpriced"]),
                   "dropped": sum(len(r["dropped"]) for r in rows),
                   "dropped_value": round(sum(d["value"] for r in rows for d in r["dropped"]), 2)},
        "exit_load": {"amount": added("exit_load", trading), "not_assessed": sum(r["exit_load_not_assessed"] for r in trading),
                      "held_value": round(sum(h["value"] for r in rows for h in r["load_held"]), 2)},
        "taxpayers": taxpayers, "rows": rows, "paused": why_paused if paused else None,
        "not_read": [SIP_NOT_READ, HOLDS_NOT_READ], "note": mc.NO_RAIL,
    }


def said_impact(result: dict, say) -> str:
    c, t = result["counts"], result["trades"]
    parts = [f"Preview of {result['model']} {result['label']} as of {result['as_of']}, nothing written: {c['in_scope']} follower(s) "
             f"in scope, {c['trades']} would trade, {c['nothing']} need nothing, {c['under_minimum']} with every trade under the "
             f"minimum, {c['blocked']} with no order that could be raised, {c['skipped']} not proposed, {c['kept']} already have "
             "their proposal or answer."]
    parts.append(f"Minimum trade: {say(result['minimum_trade'])}; {t['dropped']} trade(s) left out under it."
                 if result["minimum_trade"] else "No minimum trade is stated, so none is left out for its size.")
    if t["sell_value"] is not None:
        parts.append(f"Sales {say(t['sell_value'])}, purchases {say(t['buy_value'])}.")
    if t["not_valued"]:
        parts.append(f"{t['not_valued']} trading mandate(s) have no real price for something, so they are left out of the values.")
    if result["exit_load"]["amount"] is not None:
        parts.append(f"Exit load on the sales {say(result['exit_load']['amount'])}"
                     + (f", {result['exit_load']['not_assessed']} sale(s) not assessed" if result["exit_load"]["not_assessed"] else "")
                     + ".")
    over = [x["taxpayer"] for x in result["taxpayers"] if x["over"]]
    if over:
        parts.append("Together these sales would pass the gain budget of " + ", ".join(over) + ".")
    if c["needs_new_ips"]:
        parts.append(f"{c['needs_new_ips']} would need a new IPS version for the new class weights.")
    named = [f"{r['client']} ({r['outcome_label'].lower()}{': ' + r['why'] if r['why'] else ''})"
             for r in result["rows"] if r["outcome"] not in ("trades", "nothing", "kept")]
    if named:
        parts.append("Not trading: " + "; ".join(named[:15]) + (" and more." if len(named) > 15 else "."))
    if result["paused"]:
        parts.append(f"The rebalancer is paused, so opening would be refused: {result['paused']}")
    parts.append(SIP_NOT_READ + ".")
    return " ".join(parts)


# -- The close report -----------------------------------------------------------------------------------------------------

async def _drift(session: AsyncSession, firm: Firm, mandate: Mandate, approved: mg.Approved, rec: Recommendation,
                 held: dict) -> dict:
    """One executed mandate against what the rebalancer works to for it."""
    from app.aurea_core import ips, ips_sleeves

    if held["value"] is None:
        return {"assessed": False, "why": "; ".join(held["unpriced"])}
    total = held["value"]
    if total <= 0:
        return {"assessed": False, "why": "nothing on the book to measure"}
    policy = await ips.in_force(session, mandate.id)
    targets = {c: float(w) for c, w in ((policy.targets or {}) if policy else approved.class_weights()).items()}
    band = float(policy.drift_band if policy else approved.drift_band)
    banded = {c: (b["min"], b["max"]) for c, b in (ips_sleeves.carried(policy).get("bands") or {}).items()}
    weights = {c: v / total for c, v in held["classes"].items()}
    classes = []
    for cls in sorted((set(weights) | set(targets)) - {"cash"}):
        drift = weights.get(cls, 0.0) - targets.get(cls, 0.0)
        classes.append({"asset_class": cls, "held": round(weights.get(cls, 0.0), 4), "target": round(targets.get(cls, 0.0), 4),
                        "drift": round(drift, 4), "outside": band_side(cls, drift, targets, band, banded) != 0})
    # Each scheme against the target the proposal was worked to, a purchase counted to the line it was for.
    payload = rec.modified_payload or rec.payload or {}
    gaps = []
    for r in (rec.payload or {}).get("scheme_drift") or []:
        if not r.get("symbol"):
            continue
        parts = dict(r.get("parts") or {})
        for o in payload.get("order_set") or []:
            if o.get("side") == "buy" and o.get("scheme") == r["symbol"]:
                parts.setdefault(str(o.get("instrument_id")), 1.0)
        now = sum(held["instruments"].get(i, 0.0) * float(share) for i, share in parts.items()) / total
        gaps.append({"symbol": r["symbol"], "held": round(now, 4), "target": r["target"], "gap": round(now - r["target"], 4)})
    leaving = await mc._leaving(session, firm, mandate, approved)
    return {"assessed": True, "basis": "ips" if policy else "model", "band": band, "banded": bool(banded),
            "max_drift": max((abs(c["drift"]) for c in classes), default=0.0),
            "within": not any(c["outside"] for c in classes), "classes": classes,
            "scheme_gap": max(gaps, key=lambda g: abs(g["gap"]), default=None),
            "replaced_held": round(sum(held["instruments"].get(i, 0.0) for i in leaving) / total, 4)}


async def _gains(session: AsyncSession, firm: Firm, rows: list[dict], facts) -> list[dict]:
    """What the campaign's booked sales realised, per taxpayer and tax year, beside the budget. A household not taxed in
    India is one row with the gain settlement recorded and no taxpayer budget."""
    from app.aurea_core import tax_india, tax_india_full

    recs = [uuid.UUID(r["recommendation_id"]) for r in rows if r["recommendation_id"]]
    orders = (await session.execute(select(Order).where(
        Order.firm_id == firm.id, Order.recommendation_id.in_(recs), Order.side == "sell",
        Order.status.in_((OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED))))).scalars().all() if recs else []
    if not orders:
        return []
    ids = {str(o.id) for o in orders}
    accounts = {a.id: a for a in (await session.execute(select(Account).where(
        Account.firm_id == firm.id, Account.id.in_(list({o.account_id for o in orders}))))).scalars().all()}
    sales = [t for t in (await session.execute(select(Transaction).where(
        Transaction.account_id.in_(list(accounts)), Transaction.txn_type == "sell")
        .order_by(Transaction.trade_date, Transaction.id))).scalars().all() if (t.lineage or {}).get("order_id") in ids]
    instruments = {i.id: i for i in (await session.execute(select(Instrument).where(
        Instrument.firm_id == firm.id))).scalars().all()}
    fmv = await tax_india_full.fmv_map(session, firm.id)
    groups: dict[tuple, dict] = {}
    for t in sales:
        mandate = facts.mandates.get(accounts[t.account_id].mandate_id)
        if mandate is None:
            continue
        home = facts.homes.get(mandate.id)
        household = await session.get(Household, home.id) if home else None
        taxed = harvest_guard.applies(firm, household.values if household else None) and (mandate.person_id or mandate.entity_id)
        year = gain_budget.year_of(t.trade_date)["label"] if taxed else None
        key = (mandate.person_id, mandate.entity_id, year) if taxed else (None, None, home.id if home else mandate.id)
        got = groups.setdefault(key, {"taxed": bool(taxed), "person_id": mandate.person_id, "entity_id": mandate.entity_id,
                                      "tax_year": year, "home": home, "sales": 0, "not_assessed": 0,
                                      "buckets": {b: 0.0 for b in tax_india.BUCKETS}, "recorded": 0.0})
        got["sales"] += 1
        if not (t.lineage or {}).get("lots"):
            got["not_assessed"] += 1
        elif taxed:
            realised = tax_india._realised(t, tax_india.tax_class_of(instruments.get(t.instrument_id)), fmv.get(t.instrument_id))
            got["buckets"] = {b: got["buckets"][b] + realised[b] for b in tax_india.BUCKETS}
        elif t.lineage.get("realised_gain") is not None:
            got["recorded"] += float(t.lineage["realised_gain"])
        else:
            got["not_assessed"] += 1
    today = firm_time.today(firm)
    out = []
    for got in groups.values():
        home = got["home"]
        row = {"household_id": str(home.id) if home else None, "client": home.name if home else "No household",
               "tax_year": got["tax_year"], "sales": got["sales"], "not_assessed": got["not_assessed"]}
        assessed = got["not_assessed"] < got["sales"]
        if not got["taxed"]:
            out.append({**row, "taxpayer": row["client"], "campaign_gain": round(got["recorded"], 2) if assessed else None,
                        "buckets": None, "budget": None, "basis": None, "used": None, "pending": None, "left": None, "over": None,
                        "verdict": "no_budget", "exemption": None})
            continue
        p = await gain_budget.position(session, firm, person_id=got["person_id"], entity_id=got["entity_id"],
                                       tax_year=got["tax_year"], today=today)
        budget = p["budget"]
        unknown = got["not_assessed"] + sum(p["not_assessed"].values())
        verdict = ("no_budget" if budget is None else "over" if p["over"] and p["over"] > gain_budget.TOLERANCE
                   else "not_assessed" if unknown else "inside")
        out.append({**row, "taxpayer": p["taxpayer"],
                    "campaign_gain": round(counted_gain(got["buckets"]), 2) if assessed else None,
                    "buckets": {b: round(v, 2) for b, v in got["buckets"].items()} if assessed else None,
                    "budget": budget["amount"] if budget else None, "basis": budget["basis"] if budget else None,
                    "used": p["used"], "pending": p["pending"], "left": p["left"], "over": p["over"], "verdict": verdict,
                    "exemption": p["exemption"]})
    out.sort(key=lambda r: (r["verdict"] != "over", r["client"], r["taxpayer"], r["tax_year"] or ""))
    return out


def summary(rows: list[dict], gains: list[dict]) -> dict:
    """The report's measures over these members, so one adviser's reading adds up to their own clients."""
    proposed = [r for r in rows if r["proposed"]]
    priced = [r for r in proposed if r["assets"] is not None]
    done = round(sum(r["assets"] for r in priced if r["in_window"]), 2)
    of = round(sum(r["assets"] for r in priced), 2)
    executed = [r for r in rows if r["drift"] is not None]
    measured = [r["drift"] for r in executed if r["drift"]["assessed"]]
    spread = sorted(d["max_drift"] for d in measured)
    residue = [r for r in rows if r["residue"]]
    return {
        "members": len(rows),
        "completion": {"executed": sum(1 for r in proposed if r["in_window"]), "of": len(proposed),
                       "rate_pct": _pct(sum(1 for r in proposed if r["in_window"]), len(proposed))},
        "by_assets": {"executed": done if of else None, "of": of if of else None, "rate_pct": _pct(done, of),
                      "mandates": len(priced),
                      "unpriced": [{"client": r["client"], "mandate": r["mandate"], "why": "; ".join(r["unpriced"])}
                                   for r in proposed if r["assets"] is None]},
        "drift": {"executed": len(executed), "measured": len(measured), "within": sum(1 for d in measured if d["within"]),
                  "outside": sum(1 for d in measured if not d["within"]), "not_assessed": len(executed) - len(measured),
                  "max": spread[-1] if spread else None, "median": round(median(spread), 4) if spread else None,
                  "min": spread[0] if spread else None},
        "residue_totals": {"count": len(residue),
                           "assets": round(sum(r["assets"] for r in residue if r["assets"] is not None), 2)
                           if any(r["assets"] is not None for r in residue) else None,
                           "unpriced": sum(1 for r in residue if r["assets"] is None),
                           "with_task": sum(1 for r in residue if r["task"]),
                           "without_task": sum(1 for r in residue if not r["task"])},
        "gain_totals": {"taxpayers": len(gains), **{v: sum(1 for g in gains if g["verdict"] == v)
                                                    for v in ("inside", "over", "no_budget", "not_assessed")}},
    }


async def build(session: AsyncSession, firm: Firm, campaign: ModelCampaign, status: str) -> dict:
    """The report of a campaign as it stands today. Writes nothing."""
    facts = await mc._facts(session, firm.id)
    members = await mc.members(session, firm, campaign, facts)
    approved = await mg.approved_version(session, firm_id=firm.id, version_id=campaign.version_id)
    model = await session.get(ModelPortfolio, campaign.model_id)
    held = await values(session, firm, [uuid.UUID(m["mandate_id"]) for m in members])
    task_ids = [uuid.UUID(m["task_id"]) for m in members if m["task_id"]]
    tasks = {str(t.id): t for t in (await session.execute(select(Task).where(
        Task.firm_id == firm.id, Task.id.in_(task_ids)))).scalars().all()} if task_ids else {}
    rows = []
    for m in members:
        mandate_id = uuid.UUID(m["mandate_id"])
        mine = held[mandate_id]
        done = m["state"] == "executed" and m["in_window"]
        residue = not done and m["state"] != "no_change"
        reason = None
        if residue and m["state"] == "executed":
            reason = f"Executed on {m['executed_on']}, after the window" if m["executed_on"] else "Executed after the window"
        elif residue:
            reason = m["note"] or m["state_label"]
        rec = await session.get(Recommendation, uuid.UUID(m["recommendation_id"])) if m["recommendation_id"] else None
        task = tasks.get(m["task_id"])
        drift = None
        if m["state"] == "executed" and rec is not None and approved is not None:
            drift = await _drift(session, firm, facts.mandates[mandate_id], approved, rec, mine)
        rows.append({
            **{k: m[k] for k in ("mandate_id", "mandate", "household_id", "client", "adviser", "state", "state_label", "in_window",
                                 "executed_on", "recommendation_id", "needs_new_ips", "simulated", "settlement_breaks")},
            "proposed": m["state"] in mc.PROPOSED_STATES, "residue": residue, "reason": reason, "assets": mine["value"],
            "unpriced": mine["unpriced"], "drift": drift,
            "dropped": len((((rec.payload or {}) if rec is not None else {}).get("dropped_trades") or {}).get("trades") or []),
            "task": {"id": str(task.id), "due": task.due_date.isoformat() if task.due_date else None, "status": str(task.status)}
            if task else None})
    gains = await _gains(session, firm, rows, facts)
    dates = [v["priced_on"] for v in held.values() if v["priced_on"]]
    today = firm_time.today(firm)
    return {
        "campaign_id": str(campaign.id), "model": model.name if model else "", "label": campaign.version_label,
        "window_ends": campaign.window_end.isoformat(), "opened_on": campaign.opened_on.isoformat(),
        "valued_on": today.isoformat(), "oldest_price": min(dates) if dates else None, "closed_as": status,
        "currency": firm.base_currency, "minimum_trade": float(campaign.min_trade) if campaign.min_trade else None,
        "rows": rows, "gains": gains, **summary(rows, gains), "not_read": [SIP_NOT_READ], "note": mc.NO_RAIL,
    }


def scoped(done: ModelCampaignClose, adviser_of: dict, *, role: UserRole | str, user_id: uuid.UUID | None) -> dict:
    """A closed report as this person may read it. An adviser reads their own households, with the measures worked over
    those alone from the frozen figures. Nothing is worked again from the book."""
    report = dict(done.report)
    mine_only = str(role) == UserRole.ADVISER
    if mine_only:
        mine = {str(h) for h, u in adviser_of.items() if u == user_id}
        rows = [r for r in report["rows"] if r["household_id"] in mine]
        gains = [g for g in report["gains"] if g["household_id"] in mine]
        report.update(rows=rows, gains=gains, **summary(rows, gains))
    return {**report, "closed_on": done.closed_on.isoformat(), "closed_by": done.closed_by_name,
            "demonstration": done.demonstration, "scope": "yours" if mine_only else "firm", "frozen": True}


def said_close(report: dict) -> str:
    count, assets, drift, left, gains = (report["completion"], report["by_assets"], report["drift"], report["residue_totals"],
                                         report["gain_totals"])
    by_assets = "not assessed" if assets["rate_pct"] is None else f"{assets['rate_pct']}%"
    parts = [f"Close report, figures as of {report['valued_on']}: completed within the window {count['executed']} of "
             f"{count['of']} proposed by count, {by_assets} by assets."]
    if assets["unpriced"]:
        parts.append("Left out of the figure by assets, having no real price: "
                     + ", ".join(f"{u['client']} ({u['why']})" for u in assets["unpriced"][:10]) + ".")
    parts.append(f"Drift after execution: {drift['within']} of {drift['measured']} measured within tolerance"
                 + (f", {drift['not_assessed']} not assessed" if drift["not_assessed"] else "") + ".")
    parts.append(f"Gains: {gains['inside']} taxpayer(s) inside budget, {gains['over']} over, {gains['no_budget']} with no budget, "
                 f"{gains['not_assessed']} not assessed.")
    named = [f"{r['client']}: {r['reason'].rstrip('.')}" for r in report["rows"] if r["residue"]]
    parts.append(f"Residue {left['count']}" + (": " + "; ".join(named[:15]) + (" and more." if len(named) > 15 else ".")
                                              if named else "."))
    return " ".join(parts)


async def prepare_close(session: AsyncSession, firm: Firm, actor: User, *, campaign=None, model=None) -> dict:
    """Every check closing makes, and the report it would keep. Writes nothing."""
    if actor.role not in decision_rights.CAMPAIGN_OPENERS:
        raise mc.NotAllowed(REFUSED_CLOSE)
    if not campaign and not str(model or "").strip():
        raise mc.CampaignError("Say which campaign to close: the model's name, or the campaign's id.")
    row = await mc.find(session, firm, campaign=campaign, model=model)
    done = await mc.closed(session, row)
    if done is not None:
        raise mc.CampaignError(f"This campaign was closed on {firm_time.spoken(done.closed_on)} by {done.closed_by_name}. Its "
                               "report is frozen and is not worked again.")
    status = await mc._status(session, firm, row)
    if status == "open":
        raise mc.CampaignError(f"The window runs to {firm_time.spoken(row.window_end)}. A campaign is closed once its window has "
                               "ended, or a newer version is approved.")
    return {"campaign": row, "status": status, "report": await build(session, firm, row, status)}


async def close(session: AsyncSession, firm: Firm, actor: User, *, campaign=None, model=None) -> dict:
    """Close a campaign on its report, once."""
    from app.aurea_core.platform_admin import audit

    first = await prepare_close(session, firm, actor, campaign=campaign, model=model)
    row = first["campaign"]
    await session.execute(select(ModelCampaign).where(ModelCampaign.id == row.id).with_for_update())   # two closes never both
    if await mc.closed(session, row) is not None:
        raise mc.CampaignError("This campaign has already been closed.")
    tasks = (await mc.chase(session, firm, only=row.id))["raised"]        # the report names each unfinished client's task
    report = await build(session, firm, row, first["status"])
    today, by = firm_time.today(firm), actor.full_name or actor.email
    done = ModelCampaignClose(firm_id=firm.id, campaign_id=row.id, closed_on=today, closed_by=actor.id,
                              closed_by_name=by[:200], report=report, demonstration=row.demonstration)
    session.add(done)
    await session.flush()
    content = {"campaign_id": str(row.id), "model": report["model"], "version": row.version_label,
               "completion": report["completion"], "by_assets": {k: report["by_assets"][k] for k in ("executed", "of", "rate_pct")},
               "drift": report["drift"], "gains": report["gain_totals"], "residue": report["residue_totals"],
               "tasks_raised": tasks}
    audit(session, firm.id, actor, "model_campaign.closed", subject=report["model"], detail=content)
    await ledger.append_entry(session, firm_id=firm.id, event_type="model_campaign_closed", actor=by, content=content)
    await session.flush()
    return {"campaign": row, "close": done, "tasks_raised": tasks, "money": markets.money_for(firm)}
