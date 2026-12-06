"""Walk the L200-3 India worked case (section 10, the Mehta portfolio construction) on the demonstration firm (B-449).

  0. A firm built before is brought up to it by `seed.india_demo_backfill` itself; the new step is idempotent, leaves what
     a person recorded alone, and says every record is a demonstration record.
  1 to 5. Policy written, program selection, legacy transition, research file, governance set: each read through the
     conversation's tools, as a person would see it.

The document's figures are never typed in. Where a computed figure differs from the document's it is printed as DIFFERS
with both, and where a step cannot be shown it is printed as NOT SHOWN with why. Neither is a check; the checks beside
them pin what the demonstration does show. The questions that walk it are in `docs/India_L200-3_mehta_case.md`.

Step 3's five exits rest on `seed/india_transition.py` (B-436), which the owner has an open question on. Its checks are
in `transition_step` alone, and the new step (`seed/india_construction.py`) does not rest on it.

No market quotes are fetched: the demonstration's reference closes stand in as the day's real prices.

Runs against a throwaway SQLite database.

    python -m tests.verify_india_construction_case
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import re
import sys
from datetime import date
from pathlib import Path

import structlog
from sqlalchemy import String, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.core.db import Base
from app.core.tools import TOOLS
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import UserRole
from app.models.engagement import Task
from app.models.graph import Household, Mandate, Person
from app.models.identity import User
from app.models.model_governance import ModelVersion
from app.models.portfolio import Instrument, ModelPortfolio, Price
from app.models.research_file import ResearchThesis
from app.models.shelf import ProductDecision
from app.models.sip import Sip
from app.models.tenant import Firm
from app.models.trading import Order
from app.models.transition import TransitionPlan

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))

PASS, FAIL, NOT_SHOWN, DIFFERS = [], [], [], []
REPO = Path(__file__).resolve().parents[2]
QUESTIONS = REPO / "docs" / "India_L200-3_mehta_case.md"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def not_shown(step: str, why: str) -> None:
    NOT_SHOWN.append(step)
    print(f"  NOT SHOWN  {step}: {why}")


def differs(what: str, document: str, computed: str) -> None:
    DIFFERS.append(what)
    print(f"  DIFFERS  {what}: the document says {document}; on file {computed}")


async def section(title: str, fn) -> None:
    """One step's checks. A step that raises is one failure, and the rest still run."""
    print(f"\n=== {title} ===")
    try:
        await fn()
    except Exception as exc:  # noqa: BLE001 - reported as a failure with what raised
        FAIL.append(title)
        print(f"  FAIL  {title}: {type(exc).__name__}: {str(exc)[:600]}")


