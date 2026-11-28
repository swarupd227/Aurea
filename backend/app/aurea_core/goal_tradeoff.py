"""Multi-Goal Trade-Off Engine: the one answer to "will this goal be met?" (B-131).

The Canvas, the goals page, the staff planning view and the agents all read `likelihoods`, so no two
screens give one goal two figures. It works from what is on file: a goal's date (else its recorded
horizon), the share of the wealth recorded for it, its priority and the contributions recorded on it.
A goal with a share is funded from that share; the goals without one draw on the rest in priority
order, each residual compounding for the next. Whatever it has to assume is named in `assumed`.

What is saved for a goal is the contribution recorded on it, level. Where SIP registrations are recorded against the
goal (B-394), their schedule is counted instead, instalment by instalment with each registered step-up, until each ends or
the goal's date, as if every instalment is bought: the recorded figure is not added to it, so nothing counts twice.

Where the household's allocation policy gives a goal a portfolio (`household_policy.py`, B-430) and a share of the
wealth is recorded for it, that goal's money is projected on the portfolio's targets, year by year along any glide
schedule the policy states, on the same paths. With no share recorded it draws on the shared pool, which stays on the
household's mix, and says so. A household with no policy is projected exactly as before.

Returns are the firm's capital market assumptions when it has set them (the brain carries them, B-167). A goal
whose target is in today's money grows with its own index (CPI, education, healthcare) to its date; an education
goal recorded with a yearly cost, a start and a length is today's money by construction, and grows with education
inflation year by year (B-172). A goal with no basis recorded is read as stated. A rate the firm has not set is the
stated default, and named in `assumed`.

Human capital, the present value of the career earnings still to come, is shown beside the goals from a
person's recorded income and date of birth. It is never paid into them: a salary is not savings.
Whether savings pay a retirement income is a different question, the retirement engine's
(aurea_core/retirement.py).
"""
from __future__ import annotations

from datetime import date

import numpy as np

from app.aurea_core import markets, planning, sip_step_up
from app.aurea_core.planning import _blended_assumptions

_DISCOUNT_RATE = 0.04   # risk-free rate used to PV human capital
_TARGET_SUCCESS = 0.70  # "on track" threshold
# What a goal is to the client (B-176, L200-2 §2.3), recorded by a person on the goal. A household's success is every
# needs goal funded; a goal with no tier on file is "not tiered", never read as a need.
TIERS = ("needs", "wants", "wishes")


# ── Human capital ─────────────────────────────────────────────────────────────

def human_capital_pv(
    current_age: int, retirement_age: int, annual_income: float,
    *, discount_rate: float = _DISCOUNT_RATE,
) -> float:
    """PV of remaining career earnings as an annuity."""
    years = max(0, retirement_age - current_age)
    if years == 0 or annual_income <= 0:
        return 0.0
    if discount_rate > 0:
        pv = annual_income * (1 - (1 + discount_rate) ** -years) / discount_rate
    else:
        pv = annual_income * years
    return round(pv, 2)


# ── Core MC ───────────────────────────────────────────────────────────────────

def _saved_in(goal: dict, year: int) -> float:
    """What is saved for a goal in year `year` from today: its level contribution, or where SIPs are recorded against
    it their schedule for that year, up to the goal's date."""
    schedule = goal.get("schedule")
    if schedule is None:
        return float(goal.get("contribution") or 0.0)
    return float(schedule[year - 1]) if year <= min(len(schedule), int(goal.get("years") or ASSUMED_YEARS)) else 0.0

