"""Layer 2.2 — Portfolio & investment analytics (Analytics Companion §2.2).

The book has no benchmark of its own, so none is compared with it: each household is set beside its own, as
`performance.household_performance` measures it, and the difference is shown only where the two match (B-504).
Unrealised gains and losses are market value less the cost on file; a holding with no cost is counted and left out.
No tax figure is worked here: the tax pages read each market's own engine."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, ips, performance, planning
from app.aurea_core.analytics._common import gather_brains, goal_projections_all, positions_of
from app.models.graph import Account, Mandate
from app.models.portfolio import Holding, Instrument, ModelPortfolio, TargetAllocation
from app.models.tenant import Firm


async def _drift_summary(session: AsyncSession, firm_id: uuid.UUID) -> dict:
    """Lightweight drift across every mandate managed to a model (Companion: 'at book scale')."""
    mandates = (
        await session.execute(
            select(Mandate).where(Mandate.firm_id == firm_id, Mandate.model_portfolio_id.isnot(None))
        )
    ).scalars().all()
    instruments = {
        i.id: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all()
    }
    rows = []
    breached = 0
    for m in mandates:
        model = await session.get(ModelPortfolio, m.model_portfolio_id)
        targets = (
            await session.execute(select(TargetAllocation).where(TargetAllocation.model_id == model.id))
        ).scalars().all()
        target_w: dict[str, float] = {}
        for t in targets:
            target_w[t.asset_class] = target_w.get(t.asset_class, 0.0) + float(t.target_weight)
        band = float(model.drift_band)
        policy = await ips.in_force(session, m.id)
        if policy:
            target_w, band = {c: float(w) for c, w in (policy.targets or {}).items()}, float(policy.drift_band)
        accounts = (await session.execute(select(Account).where(Account.mandate_id == m.id))).scalars().all()
        by_class: dict[str, float] = {}
        total = 0.0
        for acc in accounts:
            total += float(acc.cash_balance or 0)
            by_class["cash"] = by_class.get("cash", 0.0) + float(acc.cash_balance or 0)
            holds = (await session.execute(select(Holding).where(Holding.account_id == acc.id))).scalars().all()
            for h in holds:
                inst = instruments.get(h.instrument_id)
                cls = inst.asset_class if inst else "multi_asset"
                mv = float(h.market_value or 0)
                by_class[cls] = by_class.get(cls, 0.0) + mv
                total += mv
        if total <= 0:
            continue
        max_drift = max((abs(by_class.get(c, 0.0) / total - target_w.get(c, 0.0))
                         for c in set(by_class) | set(target_w) if c != "cash"), default=0.0)
        needs = max_drift > band
        if policy and policy.bands:     # a class's own band stands over the single one (B-429)
            needs = any(f["kind"] == "allocation" for f in ips.findings_of(
                {"targets": target_w, "drift_band": band, "bands": policy.bands},
                weights={c: v / total for c, v in by_class.items()}, positions=[], profile={}))
        if needs:
            breached += 1
        rows.append({"mandate": m.name, "max_drift": round(max_drift, 4),
                     "drift_band": band, "needs_rebalance": needs,
                     "measured_against": "ips" if policy else "model",
                     "benchmark_symbol": getattr(model, "benchmark_symbol", None)})
    return {"mandates_monitored": len(rows), "mandates_breached": breached,
            "by_mandate": sorted(rows, key=lambda r: -r["max_drift"])}


async def _against_benchmarks(session: AsyncSession, firm_id: uuid.UUID, brains: list[dict]) -> list[dict]:
    """Each household beside its own benchmark, over its own measured window. `not_compared` names why a difference
    is not shown: the return or the benchmark could not be measured, an account has no benchmark (named), the
    benchmark is in another currency than a holding, or `performance` itself withheld it."""
    instruments = {i.symbol: i for i in (await session.execute(
        select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all()}
    rows = []
    for b in brains:
        if not b.get("accounts"):
            continue
        perf = await performance.household_performance(session, uuid.UUID(b["household"]["id"]), firm_id=firm_id)
        spec_of = {}
        for acc in b["accounts"]:
            account = await session.get(Account, uuid.UUID(acc["id"]))
            mandate = await session.get(Mandate, account.mandate_id) if account and account.mandate_id else None
            model = await session.get(ModelPortfolio, mandate.model_portfolio_id) if mandate and mandate.model_portfolio_id else None
            spec_of[acc["id"]] = model.benchmark_symbol if model else None
        invested = [a for a in b["accounts"] if any(p["market_value"] > 0 for p in a.get("positions", []))]
        uncovered = [a["name"] for a in invested if not spec_of.get(a["id"])]
        held = {instruments[p["instrument"]].currency for a in invested for p in a.get("positions", [])
                if p["instrument"] in instruments}
        marks = {instruments[s].currency for a in invested for s, _ in performance.parse_benchmark(spec_of.get(a["id"]))
                 if s in instruments}
        label = perf.get("benchmark_label") or perf.get("benchmark_unmeasured")
        benchmark, alpha = perf.get("benchmark_return"), perf.get("alpha")
        if perf.get("suppressed"):
            why, benchmark = "return_suppressed", None     # the firm's return policy shows no return here (B-507)
        elif perf.get("twr") is None:
            why, benchmark = "return_not_measured", None
        elif not any(spec_of.values()):
            why = "no_benchmark"
        elif marks and len(held | marks) > 1:
            why, benchmark = "other_currency", None
        elif uncovered:
            why = "accounts_without_benchmark"
        elif benchmark is None:
            why = "benchmark_not_measured"
        elif alpha is None:
            why = "not_like_with_like"
        else:
            why = None
        rows.append({"household": b["household"]["name"], "household_id": b["household"]["id"],
                     "return": perf.get("twr"), "from": perf.get("start"), "to": perf.get("end"),
                     "benchmark": label, "benchmark_return": benchmark, "alpha": None if why else alpha,
                     "not_compared": why, "uncovered_accounts": uncovered})
    return sorted(rows, key=lambda r: (r["alpha"] is None, -(r["alpha"] or 0.0), r["household"]))


async def compute(session: AsyncSession, firm_id: uuid.UUID, brains: list[dict] | None = None) -> dict:
    brains = brains if brains is not None else await gather_brains(session, firm_id)
    instruments = {
        i.symbol: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all()
    }

    total_mv = total_cost = 0.0
    by_class_mv: dict[str, float] = {}
    gains = losses = 0.0
    with_cost = without_cost = 0
    alt_value = alt_illiquid = 0.0
    esg_equity = esg_excluded = 0.0

    for b in brains:
        excl = set((b["household"].get("values") or {}).get("exclusions", []))
        for p in positions_of(b):
            mv, cost = p["market_value"], p["cost_basis"]
            cls = p["asset_class"]
            total_mv += mv
            by_class_mv[cls] = by_class_mv.get(cls, 0.0) + mv
            # No cost on file is not a cost of nothing: the holding is left out of the gain and counted.
            if cost <= 0:
                without_cost += 1
            else:
                with_cost += 1
                total_cost += cost
                if mv < cost:
                    losses += cost - mv
                else:
                    gains += mv - cost
            inst = instruments.get(p["instrument"])
            tags = (inst.values_tags or {}) if inst else {}
            if cls == "alternatives" or (inst and inst.market_type == "private"):
                alt_value += mv
                if (inst.private_attributes or {}).get("liquidity") == "illiquid" if inst else False:
                    alt_illiquid += mv
            if cls == "equity":
                esg_equity += mv
                excluded = bool(tags.get("sin")) or any(t in excl for t in tags.get("flags", [])) or (inst.symbol in excl if inst else False)
                if excluded:
                    esg_excluded += mv

    allocation = {k: round(v, 2) for k, v in by_class_mv.items()}

    firm = await session.get(Firm, firm_id)
    # The returns every projection runs on: the firm's, else its market's suggestion, else the platform's, and said.
    assumed = planning.assumption_set(firm.settings if firm else None, firm.jurisdiction if firm else None)
    if total_mv > 0:
        risk = planning.portfolio_risk(allocation, total_mv, cma={k: tuple(v) for k, v in assumed["cma"].items()})
        stress = planning.stress_test(allocation)
    else:
        risk, stress = {"expected_return": None, "volatility": None, "var_95_1y": None, "var_95_pct": None}, {}

    # Performance & attribution: the real linked return from `performance.py`, not the old
    # "today's holdings at the earliest price" figure. None means it could not be measured
    # (no price history), which is different from 0% and is reported as such.
    perf = await performance.book_performance(session, firm_id)
    total_return = perf["twr"]
    period = (f"{date.fromisoformat(perf['start']).strftime('%b %Y')} - "
              f"{date.fromisoformat(perf['end']).strftime('%b %Y')}") if perf["start"] else None

    goals = await goal_projections_all(brains, await firm_time.today_of(session, firm_id))
    on_track = sum(1 for g in goals if g["on_track"])

    return {
        "performance": {"total_return": total_return, "mwr": perf["mwr"],
                        "period": period, "months": perf["months"],
                        "market_value": round(total_mv, 2), "start_value": perf["start_value"],
                        "cost_basis": round(total_cost, 2) if with_cost else None,
                        "unrealised_gain": round(gains - losses, 2) if with_cost else None,
                        "unrealised_gains": round(gains, 2) if with_cost else None,
                        "unrealised_losses": round(losses, 2) if with_cost else None,
                        "holdings_without_cost": without_cost,
                        "attribution": perf["attribution"], "disclosures": perf["disclosures"],
                        "against_benchmarks": await _against_benchmarks(session, firm_id, brains)},
        "risk": {**risk, "stress_test": stress, "allocation": allocation, "returns_basis": assumed["source"]},
        "drift": await _drift_summary(session, firm_id),
        "goals": {"total": len(goals), "on_track": on_track,
                  "avg_probability": round(sum(g["probability"] for g in goals) / len(goals), 3) if goals else None,
                  "by_goal": goals},
        "esg": {"equity_value": round(esg_equity, 2), "excluded_value": round(esg_excluded, 2),
                "alignment_score": round(1 - (esg_excluded / esg_equity), 3) if esg_equity else None},
        "alternatives": {"value": round(alt_value, 2),
                         "pct_of_book": round(alt_value / total_mv, 4) if total_mv else None,
                         "illiquid_value": round(alt_illiquid, 2),
                         "illiquid_pct": round(alt_illiquid / alt_value, 4) if alt_value else None},
    }