class Walk:
    """The demonstration firm, and the conversation's tools for one of its people."""

    def __init__(self, s, firm: Firm, home: Household, users: dict):
        self.s, self.firm, self.home, self.users = s, firm, home, users

    def ex(self, role: UserRole = UserRole.ADVISER) -> ToolExecutors:
        return ToolExecutors(self.s, self.users[role].id, role, self.firm.id)

    async def ask(self, tool: str, inputs: dict | None = None, role: UserRole = UserRole.ADVISER) -> dict:
        assert role in TOOLS[tool].roles_required, f"{role.value} does not hold {tool}"
        return await self.ex(role).execute(tool, inputs or {})

    async def mine(self, tool: str, role: UserRole = UserRole.ADVISER, **inputs) -> dict:
        return await self.ask(tool, {"household_id": str(self.home.id), **inputs}, role)

    async def count(self, model, *where) -> int:
        return (await self.s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def _users(s, firm_id) -> dict:
    users: dict = {}
    for u in (await s.execute(select(User).where(User.firm_id == firm_id).order_by(User.email))).scalars().all():
        users.setdefault(u.role, u)
    return users


# ── 0. The seed step ──────────────────────────────────────────────────────────

async def left_alone(maker) -> None:
    """What a person recorded stays. Everything here is rolled back."""
    from app.aurea_core import platform_admin, research_file, shelf
    from seed import india_construction as case
    from seed import india_demo

    async with maker() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == india_demo.SLUG))).scalar_one()
        users = await _users(s, firm.id)
        research = users[UserRole.RESEARCH_CIO]
        today = date.today()
        await platform_admin.save_model_portfolio(s, firm, research, name="A person's own model", drift_band=0.1)
        await research_file.record_thesis(
            s, firm, UserRole.RESEARCH_CIO, by="A person", symbol=case.DEBT_SCHEME, segment="corporate_bond", role_in_portfolios="satellite",
            choice="passive", why="A person's own reason for holding it, kept.", would_end="A person's own ending.",
            evidence=[{"source": "A person's note", "as_of": today.isoformat(), "finding": "What the person read and wrote down."}],
            triggers="manager change", clock_days=7, review_due=date(today.year + 2, 1, 1))
        await shelf.record_decision(s, firm.id, by="A person", role="research_cio", symbol="PPFAS-FLEXI-DIRECT", status="watch",
                                    rationale="A person put it on watch", document="A person's paper")
        report: list[str] = []
        check("with a person's model, thesis and watch on file, only the two undecided schemes are approved",
              await case.add(s, firm, report), 2)
        check("and the third model is reported as skipped, nothing else", [line.split(":")[0] for line in report], [f"The {case.MODEL} model"])
        standing = await shelf.decisions(s, firm.id)
        ids = {i.symbol: i.id for i in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
        check("the person's watch stands", (standing[ids["PPFAS-FLEXI-DIRECT"]].status, standing[ids["PPFAS-FLEXI-DIRECT"]].decided_by),
              ("watch", "A person"))
        theses = await research_file.thesis_history(s, firm_id=firm.id, instrument_id=ids[case.DEBT_SCHEME])
        check("the person's thesis is the only one", [t.recorded_by for t in theses], ["A person"])
        check("no third model is added beside a person's own",
              (await s.execute(select(ModelPortfolio.name).where(ModelPortfolio.firm_id == firm.id, ModelPortfolio.name == case.MODEL))).all(), [])
        await s.rollback()

    async with maker() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == india_demo.SLUG))).scalar_one()
        await shelf.record_decision(s, firm.id, by="A person", role="research_cio", symbol=case.DEBT_SCHEME, status="closed",
                                    rationale="A person closed it to new money", document="A person's paper")
        report = []
        check("a scheme a person closed: the model that would buy it is refused and the other parts are written",
              (await case.add(s, firm, report), [("closed to new money" in line) for line in report]), (3, [True]))
        check("leaving no half-made model behind",
              (await s.execute(select(ModelPortfolio.name).where(ModelPortfolio.firm_id == firm.id, ModelPortfolio.name == case.MODEL))).all(), [])
        await s.rollback()

    async with maker() as s:
        other = Firm(name="Other", slug="other-case", jurisdiction="IN", base_currency="INR", settings={})
        us = Firm(name="US", slug="us-case", jurisdiction="US", base_currency="USD", settings={"demonstration": True})
        s.add_all([other, us])
        await s.flush()
        check("a firm that is not a demonstration, or not Indian, gets nothing",
              (await case.add(s, other), await case.add(s, us)), (0, 0))
        await s.rollback()


async def backfilled(maker) -> None:
    """The whole backfill over a firm built before, with the network and the agent run stood in for."""
    from app.conduit import service
    from seed import india_construction as case
    from seed import india_demo_backfill as backfill

    async def prices(session, firm_id):
        rows = (await session.execute(select(Price).where(Price.firm_id == firm_id))).scalars().all()
        for p in rows:
            p.is_real, p.source = True, "test"
        return {"resolved": len(rows), "failed": []}

    async def no_agent(*args, **kwargs):
        return None

    real = backfill.SessionLocal, backfill.run_agent, service.sync_market_data
    backfill.SessionLocal, backfill.run_agent, service.sync_market_data = maker, no_agent, prices
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            await backfill.main()
    finally:
        backfill.SessionLocal, backfill.run_agent, service.sync_market_data = real
    said = out.getvalue()
    check("the backfill adds the case's five records: a model, a thesis and three shelf approvals",
          "Construction case: 5 record(s) added." in said, True)
    check("and skips none of the case's parts",
          [line for line in said.splitlines() if line.startswith("SKIPPED") and re.search("Core Debt|HDFC-CORPBOND|shelf decision", line)], [])

    async with maker() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == "india-demo"))).scalar_one()

        async def sizes():
            return [(await s.execute(select(func.count()).select_from(m).where(m.firm_id == firm.id))).scalar_one()
                    for m in (Instrument, ModelPortfolio, ModelVersion, ResearchThesis, ProductDecision, Task)]

        before = await sizes()
        check("a second run adds nothing", (await case.add(s, firm), await sizes()), (0, before))
        theses = (await s.execute(select(ResearchThesis).where(ResearchThesis.recorded_by == case.BY))).scalars().all()
        shelved = (await s.execute(select(ProductDecision).where(ProductDecision.decided_by == case.BY))).scalars().all()
        version = (await s.execute(select(ModelVersion).join(ModelPortfolio, ModelPortfolio.id == ModelVersion.model_id)
                                   .where(ModelPortfolio.name == case.MODEL))).scalar_one()
        words = [*(t.why for t in theses), *(e["finding"] for t in theses for e in t.evidence), *(d.rationale for d in shelved),
                 version.pack]
        check("every record of the step says it is a demonstration record",
              (len(theses), len(shelved), version.demonstration, [w for w in words if "demonstration" not in w.lower()]), (1, 3, True, []))
        long = []
        for table in Base.metadata.sorted_tables:
            for column in table.columns:
                size = getattr(column.type, "length", None)
                if isinstance(column.type, String) and size:
                    worst = (await s.execute(select(func.max(func.length(column))))).scalar_one()
                    if worst and worst > size:
                        long.append((table.name, column.name, worst, size))
        check("every string on the firm fits its column, as Postgres would hold it", long, [])
    source = Path(case.__file__).read_text(encoding="utf-8")
    check("the step does not rest on the folio reclassification step", re.search(r"import[^\n]*india_transition", source), None)