def run_tradeoff(
    *,
    goals: list[dict],
    total_portfolio: float,
    allocation: dict[str, float],
    annual_contribution_total: float = 0.0,
    human_capital_value: float = 0.0,
    sims: int = 2500,
    seed: int = 42,
    cma: dict | None = None,
    success_target: float = _TARGET_SUCCESS,
) -> dict:
    """
    Multi-goal Monte Carlo over the household's capital.

    A goal with a recorded `share` of the wealth is funded from that share alone, with the contributions
    recorded on it; the rest of the wealth is one shared pool, which the goals with no share draw on in
    priority order (rank 1 first; within a rank the earlier goal first), each residual compounding for
    the next. What an earmarked goal leaves behind when it matures joins the shared pool. Contributions
    not recorded on a goal (`annual_contribution_total`, a what-if) are split as the wealth is.

    Career earnings (`human_capital_value`) are reported beside the goals and never paid into them: a
    salary is not savings, and only contributions on file are.
    """
    effective = round(total_portfolio + human_capital_value, 2)
    if not goals:
        return {"goals": [], "shared_capital": round(total_portfolio, 2), "human_capital": round(human_capital_value, 2),
                "total_effective_capital": effective, "assumptions": {}, "shares_scaled": False,
                "tiers": {"by_tier": {}, "not_tiered": [], "success": None, "success_basis": "not tiered", "failed_tier": None}}

    mu, sigma = _blended_assumptions(allocation, cma=cma)
    rng = np.random.default_rng(seed)

    sorted_goals = sorted(goals, key=lambda g: (g.get("priority", 99), g.get("years", ASSUMED_YEARS)))
    max_years = max(1, min(max(int(g.get("years") or ASSUMED_YEARS) for g in sorted_goals), 50))
    shocks = rng.normal(mu, sigma, (sims, max_years))  # the same paths for every pool

    # Earmarked shares as recorded; shares that add to more than the whole are scaled to it, and say so.
    shares = {str(g["id"]): float(g["share"]) for g in sorted_goals if g.get("share") is not None}
    claimed = sum(shares.values())
    scaled = claimed > 1.0
    if scaled:
        shares = {k: v / claimed for k, v in shares.items()}
    rest = max(0.0, 1.0 - sum(shares.values()))

    own = {k: np.full(sims, float(total_portfolio) * v) for k, v in shares.items()}
    earmarked = {str(g["id"]): g for g in sorted_goals if str(g["id"]) in shares}
    # A goal projected on its own portfolio takes the same paths, moved to that mix's return and volatility (B-430).
    portfolio_growth = {k: _growth_on(g["mix"], (shocks - mu) / sigma, cma) for k, g in earmarked.items() if g.get("mix")}
    pooled = [g for g in sorted_goals if str(g["id"]) not in shares]
    shared = np.full(sims, float(total_portfolio) * rest)

    due: dict[int, list[dict]] = {}
    for g in sorted_goals:
        due.setdefault(min(int(g.get("years") or ASSUMED_YEARS), max_years), []).append(g)

    goal_results: dict[str, dict] = {}
    funded: dict[str, np.ndarray] = {}   # per goal, the futures in which it is met
    for y in range(1, max_years + 1):
        growth = 1 + shocks[:, y - 1]
        shared = np.maximum(shared * growth + annual_contribution_total * rest + sum(_saved_in(g, y) for g in pooled), 0.0)
        for k in own:
            grown = portfolio_growth[k][:, y - 1] if k in portfolio_growth else growth
            own[k] = np.maximum(own[k] * grown + _saved_in(earmarked[k], y) + annual_contribution_total * shares[k], 0.0)
        for g in due.get(y, []):
            gid = str(g["id"])
            target = float(g.get("target_amount") or 0.0)
            avail = (own[gid] if gid in own else shared).copy()
            drawn = np.minimum(avail, target) if target > 0 else np.zeros(sims)
            if gid in own:
                shared = shared + np.maximum(own.pop(gid) - drawn, 0.0)   # what it leaves joins the shared pool
            else:
                shared = np.maximum(shared - drawn, 0.0)
            met = avail >= target if target > 0 else np.ones(sims, dtype=bool)
            funded[gid] = met
            success = float(np.mean(met))
            med = float(np.median(avail))
            # How bad a failure is (B-177): the median gap on the paths that fall short, in the money of the goal's date.
            short = target - avail[avail < target] if target > 0 else np.array([])
            goal_results[gid] = {
                "id": gid,
                "name": g.get("name") or _kind_label(g.get("kind", "other")),
                "kind": g.get("kind", "other"),
                "priority": g.get("priority", 99),
                "tier": g.get("tier"),
                "share": round(shares[gid], 4) if gid in shares else None,
                "target_amount": round(target, 2),
                "years": y,
                "success_probability": round(success, 3),
                "on_track": success >= success_target,
                "projected_median": round(med, 2),
                "projected_p10": round(float(np.percentile(avail, 10)), 2),
                "projected_p90": round(float(np.percentile(avail, 90)), 2),
                "shortfall": round(max(0.0, target - med), 2) if target > 0 else 0.0,
                "funded_amount": round(min(med, target) if target > 0 else med, 2),
                "failed_shortfall": round(float(np.median(short)), 2) if short.size else None,
            }

    return {
        "goals": [goal_results[str(g["id"])] for g in sorted_goals if str(g["id"]) in goal_results],
        "shared_capital": round(total_portfolio * rest, 2),
        "human_capital": round(human_capital_value, 2),
        "total_effective_capital": effective,
        "assumptions": {"expected_return": round(mu, 4), "volatility": round(sigma, 4), "sims": sims},
        "shares_scaled": scaled,
        "tiers": _tiers(sorted_goals, funded, goal_results, success_target),
    }


