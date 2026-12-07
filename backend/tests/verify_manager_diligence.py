"""Prove PMS and AIF manager diligence from documents, the AIF illiquidity budget and fund tax statements (B-447).

  - a manager's terms are only what a document states, added and never edited; a later document stands term by term,
    and a term no document states is not assessed, never a pass;
  - PMS fee terms are read against the caps on file (minimum, upfront, operating expenses, exit loads, high-water mark,
    direct onboarding); an AIF's minimum against its row, with no fee cap invented;
  - a private placement memorandum's drawdown, gate, valuation and tenure terms are shown as recorded;
  - returns are recorded as stated and read unverified; only a PMS's SEBI-format TWRR is verified, by a second person,
    against another source; nothing else may be stated to a client; missing dispersion is "not provided";
  - AIF commitments sum to what is on file and are read against the client's written budget; no budget is not assessed,
    and a budget passed blocks nothing;
  - a fund tax statement is kept as stated, beside a rule that is unreviewed until counsel records an opinion;
  - every write is behind a Confirm card held server-side and run once; a client holds none of it; one firm only;
    nothing outside India;
  - the demonstration seed writes only about the demonstration firm's own invented products, says so, seeds no return,
    dispersion or tax figure, and never overwrites.

Every figure and name below is a test figure. Runs against a throwaway SQLite database, with no network.

    python -m tests.verify_manager_diligence
"""
from __future__ import annotations

import asyncio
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
from app.api import manager_diligence as api
from app.aurea_core import anchor_map, firm_time, illiquidity, law_figures, manager_diligence as md, pms
from app.core.db import Base, utcnow
from app.core.tools import CLIENT_TOOLS, OPEN_VIEWS, TOOLS, ToolChangeState
from app.llm import follow_ups
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.gateway import Gateway, GatewayError
from app.models.enums import UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Household, Mandate, Person
from app.models.identity import User
from app.models.illiquidity import FundTaxStatement, LiquidityBudget
from app.models.india_agreements import AifCommitment
from app.models.manager_diligence import ManagerDiligence, ManagerReturns, ReturnsVerification
from app.models.portfolio import Holding, Instrument
from app.models.shelf import ProductDecision
from app.models.tenant import Firm
from app.models.thread import MessageRole, PendingAction, Thread, ThreadKind, ThreadMessage, ToolCall
from app.models.trading import Order
from seed import india_agreements as seed_agreements, india_diligence, india_program_costs

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
READS = ("read_manager_diligence", "read_liquidity_budget")
WRITES = ("record_manager_diligence", "record_manager_returns", "verify_manager_returns", "record_liquidity_budget",
          "record_fund_tax_statement")