# ── 1. Policy written ─────────────────────────────────────────────────────────

async def policy_step(w: Walk) -> None:
    from seed import india_mehta as m

    view = await w.mine("read_household_policy")
    now = view["current"]
    check("the household's targets are 60 equity, 30 debt, 5 gold and 5 international",
          now["targets"], {"equity": 0.6, "international_equity": 0.05, "debt": 0.3, "gold": 0.05})
    differs("the allocation", "60 equity / 30 debt / 10 gold-and-international",
            "gold and international held as two lines of 5, and international counted as equity (65 in all), so no sleeve hides equity")
    check("three goal portfolios and the liquidity base", [p["name"] for p in view["portfolios"]],
          ["Retirement at 58", f"Education · {m.RHEA}", f"Education · {m.DEV}", "Liquidity base"])
    check("the portfolios' targets together hold 60% equity", round(view["aggregate"]["equity_counted"], 2), 0.6)
    people = {p["person"]: p for p in view["people"]}
    check("Vivek's stated preference of 75% is on file beside it", people[m.VIVEK]["preferred_equity"], 0.75)
    check("no account is over its holder's capacity ceiling or outside its IPS",
          [a["label"] for a in view["accounts"] if a["over_ceiling"] or a["ips_breaches"]], [])
    check("Anjali Mehta's assigned money carries the more debt", people[m.ANJALI]["debt"] > people[m.VIVEK]["debt"], True)
    differs("the capacity analysis", "it supports 60% household equity against 75 preferred",
            f"capacity is recorded as {people[m.VIVEK]['capacity']} for Vivek Mehta (ceiling {people[m.VIVEK]['ceiling']:.0%}); "
            "60 is the accepted policy's target, not a figure worked from capacity")
    equity = next(c for c in view["classes"] if c["key"] == "equity")
    check("actual against policy is read, and equity is far under it", (equity["status"], equity["share"] < 0.3), ("outside", True))
    differs("the money the policy is written against", "Rs 2.4 crore consolidated",
            f"financial assets of {view['financial_total']:,.0f}, which also counts deposits and retirement savings")
    risk = await w.mine("read_risk_profiles")
    check("the two answers differ, Anjali Mehta's the more cautious", "Anjali Mehta taking less risk" in risk["message"], True)
    not_shown("a profile named aggressive", "the platform's highest indicated profile is growth")


# ── 2. Program selection ──────────────────────────────────────────────────────