def _growth_on(steps: list, paths: np.ndarray, cma: dict | None) -> np.ndarray:
    """Each year's growth factor on a goal's portfolio: `steps` are (first year they apply, mix by assumption class)."""
    out = np.empty_like(paths)
    for year in range(1, paths.shape[1] + 1):
        mean, vol = _blended_assumptions([mix for start, mix in steps if start <= year][-1], cma=cma)
        out[:, year - 1] = 1 + mean + vol * paths[:, year - 1]
    return out


def _on_policy(policy: dict, recorded: dict, share: float | None, today: date) -> dict:
    """What a goal with a portfolio in the household's policy is projected on, and how it says so."""
    from app.aurea_core import household_policy

    said = {"portfolio": recorded["portfolio"], "policy_version": policy["version"]}
    if share is None:
        return {"projected_on": {**said, "basis": "household_mix", "why": "no_share_recorded"}}
    projected = household_policy.projection(recorded, today)
    return {"mix": projected["steps"],
            "projected_on": {**said, "basis": "goal_portfolio", "targets": household_policy.targets_on(recorded, today),
                             "glide_steps": len(recorded.get("glide") or []), "stand_ins": projected["stand_ins"]}}


def _tiers(goals: list[dict], funded: dict, results: dict, success_target: float = _TARGET_SUCCESS) -> dict:
    """Each tier's goals read together: how often all of them are met in the same future. The household's success
    is that figure for its needs; the first tier, most important first, that is not on track is the one that failed.
    Goals with no tier on file are listed as not tiered and count towards no tier."""
    out: dict = {}
    for tier in TIERS:
        ids = [str(g["id"]) for g in goals if g.get("tier") == tier and str(g["id"]) in funded]
        if not ids:
            continue
        together = float(np.mean(np.all(np.vstack([funded[i] for i in ids]), axis=0)))
        out[tier] = {"goals": len(ids), "all_met": round(together, 3), "on_track": together >= success_target,
                     "short": [results[i]["name"] for i in ids if not results[i]["on_track"]]}
    not_tiered = [results[str(g["id"])]["name"] for g in goals if g.get("tier") not in TIERS and str(g["id"]) in results]
    needs = out.get("needs")
    return {
        "by_tier": out,
        "not_tiered": not_tiered,
        "success": needs["all_met"] if needs else None,
        "success_basis": "every needs goal met" if needs else ("no goal is tiered as a need" if out else "not tiered"),
        "failed_tier": next((t for t in TIERS if t in out and not out[t]["on_track"]), None),
    }


# ── Trade-off matrix ──────────────────────────────────────────────────────────