LAKH, CRORE = 100_000, 10_000_000


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, md.DiligenceError, illiquidity.IlliquidityError, GatewayError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:170]}")
    except HTTPException as e:
        ok = all(c.lower() in str(e.detail).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused {e.status_code} - {str(e.detail)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def states(found: list[dict]) -> dict:
    return {c["key"]: c["state"] for c in found}


# -- Pure ---------------------------------------------------------------------------------------------------------------

def pure() -> None:
    today = date(2026, 11, 28)
    t = lambda v: {"value": v, "document": "d", "as_of": "2026-11-01"}  # noqa: E731

    print("\n=== PMS fee terms against the caps on file ===")
    check("nothing stated is not assessed, never a pass", set(states(md.checks("pms", {}, today)).values()), {"not_assessed"})
    within = {"minimum_amount": t(50 * LAKH), "upfront_fee_pct": t(0.0), "operating_expense_pct": t(0.5), "exit_load_pct": t([3.0, 2.0, 1.0]),
              "performance_fee_pct": t(10.0), "high_water_mark": t(True), "direct_onboarding": t(True)}
    check("at every cap, within", set(states(md.checks("pms", within, today)).values()), {"pass"})
    over = {"minimum_amount": t(25 * LAKH), "upfront_fee_pct": t(1.0), "operating_expense_pct": t(0.51), "exit_load_pct": t([3.0, 2.5]),
            "performance_fee_pct": t(10.0), "high_water_mark": t(False), "direct_onboarding": t(False)}
    check("over each cap, flagged", set(states(md.checks("pms", over, today)).values()), {"fail"})
    said = {c["key"]: c["detail"] for c in md.checks("pms", over, today)}
    check("the flag names the figure and the cap", ("year 2: 2.50% over 2.00%" in said["exit_load"], "cap is 0.50%" in said["opex"]), (True, True))
    check("the operating expense and exit load readings are the agreement checks' own",
          (said["opex"], said["exit_load"]), (pms.opex_against_cap(0.0051, today)[1], pms.exit_load_against_caps([0.03, 0.025], today)[1]))
    check("a performance fee with no word on the high-water mark is not assessed",
          states(md.checks("pms", {"performance_fee_pct": t(10.0)}, today))["performance_fee"], "not_assessed")
    check("a stated absence of fee or load passes",
          [states(md.checks("pms", {"performance_fee_pct": t(0.0), "exit_load_pct": t([])}, today))[k]
           for k in ("performance_fee", "exit_load")], ["pass", "pass"])
    check("each check names a law figure with its source",
          [c["source"] for c in md.checks("pms", over, today) if c["source"] not in law_figures.VERSIONS], [])

    print("\n=== AIF ===")
    got = md.checks("aif", {"minimum_amount": t(CRORE), "management_fee_pct": t(2.0), "performance_fee_pct": t(20.0)}, today)
    check("the minimum against its row, and no fee cap invented", states(got), {"minimum": "pass", "fees": "no_cap"})
    check("below the minimum is flagged", states(md.checks("aif", {"minimum_amount": t(50 * LAKH)}, today))["minimum"], "fail")
    groups = md.groups_view("aif", {})
    check("every memorandum group is listed as not on file", [(g["group"], g["state"]) for g in groups],
          [("fees", "not_on_file"), ("drawdown", "not_on_file"), ("gate", "not_on_file"), ("valuation", "not_on_file"), ("tenure", "not_on_file")])

    print("\n=== Returns and dispersion as stated ===")
    got = md.parse_periods([{"period": "3 years", "return_pct": "12.5"}, {"period": "1y", "return_pct": -4, "benchmark_pct": 2}], benchmark="An index")
    check("periods in order, figures as given", [(p["period"], p["return_pct"], p["benchmark_pct"]) for p in got],
          [("1y", -4.0, 2.0), ("3y", 12.5, None)])
    for label, call, words in (
        ("a benchmark figure with no benchmark named", lambda: md.parse_periods([{"period": "1y", "return_pct": 1, "benchmark_pct": 2}], benchmark=None), "name"),
        ("a period with no figure", lambda: md.parse_periods([{"period": "1y"}], benchmark=None), "return_pct"),
        ("a period twice", lambda: md.parse_periods([{"period": "1y", "return_pct": 1}, {"period": "1 year", "return_pct": 2}], benchmark=None), "twice"),
        ("an unknown period", lambda: md.parse_periods([{"period": "ytd", "return_pct": 1}], benchmark=None), "one of"),
        ("dispersion with one end only", lambda: md.parse_dispersion([{"period": "1y", "highest_pct": 20}]), "lowest"),
        ("lowest above highest", lambda: md.parse_dispersion([{"period": "1y", "highest_pct": 1, "lowest_pct": 2}]), "above"),
        ("a median outside the range", lambda: md.parse_dispersion([{"period": "1y", "highest_pct": 5, "lowest_pct": 1, "median_pct": 9}]), "between"),
    ):
        try:
            call()
            check(label, "accepted", "refused")
        except md.DiligenceError as e:
            check(label, words in str(e).lower(), True)


# -- The database ---------------------------------------------------------------------------------------------------------

async def count(s, model, *where) -> int:
    return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar()


async def db_checks() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await scenario(s)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await seed_checks(s)
    finally:
        await db.dispose()


async def scenario(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="Oak", slug="oak-md", base_currency="INR", jurisdiction="IN", settings={})
    other = Firm(id=uuid.uuid4(), name="Elm", slug="elm-md", base_currency="INR", jurisdiction="IN", settings={})
    kiwi = Firm(id=uuid.uuid4(), name="Kiwi", slug="kiwi-md", base_currency="NZD", jurisdiction="NZ", settings={})
    s.add_all([firm, other, kiwi])
    await s.flush()
    today = firm_time.today(firm)
    users: dict = {}

    def user(name, role, f=None):
        u = User(id=uuid.uuid4(), firm_id=(f or firm).id, email=f"{uuid.uuid4().hex}@x.test", full_name=name, role=role,
                 hashed_password="x", is_active=True)
        s.add(u)
        users[name] = u
        return u

    ann, pat = user("Ann Adviser", R.ADVISER), user("Pat Para", R.PARAPLANNER)
    rita, pia = user("Rita Research", R.RESEARCH_CIO), user("Pia Manager", R.PORTFOLIO_TEAM)
    cora, opal = user("Cora Compliance", R.COMPLIANCE), user("Opal Ops", R.OPERATIONS)
    bea, adam, cleo = user("Bea Branch", R.BRANCH_LEADER), user("Adam Admin", R.ADMIN), user("Cleo Client", R.CLIENT)
    elm_rita, elm_ann = user("Elm Research", R.RESEARCH_CIO, other), user("Elm Adviser", R.ADVISER, other)
    kim, kay = user("Kim Research", R.RESEARCH_CIO, kiwi), user("Kay Adviser", R.ADVISER, kiwi)
    await s.flush()

    def ex(u):
        return ToolExecutors(s, u.id, u.role, u.firm_id)

    async def home(name, f=None):
        h = Household(id=uuid.uuid4(), firm_id=(f or firm).id, name=name)
        s.add(h)
        await s.flush()
        p = Person(id=uuid.uuid4(), firm_id=h.firm_id, household_id=h.id, full_name=f"{name} Holder")
        s.add(p)
        await s.flush()
        return h, p

    alpha, alma = await home("Alpha")
    beta, ben = await home("Beta")
    theirs, _ = await home("Elm Home", other)
    abroad, _ = await home("Abroad", kiwi)
    shelf_inst = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="PMS1", name="Invented Strategy Product", asset_class="equity",
                            currency="INR", values_tags={})
    s.add(shelf_inst)
    await s.flush()
    s.add(ProductDecision(created_at=utcnow(), firm_id=firm.id, instrument_id=shelf_inst.id, status="approved", rationale="r", document="d",
                          reviewed_on=today, category="pms", decided_by="r", decided_by_role="research_cio"))
    await s.commit()
    research, manager, compliance, adviser = ex(rita), ex(pia), ex(cora), ex(ann)

    print("\n=== Registration, roles and pages ===")
    check("seven tools", [k for k in (*READS, *WRITES) if k not in TOOLS], [])
    check("the writes stop for a Confirm", [TOOLS[k].change_state == ToolChangeState.PAUSE_FOR_CONFIRMATION for k in WRITES], [True] * 5)
    check("the reads change nothing", [TOOLS[k].change_state == ToolChangeState.NO for k in READS], [True] * 2)
    check("no client tool and no client reader",
          [k for k in (*READS, *WRITES) if k in CLIENT_TOOLS or R.CLIENT in TOOLS[k].roles_required], [])
    check("who writes", {k: sorted(r.value for r in TOOLS[k].roles_required) for k in WRITES}, {
        "record_manager_diligence": ["portfolio_team", "research_cio"], "record_manager_returns": ["portfolio_team", "research_cio"],
        "verify_manager_returns": ["compliance", "portfolio_team", "research_cio"], "record_liquidity_budget": ["adviser"],
        "record_fund_tax_statement": ["adviser", "compliance", "operations", "paraplanner"]})
    check("the tools and the modules agree on who writes",
          (TOOLS["record_manager_diligence"].roles_required == md.RECORDERS, TOOLS["verify_manager_returns"].roles_required == md.VERIFIERS,
           TOOLS["record_liquidity_budget"].roles_required == illiquidity.BUDGET_RECORDERS,
           TOOLS["record_fund_tax_statement"].roles_required == illiquidity.STATEMENT_RECORDERS), (True, True, True, True))
    check("each read leads somewhere", [k for k in READS if k not in follow_ups.FOLLOWS], [])
    check("the routes only read", {m for r in api.router.routes for m in r.methods}, {"GET"})
    await refused("a client reads no diligence route", api.ShelfReaderDep.dependency(user=cleo), "insufficient")
    await refused("nor the budget route", api.BudgetReaderDep.dependency(user=cleo), "insufficient")
    await refused("research reads no client's budget", api.BudgetReaderDep.dependency(user=rita), "insufficient")
    check("the client's own view reads none of it",
          [w for w in ("manager_diligence", "illiquidity", "liquidity_budget")
           if w in (ROOT / "backend/app/aurea_core/client_view.py").read_text(encoding="utf-8")], [])
    check("the open view tool says where each is, once",
          [TOOLS["open_view"].description.count(w) for w in ("PMS and AIF manager diligence", "tab illiquid")], [1, 1])
    front = ROOT / "frontend"
    renderer = (front / "app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (front / "lib/paneViews.ts").read_text(encoding="utf-8")
    check("each tool draws a card and opens its view",
          [k for k in (*READS, *WRITES) if f'case "{k}":' not in renderer or f'case "{k}":' not in panes], [])
    cards = "".join((front / "app/workspace/components/artifacts" / f).read_text(encoding="utf-8")
                    for f in ("ManagerDiligenceCard.tsx", "IlliquidityCard.tsx"))
    check("the cards carry their test ids", [w for w in (
        "diligence-card", "diligence-product", "diligence-check", "diligence-terms", "diligence-returns", "diligence-return-state",
        "diligence-dispersion", "illiquidity-card", "illiquidity-budget", "illiquidity-commitment", "illiquidity-memorandum",
        "illiquidity-tax-statement", "CounselChip") if w not in cards], [])
    check("B-555: the legal figures are listed by their own label, never the raw key",
          ("{f.label}</span>" in cards, "f.key.replace" in cards), (True, False))
    check("B-555: and each figure the card lists has a label to show",
          [k for k in md.PMS_LAW + md.AIF_LAW + md.SIF_LAW if not law_figures.get(k, today).label.strip() or k in law_figures.get(k, today).label], [])
    check("the shelf and the advice file show them",
          ("DiligenceSection" in (front / "components/views/ProductsView.tsx").read_text(encoding="utf-8"),
           "advice-tab-illiquid" in (front / "components/views/AdviceFileView.tsx").read_text(encoding="utf-8")), (True, True))
    check("the research file no longer says it is unbuilt",
          "(B-447)" in (ROOT / "backend/app/aurea_core/research_file.py").read_text(encoding="utf-8"), False)
    keys = set(md.PMS_LAW + md.AIF_LAW + list(illiquidity.TAX_RULE.values()))
    check("every figure read is on the anchor map", sorted(keys - set(anchor_map.KEYS)), [])

    print("\n=== A manager's terms: only what a document states ===")
    base = {"kind": "pms", "manager": "Invented Capital", "product": "Invented Focus", "document": "Disclosure document, filed",
            "as_of": (today - timedelta(days=60)).isoformat()}
    terms = {**base, "minimum_amount": 50 * LAKH, "upfront_fee_pct": 0, "performance_fee_pct": 15, "high_water_mark": True,
             "exit_load_pct": "4, 2, 1", "symbol": "PMS1"}
    for label, change, words in (
        ("no document", {"document": ""}, ("document",)),
        ("a date ahead", {"as_of": (today + timedelta(days=1)).isoformat()}, ("future",)),
        ("a fund's term on a PMS", {"gate_terms": "A quarter of units"}, ("records no",)),
        ("a category on a PMS", {"category": "aif_2"}, ("category",)),
        ("a fee that is no figure", {"upfront_fee_pct": "low"}, ("number",)),
        ("four years of exit load", {"exit_load_pct": "4,3,2,1"}, ("first three years",)),
    ):
        await refused(label, research.preview_change("record_manager_diligence", {**terms, **change}), *words)
    await refused("nothing stated", research.preview_change("record_manager_diligence", base), "at least one term")
    await refused("a fund with no category",
                  research.preview_change("record_manager_diligence", {**base, "kind": "aif", "minimum_amount": CRORE}), "category")
    await refused("a shelf product in another category",
                  research.preview_change("record_manager_diligence", {**base, "kind": "aif", "category": "aif_2", "symbol": "PMS1",
                                                                       "minimum_amount": CRORE}), "on the shelf as")
    for who in (ann, cora, bea, opal):
        await refused(f"{who.full_name} records no terms", ex(who).preview_change("record_manager_diligence", terms), "research team")
    await refused("nothing outside India", ex(kim).preview_change("record_manager_diligence", {**base, "minimum_amount": 1}), "indian firm")
    card = {r["label"]: r["value"] for r in (await research.preview_change("record_manager_diligence", terms))["rows"]}
    check("the card names the figures and how they read",
          (card["Exit load by year"], card["Reads: Exit load within the caps"].startswith("Flagged: year 1: 4.00% over 3.00%"),
           card["Reads: Operating expenses within the cap"].startswith("Not assessed"), card["On the shelf as"]),
          ("year 1 4%, year 2 2%, year 3 1%", True, True, "PMS1"))
    check("a card writes nothing", (await count(s, ManagerDiligence), await count(s, LedgerEntry)), (0, 0))

    async def pend(who, tool_key, tool_inputs):
        thread = Thread(id=uuid.uuid4(), firm_id=who.firm_id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=who.id)
        s.add(thread)
        await s.flush()
        msg = ThreadMessage(thread_id=thread.id, role=MessageRole.ASTRA, text="", suggestions=[])
        s.add(msg)
        await s.flush()
        call = ToolCall(message_id=msg.id, tool_key=tool_key, inputs=dict(tool_inputs))
        s.add(call)
        await s.flush()
        action = PendingAction(thread_id=thread.id, tool_call_id=call.id, confirmation_text="?", requires_user_id=who.id)
        s.add(action)
        await s.commit()
        return action.id

    async def confirm(who, tool_key, tool_inputs, yes=True):
        action = await pend(who, tool_key, tool_inputs)
        result = await Gateway(s, who.id, who.role, who.firm_id).confirm_pending_action(action, yes)
        for obj in (firm, other, kiwi, alpha, beta, theirs, abroad, alma, ben, shelf_inst, *users.values()):
            await s.refresh(obj)
        return action, result

    await confirm(rita, "record_manager_diligence", terms, yes=False)
    check("Not now writes nothing", await count(s, ManagerDiligence), 0)
    action, done = await confirm(rita, "record_manager_diligence", terms)
    check("confirmed once", (done["status"], await count(s, ManagerDiligence)), ("confirmed", 1))
    await refused("a second Confirm runs nothing", Gateway(s, rita.id, rita.role, firm.id).confirm_pending_action(action, True), "already")
    for obj in (firm, shelf_inst, *users.values()):
        await s.refresh(obj)
    await refused("the same document twice", research.preview_change("record_manager_diligence", terms), "already on file")

    seen = (await adviser.read_manager_diligence({}))["products"][0]
    check("flags and gaps as recorded", (seen["flags"], seen["symbol"], states(seen["checks"])["opex"], seen["demonstration"]),
          (["Exit load within the caps"], "PMS1", "not_assessed", False))
    check("no returns on file is not assessed, and dispersion is not provided",
          (seen["returns"], seen["dispersion"]["state"], seen["dispersion"]["asked_on"]), (None, "not_provided", None))

    await manager.record_manager_diligence({**base, "document": "Amended annexure, filed", "as_of": (today - timedelta(days=5)).isoformat(),
                                            "exit_load_pct": "2, 1", "operating_expense_pct": 0.4})
    seen = (await adviser.read_manager_diligence({"product": "invented focus"}))["products"][0]
    by_term = {t["term"]: t for g in seen["groups"] for t in g["terms"]}
    check("a later document stands for what it states, and the rest stays",
          (seen["flags"], by_term["exit_load_pct"]["document"], by_term["performance_fee_pct"]["document"], len(seen["documents"])),
          ([], "Amended annexure, filed", "Disclosure document, filed", 2))
    older = {**base, "document": "Old term sheet, filed", "as_of": (today - timedelta(days=400)).isoformat(), "exit_load_pct": "5",
             "direct_onboarding": True}
    card = {r["label"]: r["value"] for r in (await research.preview_change("record_manager_diligence", older))["rows"]}
    check("an older document's card says the later term stays", "it stays" in card["Exit load by year on file"], True)
    await research.record_manager_diligence(older)
    seen = (await adviser.read_manager_diligence({"product": "invented focus"}))["products"][0]
    check("an older document adds only what nothing later states",
          (seen["flags"], states(seen["checks"])["direct_onboarding"], await count(s, ManagerDiligence)), ([], "pass", 3))

    print("\n=== An AIF's memorandum terms ===")
    fund = {"kind": "aif", "manager": "Invented Private Managers", "product": "Invented Private Fund II", "category": "Category II",
            "document": "Private placement memorandum, filed", "as_of": (today - timedelta(days=200)).isoformat(),
            "minimum_amount": CRORE, "structure": "close ended", "drawdown_notice_days": 15, "gate_terms": "none",
            "valuation_frequency": "half yearly", "valuer": "An invented independent valuer", "management_fee_pct": 2}
    await research.record_manager_diligence(fund)
    seen = (await adviser.read_manager_diligence({"kind": "aif"}))["products"][0]
    groups = {g["group"]: g for g in seen["groups"]}
    said = {t["term"]: t["said"] for g in seen["groups"] for t in g["terms"]}
    check("drawdown, gate and valuation as the memorandum states them; tenure not on file",
          (said["drawdown_notice_days"], said["gate_terms"], said["structure"], said["valuation_frequency"], groups["tenure"]["state"]),
          ("15", "Document states none", "Close ended", "Half yearly", "not_on_file"))
    check("a gate stated as none reads differently from one not on file",
          (groups["gate"]["state"], seen["category_label"], states(seen["checks"])["fees"]), ("on_file", "Category II", "no_cap"))
    await refused("a later record cannot change the category",
                  research.preview_change("record_manager_diligence", {**fund, "document": "Another", "category": "aif_3"}), "on file as category ii")

    print("\n=== Returns: recorded as stated, unverified ===")
    figures = {"kind": "pms", "manager": "Invented Capital", "product": "Invented Focus", "document": "Manager's performance annexure",
               "document_date": (today - timedelta(days=10)).isoformat(), "basis": "twrr", "fee_basis": "net",
               "period_end": (today - timedelta(days=40)).isoformat(), "benchmark": "An invented index",
               "returns": [{"period": "1y", "return_pct": 11.2, "benchmark_pct": 9.4}, {"period": "3y", "return_pct": 13.1}]}
    for label, change, words in (
        ("no basis", {"basis": None}, ("basis",)),
        ("TWRR for a fund", {"kind": "aif", "manager": "Invented Private Managers", "product": "Invented Private Fund II"}, ("portfolio manager's format",)),
        ("no end date", {"period_end": None}, ("run to",)),
        ("figures after the document", {"period_end": today.isoformat()}, ("after its own",)),
        ("nothing at all", {"returns": None, "basis": None, "benchmark": None}, ("give the returns",)),
        ("dispersion both given and withheld", {"dispersion": [{"period": "1y", "highest_pct": 14, "lowest_pct": 6}],
                                                "dispersion_asked_on": today.isoformat()}, ("not both",)),
    ):
        await refused(label, research.preview_change("record_manager_returns", {**figures, **change}), *words)
    await refused("an adviser records no returns", adviser.preview_change("record_manager_returns", figures), "research team")
    card = {r["label"]: r["value"] for r in (await research.preview_change("record_manager_returns", figures))["rows"]}
    check("the card says unverified and not for a client, and dispersion not provided",
          (card["Reads as"].startswith("Unverified: not for a client"), card["Dispersion across accounts"]), (True, "Not provided"))
    check("and writes nothing", await count(s, ManagerReturns), 0)
    _, done = await confirm(rita, "record_manager_returns", figures)
    check("recorded once", (done["status"], await count(s, ManagerReturns)), ("confirmed", 1))
    told = (await adviser.read_manager_diligence({"product": "invented focus"}))
    seen = told["products"][0]
    check("unverified TWRR is labelled and not for a client",
          (seen["returns"]["state"], seen["returns"]["state_label"], seen["returns"]["client_may_be_told"], seen["returns"]["verification"]),
          ("unverified", "Unverified", False, None))
    check("and the conversation is told so",
          all(w in told["message"] for w in ("UNVERIFIED", "Do not state these figures to a client", "not provided")), True)
    rid = seen["returns"]["id"]

    print("\n=== Verification: a second person, another source ===")
    verify = {"returns_id": rid, "checked_against": "The published figure for the approach (invented)", "checked_on": today.isoformat(),
              "document": "Check note, filed"}
    await refused("not the one who recorded them", research.preview_change("verify_manager_returns", verify), "second person")
    await refused("not an adviser", adviser.preview_change("verify_manager_returns", verify), "compliance verifies")
    await refused("not against the document itself",
                  compliance.preview_change("verify_manager_returns", {**verify, "checked_against": "Manager's performance annexure"}), "other than")
    await refused("a withdrawal with nothing to withdraw",
                  compliance.preview_change("verify_manager_returns", {**verify, "state": "withdrawn", "note": "It was wrong"}), "no verification")
    await refused("a check before the figures' end",
                  compliance.preview_change("verify_manager_returns", {**verify, "checked_on": (today - timedelta(days=60)).isoformat()}), "before the date")
    await refused("another firm's record", ex(elm_rita).preview_change("verify_manager_returns", verify), "no record")
    await manager.preview_change("verify_manager_returns", verify)
    check("a card verifies nothing", await count(s, ReturnsVerification), 0)
    _, done = await confirm(cora, "verify_manager_returns", verify)
    seen = (await adviser.read_manager_diligence({"product": "invented focus"}))["products"][0]
    check("verified, with who and against what",
          (done["status"], seen["returns"]["state"], seen["returns"]["client_may_be_told"], seen["returns"]["verification"]["by"],
           seen["returns"]["verification"]["checked_against"]),
          ("confirmed", "verified", True, cora.email, verify["checked_against"]))
    await refused("not twice", manager.preview_change("verify_manager_returns", verify), "already verified")
    await refused("withdrawing needs why", compliance.preview_change("verify_manager_returns", {**verify, "state": "withdrawn"}), "note")
    await manager.verify_manager_returns({**verify, "state": "withdrawn", "note": "The published figure was restated"})
    seen = (await adviser.read_manager_diligence({"product": "invented focus"}))["products"][0]
    check("withdrawn reads unverified again, both rows kept",
          (seen["returns"]["state"], seen["returns"]["client_may_be_told"], await count(s, ReturnsVerification)), ("unverified", False, 2))

    model = {**figures, "basis": "model", "document": "Marketing deck", "document_date": today.isoformat(),
             "period_end": (today - timedelta(days=10)).isoformat()}
    await research.record_manager_returns(model)
    seen = (await adviser.read_manager_diligence({"product": "invented focus"}))["products"][0]
    check("later model figures read as not the regulator's format, the earlier kept",
          (seen["returns"]["state"], seen["returns"]["client_may_be_told"], [r["state"] for r in seen["returns_history"]]),
          ("not_regulator_format", False, ["unverified"]))
    await refused("and cannot be verified", compliance.preview_change("verify_manager_returns", {**verify, "returns_id": seen["returns"]["id"]}),
                  "not sebi-format twrr")
    await research.record_manager_returns({"kind": "pms", "manager": "Invented Capital", "product": "Invented Focus",
                                           "document": "Reply to our request", "document_date": today.isoformat(),
                                           "dispersion_asked_on": today.isoformat()})
    seen = (await adviser.read_manager_diligence({"product": "invented focus"}))["products"][0]
    check("asked and not given is not provided, with the day", (seen["dispersion"]["state"], seen["dispersion"]["asked_on"]),
          ("not_provided", today.isoformat()))
    await research.record_manager_returns({"kind": "pms", "manager": "Invented Capital", "product": "Invented Focus",
                                           "document": "Dispersion sheet", "document_date": today.isoformat(),
                                           "period_end": (today - timedelta(days=10)).isoformat(),
                                           "dispersion": [{"period": "1y", "highest_pct": 18.5, "lowest_pct": 4.0, "median_pct": 11, "accounts": 140}]})
    seen = (await adviser.read_manager_diligence({"product": "invented focus"}))["products"][0]
    row = seen["dispersion"]["rows"][0]
    check("dispersion as the manager states it, with its spread",
          (seen["dispersion"]["state"], row["highest_pct"], row["lowest_pct"], row["spread_pct"], row["accounts"], seen["returns"]["basis"]),
          ("provided", 18.5, 4.0, 14.5, 140, "model"))
    check("nothing from another firm", (await ex(elm_rita).read_manager_diligence({}))["products"], [])

    print("\n=== AIF commitments against the budget ===")
    from app.aurea_core import india_agreements as ag

    async def commit(person, fund_name, amount, category="aif_2"):
        await ag.record_commitment(s, firm, R.OPERATIONS, by="ops", person_id=person.id, fund_name=fund_name, category=category,
                                   commitment=amount, committed_on=today - timedelta(days=100), document="Contribution agreement")

    await commit(alma, "invented private  fund ii", 1.5 * CRORE)
    await commit(alma, "Invented Long Short Fund", CRORE, "aif_3")
    first = (await s.execute(select(AifCommitment).where(AifCommitment.fund_name == "invented private fund ii"))).scalars().one()
    view = await ag.record_drawdown(s, firm, R.OPERATIONS, by="ops", commitment_id=first.id, amount=40 * LAKH,
                                    notice_on=today - timedelta(days=50), due_on=today - timedelta(days=20), document="Notice 1")
    draw = next(d for c in view["aif"] for d in c["drawdowns"])
    await ag.record_payment(s, firm, R.OPERATIONS, by="ops", drawdown_id=draw["drawdown_id"], amount=25 * LAKH,
                            paid_on=today - timedelta(days=19), document="Bank advice")
    await s.commit()
    got = await adviser.read_liquidity_budget({"household_id": str(alpha.id)})
    check("commitments sum to what is on file, with calls and payments",
          [got["totals"][k] for k in ("count", "commitment", "called", "paid", "uncalled", "unpaid", "overdue")],
          [2, 2.5 * CRORE, 40 * LAKH, 25 * LAKH, 2.1 * CRORE, 15 * LAKH, 1])
    check("no budget is not assessed", (got["budget"]["on_file"], got["budget"]["state"], got["budget"]["limit"],
                                         "not assessed" in got["message"]), (False, "not_assessed", None, True))
    memo = {c["fund"]: c["memorandum"] for c in got["commitments"]}
    check("a fund's memorandum terms are matched on its name, another's are not on file",
          (memo["invented private fund ii"]["state"], memo["Invented Long Short Fund"]["state"],
           {g["state"] for g in memo["Invented Long Short Fund"]["groups"]}), ("on_file", "not_on_file", {"not_on_file"}))

    budget = {"household_id": str(alpha.id), "amount": 3 * CRORE, "document": "Liquidity note signed by the client",
              "accepted_on": (today - timedelta(days=90)).isoformat()}
    for label, change, words in (
        ("both an amount and a share", {"share_pct": 10}, ("one of the two",)),
        ("neither", {"amount": None}, ("one of the two",)),
        ("no document", {"document": ""}, ("document",)),
        ("accepted ahead", {"accepted_on": (today + timedelta(days=1)).isoformat()}, ("future",)),
        ("another firm's household", {"household_id": str(theirs.id)}, ("not in this firm",)),
    ):
        await refused(label, adviser.preview_change("record_liquidity_budget", {**budget, **change}), *words)
    for who in (pat, cora, pia, opal):
        await refused(f"{who.full_name} records no budget", ex(who).preview_change("record_liquidity_budget", budget), "adviser")
    await refused("nothing outside India", ex(kay).preview_change("record_liquidity_budget", {**budget, "household_id": str(abroad.id)}), "indian firm")
    await refused("research reads no client's budget", research.read_liquidity_budget({"household_id": str(alpha.id)}), "read by")
    card = {r["label"]: r["value"] for r in (await adviser.preview_change("record_liquidity_budget", budget))["rows"]}
    check("the card reads the commitments against it", (card["Reads"].startswith("Within"), card["Version"]), (True, "1"))
    check("and writes nothing", await count(s, LiquidityBudget), 0)
    _, done = await confirm(ann, "record_liquidity_budget", budget)
    got = await adviser.read_liquidity_budget({"household_id": str(alpha.id)})
    check("within the budget, with the headroom", (done["status"], got["budget"]["state"], got["budget"]["headroom"]), ("confirmed", "within", 50 * LAKH))

    terms_more = {"person_id": str(alma.id), "fund_name": "Invented Third Fund", "category": "aif_1", "commitment": CRORE,
                  "committed_on": today.isoformat(), "document": "Contribution agreement"}
    card = {r["label"]: r["value"] for r in (await ex(opal).preview_change("record_aif_commitment", terms_more))["rows"]}
    check("the commitment's card says it would pass the budget, and blocks nothing",
          card["Illiquidity budget"].startswith("Over budget by") and "Nothing is blocked" in card["Illiquidity budget"], True)
    _, done = await confirm(opal, "record_aif_commitment", terms_more)
    got = await adviser.read_liquidity_budget({"household_id": str(alpha.id)})
    check("it is recorded all the same, and shown over",
          (done["status"], got["totals"]["count"], got["budget"]["state"], got["budget"]["over_by"], "Over budget by" in done["result"]["message"]),
          ("confirmed", 3, "over", 50 * LAKH, True))

    await refused("a budget cannot be backdated before the one standing",
                  adviser.preview_change("record_liquidity_budget", {**budget, "accepted_on": (today - timedelta(days=95)).isoformat()}), "not accepted before")
    await adviser.record_liquidity_budget({"household_id": str(alpha.id), "share_pct": 20, "document": "Revised note",
                                           "accepted_on": today.isoformat()})
    got = await adviser.read_liquidity_budget({"household_id": str(alpha.id)})
    check("a share with no financial assets on file is not assessed, the earlier version kept",
          (got["budget"]["version"], got["budget"]["state"], "financial assets" in got["budget"]["reason"], len(got["history"])),
          (2, "not_assessed", True, 2))
    mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=alma.id, name="Alpha mandate", mandate_type="advisory", suitability={},
                      constraints={})
    s.add(mandate)
    await s.flush()
    from app.models.graph import Account

    s.add(Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="Alpha account", currency="INR", cash_balance=20 * CRORE))
    await s.commit()
    got = await adviser.read_liquidity_budget({"household_id": str(alpha.id)})
    check("a share is read against financial assets on file",
          (got["budget"]["financial_assets"], got["budget"]["limit"], got["budget"]["state"]), (20 * CRORE, 4 * CRORE, "within"))

    await commit(ben, "Invented Private Fund II", CRORE)
    await s.commit()
    book = await ex(bea).read_liquidity_budget({})
    check("the firm's list: who is over, who has no budget",
          ([(h["household"], h["budget"]["state"]) for h in book["households"]], book["counts"]["no_budget"]),
          ([("Beta", "not_assessed"), ("Alpha", "within")], 1))
    check("another firm sees none", (await ex(elm_ann).read_liquidity_budget({}))["households"], [])
    check("outside India says so", (await ex(kay).read_liquidity_budget({}))["applies"], False)

    print("\n=== A fund tax statement, as recorded ===")
    long_short = (await s.execute(select(AifCommitment).where(AifCommitment.fund_name == "Invented Long Short Fund"))).scalars().one()
    start = today.year if today.month >= 4 else today.year - 1
    year = f"{start - 1}-{start % 100:02d}"
    paper = {"commitment_id": str(long_short.id), "tax_year": year, "statement": "Annual tax statement (invented)",
             "issued_on": (today - timedelta(days=30)).isoformat(), "document": "Statement, filed", "tax_paid_by_fund": 3 * LAKH,
             "income": [{"head": "short_term_gain", "amount": 8 * LAKH}, {"head": "dividend", "amount": 50000}]}
    for label, change, words in (
        ("no figure", {"tax_paid_by_fund": None, "income": None}, ("at least one figure",)),
        ("a year not begun", {"tax_year": f"{start + 1}-{(start + 2) % 100:02d}"}, ("not begun",)),
        ("a year written otherwise", {"tax_year": "2025"}, ("written like",)),
        ("an unknown head", {"income": [{"head": "salary", "amount": 1}]}, ("head is one of",)),
        ("tax below nothing", {"tax_paid_by_fund": -1}, ("between",)),
        ("no such commitment", {"commitment_id": str(uuid.uuid4())}, ("no such",)),
    ):
        await refused(label, adviser.preview_change("record_fund_tax_statement", {**paper, **change}), *words)
    await refused("the portfolio team records none", manager.preview_change("record_fund_tax_statement", paper), "recorded by")
    card = {r["label"]: r["value"] for r in (await ex(pat).preview_change("record_fund_tax_statement", paper))["rows"]}
    check("the card shows the figures, what is not stated and the unreviewed rule",
          (card["Tax deducted"], "fund level" in card["Rule, unreviewed"], "Short-term capital gain" in card), ("Not stated", True, True))
    holdings, orders = await count(s, Holding), await count(s, Order)
    _, done = await confirm(pat, "record_fund_tax_statement", paper)
    got = await adviser.read_liquidity_budget({"household_id": str(alpha.id)})
    mine = next(c for c in got["commitments"] if c["fund"] == "Invented Long Short Fund")
    statement = mine["tax_statements"][0]
    check("kept as stated, nothing worked out",
          (done["status"], statement["tax_paid_by_fund"], statement["tax_deducted"], [(i["head"], i["amount"]) for i in statement["income"]],
           mine["tax_rule"]),
          ("confirmed", 3 * LAKH, None, [("short_term_gain", 8 * LAKH), ("dividend", 50000)], "in_aif_cat3_tax_rule"))
    from app.aurea_core import counsel_review

    await counsel_review.annotate(s, firm, got)
    check("the rules beside it read not reviewed",
          sorted((f["key"], f["counsel"]["state"], f["source"].startswith("ASSUMED")) for f in got["law"]),
          [("in_aif_cat3_tax_rule", "not_reviewed", True), ("in_aif_pass_through_rule", "not_reviewed", True)])
    check("and the conversation is told it is as stated and unreviewed",
          all(w in done["result"]["message"] for w in ("as stated", "unreviewed until counsel", "No tax figure anywhere else changes")), True)
    check("no holding or order changed", (await count(s, Holding), await count(s, Order)), (holdings, orders))
    await refused("the same statement twice", adviser.preview_change("record_fund_tax_statement", paper), "already on file")
    await refused("an earlier one does not stand over it",
                  adviser.preview_change("record_fund_tax_statement", {**paper, "issued_on": (today - timedelta(days=40)).isoformat()}), "never an earlier")
    await adviser.record_fund_tax_statement({**paper, "issued_on": today.isoformat(), "tax_paid_by_fund": 4 * LAKH})
    got = await adviser.read_liquidity_budget({"household_id": str(alpha.id)})
    statement = next(c for c in got["commitments"] if c["fund"] == "Invented Long Short Fund")["tax_statements"][0]
    check("a revised statement stands, the earlier kept", (statement["tax_paid_by_fund"], statement["earlier"], await count(s, FundTaxStatement)),
          (4 * LAKH, 1, 2))
    events = set((await s.execute(select(LedgerEntry.event_type).where(LedgerEntry.firm_id == firm.id))).scalars().all())
    check("each write is on the ledger", {"manager_diligence_recorded", "manager_returns_recorded", "manager_returns_verification",
                                          "liquidity_budget_recorded", "fund_tax_statement_recorded"} <= events, True)

    print("\n=== Open view ===")
    seen_turn = [{"result": {"household_id": str(alpha.id)}}]
    opened = await adviser.open_view({"view": "advice_file", "tab": "illiquid", "household_id": str(alpha.id)}, turn=seen_turn)
    check("the illiquidity tab opens on one client", opened["view"], f"/studio/advice-file?tab=illiquid&household={alpha.id}")
    check("or on every client",
          (await adviser.open_view({"view": "advice_file", "tab": "illiquid"}))["view"], "/studio/advice-file?tab=illiquid")
    await refused("an id no tool returned", adviser.open_view({"view": "advice_file", "tab": "illiquid", "household_id": str(alpha.id)}),
                  "did not come from a tool")
    await refused("not outside India", ex(kay).open_view({"view": "advice_file", "tab": "illiquid"}), "indian firm")
    check("the products view is the shelf", OPEN_VIEWS["products"][0], "/studio/products")