async def program_step(w: Walk) -> None:
    view = await w.mine("read_program_selection")
    now = view["current"]
    check("one program chosen: fund models", [k for k, v in now["standing"].items() if v == "chosen"], ["mf_model"])
    check("PMS deferred and the SIF shortlisted", (now["standing"]["pms"], now["standing"]["sif"]), ("deferred", "shortlisted"))
    pms = [o for o in now["options"] if o["program"] == "pms"]
    check("the bank's PMS proposal is declined, and every line says why",
          (sorted((o["status"], bool(o["product"])) for o in pms), all(o["reason"] for o in now["options"])),
          ([("declined", True), ("deferred", False)], True))
    kept = {c["key"]: c for c in now["cost_comparison"]["stacks"]}
    bank = next(c for c in kept.values() if c["program"] == "pms")
    direct, regular = kept["direct"]["total"], kept["regular"]["total"]
    print(f"  kept with the file: bank PMS {bank['total']:,.0f}, direct plus fee {direct:,.0f}, regular plans {regular:,.0f} a year")
    check("the comparison kept with it shows the bank's PMS dearest", bank["total"] > max(direct, regular), True)
    check("on the demonstration ratios, direct plans plus the fee cost more than regular plans", direct > regular, True)
    differs("the cost case for direct plans", "the expense-ratio saving funds the advice fee (Figure 2)",
            f"on invented demonstration ratios and the agreed fee, direct plus fee is {direct - regular:,.0f} a year dearer; "
            "Figure 2 is not in the text and none of its figures is used")
    check("a program with no cost document reads not assessed", (kept["sif"]["total"], bool(kept["sif"]["missing"])), (None, True))
    today = await w.mine("compare_program_costs")
    stacks = {c["key"]: c for c in today["stacks"]}
    check("on the family's own models the fund columns are not assessed", (stacks["direct"]["total"], bool(stacks["direct"]["missing"])),
          (None, True))
    not_shown("the fund columns on the family's own models",
              "the models' ETFs have no expense ratio on file; the kept comparison uses a stated mix of two schemes")


# ── 3. Legacy transition ──────────────────────────────────────────────────────

def _within(plan: dict) -> list:
    return [(t["taxpayer"], y["tax_year"]) for t in plan["taxpayers"] for y in t["years"]
            if y["budget"] and y["counted_total"] > y["budget"]["amount"] + 1]


