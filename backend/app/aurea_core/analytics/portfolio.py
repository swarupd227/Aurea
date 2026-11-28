"""Layer 2.2 — Portfolio & investment analytics (Analytics Companion §2.2)."""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, ips, performance, planning
from app.aurea_core.analytics._common import gather_brains, goal_projections_all, positions_of
from app.models.graph import Account, Mandate
from app.models.portfolio import Holding, Instrument, ModelPortfolio, TargetAllocation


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


async def compute(session: AsyncSession, firm_id: uuid.UUID, brains: list[dict] | None = None) -> dict:
    brains = brains if brains is not None else await gather_brains(session, firm_id)
    instruments = {
        i.symbol: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm_id))).scalars().all()
    }

    total_mv = total_cost = 0.0
    class_gain: dict[str, float] = {}
    class_cost: dict[str, float] = {}
    by_class_mv: dict[str, float] = {}
    harvestable = 0.0
    unrealised_gains = 0.0
    alt_value = alt_illiquid = 0.0
    esg_equity = esg_excluded = 0.0

    for b in brains:
        excl = set((b["household"].get("values") or {}).get("exclusions", []))
        for p in positions_of(b):
            mv, cost = p["market_value"], p["cost_basis"]
            cls = p["asset_class"]
            total_mv += mv
            total_cost += cost
            by_class_mv[cls] = by_class_mv.get(cls, 0.0) + mv
            class_gain[cls] = class_gain.get(cls, 0.0) + (mv - cost)
            class_cost[cls] = class_cost.get(cls, 0.0) + cost
            gain = mv - cost
            if gain < 0:
                harvestable += -gain
            else:
                unrealised_gains += gain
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
    from app.models.tenant import Firm

    firm = await session.get(Firm, firm_id)
    risk = planning.portfolio_risk(allocation, total_mv, cma=planning.effective_cma(firm.settings if firm else None))
    stress = planning.stress_test(allocation)

    # Performance & attribution: the real linked return from `performance.py`, not the old
    # "today's holdings at the earliest price" figure. None means it could not be measured
    # (no price history), which is different from 0% and is reported as such.
    perf = await performance.book_performance(session, firm_id)
    total_return = perf["twr"]
    period = (f"{date.fromisoformat(perf['start']).strftime('%b %Y')} - "
              f"{date.fromisoformat(perf['end']).strftime('%b %Y')}") if perf["start"] else None

    goals = await goal_projections_all(brains, await firm_time.today_of(session, firm_id))
    on_track = sum(1 for g in goals if g["on_track"])

    # Benchmark alpha over exactly the window the book was measured on.
    mandates_with_bm = (
        await session.execute(
            select(Mandate).where(Mandate.firm_id == firm_id, Mandate.model_portfolio_id.isnot(None))
        )
    ).scalars().all()
    benchmark_return: float | None = None
    benchmark_symbol_used: str | None = None
    for mb in mandates_with_bm:
        mp = await session.get(ModelPortfolio, mb.model_portfolio_id)
        bm_sym = getattr(mp, "benchmark_symbol", None) if mp else None
        bm = await performance.benchmark_return(session, firm_id, bm_sym, perf["start"], perf["end"])
        if bm is not None:
            benchmark_return, benchmark_symbol_used = bm, bm_sym
            break
    alpha = round(total_return - benchmark_return, 4) if (
        benchmark_return is not None and total_return is not None) else None

    return {
        "performance": {"total_return": total_return, "mwr": perf["mwr"],
                        "period": period, "months": perf["months"],
                        "market_value": round(total_mv, 2), "start_value": perf["start_value"],
                        "cost_basis": round(total_cost, 2), "unrealised_gain": round(total_mv - total_cost, 2),
                        "attribution": perf["attribution"], "disclosures": perf["disclosures"],
                        "benchmark_symbol": benchmark_symbol_used,
                        "benchmark_return": benchmark_return, "alpha": alpha},
        "risk": {**risk, "stress_test": stress, "allocation": allocation},
        "drift": await _drift_summary(session, firm_id),
        "tax": {"harvestable_losses": round(harvestable, 2), "unrealised_gains": round(unrealised_gains, 2),
                "estimated_tax_alpha": round(harvestable * 0.28, 2)},  # at a 28% rate
        "goals": {"total": len(goals), "on_track": on_track,
                  "avg_probability": round(sum(g["probability"] for g in goals) / len(goals), 3) if goals else None,
                  "by_goal": goals},
        "esg": {"equity_value": round(esg_equity, 2), "excluded_value": round(esg_excluded, 2),
                "alignment_score": round(1 - (esg_excluded / esg_equity), 3) if esg_equity else 1.0},
        "alternatives": {"value": round(alt_value, 2),
                         "pct_of_book": round(alt_value / total_mv, 4) if total_mv else 0.0,
                         "illiquid_value": round(alt_illiquid, 2),
                         "illiquid_pct": round(alt_illiquid / alt_value, 4) if alt_value else 0.0},
    }