def compute_tradeoff_matrix(
    *,
    goals: list[dict],
    total_portfolio: float,
    allocation: dict[str, float],
    annual_contribution_total: float = 0.0,
    human_capital_value: float = 0.0,
    ccy: str | None = None,
    cma: dict | None = None,
    success_target: float = _TARGET_SUCCESS,
) -> list[dict]:
    """
    For each goal compute three what-if levers and show cross-goal impact.

    Levers per goal:
      - delay_2y: add 2 years to this goal's horizon
      - reduce_20pct: cut target amount by 20 %
      - contribute_5k: add 5,000 a year to household contributions, in the firm's currency
    """
    base = run_tradeoff(
        goals=goals, total_portfolio=total_portfolio, allocation=allocation,
        annual_contribution_total=annual_contribution_total,
        human_capital_value=human_capital_value, sims=1200, cma=cma, success_target=success_target,
    )
    base_by_id = {g["id"]: g["success_probability"] for g in base["goals"]}

    matrix = []
    for i, g in enumerate(goals):
        levers = []

        for lever_key, lever_label, mod_fn in [
            # A target in today's money grows two more years of its own inflation when it is put off.
            ("delay_2y", "Delay by 2 years", lambda g: dict(g, years=g.get("years", 10) + 2,
                                                            target_amount=(g.get("target_amount") or 0) * (1 + (g.get("inflation") or 0)) ** 2)),
            ("reduce_20pct", "Reduce target 20%", lambda g: dict(g, target_amount=(g.get("target_amount") or 0) * 0.80)),
            ("contribute_5k", f"Add {markets.money(5000, ccy)} a year", None),
        ]:
            modified = [dict(gg) for gg in goals]
            if lever_key == "contribute_5k":
                result = run_tradeoff(
                    goals=modified, total_portfolio=total_portfolio, allocation=allocation,
                    annual_contribution_total=annual_contribution_total + 5000,
                    human_capital_value=human_capital_value, sims=1200, cma=cma, success_target=success_target,
                )
            else:
                modified[i] = mod_fn(g)
                result = run_tradeoff(
                    goals=modified, total_portfolio=total_portfolio, allocation=allocation,
                    annual_contribution_total=annual_contribution_total,
                    human_capital_value=human_capital_value, sims=1200, cma=cma, success_target=success_target,
                )
            res_by_id = {r["id"]: r["success_probability"] for r in result["goals"]}
            levers.append({
                "key": lever_key,
                "label": lever_label,
                "impact": [
                    {
                        "id": r["id"], "name": r["name"],
                        "success_probability": res_by_id.get(r["id"], base_by_id.get(r["id"], 0)),
                        "delta": round(res_by_id.get(r["id"], 0) - base_by_id.get(r["id"], 0), 3),
                    }
                    for r in result["goals"]
                ],
            })

        matrix.append({"goal_id": str(g.get("id")), "goal_name": g.get("name"), "levers": levers})

    return matrix


# ── What the engine works from ────────────────────────────────────────────────

ASSUMED_YEARS = 10           # a goal with neither a date nor a horizon on file
ASSUMED_RETIREMENT_AGE = 65  # career earnings stop here when no retirement age or date is on file


def age_of(dob: str | None, today: date) -> int | None:
    """Age on `today` from a date of birth as the brain carries it, or None with none on file."""
    if not dob:
        return None
    born = date.fromisoformat(str(dob)[:10])
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def horizon(goal: dict, today: date) -> tuple[int, str]:
    """Years to a goal and where they came from: its date, else the horizon recorded on it, else assumed."""
    a = goal.get("assumptions") or {}
    if goal.get("target_date"):
        days = (date.fromisoformat(str(goal["target_date"])[:10]) - today).days
        return max(1, round(days / 365.25)), "target_date"
    if a.get("years"):
        return max(1, int(a["years"])), "recorded"
    return ASSUMED_YEARS, "assumed"