async def transition_step(w: Walk) -> None:
    """The five exits rest on `seed/india_transition.py` (B-436)."""
    from seed import india_mehta as m

    book = await w.mine("read_consolidation")
    summary = book["summary"]
    check("nine folios kept or re-mapped and five to exit", (summary["classified"]["keep_remap"], summary["classified"]["exit"]), (9, 5))
    open_ = [h["account_label"] for h in book["holdings"] if not h["decision"]]
    check("the unclassified lines are the emergency fund's folio and the products-shelf demonstration's bond (B-553), not one of the fourteen", sorted(open_), sorted([m.LIQUID[1], "DEMO-BOND-01"]))
    check("eleven code changes and two transfers confirmed", (summary["code_changes"], summary["demat_transfers"]),
          ({"confirmed": 11}, {"confirmed": 2}))
    check("the workbench, with every exit on one planned day, reads over budget", "over by" in book["message"], True)

    budgets = await w.mine("read_gain_budget")
    on_file = {t["taxpayer"]: (t["budget"]["amount"], t["budget"]["basis"]) for t in budgets["taxpayers"]}
    check("each of the couple has the mandate's budget", on_file, {m.ANJALI: (150000.0, "mandate"), m.VIVEK: (150000.0, "mandate")})
    differs("the annual gain budget", "Rs 12 lakh for the household",
            "Rs 1.5 lakh on each of the two mandates (Rs 3 lakh), and no household figure; no Rs 12 lakh is recorded")

    plan = await w.mine("draft_transition_plan")
    totals = plan["totals"]
    check("five holdings sold, all dated, none left over", (totals["holdings_sold"], totals["left_over"], totals["not_assessed"]), (5, 0, 0))
    check("across two tax years", len(totals["years"]), 2)
    check("inside each taxpayer's budget every year", _within(plan), [])
    check("no exit load paid", totals["exit_load"], 0)
    exits = [h for h in book["holdings"] if (h["decision"] or {}).get("decision") == "exit"]
    worked = sum(h["value"] - sum(float(x["units"]) * float(x["cost_per_unit"]) for x in h["lots"]) for h in exits)
    check("the gain is what the recorded lots and statement values give", abs(totals["gain"] - worked) < 1, True)
    first = {t["taxpayer"]: t["years"][0] for t in plan["taxpayers"]}
    year_one = sum(y["counted_total"] for y in first.values())
    print(f"  gain {totals['gain']:,.0f} in all, {year_one:,.0f} counted in {totals['years'][0]}")
    differs("year-one realised gains", "Rs 11.6 lakh including two harvests",
            f"{year_one:,.0f} from exits alone, {totals['gain']:,.0f} over both years")
    used = {n: y["exemption"]["used_by_plan"] for n, y in first.items()}
    check("both use the exemption in year one, Vivek Mehta's in full", (all(v > 0 for v in used.values()), used[m.VIVEK]), (True, 125000))
    differs("both exemptions used", "both Rs 1.25 lakh exemptions used",
            f"the exits use {used[m.VIVEK]:,.0f} for Vivek Mehta and {used[m.ANJALI]:,.0f} for Anjali Mehta")
    check("no sale waits for a load-free day, because no lot on file is inside a load window",
          (totals["waited_for_load"], plan["load_calendar"]), (0, []))
    not_shown("two sales deferred past their load dates", "every lot to be sold was bought before its load window, so none is deferred")

    harvest = (await w.mine("read_tax_habits"))["gain_harvest"]
    check("each of the couple has lots that would use the exemption, and none is sold",
          sorted((h["person"], bool(h["candidates"]), 0 < h["total_step_up"] <= h["exemption"]) for h in harvest),
          [(m.ANJALI, True, True), (m.VIVEK, True, True)])
    reviews = await w.mine("read_tax_reviews")
    check("no harvest review is on record", "harvest reviews for 0 of 2" in reviews["message"], True)
    not_shown("two harvests inside the year-one figure",
              "the harvest position is read; none is held or recorded, and the transition schedules exits only")

    sips = await w.mine("read_sips")
    check("fresh saving of Rs 60,000 a month is registered", "₹60,000 a month" in sips["message"], True)
    check("the exhibit counts them in, and the distance from model weights falls",
          (sum(q["sip"] for q in plan["exhibit"]) > 0, plan["exhibit"][-1]["distance_by_line"] < plan["exhibit"][0]["distance_by_line"]),
          (True, True))
    not_shown("all fresh SIPs directed to underweights",
              "not built (B-435): a SIP buys the scheme its registration names; the exhibit's counting is an assumption, not a redirection")
    lines = {line["symbol"] for t in plan["taxpayers"] for line in t["lines"]}
    check("no retained fund scheme is a line of the two models followed", sorted(s for s in lines if "-" in (s or "")), [])
    not_shown("the nine retained folios mapped onto model lines",
              "the followed models hold ETFs, so the retained schemes count as off the model; each account also has an IPS, which outranks it")

    # Adopting is the adviser's, behind a Confirm card.
    orders, standing = await w.count(Order), await w.count(Sip, Sip.ended_on.is_(None))
    terms = {"household_id": str(w.home.id), "draft": plan["fingerprint"], "document": "Adoption note, a demonstration",
             "reason": "Adopted in the demonstration walk"}
    card = await w.ex().preview_change("adopt_transition_plan", terms)
    rows = {r["label"]: str(r["value"]) for r in card["rows"]}
    check("the Confirm card names the sales and that no order is placed, and writes nothing",
          ("5 holding(s)" in rows["Sales"], "no order" in rows["Effect"].lower(), await w.count(TransitionPlan)), (True, True, 0))
    await w.ask("adopt_transition_plan", terms)
    read = await w.mine("read_transition_plan")
    check("adopted as version 1, with no order placed and no SIP changed",
          (read["adopted"]["version"], await w.count(Order), await w.count(Sip, Sip.ended_on.is_(None))), (1, orders, standing))
    await w.s.commit()


async def at_twelve_lakh(maker, firm_id, home_id) -> None:
    """What the document's budget would do to the same exits, recorded in a session that is rolled back."""
    async with maker() as s:
        firm, home = await s.get(Firm, firm_id), await s.get(Household, home_id)
        w = Walk(s, firm, home, await _users(s, firm_id))
        for t in (await w.mine("read_gain_budget"))["taxpayers"]:
            terms = {"person_id": t["person_id"], "tax_year": t["tax_year"], "amount": 600000,
                     "document": "A what-if for the suite, rolled back", "reason": "Half of the document's household figure"}
            await w.ex().preview_change("record_gain_budget", terms)
            await w.ask("record_gain_budget", terms)
        plan = await w.mine("draft_transition_plan")
        check("under a Rs 12 lakh budget every exit would fall in one tax year, so the document's two years and budget do not both hold",
              (len(plan["totals"]["years"]), plan["totals"]["holdings_sold"]), (1, 5))
        await s.rollback()