async def seed_checks(s) -> None:
    print("\n=== The demonstration seed ===")
    demo = Firm(id=uuid.uuid4(), name="Demo", slug="demo-md", base_currency="INR", jurisdiction="IN", settings={"demonstration": True})
    plain = Firm(id=uuid.uuid4(), name="Plain", slug="plain-md", base_currency="INR", jurisdiction="IN", settings={})
    s.add_all([demo, plain])
    await s.flush()
    today = firm_time.today(demo)
    from app.aurea_core import india_agreements as ag

    async def household(f, name, person):
        h = Household(id=uuid.uuid4(), firm_id=f.id, name=name)
        s.add(h)
        await s.flush()
        p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name=person)
        s.add(p)
        await s.flush()
        return h, p

    await household(demo, india_program_costs.HOME, "A Mehta")
    iyers, karthik = await household(demo, "The Iyers", "Karthik Iyer")
    await ag.record_commitment(s, demo, R.OPERATIONS, by="seed: x", person_id=karthik.id, fund_name=seed_agreements.AIF_FUND,
                               category="aif_2", commitment=1.5 * CRORE, committed_on=today - timedelta(days=200), document="Agreement")
    report: list[str] = []
    check("four records: the bank's terms and its unanswered request, the fund's memorandum and one budget",
          (await india_diligence.add(s, demo, report), report), (4, []))
    check("a second run adds nothing", await india_diligence.add(s, demo), 0)
    view = await md.view(s, demo, role=R.RESEARCH_CIO)
    check("every product is invented and marked a demonstration",
          [(v["demonstration"], "(invented)" in v["manager"] + v["product"]) for v in view["products"]], [(True, True)] * 2)
    check("every document says it is a demonstration",
          [d["document"] for v in view["products"] for d in v["documents"] if india_diligence.SOURCE not in d["document"]], [])
    check("no return, benchmark or dispersion figure is seeded",
          ([v["returns"] for v in view["products"]], [v["dispersion"]["state"] for v in view["products"]],
           await count(s, ReturnsVerification, ReturnsVerification.firm_id == demo.id),
           await count(s, FundTaxStatement, FundTaxStatement.firm_id == demo.id)), ([None, None], ["not_provided"] * 2, 0, 0))
    bank = next(v for v in view["products"] if v["kind"] == "pms")
    check("the bank's terms read within where stated and not assessed where not",
          (states(bank["checks"])["exit_load"], states(bank["checks"])["opex"], states(bank["checks"])["upfront"], bank["dispersion"]["asked_on"] is not None),
          ("pass", "not_assessed", "not_assessed", True))
    got = await illiquidity.for_household(s, iyers.id, firm_id=demo.id, role=R.ADVISER)
    check("the one budget reads the commitment within it, and says it is a demonstration",
          (got["budget"]["state"], got["budget"]["headroom"], got["budget"]["demonstration"], got["commitments"][0]["memorandum"]["state"]),
          ("within", 50 * LAKH, True, "on_file"))

    mine = Firm(id=uuid.uuid4(), name="Demo two", slug="demo2-md", base_currency="INR", jurisdiction="IN", settings={"demonstration": True})
    s.add(mine)
    await s.flush()
    await household(mine, india_program_costs.HOME, "B Mehta")
    home, person = await household(mine, "The Iyers", "Karthik Iyer")
    await ag.record_commitment(s, mine, R.OPERATIONS, by="ops", person_id=person.id, fund_name=seed_agreements.AIF_FUND, category="aif_2",
                               commitment=1.5 * CRORE, committed_on=today - timedelta(days=200), document="Agreement")
    await md.record_terms(s, mine, R.RESEARCH_CIO, by="a person", kind="pms", manager=india_program_costs.BANK,
                          product=india_program_costs.BANK_PRODUCT, document="A person's own reading", as_of=today, upfront_fee_pct=0)
    await illiquidity.record_budget(s, mine, R.ADVISER, by="a person", household_id=home.id, amount=CRORE, accepted_on=today,
                                    document="A person's own note")
    check("only what nothing is on file for is added", await india_diligence.add(s, mine), 2)
    standing = await md.standing(s, firm_id=mine.id)
    bank = standing[("pms", md.key_of(india_program_costs.BANK), md.key_of(india_program_costs.BANK_PRODUCT))]
    check("a person's terms and budget are left as they were",
          ([r.recorded_by for r in bank.records], [float(b.amount) for b in await illiquidity.budgets(s, mine.id, home.id)]),
          (["a person"], [float(CRORE)]))
    check("a firm that is not a demonstration gets nothing", await india_diligence.add(s, plain), 0)
    for path, needle in (("seed/india_demo_backfill.py", "india_diligence.add(s, firm, diligence_skipped)"),
                         ("seed/india_demo.py", "india_diligence.add(s, firm)")):
        check(f"{path} runs it", needle in (ROOT / "backend" / path).read_text(encoding="utf-8"), True)


def main() -> int:
    pure()
    asyncio.run(db_checks())
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
