"""A household's allocation policy against its total financial assets: a portfolio per goal plus a liquidity base
(B-430, India L200-3 sections 3 and 10).

A policy is what the client accepted, recorded by their adviser from a named document: the household's targets by class,
the band either side of them where the document states one, a portfolio for each goal it covers (with a glide schedule
where the document states one), the liquidity base, and which accounts and holdings each portfolio is read against. Added
and never edited; a change is a new version. No target, share, band or glide step is worked out or supplied.

**It changes nothing.** Recording one moves no money and changes no mandate, IPS, model, order or likelihood.
Assigning is not transferring: every holding stays its owner's, and money moved between spouses is a gift, which nothing
here does. A goal's likelihood is `goal_tradeoff.likelihoods`, worked from what is held now, and a policy does not enter
it. For a goal with a portfolio and a share of the wealth recorded, this module works a second figure, "on policy
targets" (`on_targets`): the same engine and paths with that goal's money on the portfolio's targets from today, along any
glide schedule stated. It is for staff, is shown beside the likelihood with what it assumes, is read by nothing else and
is never called the goal's likelihood. A goal with no share has none, and says so.

**No account over its ceiling or outside its IPS.** Each assigned account takes the blend of its portfolios' targets, and
the blend is refused where its equity (international equity included) is over the account's capacity ceiling, or where it
is outside the terms of its mandate's IPS in force: the class bands, the cash floor, and a sleeve limit it is certainly
outside. A managed account is assigned in full, because both are read on the whole of it. A holding held elsewhere, or a
recorded asset, has no IPS: it answers to its owner's lowest ceiling on file (a joint one to the household's lowest).
Every glide step is read the same way, against what is on file today. No capacity or IPS on file reads "not on file" and
is not a pass. A mandate or a capacity changed afterwards is not refused here: the read says the account is now outside.

**Money due within three years holds no equity** (the glide path rule of B-393): from three years before a dated
spending goal falls due its portfolio holds none, so a policy with equity then is refused. Retirement and legacy are not
spent at a date and are not read that way. The liquidity base holds no equity at all.

Read API for other modules (firm_id is keyword-only):
    standing(session, household_id, firm_id=...)             the policy in force as plain dicts, or None
    on_targets(brain, today, portfolios)                     pure: the second figure for each goal that has one (staff only)
    targets_on(portfolio, day)                               pure: the targets of one portfolio in force on a day
    mix_for(policy, key, day)                                pure: the blend an assigned account or holding takes, or None
    assigned_positions(session, household_id, firm_id=...)   every financial position (asset_mix.Position) with the
                                                             portfolios it is assigned to and their shares
    for_household(session, household_id, firm_id=...)        actual against policy: what the card and the page show
A key is "account:<account id>", "line:<holding key>" (consolidation.holding_key) or "item:<balance item id>".
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import asset_mix, firm_time, ips, ips_sleeves, planning_measures
from app.aurea_core.graph import household_brain
from app.aurea_core.risk_profile import CAPACITY_EQUITY_MAX, on_file
from app.models.enums import UserRole
from app.models.graph import Account, Household, Mandate
from app.models.held_away import HeldAwayHolding
from app.models.household_policy import GoalPortfolio, HouseholdPolicy
from app.models.tenant import Firm
from app.provenance import ledger

CLASSES = {"equity": "Equity", "international_equity": "International equity", "debt": "Debt", "gold": "Gold",
           "reit_invit": "REIT and InvIT", "cash": "Cash", "alternatives": "Alternatives"}
EQUITY = ("equity", "international_equity")
# The class of the assumption set a policy class is read on, and where that is another class's figure, said.
PROJECTED = {"equity": "equity", "international_equity": "equity", "debt": "fixed_income", "gold": "commodity",
             "reit_invit": "property", "cash": "cash", "alternatives": "alternatives"}
STAND_INS = {"international_equity": "International equity on the equity figure", "gold": "Gold on the commodity figure",
             "reit_invit": "REIT and InvIT on the property figure"}
# The IPS asset class a policy class counts as.
IPS_CLASS = PROJECTED
RECORDERS = (UserRole.ADVISER,)
READERS = asset_mix.READERS
REFUSED_ROLE = "The client's adviser records a household's allocation policy, from the document the client accepted."
NEAR_YEARS = 3                     # money a dated goal spends within this many years holds no equity (B-393)
NOT_A_SPEND = ("retire", "legacy")
TOL = 1e-6
SUM_TOL = 0.001
CHANGES = "Moves no money and changes no mandate, IPS, order or likelihood"
NOT_MODELLED = ["Position limits and restricted lists are not read against a target mix",
                "The tax and loads of moving to the policy are not worked out",
                "Funds are not looked through to what they hold"]


class PolicyError(ValueError):
    """This cannot be recorded, with the reason."""


# -- Small readings (pure) ------------------------------------------------------------------------------------------

def _pct(value: float) -> str:
    return f"{round(value * 100, 1):g}%"


def _said_day(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def add_years(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:                      # 29 February
        return day.replace(year=day.year + years, day=28)


def equity_of(targets: dict) -> float:
    """Equity as a ceiling and an IPS read it: international equity counted."""
    return sum(float(targets.get(c, 0.0)) for c in EQUITY)


def said_targets(targets: dict) -> str:
    return ", ".join(f"{CLASSES[c]} {_pct(targets[c])}" for c in CLASSES if targets.get(c))


def targets_on(portfolio: dict, day: date) -> dict:
    """The targets in force on a day: the latest glide step reached, else the portfolio's own."""
    now = portfolio["targets"]
    for step in portfolio.get("glide") or []:
        if date.fromisoformat(step["from"]) <= day:
            now = step["targets"]
    return dict(now)


def _blend(parts: list[tuple[dict, float]], day: date) -> dict:
    """The mix of several (portfolio, share) pairs, over the share assigned."""
    total = sum(share for _, share in parts)
    mix: dict = {}
    for portfolio, share in parts:
        for cls, weight in targets_on(portfolio, day).items():
            mix[cls] = mix.get(cls, 0.0) + weight * share / total
    return {c: round(w, 6) for c, w in mix.items()}