# ── 4. Research file ──────────────────────────────────────────────────────────

async def research_step(w: Walk) -> None:
    from seed import india_construction as case
    from seed import india_demo

    research = UserRole.RESEARCH_CIO
    whole = await w.ask("read_research_file", {}, research)
    check("the large-cap choice is recorded as passive, saying no scorecard was read",
          ([(c["segment"], c["choice"]) for c in whole["segments"]], "no scorecard" in whole["message"]), ([("large", "passive")], True))
    expected = {"UTI-NIFTY50-DIRECT": "passive", "PPFAS-FLEXI-DIRECT": "active", case.DEBT_SCHEME: "active"}
    for symbol, choice in expected.items():
        said = (await w.ask("read_research_file", {"symbol": symbol}, research))["message"]
        check(f"{symbol}: a thesis, its triggers, a review date, nothing read and approved on the shelf",
              (f"{choice}." in said, "Manager change" in said, "review due" in said, "no scorecard" in said, "Shelf: No decision" in said),
              (True, True, True, True, False))
    schemes = sorted(i.symbol for i in (await w.s.execute(select(Instrument).where(Instrument.firm_id == w.firm.id))).scalars().all()
                     if (i.values_tags or {}).get("amfi_code"))
    check("only the demonstration firm's own schemes are named",
          schemes, sorted(s for s, spec in india_demo.INSTRUMENTS.items() if spec[4].get("amfi_code")))
    try:
        await w.ask("read_research_file", {"symbol": "GOLDBEES.NS"}, research)
        refused = ""
    except ExecutorError as exc:
        refused = str(exc)
    check("the gold ETF held has no research file", "not read as a mutual fund scheme" in refused, True)
    screen = await w.ask("read_scheme_screen", {"symbol": "PPFAS-FLEXI-DIRECT"}, research)
    check("the scheme screen says what it cannot assess", "not assessed" in screen["message"].lower(), True)
    not_shown("two active mid and small cap satellites with inflow-discipline history",
              "no mid or small cap scheme is on the firm; the one active satellite is a flexi cap, with no inflow record")
    not_shown("short-duration and target-maturity debt", "no such scheme is on the firm; the debt scheme is a corporate bond fund")
    not_shown("one gold fund", "the firm holds a gold ETF, which carries no AMFI code and so has no thesis")
    not_shown("one international feeder with headroom confirmed at purchase", "no international scheme is on the firm")
    not_shown("the SPIVA logic for the passive core", "no report is recorded; research records its name, date and finding")
    not_shown("selection on rolling returns and capacity", "no real NAV history or capacity figure is on file, so the screen is not assessed")


# ── 5. Governance set ─────────────────────────────────────────────────────────