def earnings(brain: dict, today: date, *, annual_income: float | None = None) -> dict:
    """Career earnings still to come, shown beside the goals: each living person's recorded income (where
    protection and tax read it), until the retirement age the retirement goal states or reaches on its
    date. An income is never worked out from wealth, so with none on file there is none. A what-if
    income replaces what is recorded, earned by the eldest person whose date of birth is on file."""
    ret = next((g for g in brain.get("goals", []) if g.get("kind") == "retirement"), None)
    stated = ((ret or {}).get("assumptions") or {}).get("retirement_age")
    living = [p for p in brain.get("persons", []) if not p.get("deceased_on")]
    if annual_income is not None:
        aged = sorted((p for p in living if p.get("date_of_birth")), key=lambda p: p["date_of_birth"])
        eldest = aged[0] if aged else {}
        streams, basis = [(eldest.get("full_name"), eldest, float(annual_income))], "what_if"
    else:
        streams = [(p.get("full_name"), p, float(v)) for p in living
                   if (v := ((p.get("profile") or {}).get("tax") or {}).get("annual_income")) is not None]
        basis = "recorded" if streams else "not_on_file"
    earners, assumed = [], set()
    for name, person, income in streams:
        age = age_of(person.get("date_of_birth"), today)
        if age is None:
            assumed.add("age")       # an income with no date of birth: its working years cannot be counted
            continue
        if stated:
            stops = int(stated)
        elif ret and (ret.get("target_date") or (ret.get("assumptions") or {}).get("years")):
            stops = age + horizon(ret, today)[0]
        else:
            stops = planning.default_of(brain, "retirement_age", ASSUMED_RETIREMENT_AGE)
            assumed.add("retirement_age")
        earners.append({"name": name, "age": age, "annual_income": income, "retirement_age": stops,
                        "value": human_capital_pv(age, stops, income)})
    return {"value": round(sum(e["value"] for e in earners), 2), "earners": earners, "basis": basis,
            "assumed": sorted(assumed)}


def grown_target(goal: dict, target: float, years: int, today: date, assumptions: dict | None, *,
                 years_delta: int = 0) -> dict:
    """A goal's target in the money of its date. Read as stated unless it is recorded in today's money
    (`target_basis: "today"`, with its `index`), or is an education goal recorded with a yearly cost, start
    and length, which is today's money by construction and grows year by year from its start."""
    a = goal.get("assumptions") or {}
    school = goal.get("kind") == "education" and a.get("annual_cost") and a.get("start_year") and a.get("years")
    if not school and a.get("target_basis") != "today":
        return {"target": target, "target_basis": "as_stated", "index": None, "inflation": None, "target_today": None, "assumed": []}
    rates = assumptions or planning.assumption_set(None)
    index = a.get("index") if a.get("index") in planning.INFLATION_INDEXES else ("education" if goal.get("kind") == "education" else "cpi")
    rate = float((rates.get("inflation") or {}).get(index, planning.INFLATION_INDEXES[index][1]))
    named = [f"{index}_inflation"] if f"{index}_inflation" in rates.get("inflation_assumed", [f"{index}_inflation"]) else []
    if school:
        cost, span = float(a["annual_cost"]), int(a["years"])
        wait = max(int(a["start_year"]) - today.year + years_delta, 0)
        scale = target / (cost * span) if cost * span else 1.0   # a what-if scale on the target carries through
        today_total, grown = target, sum(cost * scale * (1 + rate) ** (wait + k) for k in range(span))
    else:
        today_total, grown = target, target * (1 + rate) ** years
    return {"target": grown, "target_basis": "today", "index": index, "inflation": rate, "target_today": round(today_total, 2), "assumed": named}