def mix_for(policy: dict, key: str, day: date) -> dict | None:
    """The blend the account or holding with this key takes on a day, or None where no portfolio holds it."""
    parts = [(p, a["share"]) for p in policy["portfolios"] for a in p["assigned"] if a["key"] == key]
    return _blend(parts, day) if parts else None


def projection(recorded: dict, today: date) -> dict:
    """What the second figure reads a portfolio as: the assumption classes in force at the start of each year from today,
    as (first year they apply, weights), and which classes stand on another's figure."""
    steps: list[tuple[int, dict]] = []
    for year in range(1, 51):
        mix: dict = {}
        for cls, weight in targets_on(recorded, add_years(today, year - 1)).items():
            mix[PROJECTED[cls]] = mix.get(PROJECTED[cls], 0.0) + weight
        if not steps or steps[-1][1] != mix:
            steps.append((year, mix))
    named = {c for t in [recorded["targets"], *(s["targets"] for s in recorded.get("glide") or [])] for c in t}
    return {"steps": steps, "stand_ins": [STAND_INS[c] for c in STAND_INS if c in named]}


def on_targets(brain: dict, today: date, portfolios: list[dict], *, sims: int = 2500) -> dict:
    """{goal id: {"success_probability", "targets", "assumes"}} for each goal with a portfolio and a share of the wealth
    recorded: the goal engine on the same paths, with that goal's money on its portfolio's targets from today. A second
    figure for staff, never the goal's likelihood, and nothing else reads it."""
    from app.aurea_core import goal_tradeoff, planning

    inputs = goal_tradeoff.prepare(brain, today)
    by_goal = {p["goal_id"]: p for p in portfolios if p["kind"] == "goal" and p["goal_id"]}
    chosen = {g["id"]: (g, by_goal[g["id"]], projection(by_goal[g["id"]], today)) for g in inputs["goals"]
              if g["id"] in by_goal and g["share"] is not None}
    if not chosen:
        return {}
    run = goal_tradeoff.run_tradeoff(
        goals=inputs["goals"], total_portfolio=brain["totals"]["total_value"] or 0.0,
        allocation={k: v for k, v in brain["totals"]["by_asset_class"].items() if v}, annual_contribution_total=inputs["contributions"],
        human_capital_value=inputs["earnings"]["value"], sims=sims, cma=planning.cma_of(brain),
        success_target=planning.target_of(brain, "goals"), mixes={gid: made["steps"] for gid, (_, _, made) in chosen.items()})
    figures = {r["id"]: r["success_probability"] for r in run["goals"]}
    out = {}
    for gid, (goal, portfolio, made) in chosen.items():
        glide = [s for s in portfolio["glide"] if s["from"] > today.isoformat()]
        assumes = ["The goal's money on these targets from today, whatever is held now",
                   f"{_pct(goal['share'])} of the managed book, the share recorded for it",
                   *([f"{len(glide)} later glide step(s) followed"] if glide else []),
                   "Same paths, contributions and assumption set as the likelihood", *made["stand_ins"],
                   "Tax and costs of moving there not counted",
                   *(["Recorded shares add to more than the whole and are scaled"] if run["shares_scaled"] else [])]
        out[gid] = {"success_probability": figures[gid], "targets": targets_on(portfolio, today), "assumes": assumes}
    return out


def no_equity_from(goal: dict, today: date) -> tuple[date, date] | None:
    """(when a spending goal falls due, the day from which its money holds no equity), or None for a goal that is not
    spent at a date, or has none on file."""
    if any(word in str(goal.get("kind", "")).lower() for word in NOT_A_SPEND):
        return None
    years = (goal.get("assumptions") or {}).get("years")
    if goal.get("target_date"):
        due = date.fromisoformat(str(goal["target_date"])[:10])
    elif years:
        due = add_years(today, max(1, int(years)))
    else:
        return None
    return due, add_years(due, -NEAR_YEARS)


def _near(portfolio: dict, goal: dict, today: date) -> str | None:
    """Why a goal's portfolio holds equity when its money is due within three years, or None."""
    found = no_equity_from(goal, today)
    if found is None:
        return None
    due, start = found
    start = max(start, today)
    glide = portfolio.get("glide") or []
    ends = [date.fromisoformat(s["from"]) for s in glide] + [None]
    for end, targets in zip(ends, [portfolio["targets"], *(s["targets"] for s in glide)]):
        if equity_of(targets) > TOL and (end is None or end > start):
            return (f"{goal['name']} falls due on {_said_day(due)}. Money due within {NEAR_YEARS} years holds no equity, so from "
                    f"{_said_day(start)} its portfolio holds none: record targets with no equity, or a glide step on or before "
                    "that day that has none.")
    return None


# -- What a person gave ---------------------------------------------------------------------------------------------

_ALIASES = {"fixed_income": "debt", "domestic_equity": "equity", "international": "international_equity",
            "intl_equity": "international_equity", "global_equity": "international_equity",
            "equity_international": "international_equity", "reit": "reit_invit", "invit": "reit_invit",
            "reit_and_invit": "reit_invit"}
_LINE = re.compile(r"^\s*([A-Za-z_ \-]+?)[\s:=]+(\d+(?:\.\d+)?)\s*%?\s*$")


def _percent(value, label: str) -> float:
    try:
        n = float(str(value).replace("%", "").strip())
    except (TypeError, ValueError):
        raise PolicyError(f"{label} is a percentage.") from None
    if not 0 <= n <= 100:
        raise PolicyError(f"{label} is between 0% and 100%.")
    return n


def parse_targets(value, label: str) -> dict:
    """{class: share} from lines like "equity 60" (percent), or {class: percent}. They add to 100%."""
    if isinstance(value, dict):
        pairs = list(value.items())
    else:
        lines = re.split(r"[;,\n]", value) if isinstance(value, str) else list(value or [])
        pairs = []
        for line in lines:
            if isinstance(line, dict):
                pairs.extend(line.items())
            elif str(line).strip():
                found = _LINE.match(str(line))
                if not found:
                    raise PolicyError(f"{label}: give each target as a class and its percentage, like 'equity 60', not '{line}'.")
                pairs.append((found.group(1), found.group(2)))
    out: dict = {}
    for name, number in pairs:
        key = re.sub(r"[\s\-]+", "_", str(name).strip().lower())
        key = _ALIASES.get(key, key)
        if key not in CLASSES:
            raise PolicyError(f"{label}: unknown class '{name}'. The classes are {', '.join(CLASSES)}.")
        if key in out:
            raise PolicyError(f"{label}: give each class once.")
        out[key] = _percent(number, f"{label}: {CLASSES[key].lower()}")
    if not out:
        raise PolicyError(f"{label}: give the targets, as the document states them.")
    if abs(sum(out.values()) - 100) > SUM_TOL * 100:
        raise PolicyError(f"{label}: the targets add up to {sum(out.values()):g}%, and they must add up to 100%.")
    return {c: round(out[c] / 100, 6) for c in CLASSES if out.get(c)}


