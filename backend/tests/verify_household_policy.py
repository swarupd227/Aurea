"""Prove the household allocation policy (B-430): recorded by an adviser from a document as a version that is never
edited; a portfolio per goal and a liquidity base against total financial assets; refused where an account would be over
its capacity ceiling or outside its IPS, where money due within three years would hold equity, or where an account is in
two portfolios without shares; it moves no money and changes no mandate, IPS, order or likelihood, anywhere, the client's
reads included; a goal's likelihood stays worked from current holdings, and the second figure "on policy targets" sits
beside it, for staff only, with what it assumes; actual against policy is worked from what is on file; no client reads
it; and the demonstration policy adds to the Mehtas' story without changing it.

Runs against a throwaway SQLite database, with no network.

    python -m tests.verify_household_policy
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

import structlog
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents.glide_path import _NO_EQUITY_YEARS
from app.api import canvas
from app.api import household_policy as api
from app.aurea_core import asset_mix, balance_sheet, consolidation, financial_plan, firm_time, goal_sizing, goal_tradeoff
from app.aurea_core import held_away, household_policy as hp, ips, plan_record, planning, scenarios
from app.aurea_core.graph import household_brain
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Account, Goal, Household, Mandate, Person
from app.models.held_away import HeldAwayHolding
from app.models.household_policy import GoalPortfolio, HouseholdPolicy
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, InvestmentPolicy, Price
from app.models.tenant import Firm

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))

PASS, FAIL = [], []
DOC = "A signed allocation paper, filed"
FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, hp.PolicyError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:170]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def by_key(rows: list[dict]) -> dict:
    return {r["key"]: r for r in rows}


# ── Pure ──────────────────────────────────────────────────────────────────────

def pure() -> None:
    print("\n=== What a person gave, and the rules read on their own ===")
    check("lines and a mapping read the same, international a line of its own",
          (hp.parse_targets(["equity 60", "international equity 5%", "debt 30", "gold 5"], "x"),
           hp.parse_targets({"equity": 60, "international_equity": 5, "debt": 30, "gold": 5}, "x")),
          ({"equity": 0.6, "international_equity": 0.05, "debt": 0.3, "gold": 0.05},) * 2)
    check("international equity counts as equity", round(hp.equity_of({"equity": 0.6, "international_equity": 0.05}), 4), 0.65)
    for label, given, words in (("targets short of 100%", ["equity 60", "debt 30"], "add up to"), ("an unknown class", ["crypto 100"], "unknown class"),
                                ("a class twice", ["debt 50", "fixed_income 50"], "once"), ("no targets", [], "give the targets")):
        try:
            hp.parse_targets(given, "x")
            check(label, "read", "refused")
        except hp.PolicyError as exc:
            check(label, words in str(exc).lower(), True)
    today = date(2026, 3, 1)
    portfolio = {"targets": {"equity": 0.6, "debt": 0.4}, "glide": [{"from": "2028-03-01", "targets": {"debt": 1.0}}],
                 "assigned": [{"key": "account:a", "share": 0.25}]}
    other = {"targets": {"debt": 1.0}, "glide": [], "assigned": [{"key": "account:a", "share": 0.75}]}
    policy = {"portfolios": [portfolio, other]}
    check("the step reached stands", (hp.targets_on(portfolio, date(2028, 2, 29)), hp.targets_on(portfolio, date(2028, 3, 1))),
          ({"equity": 0.6, "debt": 0.4}, {"debt": 1.0}))
    check("a split account takes the blend", hp.mix_for(policy, "account:a", today), {"equity": 0.15, "debt": 0.85})
    check("an unassigned key takes none", hp.mix_for(policy, "account:b", today), None)
    shown = hp.projection(portfolio, today)
    check("the projection moves in the year the step is reached", [(y, sorted(m)) for y, m in shown["steps"]],
          [(1, ["equity", "fixed_income"]), (3, ["fixed_income"])])
    check("the same three years as the glide path rule", hp.NEAR_YEARS, _NO_EQUITY_YEARS)
    check("a spending goal holds no equity from three years before it",
          hp.no_equity_from({"kind": "education", "target_date": "2031-06-01"}, today), (date(2031, 6, 1), date(2028, 6, 1)))
    check("retirement and legacy are not read that way, nor a goal with no date",
          [hp.no_equity_from(g, today) for g in ({"kind": "retirement", "target_date": "2027-01-01"}, {"kind": "legacy", "target_date": "2027-01-01"},
                                                 {"kind": "education", "assumptions": {}})], [None, None, None])
    terms = {"targets": {"equity": 0.7, "fixed_income": 0.28, "cash": 0.02}, "drift_band": 0.05, "bands": {}, "sleeve_limits": {}, "credit_floor": None,
             "min_cash": 0.02, "max_position": 0.1, "profile": {}}
    check("exactly at a band's edge is inside the IPS", hp._against_ips(terms, {"equity": 0.7, "international_equity": 0.05, "debt": 0.23, "cash": 0.02})[0], [])
    out = hp._against_ips(terms, {"equity": 0.7, "international_equity": 0.1, "debt": 0.2})[0]
    check("international equity is equity against the IPS, and the cash floor is read", [s.split(" ")[0] for s in out], ["equity", "fixed", "cash"])
    limited = {**terms, "min_cash": None, "sleeve_limits": {"gold": {"min": None, "max": 0.05, "of": "portfolio"},
                                                           "mid": {"min": None, "max": 0.2, "of": "portfolio"}},
               "targets": {"equity": 0.7, "fixed_income": 0.2, "commodity": 0.1}, "drift_band": 0.05}
    breaches, unread = hp._against_ips(limited, {"equity": 0.7, "debt": 0.2, "gold": 0.1})
    check("a gold limit is read, a cap segment a class mix cannot show is not read", (len(breaches), "gold" in breaches[0], unread),
          (1, True, ["Mid cap"]))

    print("\n=== The engine answers as before ===")
    goals = [{"id": "a", "name": "A", "kind": "education", "priority": 1, "years": 4, "target_amount": 700000, "share": 0.3, "contribution": 10000.0},
             {"id": "b", "name": "B", "kind": "retirement", "priority": 2, "years": 12, "target_amount": 3000000, "share": 0.5, "contribution": 60000.0},
             {"id": "c", "name": "C", "kind": "other", "priority": 3, "years": 8, "target_amount": 500000, "share": None, "contribution": 0.0}]
    held = {"equity": 40, "fixed_income": 50, "cash": 10}
    out = goal_tradeoff.run_tradeoff(goals=goals, total_portfolio=1500000, allocation=held)
    check("the figures are those the engine gave before this item",
          [[g["id"], g["success_probability"], g["projected_median"], g["projected_p10"]] for g in out["goals"]],
          [["a", 0.123, 589239.5, 481519.52], ["b", 0.101, 2243749.45, 1716803.05], ["c", 0.277, 434688.19, 328621.03]])
    mine = goal_tradeoff.run_tradeoff(goals=goals, total_portfolio=1500000, allocation=held, mixes={"a": [(1, held)], "b": [(1, held)]})
    check("another mix equal to the one held gives the same answer",
          [abs(a["success_probability"] - b["success_probability"]) <= 0.001 and abs(a["projected_median"] / b["projected_median"] - 1) < 1e-9
           for a, b in zip(out["goals"], mine["goals"])], [True, True, True])
    cautious = goal_tradeoff.run_tradeoff(goals=goals, total_portfolio=1500000, allocation=held, mixes={"a": [(1, {"cash": 1})]})
    check("a different mix moves that goal's own money alone",
          (cautious["goals"][0]["projected_median"] != out["goals"][0]["projected_median"],
           cautious["goals"][1]["projected_median"] == out["goals"][1]["projected_median"]), (True, True))

    brain = {"persons": [], "goals": [{"id": "a", "name": "A", "kind": "education", "priority": 1, "target_amount": 700000, "target_date": None,
                                       "assumptions": {"years": 4, "funding_share": 0.3, "annual_contribution": 10000}},
                                      {"id": "n", "name": "N", "kind": "other", "priority": 2, "target_amount": 100000, "target_date": None,
                                       "assumptions": {"years": 6}}],
             "totals": {"total_value": 1500000, "by_asset_class": held}}
    likely = {g["id"]: g["success_probability"] for g in goal_tradeoff.likelihoods(brain, today)["goals"]}

    def portfolio(gid, targets, glide=()):
        return {"kind": "goal", "goal_id": gid, "targets": targets, "glide": list(glide)}

    as_held = hp.on_targets(brain, today, [portfolio("a", {"equity": 0.4, "debt": 0.5, "cash": 0.1}), portfolio("n", {"debt": 1.0})])
    check("the second figure on the mix held now is the likelihood, and a goal with no share has none",
          (sorted(as_held), abs(as_held["a"]["success_probability"] - likely["a"]) <= 0.001), (["a"], True))
    in_cash = hp.on_targets(brain, today, [portfolio("a", {"cash": 1.0}, [{"from": "2027-03-01", "targets": {"debt": 1.0}}])])["a"]
    check("on other targets it differs, and says what it assumes",
          (in_cash["success_probability"] != likely["a"], any("from today, whatever is held now" in a for a in in_cash["assumes"]),
           "1 later glide step(s) followed" in in_cash["assumes"], "30% of the managed book, the share recorded for it" in in_cash["assumes"]),
          (True, True, True, True))
    check("working it leaves the likelihood as it was", {g["id"]: g["success_probability"] for g in goal_tradeoff.likelihoods(brain, today)["goals"]}, likely)


# ── The household ─────────────────────────────────────────────────────────────

async def household(s) -> None:
    print("\n=== A household, its accounts and goals ===")
    firm = Firm(id=uuid.uuid4(), name="F", slug="f", base_currency="INR", jurisdiction="IN", settings={})
    other = Firm(id=uuid.uuid4(), name="O", slug="o", base_currency="INR", jurisdiction="IN", settings={})
    s.add_all([firm, other])
    await s.flush()
    users = {}
    for role in (R.ADVISER, R.PARAPLANNER, R.PORTFOLIO_TEAM, R.COMPLIANCE, R.OPERATIONS, R.BRANCH_LEADER, R.RESEARCH_CIO, R.CLIENT, R.ADMIN):
        users[role] = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{role.value}@f", full_name=role.value, role=role, hashed_password="x")
        s.add(users[role])
    home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Invented household", values={"jurisdiction": "IN"})
    plain = Household(id=uuid.uuid4(), firm_id=firm.id, name="A household with no policy", values={"jurisdiction": "IN"})
    s.add_all([home, plain])
    await s.flush()
    today = firm_time.today(firm)
    asha = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Asha Test", kyc={}, profile={})
    bala = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Bala Test", kyc={}, profile={})
    solo = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=plain.id, full_name="Solo Test", kyc={}, profile={})
    s.add_all([asha, bala, solo])
    await s.flush()

    async def mandate(person, capacity, name, cash):
        m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name=name, mandate_type="advisory", is_active=True,
                    suitability={"capacity_for_loss": capacity, "risk_profile": "balanced"}, constraints={})
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{person.full_name} demat", custodian="CDSL", currency="INR",
                    cash_balance=cash)
        s.add(a)
        await s.flush()
        return m, a

    asha_m, asha_a = await mandate(asha, "high", "Asha mandate", 100_000)
    bala_m, bala_a = await mandate(bala, "medium", "Bala mandate", 0)
    _, solo_a = await mandate(solo, "high", "Solo mandate", 900_000)

    def instrument(symbol, asset_class):
        row = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=f"Invented {symbol}", asset_class=asset_class, currency="INR", values_tags={})
        s.add(row)
        return row

    eq, debt, hyb = instrument("T-EQ", "equity"), instrument("T-DEBT", "fixed_income"), instrument("T-HYB", "multi_asset")
    await s.flush()
    for account, row, value in ((asha_a, eq, 400_000), (asha_a, hyb, 100_000), (bala_a, debt, 300_000), (bala_a, eq, 100_000)):
        s.add(Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=account.id, instrument_id=row.id, quantity=1, market_value=value, cost_basis=value))
    for row in (eq, debt, hyb):
        s.add(Price(firm_id=firm.id, instrument_id=row.id, as_of=today, close=1, currency="INR", source="nse", is_real=True))
    await s.flush()

    async def line(owner, name, value, label, **kw):
        out = await held_away.record_holding(s, home.id, firm_id=firm.id, by="x", institution="House A", instrument_name=name, value=value,
                                             value_on=today - timedelta(days=3), source_document=DOC, person_id=owner.id, account_label=label, **kw)
        row = await s.get(HeldAwayHolding, uuid.UUID(out["holding_id"]))
        return row, f"line:{consolidation.holding_key(row)}"

    _, debt_line = await line(asha, "A debt folio", 200_000, "F1", asset_class="fixed_income")
    abroad_row, abroad_line = await line(bala, "A feeder fund", 50_000, "F2", asset_class="equity")
    await asset_mix.record_class(s, firm, R.ADVISER, by="x", holding_id=abroad_row.id, asset_class="equity", sub_class="international",
                                 document="Fund factsheet, filed", as_of=today - timedelta(days=3))
    loose_row, loose_line = await line(asha, "A loose equity folio", 100_000, "F3", asset_class="equity")

    async def item(kind, name, amount):
        out = await balance_sheet.record_item(s, home.id, firm_id=firm.id, by="x", kind=kind, name=name, amount=amount,
                                              as_of=today - timedelta(days=3), source_document=DOC, person_id=None)
        return f"item:{out['item_id']}"

    deposit = await item("cash", "A joint deposit", 150_000)
    flat = await item("property", "A flat", 5_000_000)

    def goal(hid, name, kind, target, years=None, assumptions=None, priority=1):
        g = Goal(id=uuid.uuid4(), firm_id=firm.id, household_id=hid, name=name, kind=kind, target_amount=target,
                 target_date=hp.add_years(today, years) if years else None, assumptions=assumptions or {}, priority=priority)
        s.add(g)
        return g

    college = goal(home.id, "College", "education", 400_000, 2, {"funding_share": 0.2})
    house = goal(home.id, "Second home", "property", 900_000, 10, {"funding_share": 0.3}, 2)
    retire = goal(home.id, "Retirement", "retirement", 2_500_000, 20, {"funding_share": 0.4, "annual_contribution": 50_000}, 3)
    trip = goal(home.id, "A long trip", "other", 200_000, 6, {}, 4)
    goal(plain.id, "Solo retirement", "retirement", 2_000_000, 15, {"funding_share": 1.0})
    await s.flush()

    terms = {"accepted_on": today, "document": "The client's signed IPS, filed", "targets": {"equity": 0.5, "fixed_income": 0.5}, "drift_band": 0.1}
    await ips.record(s, bala_m.id, firm_id=firm.id, by="adviser@f", role=R.ADVISER, **terms)

    def ex(role, firm_id=None):
        return ToolExecutors(s, users[role].id, role, firm_id or firm.id)

    adviser = ex(R.ADVISER)

    async def count(model, *where) -> int:
        return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()

    async def book() -> tuple:
        rows = []
        for model, cols in ((Account, (Account.id, Account.cash_balance, Account.mandate_id)), (Holding, (Holding.id, Holding.quantity, Holding.market_value)),
                            (Mandate, (Mandate.id, Mandate.model_portfolio_id)), (InvestmentPolicy, (InvestmentPolicy.id, InvestmentPolicy.version)),
                            (HeldAwayHolding, (HeldAwayHolding.id, HeldAwayHolding.value, HeldAwayHolding.status)),
                            (Goal, (Goal.id, Goal.target_amount, Goal.target_date))):
            rows.append(sorted(str(tuple(r)) for r in (await s.execute(select(*cols))).all()))
        suit = sorted(str(m.suitability) for m in (await s.execute(select(Mandate))).scalars().all())
        return rows, suit

    async def likely(hid) -> dict:
        brain = await household_brain(s, hid, firm_id=firm.id)
        return {g["name"]: g for g in goal_tradeoff.likelihoods(brain, today)["goals"]}

    client_user = users[R.CLIENT]
    client_user.person_id = asha.id
    await s.flush()
    client = ex(R.CLIENT)

    async def client_reads() -> dict:
        return {"the client's goals tool": await client.execute("read_my_goals", {}),
                "the client's wealth tool": await client.execute("read_my_wealth", {}),
                "the client's goals page": await canvas.canvas_goals(body=None, household_id=None, user=client_user, firm=firm, db=s)}

    async def readings() -> dict:
        brain = await household_brain(s, home.id, firm_id=firm.id)
        return {"the client brain": brain, "the likelihoods": goal_tradeoff.likelihoods(brain, today),
                "the goals page": await goal_tradeoff.for_household(s, home.id, firm_id=firm.id),
                "the goal sizing card": await goal_sizing.for_household(s, home.id, firm_id=firm.id),
                "the financial plan": await financial_plan.for_household(s, home.id, firm_id=firm.id),
                "what a plan baseline freezes": await plan_record.figures_of(s, home.id, firm_id=firm.id),
                "a scenario": await scenarios.run(s, firm, home.id, {"extra_contribution": 1000}),
                "another household's goals": await likely(plain.id), **await client_reads()}
    empty = await hp.for_household(s, home.id, firm_id=firm.id)
    check("the read says none is on file, with what could be assigned",
          (empty["current"], empty["portfolios"], deposit in by_key(empty["assignable"]), flat in by_key(empty["assignable"])), (None, [], True, False))
    check("and offers no target", [r["target"] for r in empty["classes"] if r["target"] is not None], [])

    window = hp.add_years(house.target_date, -3)
    no_equity = [{"from": (window - timedelta(days=1)).isoformat(), "targets": ["debt 100"]}]
    portfolios = [
        {"goal": "Retirement", "targets": ["equity 70", "international_equity 5", "debt 25"], "assigned": [f"account:{asha_a.id}", f"account:{bala_a.id} 60"]},
        {"goal": str(college.id), "targets": ["debt 100"], "assigned": [f"account:{bala_a.id} 40%", debt_line]},
        {"goal": "second home", "targets": ["equity 40", "debt 60"], "glide": no_equity, "assigned": [abroad_line, f"{deposit} 40"]},
        {"goal": "A long trip", "targets": ["equity 50", "debt 50"], "glide": [{"from": hp.add_years(today, 2).isoformat(), "targets": ["debt 100"]}]},
        {"liquidity_base": True, "targets": ["cash 100"], "amount": 100_000, "assigned": [{"key": deposit, "share": 60}]},
    ]
    good = {"household_id": str(home.id), "accepted_on": today.isoformat(), "document": DOC,
            "targets": ["equity 55", "international_equity 5", "debt 30", "gold 10"], "drift_band": 5, "portfolios": portfolios,
            "preferred_equity": ["Asha Test 75"]}

    def changed(index: int, **fields) -> dict:
        rows = [dict(p) for p in portfolios]
        rows[index].update(fields)
        return {**good, "portfolios": rows}

    async def preview(inputs, who=adviser):
        return await who.preview_change("record_household_policy", inputs)

    print("\n=== Who may, and what is refused ===")
    check("recording waits for a Confirm and reading changes nothing",
          (TOOLS["record_household_policy"].change_state, TOOLS["read_household_policy"].change_state),
          (ToolChangeState.PAUSE_FOR_CONFIRMATION, ToolChangeState.NO))
    check("only an adviser holds the record tool", sorted(r.value for r in TOOLS["record_household_policy"].roles_required), ["adviser"])
    check("a client holds neither", [k in tools_for_role(R.CLIENT) for k in ("read_household_policy", "record_household_policy")], [False, False])
    for role in (R.PARAPLANNER, R.COMPLIANCE, R.PORTFOLIO_TEAM, R.CLIENT, R.ADMIN):
        await refused(f"{role.value} records none", preview(good, ex(role)), "adviser")
    await refused("nor by writing past the card", ex(R.PARAPLANNER).record_household_policy(good), "adviser")
    await refused("another firm finds no household", preview(good, ex(R.ADVISER, other.id)), "not found")
    await refused("no document", preview({**good, "document": " "}), "document")
    await refused("accepted ahead of today", preview({**good, "accepted_on": (today + timedelta(days=1)).isoformat()}), "before it has been accepted")
    await refused("targets short of 100%", preview({**good, "targets": ["equity 60", "debt 30"]}), "add up to")
    await refused("a band too wide", preview({**good, "drift_band": 40}), "band")
    await refused("no goal portfolio", preview({**good, "portfolios": [portfolios[4]]}), "at least one goal")
    await refused("an unknown goal", preview(changed(0, goal="A yacht")), "not a goal", "Second home")
    await refused("a goal twice", preview(changed(3, goal="College", targets=["debt 100"], glide=[])), "two portfolios")
    await refused("an account in two portfolios with no shares",
                  preview(changed(1, assigned=[f"account:{bala_a.id}", debt_line])), "two portfolios", "share")
    await refused("shares past the whole", preview(changed(1, assigned=[f"account:{bala_a.id} 70", debt_line])), "more than the whole")
    await refused("a managed account in part", preview(changed(1, assigned=[f"account:{bala_a.id} 10", debt_line])), "assigned in full")
    await refused("a home is not assigned", preview(changed(1, assigned=[f"account:{bala_a.id} 40", flat])), "not a financial account")
    await refused("an unknown account", preview(changed(1, assigned=[f"account:{solo_a.id}"])), "not a financial account")
    await refused("equity for money due within three years", preview(changed(1, targets=["equity 10", "debt 90"])), "College", "holds no equity")
    await refused("no glide step to no equity", preview(changed(2, glide=[])), "Second home", "holds no equity")
    await refused("a step that comes too late",
                  preview(changed(2, glide=[{"from": (window + timedelta(days=30)).isoformat(), "targets": ["debt 100"]}])), "holds no equity")
    await refused("equity in the liquidity base", preview(changed(4, targets=["equity 10", "cash 90"])), "liquidity base", "no equity")
    await refused("an amount on a goal", preview(changed(0, amount=5)), "liquidity base only")
    await refused("a preference of someone outside the household", preview({**good, "preferred_equity": ["Solo Test 40"]}), "not a person")

    bala_m.suitability = {**bala_m.suitability, "capacity_for_loss": "low"}
    await s.flush()
    await refused("an account over its capacity ceiling, naming it", preview(good), "Bala Test demat", "40% ceiling", "low capacity")
    bala_m.suitability = {**bala_m.suitability, "capacity_for_loss": "medium"}
    await s.flush()
    await refused("outside its IPS, naming the mandate",
                  preview(changed(0, assigned=[f"account:{asha_a.id}"]) | {"portfolios": [
                      {**portfolios[0], "assigned": [f"account:{asha_a.id}"]}, {**portfolios[1], "assigned": [f"account:{bala_a.id}", debt_line]},
                      *portfolios[2:]]}), "outside IPS version 1", "Bala mandate")
    later = [{"from": hp.add_years(today, 5).isoformat(), "targets": ["debt 100"]}]
    await refused("a later glide step that would leave the IPS", preview(changed(0, glide=later)), "outside IPS", "from")
    await refused("a holding elsewhere over its owner's ceiling",
                  preview({**good, "portfolios": [{**portfolios[0], "assigned": [*portfolios[0]["assigned"], abroad_line]},
                                                  portfolios[1], {**portfolios[2], "assigned": [f"{deposit} 40"]}, *portfolios[3:]]}),
                  "A feeder fund", "70% ceiling")
    await refused("a joint holding over the household's lowest ceiling",
                  preview({**good, "portfolios": [{**portfolios[0], "assigned": [*portfolios[0]["assigned"], deposit]},
                                                  portfolios[1], {**portfolios[2], "assigned": [abroad_line]}, portfolios[3]]}),
                  "joint deposit", "70% ceiling")
    check("nothing was written by any of that", (await count(HouseholdPolicy), await count(GoalPortfolio)), (0, 0))

    print("\n=== The card, and recording ===")
    held_before, reads_before = await book(), await readings()
    shown = {r["label"]: r["value"] for r in (await preview(good))["rows"]}
    check("the card names the targets with equity counted", "equity counted 60%" in shown["Household targets"], True)
    check("each portfolio with its accounts and their owners", ("Bala Test: 60% of" in shown["Retirement"], "from " in shown["Second home"]), (True, True))
    check("capacity beside the stated preference", ("capacity high" in shown["Capacity · Asha Test"], "prefers 75% equity" in shown["Capacity · Asha Test"]),
          (True, True))
    check("each account against its ceiling and IPS", "45% equity · within the 70% ceiling · within IPS v1" in shown["Check · Bala Test demat · CDSL"], True)
    figures = shown["Likelihood, and on policy targets"]
    check("each goal's likelihood with the second figure beside it, or why there is none",
          ("College: likelihood" in figures, "on policy targets" in figures, "A long trip: likelihood" in figures, "no share recorded" in figures),
          (True, True, True, True))
    check("and that it changes nothing else", shown["Changes"].startswith("Moves no money and changes no mandate, IPS, order or likelihood"), True)
    check("showing it writes nothing", await count(HouseholdPolicy), 0)

    result = await adviser.execute("record_household_policy", good)
    check("version 1 is recorded with its five portfolios",
          (result["current"]["version"], await count(HouseholdPolicy), await count(GoalPortfolio)), (1, 1, 5))
    check("it goes on the ledger", await count(LedgerEntry, LedgerEntry.event_type == "household_policy_recorded"), 1)
    check("no account, holding, mandate, IPS, line or goal changed", await book() == held_before, True)
    check("the message says so", "No money moved and no mandate, IPS, order or likelihood changed" in result["message"], True)

    print("\n=== Actual against policy ===")
    view = await hp.for_household(s, home.id, firm_id=firm.id)
    rows = by_key(view["classes"])
    check("the financial assets, the flat apart", view["financial_total"], 1_500_000.0)
    check("equity counted with international, certainly under its band",
          (rows["equity"]["amount"], rows["equity"]["target"], rows["equity"]["share"], rows["equity"]["status"]),
          (650_000.0, 0.6, 0.4333, "outside"))
    check("debt over its target and not certainly outside, with what is unclassified",
          (rows["debt"]["amount"], rows["debt"]["share"], rows["debt"]["may_be_share"], rows["debt"]["status"]), (500_000.0, 0.3333, 0.4, "not_assessed"))
    check("cash, gold and the unclassified", (rows["cash"]["status"], rows["gold"]["amount"], rows["gold"]["status"], rows["unclassified"]["amount"],
                                              rows["unclassified"]["status"]), ("outside", 0.0, "not_assessed", 100_000.0, None))
    check("the gap to the target in money", rows["equity"]["gap_amount"], 250_000.0)
    check("international apart, with equity of no recorded size said",
          (view["international"]["amount"], view["international"]["share"], view["international"]["status"], view["international"]["may_be_share"]),
          (50_000.0, 0.0333, "not_assessed", 0.5))
    check("the classes add up to the financial assets", round(sum(r["amount"] for r in view["classes"]), 2), view["financial_total"])
    shares = {p["name"]: p for p in view["portfolios"]}
    check("each portfolio holds its shares", {n: p["value"] for n, p in shares.items()},
          {"Retirement": 840_000.0, "College": 360_000.0, "Second home": 110_000.0, "A long trip": 0.0, "Liquidity base": 90_000.0})
    check("a portfolio's actual mix is of what is assigned to it",
          {r["key"]: r["amount"] for r in shares["Retirement"]["rows"] if r["amount"]},
          {"equity": 460_000.0, "debt": 180_000.0, "cash": 100_000.0, "unclassified": 100_000.0})
    check("by owner, and nothing moves between them", shares["Retirement"]["owners"],
          [{"owner": "Asha Test", "value": 600_000.0}, {"owner": "Bala Test", "value": 240_000.0}])
    check("the liquidity base beside the amount stated", (shares["Liquidity base"]["amount"], shares["Liquidity base"]["amount_basis"]), (100_000.0, "policy"))
    expected = sum(p["value"] * hp.equity_of(p["targets"]) for p in view["portfolios"]) / sum(p["value"] for p in view["portfolios"])
    check("the household view adds the portfolios up", view["aggregate"]["equity_counted"], round(expected, 4))
    accounts = by_key(view["accounts"])
    bala_check = accounts[f"account:{bala_a.id}"]
    check("the split account's blend, within its ceiling and IPS",
          (bala_check["equity"], bala_check["ceiling"], bala_check["ips_version"], bala_check["status"]), (0.45, 0.7, 1, "within"))
    check("an account with no IPS says none and answers to its ceiling",
          (accounts[f"account:{asha_a.id}"]["ips_version"], accounts[f"account:{asha_a.id}"]["status"]), (None, "within"))
    check("a joint deposit answers to the household's lowest ceiling", (accounts[deposit]["owner"], accounts[deposit]["ceiling"], accounts[deposit]["equity"]),
          ("Joint", 0.7, 0.16))
    people = {p["person"]: p for p in view["people"]}
    check("preferred equity as stated beside capacity", (people["Asha Test"]["capacity"], people["Asha Test"]["preferred_equity"],
                                                        people["Bala Test"]["capacity"], people["Bala Test"]["preferred_equity"]),
          ("high", 0.75, "medium", None))
    check("what the policy puts on each person's own", (people["Bala Test"]["assigned"], people["Bala Test"]["equity"]), (450_000.0, 0.4444))
    check("what is in no portfolio", (view["unassigned_total"], [r["key"] for r in view["unassigned"]]), (100_000.0, [loose_line]))
    check("it names no goal as missing and no assignment as gone", ([p["goal_missing"] for p in view["portfolios"]].count(True), view["missing"]), (0, []))

    print("\n=== One goal, one likelihood: the policy changes none ===")
    reads_after = await readings()
    check("recording it changed no reading anywhere, the client's included",
          [name for name in reads_before if reads_before[name] != reads_after[name]], [])
    truth = {g["name"]: g["success_probability"] for g in reads_after["the likelihoods"]["goals"]}
    check("the policy read gives the same likelihoods",
          {p["name"]: p["likelihood"]["success_probability"] for p in view["portfolios"] if p["likelihood"]}, truth)
    second = {p["name"]: p["on_policy_targets"] for p in view["portfolios"]}
    check("the second figure sits beside each goal with a portfolio and a share, and nowhere else",
          {n: x is not None for n, x in second.items()},
          {"Retirement": True, "College": True, "Second home": True, "A long trip": False, "Liquidity base": False})
    check("a goal with no share says why it has none", {p["name"]: p["no_second_figure"] for p in view["portfolios"] if p["no_second_figure"]},
          {"A long trip": "No share of the wealth recorded for it"})
    check("it is another figure from the likelihood", any(x["success_probability"] != truth[n] for n, x in second.items() if x), True)
    check("with what it assumes: the stand-in figures and the glide step",
          ("International equity on the equity figure" in second["Retirement"]["assumes"],
           "1 later glide step(s) followed" in second["Second home"]["assumes"]), (True, True))
    theirs = json.dumps(await client_reads(), default=str).lower()
    check("a client's reads carry neither the second figure nor the policy",
          [word for word in ("on_policy_targets", "on policy targets", "allocation_policy", "projected_on", "portfolio_id\": \"policy") if word in theirs], [])
    check("no staff reading but the policy's carries it", "on_policy_targets" in json.dumps(
        {k: v for k, v in reads_after.items()}, default=str), False)
    try:
        await api.ReaderDep.dependency(user=client_user)
        check("and the one route that does refuses a client", "read", "refused")
    except HTTPException as exc:
        check("and the one route that does refuses a client", exc.status_code, 403)

    print("\n=== The tool, the page and the pane ===")
    said = await adviser.execute("read_household_policy", {"household_id": str(home.id)})
    college_second = second["College"]["success_probability"]
    check("the model is told actual against target, each likelihood, and the second figure as a second figure",
          ("Actual against target" in said["message"],
           f"likelihood {truth['College']:.0%} from current holdings; on policy targets {college_second:.0%} (a second figure, not the likelihood)"
           in said["message"], "change no likelihood" in said["message"]), (True, True, True))
    await refused("research reads no client's policy", ex(R.RESEARCH_CIO).read_household_policy({"household_id": str(home.id)}), "role")
    await refused("nor another firm", ex(R.ADVISER, other.id).execute("read_household_policy", {"household_id": str(home.id)}), "not found")
    check("the route only reads", sorted({m for r in api.router.routes for m in r.methods}), ["GET"])
    try:
        await api.ReaderDep.dependency(user=users[R.CLIENT])
        check("the route refuses a client", "read", "refused")
    except HTTPException as exc:
        check("the route refuses a client", exc.status_code, 403)
    routed = await api.read(home.id, user=users[R.ADVISER], firm=firm, session=s)
    check("the page reads the same view, and only an adviser may record",
          (routed["classes"] == view["classes"], routed["can_record"],
           (await api.read(home.id, user=users[R.PARAPLANNER], firm=firm, session=s))["can_record"]), (True, True, False))
    try:
        await api.read(home.id, user=users[R.ADVISER], firm=other, session=s)
        check("another firm finds no household on the route", "read", "refused")
    except HTTPException as exc:
        check("another firm finds no household on the route", exc.status_code, 404)
    opened = await adviser.open_view({"view": "plan", "tab": "allocation", "household_id": str(home.id)},
                                     turn=[{"result": {"household_id": str(home.id)}}])
    check("open_view opens the tab beside the conversation", opened["view"], f"/studio/plan?household={home.id}&tab=allocation")
    await refused("and only on a client looked up this turn",
                  adviser.open_view({"view": "plan", "tab": "allocation", "household_id": str(home.id)}, turn=[]), "this turn")

    print("\n=== A version is added, never edited ===")
    await refused("a replacement gives its reason", preview({**good, "targets": ["equity 60", "debt 40"]}), "reason")
    await refused("the same terms are refused", preview({**good, "reason": "Nothing new"}), "terms of version 1")
    await refused("a later version cannot predate it",
                  preview({**good, "reason": "Earlier", "accepted_on": (today - timedelta(days=1)).isoformat()}), "cannot predate")
    second = {**changed(2, targets=["equity 30", "debt 70"]), "targets": ["equity 60", "debt 40"], "reason": "Revised at the review"}
    result = await adviser.execute("record_household_policy", second)
    check("version 2 stands, and version 1 stays as recorded",
          (result["current"]["version"], [h["version"] for h in result["history"]], result["history"][1]["targets"]["gold"], await count(GoalPortfolio)),
          (2, [2, 1], 0.1, 10))
    newer = {p["name"]: p for p in result["portfolios"]}
    check("the second figure is read on the version in force, and the likelihoods are still the same",
          (newer["Second home"]["on_policy_targets"]["targets"], {n: g["success_probability"] for n, g in (await likely(home.id)).items()}),
          ({"equity": 0.3, "debt": 0.7}, truth))
    standing = await hp.standing(s, home.id, firm_id=firm.id)
    check("the read API gives the policy in force", (standing["version"], len(standing["portfolios"])), (2, 5))
    held = await hp.assigned_positions(s, home.id, firm_id=firm.id)
    check("and every financial position with its portfolios",
          (round(sum(h["position"].value for h in held), 2), sorted(p["name"] for h in held if h["key"] == f"account:{bala_a.id}"
                                                                    for p, _ in h["portfolios"])[:2]), (1_500_000.0, ["College", "College"]))
    check("another firm reads none of it", (await hp.standing(s, home.id, firm_id=other.id), await hp.assigned_positions(s, home.id, firm_id=other.id)),
          (None, None))

    print("\n=== What changes afterwards is said, not refused ===")
    bala_m.suitability = {**bala_m.suitability, "capacity_for_loss": "low"}
    await s.flush()
    view = await hp.for_household(s, home.id, firm_id=firm.id)
    a = by_key(view["accounts"])[f"account:{bala_a.id}"]
    check("a capacity lowered since shows the account outside", (a["status"], a["over_ceiling"], a["equity"] > a["ceiling"]), ("outside", True, True))
    bala_m.suitability = {**bala_m.suitability, "capacity_for_loss": "medium"}
    await s.flush()
    await ips.record(s, bala_m.id, firm_id=firm.id, by="adviser@f", role=R.ADVISER, accepted_on=today, document="A new IPS, filed",
                     targets={"equity": 0.2, "fixed_income": 0.8}, drift_band=0.05, reason="Revised")
    view = await hp.for_household(s, home.id, firm_id=firm.id)
    a = by_key(view["accounts"])[f"account:{bala_a.id}"]
    check("and a new IPS shows it outside those terms", (a["status"], a["ips_version"], bool(a["ips_breaches"])), ("outside", 2, True))
    college.target_date, house.target_date = hp.add_years(today, 2), hp.add_years(today, 4)
    await s.flush()
    view = await hp.for_household(s, home.id, firm_id=firm.id)
    check("a goal brought nearer is flagged", {p["name"]: p["equity_too_near"] for p in view["portfolios"]}["Second home"], True)
    await held_away.end_holding(s, uuid.UUID(str(abroad_row.id)), firm_id=firm.id, by="x", reason="Sold, on the statement")
    view = await hp.for_household(s, home.id, firm_id=firm.id)
    check("a holding no longer on file is named", [m["key"] for m in view["missing"]], [abroad_line])
    home.left_on = today
    await s.flush()
    await refused("a household that left takes no version", preview({**second, "reason": "Again"}), "has left")


# ── The demonstration ─────────────────────────────────────────────────────────

async def demonstration(s) -> None:
    print("\n=== The Mehtas' policy adds to their story and changes nothing ===")
    from seed import india_demo, india_demo_backfill, india_household_policy, india_mehta

    real = india_household_policy.add

    async def later(session, firm, report=None):
        return 0

    india_household_policy.add = later          # the firm as it stood before this item
    try:
        firm = await india_demo.build(s, quotes=None)
    finally:
        india_household_policy.add = real
    await s.flush()
    home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == india_mehta.HOME))).scalar_one()
    today = firm_time.today(firm)

    async def snapshot() -> list:
        out = []
        for cols in ((Account.id, Account.cash_balance), (Holding.id, Holding.quantity, Holding.market_value), (Mandate.id, Mandate.model_portfolio_id),
                     (InvestmentPolicy.id, InvestmentPolicy.version), (HeldAwayHolding.id, HeldAwayHolding.value, HeldAwayHolding.status),
                     (Goal.id, Goal.target_amount, Goal.target_date, Goal.priority), (LedgerEntry.id,)):
            out.append({str(tuple(r)) for r in (await s.execute(select(*cols))).all()})
        out.append({f"{m.id} {m.suitability} {m.constraints}" for m in (await s.execute(select(Mandate))).scalars().all()})
        out.append({f"{g.id} {g.assumptions}" for g in (await s.execute(select(Goal))).scalars().all()})
        return out

    async def likely() -> dict:
        brain = await household_brain(s, home.id, firm_id=firm.id)
        return {g["name"]: g["success_probability"] for g in goal_tradeoff.likelihoods(brain, today)["goals"]}

    before, was = await snapshot(), await likely()
    report: list[str] = []
    added = await india_household_policy.add(s, firm, report)
    check("one policy, nothing skipped", (added, report), (1, []))
    check("run again, nothing more", await india_household_policy.add(s, firm, report), 0)
    after = await snapshot()
    check("nothing on file changed: one ledger entry is all that joins it",
          ([b <= a for b, a in zip(before, after)], [len(a - b) for b, a in zip(before, after)]),
          ([True] * 9, [0, 0, 0, 0, 0, 0, 1, 0, 0]))
    view = await hp.for_household(s, home.id, firm_id=firm.id)
    now = view["current"]
    check("it says it is a demonstration record", ("Demonstration record" in now["document"], now["recorded_by"] == india_household_policy.BY), (True, True))
    check("60 equity, 30 debt, 10 as gold and international, international counted as equity",
          (now["targets"], now["equity_counted"]), ({"equity": 0.6, "international_equity": 0.05, "debt": 0.3, "gold": 0.05}, 0.65))
    check("three goal portfolios and the liquidity base", sorted(p["name"] for p in view["portfolios"]),
          sorted([india_household_policy.RETIREMENT, india_household_policy.RHEA_GOAL, india_household_policy.DEV_GOAL, "Liquidity base"]))
    check("no account is over its ceiling or outside its IPS, now or at a later step",
          [(a["label"], a["status"], a["outside_from"]) for a in view["accounts"] if a["status"] != "within" or a["outside_from"]], [])
    demats = [a for a in view["accounts"] if a["kind"] == "account"]
    check("all three demats are read against an IPS", (len(demats), all(a["ips_version"] == 1 for a in demats)), (3, True))
    people = {p["person"]: p for p in view["people"]}
    v, a = people[india_mehta.VIVEK], people[india_mehta.ANJALI]
    check("Anjali Mehta's accounts take the debt-heavy side", (a["debt"] > v["debt"] + 0.15, a["equity"] < v["equity"]), (True, True))
    check("Vivek Mehta's stated preference beside their capacity", (v["preferred_equity"], v["capacity"]), (0.75, "high"))
    check("money due within three years holds no equity",
          [(p["name"], p["equity_too_near"], hp.equity_of(p["targets"])) for p in view["portfolios"] if p["name"].startswith("Education")],
          [(india_household_policy.RHEA_GOAL, False, 0.0), (india_household_policy.DEV_GOAL, False, 0.0)])
    check("every assignment is on file", view["missing"], [])
    now_likely = await likely()
    second = {p["name"]: p["on_policy_targets"]["success_probability"] for p in view["portfolios"] if p["on_policy_targets"]}
    print(f"    likelihoods, before and after: {was}")
    print(f"    on policy targets:             {second}")
    print(f"    equity: household target {now['equity_counted']:.0%}, portfolios together {view['aggregate']['equity_counted']:.1%}, "
          f"actual {next(r['share'] for r in view['classes'] if r['key'] == 'equity'):.1%} of financial {view['financial_total']:,.0f}")
    for p in view["people"]:
        print(f"    {p['person']:<18} assigned {p['assigned']:>14,.0f}  equity {p['equity']}  debt {p['debt']}")
    print(f"    unassigned: {[(r['label'], r['value']) for r in view['unassigned']]}")
    check("every likelihood in the story is what it was", now_likely, was)
    check("each of the three goals has the second figure beside it", sorted(second),
          sorted([india_household_policy.RETIREMENT, india_household_policy.RHEA_GOAL, india_household_policy.DEV_GOAL]))
    check("the goal with no portfolio has no part in it", "Rhea's wedding" in now_likely and "Rhea's wedding" not in [p["name"] for p in view["portfolios"]], True)
    source = Path(india_demo_backfill.__file__).read_text(encoding="utf-8")
    check("the backfill runs the step and prints what it skipped", ("india_household_policy.add" in source, "*policy_skipped" in source), (True, True))
    widths = {c.name: c.type.length for t in (HouseholdPolicy.__table__, GoalPortfolio.__table__) for c in t.columns if getattr(c.type, "length", None)}
    rows = [*(await s.execute(select(HouseholdPolicy))).scalars().all(), *(await s.execute(select(GoalPortfolio))).scalars().all()]
    check("every string seeded fits its column",
          [(n, len(getattr(r, n))) for r in rows for n, w in widths.items() if isinstance(getattr(r, n, None), str) and len(getattr(r, n)) > w], [])

    # Where the case no longer fits what is on file, nothing is written.
    for model in (GoalPortfolio, HouseholdPolicy):
        for row in (await s.execute(select(model))).scalars().all():
            await s.delete(row)
        await s.flush()
    theirs = (await s.execute(select(Mandate).join(Person, Person.id == Mandate.person_id).where(
        Person.full_name == india_mehta.ANJALI, Person.household_id == home.id))).scalars().one()
    await ips.record(s, theirs.id, firm_id=firm.id, by="adviser@firm", role=R.ADVISER, accepted_on=today, document="A person's later IPS, filed",
                     targets={"equity": 0.5, "fixed_income": 0.2, "commodity": 0.2, "property": 0.1}, drift_band=0.05, reason="Revised")
    report = []
    added = await india_household_policy.add(s, firm, report)
    check("an IPS that no longer allows it skips the policy and says why",
          (added, len(report), "outside IPS version 2" in report[0] if report else False,
           (await s.execute(select(func.count()).select_from(HouseholdPolicy))).scalar_one()), (0, 1, True, 0))
    plain = Firm(id=uuid.uuid4(), name="P", slug="p", base_currency="INR", jurisdiction="IN", settings={})
    s.add(plain)
    await s.flush()
    check("a firm that is not a demonstration gets none", await india_household_policy.add(s, plain), 0)


def screens() -> None:
    print("\n=== The card and the page ===")
    panes = (FRONTEND / "lib" / "paneViews.ts").read_text(encoding="utf-8")
    renderer = (FRONTEND / "app" / "workspace" / "components" / "artifacts" / "ArtifactRenderer.tsx").read_text(encoding="utf-8")
    check("both tools have a pane and a card",
          all(f'case "{k}"' in text for k in ("read_household_policy", "record_household_policy") for text in (panes, renderer)), True)
    card = (FRONTEND / "app" / "workspace" / "components" / "artifacts" / "HouseholdPolicyCard.tsx").read_text(encoding="utf-8")
    check("the card shows the two figures apart and labelled",
          all(x in card for x in ('data-testid="household-policy-likelihood"', 'data-testid="household-policy-on-targets"', "current holdings",
                                  "on policy targets", "not the goal")), True)
    page = (FRONTEND / "components" / "views" / "FinancialPlanView.tsx").read_text(encoding="utf-8")
    check("the plan page has the tab", all(x in page for x in ('data-testid="plan-tab-plan"', 'data-testid="plan-tab-allocation"', "HouseholdPolicyView")), True)
    check("and passes it from the address", 'get("tab")' in (FRONTEND / "app" / "(app)" / "studio" / "plan" / "page.tsx").read_text(encoding="utf-8"), True)


async def main() -> int:
    pure()
    for part in (household, demonstration):
        db = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with db.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(db, expire_on_commit=False)() as s:
                await part(s)
        except Exception as exc:  # noqa: BLE001 - reported as a failure with what raised
            import traceback

            traceback.print_exc()
            FAIL.append(part.__name__)
            print(f"  FAIL  {part.__name__}: {type(exc).__name__}: {str(exc)[:400]}")
        finally:
            await db.dispose()
    screens()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  failed: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