def prepare(brain: dict, today: date, *, priority_overrides: dict | None = None, goal_overrides: dict | None = None,
            annual_income: float | None = None) -> dict:
    """The goals as the engine runs them, the earnings beside them and the contributions recorded on them."""
    goals = []
    policy = brain.get("allocation_policy") or {}
    for g in brain.get("goals", []):
        gid, a = str(g.get("id") or g["name"]), g.get("assumptions") or {}
        years, basis = horizon(g, today)
        priority = (priority_overrides or {}).get(gid, g.get("priority") or 99)
        target = float(g.get("target_amount") or 0.0)
        ov = (goal_overrides or {}).get(gid) or {}
        years = max(1, years + int(ov.get("years_delta", 0)))
        target = target * float(ov.get("target_scale", 1.0))
        grown = grown_target(g, target, years, today, brain.get("planning"), years_delta=int(ov.get("years_delta", 0)))
        schedule = sip_step_up.yearly(g["sips"], today) if g.get("sips") else None
        recorded = float(a.get("annual_contribution") or 0.0)
        goals.append({"id": gid, "name": g.get("name") or _kind_label(g.get("kind", "other")),
                      "kind": g.get("kind", "other"), "priority": priority, "target_amount": round(grown["target"], 2),
                      "tier": a.get("tier") if a.get("tier") in TIERS else None,
                      "years": years, "horizon": basis, "assumptions": a,
                      "target_basis": grown["target_basis"], "target_today": grown["target_today"], "index": grown["index"],
                      "inflation": grown["inflation"], "rates_assumed": grown["assumed"],
                      "share": float(a["funding_share"]) if a.get("funding_share") is not None else None,
                      "contribution": schedule[0] if schedule is not None else recorded, "schedule": schedule,
                      "contribution_basis": "sip_registration" if schedule is not None
                      else "recorded" if a.get("annual_contribution") is not None else "not_on_file"})
        recorded_portfolio = (policy.get("goals") or {}).get(gid)
        if recorded_portfolio:
            goals[-1].update(_on_policy(policy, recorded_portfolio, goals[-1]["share"], today))
    extra = sum(float(((goal_overrides or {}).get(g["id"]) or {}).get("extra_contribution", 0)) for g in goals)
    earned = earnings(brain, today, annual_income=annual_income)
    what_if = bool(priority_overrides or goal_overrides or annual_income is not None)
    rates = {k for g in goals for k in g["rates_assumed"]}
    return {"goals": goals, "contributions": extra, "earnings": earned, "what_if": what_if,
            "assumed": sorted(set(earned["assumed"]) | rates | ({"years"} if any(g["horizon"] == "assumed" for g in goals) else set()))}


def _annotate(results: list[dict], goals: list[dict]) -> list[dict]:
    by_id = {g["id"]: g for g in goals}
    return [{**r, "horizon": by_id[r["id"]]["horizon"],
             **{k: by_id[r["id"]][k] for k in ("target_basis", "target_today", "index", "inflation", "tier", "contribution", "contribution_basis")},
             "assumed": (["years"] if by_id[r["id"]]["horizon"] == "assumed" else []) + by_id[r["id"]]["rates_assumed"],
             **({"projected_on": by_id[r["id"]]["projected_on"]} if "projected_on" in by_id[r["id"]] else {}),
             "estimate": True} for r in results]


def for_client(plan: dict) -> dict:
    """The goals page as a client reads it: the same likelihoods, without what each is projected on, because the
    allocation policy behind it is staff's to read and reaches a client through their adviser (B-430)."""
    return {**plan, "goals": [{k: v for k, v in g.items() if k != "projected_on"} for g in plan["goals"]]}


def likelihoods(brain: dict, today: date, *, sims: int = 2500, **overrides) -> dict:
    """Each goal's likelihood from the brain alone. Every reader of a goal's likelihood comes here, so no
    two screens disagree about one goal."""
    inputs = prepare(brain, today, **overrides)
    total = brain["totals"]["total_value"] or 0.0
    allocation = {k: v for k, v in brain["totals"]["by_asset_class"].items() if v}
    base = run_tradeoff(goals=inputs["goals"], total_portfolio=total, allocation=allocation,
                        annual_contribution_total=inputs["contributions"],
                        human_capital_value=inputs["earnings"]["value"], sims=sims, cma=planning.cma_of(brain),
                        success_target=planning.target_of(brain, "goals"))
    source = planning.source_of(brain)
    floor, ceiling = planning.target_of(brain, "goals"), planning.ceiling_of(brain)
    goals = [{**g, "band": planning.band(g["success_probability"], floor, ceiling)}
             for g in _annotate(base["goals"], inputs["goals"])]
    return {**base, "goals": goals, "earnings": inputs["earnings"],
            "assumed": inputs["assumed"], "what_if": inputs["what_if"], "assumptions_source": source,
            "assumptions_version": planning.version_of(brain), "success_target": floor, "success_ceiling": ceiling,
            "assumptions": {**base["assumptions"], "source": source} if base["assumptions"] else {}}