async def governance_step(w: Walk) -> None:
    from app.models.enums import AgentKey
    from app.models.governance import Recommendation
    from seed import india_construction as case

    pm = UserRole.PORTFOLIO_TEAM
    whole = await w.ask("read_model", {}, pm)
    models = {m["name"]: m for m in whole["models"]}
    # The L200-4 operations story (B-483) puts Core Balanced forward again as v2026.5, on the same vintage and band.
    check("three governed models on the 2026.4 vintage with a five-point band, Core Balanced at v2026.5",
          sorted((n, m["state"], m["label"], m["vintage"], m["drift_band"]) for n, m in models.items()),
          [(n, "governed", "v2026.5" if n == "Core Balanced" else "v2026.4", "2026.4", 0.05)
           for n in ("Core Balanced", case.MODEL, "Core Growth")])
    check("no mandate follows the third", (models[case.MODEL]["followers"], models["Core Growth"]["followers"] > 0), (0, True))
    debt = await w.ask("read_model", {"model": case.MODEL}, pm)
    check("the third names only instruments the firm holds", sorted((l["symbol"], l["target_weight"]) for l in debt["lines"]),
          sorted(case.LINES))
    itself = []
    for name in models:
        version = (await w.ask("read_model", {"model": name}, pm))["in_force"]
        if version["proposed_by"] == version["decided_by"]:
            itself.append(name)
    check("each was proposed by one person and approved by another", itself, [])
    titles = sorted((await w.s.execute(select(Task.title).where(Task.firm_id == w.firm.id, Task.source == "model_review",
                                                                Task.status == "open"))).scalars().all())
    check("a quarterly review is scheduled for each, with its task",
          (len(titles), all(m["review_due"] and not m["review_overdue"] for m in models.values())), (3, True))
    assumptions = await w.ask("read_assumption_set", {}, UserRole.RESEARCH_CIO)
    check("the firm's assumption version is the one referenced", "Version 1" in assumptions["message"], True)
    held = await w.mine("read_household_policy")
    check("the Mehtas' policy carries a five-point band", held["current"]["drift_band"], 0.05)

    mandates = (await w.s.execute(select(Mandate).join(Person, Person.id == Mandate.person_id).where(
        Person.household_id == w.home.id))).scalars().all()
    within = []
    for mandate in mandates:
        run = {"agent_key": AgentKey.DRIFT_REBALANCING.value, "mandate_id": str(mandate.id)}
        await w.ex().preview_change("run_agent", run)
        await w.ask("run_agent", run)
        rec =(await w.s.execute(select(Recommendation).where(
            Recommendation.subject_id == mandate.id, Recommendation.agent_key == AgentKey.DRIFT_REBALANCING)
            .order_by(Recommendation.created_at.desc()))).scalars().first()
        payload = rec.payload
        sells = [o for o in payload["order_set"] if o["side"] == "sell"]
        gain = sum(float(o.get("est_realised_gain") or 0) for o in sells)
        print(f"  {mandate.name}: {len(sells)} sale(s), gain about {gain:,.0f} of {payload['cgt_budget']:,.0f}")
        within.append((bool(sells), gain <= payload["cgt_budget"], str(rec.status)))
    check("each account's rebalancing proposal sells only inside the budget, and waits for a person",
          within, [(True, True, "proposed")] * 2)
    not_shown("new money first", "not built (B-435): the rebalancer proposes sales without waiting for SIP flow")
    not_shown("a consent campaign for the next model version", "not built (B-437): each proposal takes its own consent")
    not_shown("a quarterly monitoring pack produced and sent",
              "a review task is scheduled and read_model shows the figures; no pack document is produced or sent")


def entitlements() -> None:
    tools = ("read_household_policy", "read_risk_profiles", "read_program_selection", "compare_program_costs", "read_consolidation",
             "read_gain_budget", "draft_transition_plan", "adopt_transition_plan", "read_transition_plan", "read_tax_habits",
             "read_tax_reviews", "read_sips", "read_research_file", "read_scheme_screen", "read_model", "read_assumption_set", "run_agent")
    # A client's own SIPs and figures are read by their own tools; none of the case's staff tools is theirs.
    check("a client holds none of the case's selection, research, transition or model tools",
          [t for t in tools if t not in ("read_sips",) and UserRole.CLIENT in TOOLS[t].roles_required], [])
    text = QUESTIONS.read_text(encoding="utf-8")
    named = set(re.findall(r"`((?:read|draft|adopt|compare|record|run)_[a-z_]+)`", text))
    check("the demonstration questions name only tools this walk covers", sorted(named - set(tools)), [])


async def main() -> int:
    from seed import india_demo, india_mehta

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(db, expire_on_commit=False)
        async with maker() as s:
            await india_demo.build(s, quotes=None)
            await s.commit()
        await section("0a. What a person recorded is left alone", lambda: left_alone(maker))
        await section("0b. A firm built before, brought up by the backfill", lambda: backfilled(maker))
        async with maker() as s:
            firm = (await s.execute(select(Firm).where(Firm.slug == india_demo.SLUG))).scalar_one()
            home = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == india_mehta.HOME))).scalar_one()
            w = Walk(s, firm, home, await _users(s, firm.id))
            firm_id, home_id = firm.id, home.id
            await section("1. Policy written", lambda: policy_step(w))
            await section("2. Program selection", lambda: program_step(w))
            await section("3. Legacy transition", lambda: transition_step(w))
            await section("4. Research file", lambda: research_step(w))
            await section("5. Governance set", lambda: governance_step(w))
            await s.commit()
        await section("3b. The document's budget, tried and rolled back", lambda: at_twelve_lakh(maker, firm_id, home_id))

        async def staff_only():
            entitlements()

        await section("6. Who reads it, and the questions", staff_only)
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed; {len(DIFFERS)} figure(s) differ from the document, "
          f"{len(NOT_SHOWN)} step(s) named as not shown")
    for f in FAIL:
        print(f"  failed: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