def _day(value, label: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise PolicyError(f"Give {label} as YYYY-MM-DD.") from None


def _glide(value, accepted_on: date, label: str) -> list[dict]:
    if value in (None, "", []):
        return []
    if not isinstance(value, list) or not all(isinstance(s, dict) for s in value):
        raise PolicyError(f"{label}: a glide schedule is a list of steps, each {{from, targets}} as the document states them.")
    out = []
    for step in value:
        starts = _day(step.get("from"), f"{label}: each glide step's date")
        if starts < accepted_on:
            raise PolicyError(f"{label}: a glide step cannot start before the policy was accepted.")
        out.append({"from": starts.isoformat(), "targets": parse_targets(step.get("targets"), f"{label}, from {starts.isoformat()}")})
    out.sort(key=lambda s: s["from"])
    if len({s["from"] for s in out}) != len(out):
        raise PolicyError(f"{label}: give one glide step a day.")
    return out


_KEY = re.compile(r"^\s*(account|line|item)\s*:\s*([0-9A-Za-z\-]+)(?:\s+(?:share\s+)?(\d+(?:\.\d+)?)\s*%?)?\s*$", re.IGNORECASE)


def _assigned(value, label: str) -> list[tuple[str, float | None]]:
    """(key, share or None) for each account or holding named: "account:<id>", or "line:<key> 60" for 60% of it."""
    lines = re.split(r"[;,\n]", value) if isinstance(value, str) else list(value or [])
    out: list = []
    for line in lines:
        share = None
        if isinstance(line, dict):
            line, share = str(line.get("key") or ""), line.get("share")
        if not str(line).strip():
            continue
        found = _KEY.match(str(line))
        if not found:
            raise PolicyError(f"{label}: name each account or holding by its key from read_household_policy, like 'account:<id>' or "
                              f"'line:<key> 60' for 60% of it, not '{line}'.")
        key = f"{found.group(1).lower()}:{found.group(2).lower()}"
        share = found.group(3) if share in (None, "") else share
        if share is not None:
            share = round(_percent(share, f"{label}: a share") / 100, 6)
            if share <= 0:
                raise PolicyError(f"{label}: a share is above 0%.")
        if any(k == key for k, _ in out):
            raise PolicyError(f"{label}: {key} is named twice in one portfolio.")
        out.append((key, share))
    return out


# -- The household as the policy reads it ---------------------------------------------------------------------------

@dataclass
class Holder:
    """One thing a portfolio may be read against: a managed account, a holding held elsewhere or a recorded asset."""
    key: str
    kind: str                       # account | line | item
    label: str
    owner: str
    owner_id: uuid.UUID | None
    mandate_id: uuid.UUID | None = None
    positions: list = field(default_factory=list)

    @property
    def value(self) -> float:
        return sum(p.value for p in self.positions)


@dataclass
class _Home:
    firm: Firm
    household: Household
    brain: dict
    today: date
    positions: list
    holders: dict
    mandates: dict                  # {mandate id: Mandate}
    ips: dict                       # {mandate id: (version, terms)}
    names: dict                     # {person or entity id: name}


def key_of(p: asset_mix.Position) -> str | None:
    """The key a financial position is assigned by, or None: a non-financial asset, or a profile figure with no record."""
    if not p.financial:
        return None
    if p.account_id:
        return f"account:{p.account_id}"
    if p.source == "held_away" and p.holding_key:
        return f"line:{p.holding_key}"
    if p.source == "balance_item":
        return "item:" + p.key.split(":", 1)[1]
    return None


async def _load(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> _Home | None:
    brain = await household_brain(session, household_id, firm_id=firm_id)
    if brain is None:
        return None
    household_id = uuid.UUID(brain["household"]["id"])
    firm = await session.get(Firm, firm_id)
    household = await session.get(Household, household_id)
    held = await asset_mix.positions(session, household_id, firm_id=firm_id) or []
    names = {uuid.UUID(p["id"]): p["full_name"] for p in brain["persons"]}
    names |= {uuid.UUID(e["id"]): e["name"] for e in brain["entities"]}
    mandates = {}
    for m in brain["mandates"]:
        mandates[uuid.UUID(m["id"])] = await session.get(Mandate, uuid.UUID(m["id"]))
    terms = {}
    for mandate_id in mandates:
        policy = await ips.in_force(session, mandate_id)
        if policy is not None:
            terms[mandate_id] = (policy.version, ips.terms_view(policy))
    holders: dict = {}
    # Every managed account may be assigned, one with nothing in it too.
    for view in sorted(brain["accounts"], key=lambda a: (a["name"], a["id"])):
        account = await session.get(Account, uuid.UUID(view["id"]))
        mandate = mandates.get(account.mandate_id)
        owner_id = (mandate.person_id or mandate.entity_id) if mandate is not None else None
        joint = str(account.registration_type or "").startswith("joint")
        holders[f"account:{account.id}"] = Holder(
            key=f"account:{account.id}", kind="account", label=f"{account.name} · {account.custodian}",
            owner="Joint" if joint else names.get(owner_id, "Not recorded"), owner_id=None if joint else owner_id,
            mandate_id=account.mandate_id)
    # A folio or account number tells two holdings of one fund apart.
    folios = dict((await session.execute(select(HeldAwayHolding.id, HeldAwayHolding.account_label).where(
        HeldAwayHolding.firm_id == firm_id, HeldAwayHolding.household_id == household_id))).all())
    for p in held:
        key = key_of(p)
        if key is None:
            continue
        holder = holders.get(key)
        if holder is None:
            kind = key.split(":", 1)[0]
            label = " · ".join(x for x in (p.name, p.institution, folios.get(p.line_id)) if x)
            holder = holders[key] = Holder(key=key, kind=kind, label=label, owner=p.owner or "Joint", owner_id=p.owner_id)
        holder.positions.append(p)
    return _Home(firm, household, brain, firm_time.today(firm), held, holders, mandates, terms, names)


def _lowest(mandates: list) -> tuple[float | None, str | None]:
    """The lowest equity ceiling on file among some mandates, with its capacity."""
    known = [(CAPACITY_EQUITY_MAX[c], c) for m in mandates if (c := on_file(m.suitability)[1]) in CAPACITY_EQUITY_MAX]
    return min(known) if known else (None, None)


def _mandates_of(home: _Home, owner_id) -> list:
    """An owner's own active mandates; for a joint holding, every person's in the household."""
    people = {uuid.UUID(p["id"]) for p in home.brain["persons"]}
    return [m for m in home.mandates.values() if m.is_active
            and (m.person_id in people if owner_id is None else owner_id in (m.person_id, m.entity_id))]


def _against_ips(terms: dict, mix: dict) -> tuple[list[str], list[str]]:
    """(the terms of an IPS a target mix is outside, the sleeve and credit terms a mix by class cannot be read against).
    A sleeve is outside only where the mix is certainly outside it."""
    weights: dict = {}
    for cls, weight in mix.items():
        weights[IPS_CLASS[cls]] = weights.get(IPS_CLASS[cls], 0.0) + weight
    found = ips.findings_of({**terms, "sleeve_limits": {}, "credit_floor": None}, weights=weights, positions=[], profile=terms["profile"])
    unread: list[str] = []
    if ips_sleeves.limited(terms):
        reading = {"international_equity": ("equity", "international"), "debt": ("debt", None)}
        positions = [{"symbol": CLASSES[c], "weight": w, "reading": {"parts": [(*reading.get(c, (c, None)), 1.0)], "credit": {}}}
                     for c, w in mix.items() if w]
        found += ips_sleeves.findings(terms, positions)
        unread = [r["label"] for r in ips_sleeves.assess(terms, positions) if r["status"] == "not_assessed"]
    said = []
    for f in found:
        if f["excess"] <= TOL:                      # exactly at an edge is inside
            continue
        if f["kind"] == "allocation":
            said.append(f"{f['asset_class'].replace('_', ' ')} {_pct(f['weight'])} against a band of {_pct(f['low'])} to {_pct(f['high'])}")
        elif f["kind"] == "cash":
            said.append(f"cash {_pct(f['weight'])} under the {_pct(f['limit'])} floor")
        else:
            said.append(ips_sleeves.words(f))
    return said, unread


def _check(home: _Home, holder: Holder, parts: list, day: date) -> dict:
    """One account or holding on one day: the mix its portfolios give it, against its ceiling and its IPS."""
    mix = _blend(parts, day)
    equity = round(equity_of(mix), 6)
    mandate = home.mandates.get(holder.mandate_id) if holder.mandate_id else None
    if holder.kind == "account":
        capacity = on_file(mandate.suitability)[1] if mandate is not None else None
        ceiling = CAPACITY_EQUITY_MAX.get(capacity)
    else:
        ceiling, capacity = _lowest(_mandates_of(home, holder.owner_id))
    version, terms = home.ips.get(holder.mandate_id, (None, None)) if holder.kind == "account" else (None, None)
    over = ceiling is not None and equity > ceiling + TOL
    breaches, unread = _against_ips(terms, mix) if terms else ([], [])
    status = "outside" if over or breaches else "not_checked" if ceiling is None and terms is None else "within"
    return {"key": holder.key, "kind": holder.kind, "label": holder.label, "owner": holder.owner,
            "mandate": mandate.name if mandate is not None else None, "mix": mix, "equity": equity, "capacity": capacity,
            "ceiling": ceiling, "over_ceiling": over, "ips_version": version, "ips_breaches": breaches,
            "not_read": unread, "status": status}


def _by_key(portfolios: list[dict]) -> dict:
    out: dict = {}
    for p in portfolios:
        for a in p["assigned"]:
            out.setdefault(a["key"], []).append((p, a["share"]))
    return out


def _days(portfolios: list[dict], today: date) -> list[date]:
    return sorted({today} | {d for p in portfolios for s in p.get("glide") or [] if (d := date.fromisoformat(s["from"])) > today})


def _refuse_outside(home: _Home, portfolios: list[dict]) -> list[dict]:
    """Every assigned account on every day the schedule changes; refused at the first that is over or outside. Returns
    today's checks."""
    assigned = _by_key(portfolios)
    now = []
    for day in _days(portfolios, home.today):
        for key, parts in assigned.items():
            c = _check(home, home.holders[key], parts, day)
            when = "" if day == home.today else f" from {_said_day(day)}"
            if c["over_ceiling"]:
                raise PolicyError(f"{c['label']} ({c['owner']}) would hold {_pct(c['equity'])} equity{when}, over the {_pct(c['ceiling'])} "
                                  f"ceiling for {c['capacity']} capacity. A policy puts no account over its capacity ceiling.")
            if c["ips_breaches"]:
                raise PolicyError(f"{c['label']} would be outside IPS version {c['ips_version']} of {c['mandate']}{when}: "
                                  f"{'; '.join(c['ips_breaches'])}. A policy puts no account outside its IPS: assign it portfolios "
                                  "whose blend is within the terms, or record the new IPS the client accepts first.")
            if day == home.today:
                now.append(c)
    return now


# -- Records --------------------------------------------------------------------------------------------------------

async def _versions(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID) -> list[HouseholdPolicy]:
    """Every version, the one in force first."""
    return list((await session.execute(select(HouseholdPolicy).where(
        HouseholdPolicy.firm_id == firm_id, HouseholdPolicy.household_id == household_id)
        .order_by(HouseholdPolicy.version.desc()))).scalars().all())


async def _view_of(session: AsyncSession, row: HouseholdPolicy) -> dict:
    rows = (await session.execute(select(GoalPortfolio).where(GoalPortfolio.policy_id == row.id)
                                  .order_by(GoalPortfolio.position))).scalars().all()
    return {"id": str(row.id), "version": row.version, "accepted_on": row.accepted_on.isoformat(), "document": row.document,
            "reason": row.reason, "recorded_by": row.recorded_by, "recorded_by_role": row.recorded_by_role,
            "targets": dict(row.targets or {}), "equity_counted": round(equity_of(row.targets or {}), 6),
            "drift_band": float(row.drift_band) if row.drift_band is not None else None, "preferred": list(row.preferred or []),
            "portfolios": [{"id": str(p.id), "kind": p.kind, "goal_id": str(p.goal_id) if p.goal_id else None, "name": p.name,
                            "targets": dict(p.targets or {}), "glide": list(p.glide or []), "assigned": list(p.assigned or []),
                            "amount": float(p.amount) if p.amount is not None else None} for p in rows]}


async def standing(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    """The policy in force, or None where none is on file (or the household is not this firm's)."""
    rows = await _versions(session, firm_id, household_id)
    return await _view_of(session, rows[0]) if rows else None


async def assigned_positions(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> list[dict] | None:
    """[{"position": asset_mix.Position, "key", "portfolios": [(portfolio, share)]}] for every financial position, with no
    portfolios where it is unassigned. None if the household is not this firm's."""
    home = await _load(session, firm_id, household_id)
    if home is None:
        return None
    policy = await standing(session, home.household.id, firm_id=firm_id)
    assigned = _by_key(policy["portfolios"]) if policy else {}
    return [{"position": p, "key": key_of(p), "portfolios": assigned.get(key_of(p), [])} for p in home.positions if p.financial]


# -- Recording ------------------------------------------------------------------------------------------------------

def _portfolios(home: _Home, given, accepted_on: date) -> list[dict]:
    if not isinstance(given, list) or not given or not all(isinstance(g, dict) for g in given):
        raise PolicyError("Give the portfolios: one for each goal the policy covers, as {goal, targets, assigned, glide}, and the "
                          "liquidity base as {liquidity_base: true, targets, assigned, amount}.")
    goals = {str(g["id"]): g for g in home.brain["goals"]}
    out: list[dict] = []
    for entry in given:
        liquidity = str(entry.get("liquidity_base") or "").lower() in ("true", "yes", "1") or entry.get("kind") == "liquidity"
        goal = None
        if liquidity:
            if any(p["kind"] == "liquidity" for p in out):
                raise PolicyError("A policy has one liquidity base.")
            name = "Liquidity base"
        else:
            said = " ".join(str(entry.get("goal") or "").split())
            if not said:
                raise PolicyError("Each portfolio names its goal, or is the liquidity base.")
            hits = [g for gid, g in goals.items() if gid == said.lower() or g["name"].lower() == said.lower()]
            if len(hits) != 1:
                raise PolicyError(f"'{said}' is {'more than one goal' if hits else 'not a goal'} of {home.household.name}. Goals on file: "
                                  f"{', '.join(g['name'] for g in goals.values()) or 'none'}.")
            goal = hits[0]
            if any(p["goal_id"] == str(goal["id"]) for p in out):
                raise PolicyError(f"{goal['name']} has two portfolios. Give each goal one.")
            name = goal["name"]
        targets = parse_targets(entry.get("targets"), name)
        glide = _glide(entry.get("glide"), accepted_on, name)
        amount = entry.get("amount")
        if amount not in (None, ""):
            if not liquidity:
                raise PolicyError(f"{name}: an amount is stated for the liquidity base only. A goal's target is on the goal.")
            try:
                amount = round(float(str(amount).replace(",", "")), 2)
            except ValueError:
                raise PolicyError("The liquidity base's amount is a number, as the document states it.") from None
            if not 0 < amount < 1e15:
                raise PolicyError("The liquidity base's amount is more than nothing.")
        else:
            amount = None
        portfolio = {"kind": "liquidity" if liquidity else "goal", "goal_id": str(goal["id"]) if goal else None, "name": name,
                     "targets": targets, "glide": glide, "amount": amount,
                     "named": _assigned(entry.get("assigned", entry.get("accounts")), name)}
        if liquidity and any(equity_of(t) > TOL for t in [targets, *(s["targets"] for s in glide)]):
            raise PolicyError("The liquidity base is money that may be needed at any time, so it holds no equity.")
        if goal is not None:
            refused = _near(portfolio, goal, home.today)
            if refused:
                raise PolicyError(refused)
        out.append(portfolio)
    if not any(p["kind"] == "goal" for p in out):
        raise PolicyError("Give a portfolio for at least one goal.")

    # Shares: an account or holding in two portfolios states how much each takes.
    named: dict = {}
    for p in out:
        for key, share in p["named"]:
            named.setdefault(key, []).append((p["name"], share))
    unknown = [key for key in named if key not in home.holders]
    if unknown:
        raise PolicyError(f"{unknown[0]} is not a financial account or holding of {home.household.name}. Use a key from "
                          "read_household_policy: property, a business, physical gold and profile figures are not assigned.")
    for key, uses in named.items():
        holder = home.holders[key]
        if len(uses) > 1 and any(share is None for _, share in uses):
            raise PolicyError(f"{holder.label} is in two portfolios ({', '.join(n for n, _ in uses)}). State the share of it each takes.")
        total = sum(1.0 if share is None else share for _, share in uses)
        if total > 1 + SUM_TOL:
            raise PolicyError(f"The shares of {holder.label} add up to {_pct(total)}, more than the whole of it.")
        if holder.kind == "account" and total < 1 - SUM_TOL:
            raise PolicyError(f"{holder.label} is a managed account and is assigned in full, because its ceiling and IPS are read on "
                              f"the whole of it: the shares add up to {_pct(total)}.")
    for p in out:
        p["assigned"] = [{"key": key, "share": 1.0 if share is None else share, "label": home.holders[key].label}
                         for key, share in p.pop("named")]
    return out


def _preferred(home: _Home, given) -> list[dict]:
    lines = re.split(r"[;\n]", given) if isinstance(given, str) else list(given or [])
    people = home.brain["persons"]
    out: list[dict] = []
    for line in lines:
        if isinstance(line, dict):
            said, number = line.get("person"), line.get("equity")
        elif str(line).strip():
            found = re.match(r"^(.*?)[\s:=]+(\d+(?:\.\d+)?)\s*%?\s*$", str(line))
            if not found:
                raise PolicyError(f"Give a preference as a person and the equity they stated, like 'Asha Rao 75', not '{line}'.")
            said, number = found.group(1), found.group(2)
        else:
            continue
        said = " ".join(str(said or "").split())
        hits = [p for p in people if p["id"] == said.lower() or p["full_name"].lower() == said.lower()]
        if len(hits) != 1:
            raise PolicyError(f"'{said}' is not a person of this household. People on file: {', '.join(p['full_name'] for p in people)}.")
        if any(x["person_id"] == hits[0]["id"] for x in out):
            raise PolicyError(f"Give {hits[0]['full_name']}'s preference once.")
        out.append({"person_id": hits[0]["id"], "person": hits[0]["full_name"],
                    "equity": round(_percent(number, "The equity preferred") / 100, 6)})
    return out


def _terms(targets: dict, band, preferred: list, portfolios: list) -> tuple:
    """A version's terms in a form two versions compare by."""
    rows = sorted((p["kind"], p["goal_id"] or "", repr(sorted(p["targets"].items())), repr([(s["from"], sorted(s["targets"].items())) for s in p["glide"]]),
                   repr(sorted((a["key"], round(a["share"], 6)) for a in p["assigned"])), p["amount"] or 0) for p in portfolios)
    return (sorted(targets.items()), round(band, 5) if band is not None else None,
            sorted((x["person_id"], x["equity"]) for x in preferred), rows)


async def prepare(session: AsyncSession, firm: Firm, role, *, household_id=None, accepted_on=None, document=None, targets=None,
                  portfolios=None, drift_band=None, preferred_equity=None, reason=None) -> dict:
    """Everything recording would refuse, refused without writing, and what the Confirm card says of the version."""
    if role not in RECORDERS:
        raise PolicyError(REFUSED_ROLE)
    try:
        hid = household_id if isinstance(household_id, uuid.UUID) else uuid.UUID(str(household_id))
    except ValueError:
        raise PolicyError("Give the household_id from search_households.") from None
    home = await _load(session, firm.id, hid)
    if home is None:
        raise PolicyError("Household not found.")
    if home.household.left_on is not None:
        raise PolicyError(f"{home.household.name} has left the firm.")
    if accepted_on in (None, ""):
        raise PolicyError("Give the date the client accepted this policy.")
    accepted = _day(accepted_on, "the date it was accepted")
    if accepted > home.today:
        raise PolicyError("A policy cannot be recorded before it has been accepted.")
    named = " ".join(str(document or "").split())
    if not 5 <= len(named) <= 300:
        raise PolicyError("Name the document the client accepted (up to 300 characters).")
    was = await standing(session, hid, firm_id=firm.id)
    why = " ".join(str(reason or "").split()) or None
    if was and accepted < date.fromisoformat(was["accepted_on"]):
        raise PolicyError(f"Version {was['version']} was accepted on {was['accepted_on']}, so a later version cannot predate it.")
    if was and (why is None or len(why) < 3):
        raise PolicyError(f"This replaces version {was['version']}. Give the reason.")

    weights = parse_targets(targets, "The household's targets")
    band = None
    if drift_band not in (None, ""):
        band = round(_percent(drift_band, "The band") / 100, 5)
        if not 0 < band <= ips.MAX_BAND:
            raise PolicyError(f"The band is above 0% and at most {_pct(ips.MAX_BAND)}.")
    recorded = _portfolios(home, portfolios, accepted)
    preferred = _preferred(home, preferred_equity)
    if was and _terms(weights, band, preferred, recorded) == _terms(was["targets"], was["drift_band"], was["preferred"], was["portfolios"]):
        raise PolicyError(f"These are the terms of version {was['version']}.")
    checks = _refuse_outside(home, recorded)
    version = (was["version"] if was else 0) + 1

    from app.aurea_core import goal_tradeoff

    covered = {p["goal_id"] for p in recorded if p["goal_id"]}
    second = on_targets(home.brain, home.today, recorded)
    figures = [{"goal": g["name"], "likelihood": g["success_probability"],
                "on_policy_targets": (second.get(g["id"]) or {}).get("success_probability")}
               for g in goal_tradeoff.likelihoods(home.brain, home.today)["goals"] if g["id"] in covered]
    taken: dict = {}
    for p in recorded:
        for a in p["assigned"]:
            taken[a["key"]] = taken.get(a["key"], 0.0) + a["share"]
    unassigned = sum(p.value * (1 - min(taken.get(key_of(p), 0.0), 1.0)) for p in home.positions if p.financial)
    return {"household": home.household, "today": home.today, "currency": home.firm.base_currency, "version": version, "was": was,
            "accepted_on": accepted, "document": named, "reason": why, "targets": weights, "drift_band": band, "preferred": preferred,
            "portfolios": recorded, "holders": home.holders, "checks": checks, "likelihoods": figures, "unassigned": round(unassigned, 2),
            "people": _people(home, {"portfolios": recorded, "preferred": preferred})}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, **terms) -> dict:
    """Add the version and return the household's read of it."""
    ready = await prepare(session, firm, role, **terms)
    household = ready["household"]
    row = HouseholdPolicy(firm_id=firm.id, household_id=household.id, version=ready["version"], accepted_on=ready["accepted_on"],
                          document=ready["document"], reason=ready["reason"], targets=ready["targets"], drift_band=ready["drift_band"],
                          preferred=ready["preferred"], recorded_by=by, recorded_by_role=str(role))
    session.add(row)
    await session.flush()
    for n, p in enumerate(ready["portfolios"]):
        session.add(GoalPortfolio(firm_id=firm.id, policy_id=row.id, household_id=household.id, position=n, kind=p["kind"],
                                  goal_id=uuid.UUID(p["goal_id"]) if p["goal_id"] else None, name=p["name"][:200], targets=p["targets"],
                                  glide=p["glide"], assigned=p["assigned"], amount=p["amount"]))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm.id, event_type="household_policy_recorded", actor=by, content={
        "policy_id": str(row.id), "household_id": str(household.id), "version": row.version,
        "accepted_on": row.accepted_on.isoformat(), "document": row.document, "reason": row.reason, "targets": row.targets,
        "drift_band": ready["drift_band"], "preferred": ready["preferred"],
        "portfolios": [{k: p[k] for k in ("kind", "goal_id", "name", "targets", "glide", "assigned", "amount")} for p in ready["portfolios"]]})
    return {**await for_household(session, household.id, firm_id=firm.id), "recorded_version": row.version}


# -- Actual against policy ------------------------------------------------------------------------------------------

_ACTUAL = ("equity", "debt", "gold", "reit_invit", "cash", "alternatives", "property", "commodity", "business", "unclassified")
_ACTUAL_LABELS = {"equity": "Equity, international included", "property": "Property held as a security"}


def compare(held: list[tuple], targets: dict, band: float | None) -> dict:
    """What some positions, each taken by a share, hold by class against targets. Pure. What is unclassified could be any
    class, and equity of no recorded size could be international, so a status is "outside" or "within" only where that
    holds whatever they turn out to be."""
    total = unsized = abroad = 0.0
    amounts: dict = {}
    for position, share in held:
        total += position.value * share
        for part in position.parts:
            amount = part.amount * share
            amounts[part.cls] = amounts.get(part.cls, 0.0) + amount
            if part.cls == "equity":
                abroad += amount if part.sub == "international" else 0.0
                unsized += amount if part.sub is None else 0.0
    unclassified = amounts.get("unclassified", 0.0)

    def row(key: str, label: str, amount: float, may: float, target: float | None) -> dict:
        share = amount / total if total > TOL else None
        status = None
        if share is not None and target is not None and band is not None:
            high, low_edge, high_edge = (amount + may) / total, target - band, target + band
            if share >= low_edge - TOL and high <= high_edge + TOL:
                status = "within"
            elif share > high_edge + TOL or high < low_edge - TOL:
                status = "outside"
            else:
                status = "not_assessed"
        return {"key": key, "label": label, "target": None if target is None else round(target, 4), "amount": round(amount, 2),
                "share": None if share is None else round(share, 4),
                "may_be_share": None if share is None or may <= TOL else round((amount + may) / total, 4),
                "gap": None if share is None or target is None else round(share - target, 4),
                "gap_amount": None if share is None or target is None else round(target * total - amount, 2), "status": status}

    rows = []
    for cls in _ACTUAL:
        target = equity_of(targets) if cls == "equity" else targets.get(cls, 0.0)
        amount = amounts.get(cls, 0.0)
        if not targets or cls == "unclassified":
            target = None
        if (target or 0.0) <= TOL and abs(amount) <= 0.005:
            continue
        label = _ACTUAL_LABELS.get(cls) or CLASSES.get(cls) or asset_mix.CLASSES[cls]
        rows.append(row(cls, label, amount, 0.0 if cls == "unclassified" else unclassified, target))
    international = None
    if targets.get("international_equity") or abroad > 0.005:
        international = row("international_equity", "Of which international", abroad, unsized + unclassified,
                            targets.get("international_equity", 0.0) if targets else None)
    return {"value": round(total, 2), "rows": rows, "international": international}


def _people(home: _Home, policy: dict | None) -> list[dict]:
    """Each adult, and each entity or joint holding with something assigned or a mandate: capacity on file and its ceiling,
    the equity they said they would prefer, and what the policy puts on what is theirs."""
    portfolios = policy["portfolios"] if policy else []
    preferred = {x["person_id"]: x["equity"] for x in (policy or {}).get("preferred") or []}
    theirs: dict = {}
    for key, parts in _by_key(portfolios).items():
        holder = home.holders.get(key)
        if holder is None:
            continue
        value = holder.value * sum(share for _, share in parts)
        row = theirs.setdefault(holder.owner, [0.0, 0.0, 0.0])
        mix = _blend(parts, home.today)
        row[0] += value
        row[1] += value * equity_of(mix)
        row[2] += value * mix.get("debt", 0.0)
    out = []
    subjects = [(p["id"], p["full_name"], True) for p in home.brain["persons"] if not p["is_next_gen"] and not p["deceased_on"]]
    subjects += [(e["id"], e["name"], False) for e in home.brain["entities"]]
    for ident, name, person in sorted(subjects, key=lambda s: (not s[2], s[1])):
        mandates = _mandates_of(home, uuid.UUID(ident))
        value, equity, debt = theirs.pop(name, [0.0, 0.0, 0.0])
        if not person and not mandates and not value:
            continue
        ceiling, capacity = _lowest(mandates)
        out.append({"person_id": ident, "person": name, "capacity": capacity, "ceiling": ceiling, "preferred_equity": preferred.get(ident),
                    "mandates": [{"mandate": m.name, "capacity": on_file(m.suitability)[1]} for m in mandates],
                    "assigned": round(value, 2), "equity": round(equity / value, 4) if value else None,
                    "debt": round(debt / value, 4) if value else None})
    for name, (value, equity, debt) in sorted(theirs.items()):
        ident = next((i for i, n in home.names.items() if n == name), None)
        ceiling, capacity = _lowest(_mandates_of(home, ident) if ident or name == "Joint" else [])
        out.append({"person_id": None, "person": name, "capacity": capacity, "ceiling": ceiling, "preferred_equity": None, "mandates": [],
                    "assigned": round(value, 2), "equity": round(equity / value, 4) if value else None,
                    "debt": round(debt / value, 4) if value else None})
    return out


async def for_household(session: AsyncSession, household_id: uuid.UUID, *, firm_id: uuid.UUID) -> dict | None:
    """Actual against policy for one household, or None if it is not this firm's. With no policy on file it gives what
    one would be recorded against: what is held by class, the goals and what may be assigned."""
    from app.aurea_core import goal_tradeoff

    home = await _load(session, firm_id, household_id)
    if home is None:
        return None
    household_id = home.household.id
    versions = await _versions(session, firm_id, household_id)
    policy = await _view_of(session, versions[0]) if versions else None
    portfolios = policy["portfolios"] if policy else []
    band = policy["drift_band"] if policy else None
    assigned = _by_key(portfolios)
    financial = [p for p in home.positions if p.financial]
    whole = compare([(p, 1.0) for p in financial], policy["targets"] if policy else {}, band)

    goals = {str(g["id"]): g for g in home.brain["goals"]}
    likely = {g["id"]: g for g in goal_tradeoff.likelihoods(home.brain, home.today)["goals"]}
    second = on_targets(home.brain, home.today, portfolios)
    fund = await planning_measures.emergency_fund(session, home.firm, household_id)
    shown, missing = [], []
    for p in portfolios:
        goal = goals.get(p["goal_id"]) if p["goal_id"] else None
        targets = targets_on(p, home.today)
        held, lines, owners = [], [], {}
        for a in p["assigned"]:
            holder = home.holders.get(a["key"])
            value = holder.value * a["share"] if holder else 0.0
            lines.append({"key": a["key"], "label": holder.label if holder else a["label"], "owner": holder.owner if holder else None,
                          "share": a["share"], "value": round(value, 2), "missing": holder is None})
            if holder is None:
                missing.append({"key": a["key"], "label": a["label"], "portfolio": p["name"]})
                continue
            held += [(position, a["share"]) for position in holder.positions]
            owners[holder.owner] = owners.get(holder.owner, 0.0) + value
        actual = compare(held, targets, band)
        got = likely.get(p["goal_id"]) if p["goal_id"] else None
        near = no_equity_from(goal, home.today) if goal else None
        stated = p["amount"] if p["amount"] is not None else fund.get("target")
        shown.append({
            "id": p["id"], "kind": p["kind"], "name": goal["name"] if goal else p["name"], "goal_id": p["goal_id"],
            "goal_missing": p["kind"] == "goal" and goal is None, "tier": ((goal or {}).get("assumptions") or {}).get("tier"),
            "due": near[0].isoformat() if near else (goal or {}).get("target_date"), "no_equity_from": near[1].isoformat() if near else None,
            "equity_too_near": bool(goal and _near(p, goal, home.today)),
            "targets": targets, "recorded_targets": p["targets"], "glide": p["glide"],
            "next_step": next((s for s in p["glide"] if s["from"] > home.today.isoformat()), None),
            "value": actual["value"], "rows": actual["rows"], "international": actual["international"], "assigned": lines,
            "owners": [{"owner": o, "value": round(v, 2)} for o, v in sorted(owners.items(), key=lambda kv: -kv[1])],
            "likelihood": None if got is None else {"success_probability": got["success_probability"], "on_track": got["on_track"],
                                                    "band": got.get("band"), "years": got["years"]},
            # The second figure, beside the likelihood and never in its place, with what it assumes.
            "on_policy_targets": second.get(p["goal_id"]) if p["goal_id"] else None,
            "no_second_figure": "No share of the wealth recorded for it" if got is not None and p["goal_id"] not in second else None,
            # The liquidity base beside the amount the policy states, else the emergency fund target on file, named.
            "amount": stated if p["kind"] == "liquidity" else None,
            "amount_basis": None if p["kind"] != "liquidity" or stated is None else "policy" if p["amount"] is not None else "emergency_fund",
        })

    weighted = [(s["value"], s["targets"]) for s in shown if s["value"] > 0]
    value = sum(v for v, _ in weighted)
    aggregate = None
    if value:
        mix = {c: round(sum(v * t.get(c, 0.0) for v, t in weighted) / value, 4) for c in CLASSES}
        aggregate = {"value": round(value, 2), "targets": {c: w for c, w in mix.items() if w}, "equity_counted": round(equity_of(mix), 4)}

    accounts = []
    for key, parts in assigned.items():
        holder = home.holders.get(key)
        if holder is None:
            continue
        now = _check(home, holder, parts, home.today)
        later = [d for d in _days(portfolios, home.today)[1:] if _check(home, holder, parts, d)["status"] == "outside"]
        accounts.append({**now, "value": round(holder.value, 2), "assigned_share": round(sum(s for _, s in parts), 6),
                         "outside_from": later[0].isoformat() if later else None,
                         "portfolios": [{"name": p["name"], "share": s} for p, s in parts]})
    accounts.sort(key=lambda a: (a["status"] != "outside", a["owner"], a["label"]))

    unassigned, assignable = [], []
    for key, holder in home.holders.items():
        taken = sum(s for _, s in assigned.get(key, []))
        left = round(holder.value * max(1 - taken, 0.0), 2)
        mandate = home.mandates.get(holder.mandate_id) if holder.mandate_id else None
        version = home.ips.get(holder.mandate_id, (None, None))[0]
        assignable.append({"key": key, "kind": holder.kind, "label": holder.label, "owner": holder.owner, "value": round(holder.value, 2),
                           "mandate": mandate.name if mandate else None, "ips_version": version,
                           "capacity": on_file(mandate.suitability)[1] if mandate else None})
        if left > 0.005:
            unassigned.append({"key": key, "label": holder.label, "owner": holder.owner, "value": left})
    unassigned += [{"key": None, "label": p.name, "owner": p.owner, "value": round(p.value, 2)} for p in financial if key_of(p) is None]
    unassigned.sort(key=lambda r: (-r["value"], r["label"]))
    assignable.sort(key=lambda r: (r["owner"], -r["value"], r["label"]))
    covered = {p["goal_id"] for p in portfolios if p["goal_id"]}

    return {
        "view": "household_policy", "household_id": str(household_id), "household": home.household.name,
        "currency": home.firm.base_currency, "as_of": home.today.isoformat(),
        "current": None if policy is None else {k: policy[k] for k in ("version", "accepted_on", "document", "reason", "recorded_by",
                                                                       "targets", "equity_counted", "drift_band")},
        "financial_total": whole["value"], "classes": whole["rows"], "international": whole["international"], "aggregate": aggregate,
        "portfolios": shown, "accounts": accounts, "people": _people(home, policy),
        "unassigned": unassigned, "unassigned_total": round(sum(r["value"] for r in unassigned), 2), "missing": missing,
        "goals": [{"id": gid, "name": g["name"], "kind": g["kind"], "target_date": g["target_date"],
                   "tier": (g.get("assumptions") or {}).get("tier"), "has_portfolio": gid in covered} for gid, g in goals.items()],
        "assignable": assignable,
        "history": [{"version": r.version, "accepted_on": r.accepted_on.isoformat(), "document": r.document, "reason": r.reason,
                     "recorded_by": r.recorded_by, "targets": dict(r.targets or {})} for r in versions],
        "synthetic": any(p.synthetic for p in financial), "changes": CHANGES, "not_modelled": NOT_MODELLED,
    }