# ── Household assembler ───────────────────────────────────────────────────────

async def for_household(
    session,
    household_id,
    *,
    firm_id,
    priority_overrides: dict[str, int] | None = None,   # goal_id -> new rank
    goal_overrides: dict[str, dict] | None = None,       # goal_id -> {years_delta, target_scale, extra_contribution}
    annual_income: float | None = None,                  # a what-if career income, saved nowhere
) -> dict | None:
    """The goals page: every goal's likelihood (`likelihoods`) and what each lever would do to the others."""
    from app.aurea_core import firm_time
    from app.aurea_core.graph import household_brain
    from app.models.tenant import Firm

    brain = await household_brain(session, household_id, firm_id=firm_id)
    if not brain:
        return None
    today = firm_time.today(await session.get(Firm, firm_id))
    total = brain["totals"]["total_value"] or 0.0
    allocation = {k: v for k, v in brain["totals"]["by_asset_class"].items() if v}
    inputs = prepare(brain, today, priority_overrides=priority_overrides, goal_overrides=goal_overrides,
                     annual_income=annual_income)
    earned = inputs["earnings"]
    lead = earned["earners"][0] if earned["earners"] else None
    shared = {
        "household": {"id": str(household_id), "name": brain["household"]["name"]},
        "currency": brain.get("currency"), "invested": round(total, 2), "earnings": earned, "assumed": inputs["assumed"], "what_if": inputs["what_if"],
        "assumptions_source": planning.source_of(brain),
        "assumptions_version": planning.version_of(brain), "success_target": planning.target_of(brain, "goals"),
        # The figures the page lays out; None where nothing is on file, never a stand-in.
        "current_age": lead["age"] if lead else None,
        "retirement_age": lead["retirement_age"] if lead else None,
        "annual_income": round(sum(e["annual_income"] for e in earned["earners"]), 2) if lead else None,
    }
    if not inputs["goals"]:
        return {**shared, "goals": [], "shared_capital": round(total, 2), "human_capital": earned["value"],
                "total_effective_capital": round(total + earned["value"], 2), "tradeoff_matrix": [], "assumptions": {},
                "tiers": {"by_tier": {}, "not_tiered": [], "success": None, "success_basis": "not tiered", "failed_tier": None}}

    cma = planning.cma_of(brain)
    base = run_tradeoff(goals=inputs["goals"], total_portfolio=total, allocation=allocation,
                        annual_contribution_total=inputs["contributions"], human_capital_value=earned["value"], cma=cma,
                        success_target=shared["success_target"])
    matrix = compute_tradeoff_matrix(goals=inputs["goals"], total_portfolio=total, allocation=allocation,
                                     annual_contribution_total=inputs["contributions"],
                                     human_capital_value=earned["value"], ccy=brain.get("currency"), cma=cma,
                                     success_target=shared["success_target"])
    return {
        **shared,
        "goals": [{**g, "band": planning.band(g["success_probability"], shared["success_target"], planning.ceiling_of(brain))}
                  for g in _annotate(base["goals"], inputs["goals"])],
        "success_ceiling": planning.ceiling_of(brain),
        "shared_capital": base["shared_capital"],
        "human_capital": base["human_capital"],
        "total_effective_capital": base["total_effective_capital"],
        "tradeoff_matrix": matrix,
        "tiers": base["tiers"],
        "assumptions": {**base["assumptions"], "source": shared["assumptions_source"]},
    }


def _kind_label(kind: str) -> str:
    return {
        "retirement": "Retirement income",
        "education": "Education fund",
        "property": "Property purchase",
        "legacy": "Legacy / bequest",
    }.get(kind, kind.replace("_", " ").title())
