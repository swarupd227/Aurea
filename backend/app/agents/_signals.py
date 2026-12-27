"""Shared signal-scanning over a household 'brain' snapshot.

Centralises the analytics reused by Meeting Prep, Research & Reporting, Next-Best-Action and
Client Care so each agent draws on one consistent view (spec 'agents are consumers of the
client brain, never owners of their own siloed copy')."""
from __future__ import annotations

from datetime import date

from app.aurea_core import goal_tradeoff, markets, nz_tax_inputs


def positions_of(brain: dict) -> list[dict]:
    return [p for acc in brain.get("accounts", []) for p in acc.get("positions", [])]


def book_signals(brain: dict, today: date) -> list[dict]:
    """Opportunities / risks / anomalies for a single household, each with a priority. `today` is the
    firm's date (firm_time.today): a goal's horizon is counted from the firm's day, not the server's."""
    out: list[dict] = []
    total = brain["totals"]["total_value"] or 1.0
    positions = positions_of(brain)

    # Concentration.
    for p in positions:
        w = p["market_value"] / total
        if w > 0.20 and p["asset_class"] != "cash":
            out.append({"kind": "concentration", "priority": 2, "confidence": 0.8,
                        "title": f"{p['instrument']} is {w:.0%} of the portfolio",
                        "detail": f"Single-name concentration in {p['instrument']} ({w:.0%}); consider trimming.",
                        "payload": {"instrument": p["instrument"], "weight": round(w, 4)}})

    # Harvestable losses.
    # Not for a household taxed in New Zealand: a loss on shares held on capital account offsets nothing there (B-703).
    losers = [p for p in positions if p["unrealised_gain"] < -500] if nz_tax_inputs.capital_gains_taxed(brain.get("jurisdiction")) else []
    if losers:
        tot = sum(p["unrealised_gain"] for p in losers)
        out.append({"kind": "loss_harvest", "priority": 2, "confidence": 0.78,
                    "title": f"Harvest ~{markets.money(-tot, brain.get('currency'))} of losses",
                    "detail": f"{len(losers)} position(s) in a loss could offset realised gains.",
                    "payload": {"candidates": [l["instrument"] for l in losers], "total_loss": round(tot, 2)}})

    # Idle cash drag.
    cash = brain["totals"]["by_asset_class"].get("cash", 0)
    if cash / total > 0.15 and cash > 20000:
        out.append({"kind": "idle_cash", "priority": 3, "confidence": 0.7,
                    "title": f"{markets.money(cash, brain.get('currency'))} cash ({cash/total:.0%}) is uninvested",
                    "detail": "Cash drag above 15% of the portfolio; consider deploying to target.",
                    "payload": {"cash": round(cash, 2)}})

    # Goal off-track.
    for g in goal_projections(brain, today):
        if not g["on_track"]:
            out.append({"kind": "goal_gap", "priority": 2, "confidence": 0.72,
                        "title": f"Goal off-track: {g['name']}",
                        "detail": f"{g['name']} has a {g['probability']:.0%} probability of success — review funding.",
                        "payload": {"goal": g["name"], "probability": g["probability"]}})

    # Intergenerational moment.
    nextgen = [p for p in brain.get("persons", []) if p.get("is_next_gen")]
    if nextgen:
        n = nextgen[0]
        out.append({"kind": "intergenerational", "priority": 3, "confidence": 0.7,
                    "title": f"Engage next-gen heir: {n.get('preferred_name') or n['full_name']}",
                    "detail": "A next-gen family member is in this household — engage early to retain the relationship.",
                    "payload": {"person_id": n["id"]}})

    return out


def goal_projections(brain: dict, today: date) -> list[dict]:
    """Each goal's likelihood, from the one engine every screen reads (goal_tradeoff.likelihoods), so an
    agent says what the client's page says. `today` is the firm's day (firm_time.today)."""
    result = goal_tradeoff.likelihoods(brain, today)
    return [{"name": g["name"], "kind": g["kind"], "target_amount": g["target_amount"], "on_track": g["on_track"],
             "probability": g["success_probability"], "projected_median": g["projected_median"],
             "years": g["years"], "horizon": g["horizon"], "assumed": g["assumed"], "estimate": True}
            for g in result["goals"]]


def life_events(brain: dict) -> list[str]:
    events = []
    for p in brain.get("persons", []):
        stage = (p.get("profile") or {}).get("life_stage")
        if stage:
            events.append(f"{p.get('preferred_name') or p['full_name']}: {stage.replace('-', ' ')}")
        if p.get("is_next_gen"):
            events.append(f"{p.get('preferred_name') or p['full_name']} is a next-generation family member")
    return events
