"""Prove the yearly cost by program (B-441, L200-3 India sections 4, 5 and 10): side by side in rupees for one
household, every line sourced.

  - a column's total is the sum of its lines, and every line with a figure names its document and date;
  - a line with nothing on file is "not assessed", never zero, and its column has no total: one missing expense ratio,
    no custody document, an unrecorded performance term, no cost document at all, no amount;
  - expense ratios are weighted over a stated mix, a named model or the models the mandates follow;
  - the advice fee is the household's confirmed agreement, with the fee cap beside it;
  - a performance fee is never worked out: its terms are shown;
  - a column that pays a third party is not offered under a fee-only adviser; nothing is ranked or recommended;
  - only an adviser or paraplanner records a cost document, added and never edited; a client reads none of it, and one
    firm never reads or records on another's;
  - the Confirm card names the change, refuses what recording would refuse, and writes nothing;
  - the program-selection version keeps the comparison as shown, and a later document does not change it;
  - the demonstration seed adds labelled documents once and never beside a person's.

Runs against throwaway SQLite databases.

    python -m tests.verify_program_costs
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from datetime import timedelta
from pathlib import Path

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import (billing, distribution_separation as ds, firm_time, model_governance, program_costs as pc,
                            program_selection as ps, scheme_facts)
from app.core.db import Base, utcnow
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import MarketType, UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.onboarding import FeeSchedule
from app.models.portfolio import Holding, Instrument, ModelPortfolio, TargetAllocation
from app.models.program_quote import ProgramQuote
from app.models.program_selection import ProgramSelection
from app.models.tenant import Firm

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
KEYS = ("compare_program_costs", "record_program_quote")
LAKH = 100_000
CRORE = 100 * LAKH


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, pc.CostError, ps.ProgramError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:160]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def col(view: dict, key: str) -> dict:
    """A column by its key, or the first of a program's."""
    return next(s for s in view["stacks"] if s["key"] == key or s["program"] == key and s["key"] not in ("direct", "regular"))


def line(stack: dict, name: str) -> dict:
    return next(l for l in stack["lines"] if l["line"] == name)


def summed(stack: dict) -> float:
    return round(sum(l["amount"] for l in stack["lines"] if l["state"] in ("recorded", "none_stated")), 2)


def catalogue() -> None:
    print("\n=== The tools, who holds them, and where it opens ===")
    check("comparing changes nothing", TOOLS["compare_program_costs"].change_state, ToolChangeState.NO)
    check("recording stops for a Confirm", TOOLS["record_program_quote"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
    check("compared by those who read the selection file", {r.value for r in TOOLS["compare_program_costs"].roles_required},
          {str(r) for r in ps.READERS})
    check("recorded by an adviser or paraplanner", TOOLS["record_program_quote"].roles_required, {R.ADVISER, R.PARAPLANNER})
    check("a client holds neither", [k for k in KEYS if k in CLIENT_TOOLS or k in tools_for_role(R.CLIENT)], [])
    view = (ROOT / "backend" / "app" / "aurea_core" / "client_view.py").read_text(encoding="utf-8")
    check("the client's own view reads none of it", "program_cost" in view or "program_quote" in view, False)
    route = (ROOT / "backend" / "app" / "api" / "program_selection.py").read_text(encoding="utf-8")
    check("the route is read by the selection file's readers", ('@router.get("/costs")' in route, "user: User = ReaderDep" in route.split('"/costs"', 1)[1]), (True, True))
    module = (ROOT / "backend" / "app" / "aurea_core" / "program_costs.py").read_text(encoding="utf-8")
    check("nothing in the module edits or deletes a record", any(w in module for w in ("session.delete", "setattr(", "flag_modified")), False)
    bootstrap = (ROOT / "backend" / "app" / "db_bootstrap.py").read_text(encoding="utf-8")
    check("the new column is added on a deployed database",
          "ALTER TABLE program_selection ADD COLUMN IF NOT EXISTS cost_comparison JSON" in bootstrap, True)

    front = ROOT / "frontend"
    read = lambda p: (front / p).read_text(encoding="utf-8")  # noqa: E731
    renderer, panes = read("app/workspace/components/artifacts/ArtifactRenderer.tsx"), read("lib/paneViews.ts")
    check("each tool draws a card and opens the view", [k for k in KEYS if f'case "{k}":' not in renderer or f'case "{k}":' not in panes], [])
    card = read("app/workspace/components/artifacts/ProgramCostsCard.tsx")
    check("the card shows columns, totals, what is missing and what is not offered",
          [w for w in ("program-cost-table", "program-cost-totals", "program-cost-missing", "program-cost-not-offered", "program-cost-cap")
           if w not in card], [])
    page = read("components/views/ProgramSelectionView.tsx")
    check("it sits inside the selection file, live and as kept",
          [w for w in ("ProgramCostTable", "program-costs-kept", "program-compare-costs", "program-record-quote") if w not in page], [])
    check("no menu entry of its own", "program-cost" in read("lib/nav.ts"), False)


async def build(s, licences, slug, **settings):
    firm = Firm(id=uuid.uuid4(), name=slug.title(), slug=slug, base_currency="INR", jurisdiction="IN", settings={"licences": licences, **settings})
    s.add(firm)
    await s.flush()
    return firm


def user(s, firm, name, role):
    u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{uuid.uuid4().hex}@x.test", full_name=name, role=role, hashed_password="x", is_active=True)
    s.add(u)
    return u


async def home(s, firm, name, *, cash=0, track="investment_adviser", model=None, people=1):
    """A household with one mandate a person: (household, [mandates], [accounts])."""
    h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name)
    s.add(h)
    await s.flush()
    mandates, accounts = [], []
    for n in range(people):
        p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=f"{name} Holder {n + 1}")
        s.add(p)
        await s.flush()
        m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=f"{name} mandate {n + 1}", mandate_type="advisory", suitability={},
                    constraints={"service_track": track}, model_portfolio_id=model.id if model else None)
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{name} account {n + 1}", currency="INR", cash_balance=cash)
        s.add(a)
        await s.flush()
        mandates.append(m)
        accounts.append(a)
    return h, mandates, accounts


async def schedule(s, firm, code, fee_type="flat_fee", **terms):
    row = FeeSchedule(id=uuid.uuid4(), firm_id=firm.id, code=code, name=f"Schedule {code}", fee_type=fee_type, tiers=terms.pop("tiers", []),
                      currency="INR", **terms)
    s.add(row)
    await s.flush()
    return row


async def agree(s, firm, mandate, sched, *, confirmed=True):
    await billing.activate_arrangement(
        s, firm_id=firm.id, mandate=mandate, fee_schedule_id=sched.id, billing_method="arrears", billing_frequency="quarterly",
        householding=False, effective_from=firm_time.today(firm) - timedelta(days=100), set_by="a@x", set_at=utcnow(),
        confirmed_by="c@x" if confirmed else None, confirmed_at=utcnow() if confirmed else None, source="manual")


async def db_checks() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = await build(s, ["investment_adviser", "pms_discretionary"], "oak-in")
            mfd = await build(s, ["investment_adviser", "mutual_fund_distributor"], "both-in")
            us = Firm(id=uuid.uuid4(), name="US", slug="us-c", base_currency="USD", jurisdiction="US", settings={})
            s.add(us)
            await s.flush()
            today = firm_time.today(firm)
            ann, pat = user(s, firm, "Ann Adviser", R.ADVISER), user(s, firm, "Pat Para", R.PARAPLANNER)
            cora, rita = user(s, firm, "Cora Compliance", R.COMPLIANCE), user(s, firm, "Rita Research", R.RESEARCH_CIO)
            paul = user(s, firm, "Paul Manager", R.PORTFOLIO_TEAM)
            cleo = user(s, firm, "Cleo Client", R.CLIENT)
            mira, uma = user(s, mfd, "Mira Adviser", R.ADVISER), user(s, us, "Uma Adviser", R.ADVISER)

            def fund(f, symbol, scheme, plan, cls="equity"):
                tags = {"scheme": scheme, "fund_plan": plan, "amfi_code": str(abs(hash(symbol)) % 900000 + 100000)} if scheme else {}
                i = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=symbol, name=f"{scheme or symbol} {plan or ''} Growth", asset_class=cls,
                               market_type=MarketType.PUBLIC, currency="INR", values_tags=tags)
                s.add(i)
                return i

            alpha_d, alpha_r = fund(firm, "ALPHA-D", "Alpha Fund", "direct"), fund(firm, "ALPHA-R", "Alpha Fund", "regular")
            beta_d, beta_r = fund(firm, "BETA-D", "Beta Fund", "direct", "fixed_income"), fund(firm, "BETA-R", "Beta Fund", "regular", "fixed_income")
            gamma_d = fund(firm, "GAMMA-D", "Gamma Fund", "direct")
            etf = fund(firm, "ETF1", None, None)
            mfd_alpha = fund(mfd, "ALPHA-D", "Alpha Fund", "direct")
            await s.flush()
            for f, scheme, plan, ter in ((firm, "Alpha Fund", "direct", 0.50), (firm, "Alpha Fund", "regular", 1.50),
                                         (firm, "Beta Fund", "direct", 0.20), (firm, "Beta Fund", "regular", 0.60),
                                         (firm, "Gamma Fund", "direct", 0.40), (mfd, "Alpha Fund", "direct", 0.50),
                                         (mfd, "Alpha Fund", "regular", 1.50)):
                await ds.record_ter(s, f, R.RESEARCH_CIO, by="r", scheme=scheme, plan=plan, ter_pct=ter, as_of=today - timedelta(days=30),
                                    document=f"Scheme document of {scheme}")
            await scheme_facts.record_facts(s, firm, R.RESEARCH_CIO, by="r", symbol="ALPHA-D", document="Alpha scheme document",
                                            as_of=today, exit_load="1% within 365 days")

            core = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name="Core Funds", drift_band=0.05)
            debt = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name="Debt Funds", drift_band=0.05)
            etfs = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name="ETF Model", drift_band=0.05)
            s.add_all([core, debt, etfs])
            await s.flush()
            for m, rows in ((core, ((alpha_d, 0.6), (beta_d, 0.4))), (debt, ((beta_d, 1.0),)), (etfs, ((etf, 1.0),))):
                for inst, w in rows:
                    s.add(TargetAllocation(firm_id=firm.id, model_id=m.id, asset_class=str(inst.asset_class), target_weight=w,
                                           instrument_id=inst.id))

            # Rao: one mandate on the core model, Rs 1 crore of cash, a flat fee of Rs 50,000.
            rao, (rao_m,), _ = await home(s, firm, "Rao", cash=1 * CRORE, model=core)
            flat = await schedule(s, firm, "FLAT", flat_fee=50_000)
            await agree(s, firm, rao_m, flat)
            # Das: two mandates on two models, Rs 30 lakh and Rs 10 lakh, a flat fee each.
            das, das_m, das_a = await home(s, firm, "Das", people=2)
            das_m[0].model_portfolio_id, das_m[1].model_portfolio_id = core.id, debt.id
            das_a[0].cash_balance, das_a[1].cash_balance = 30 * LAKH, 10 * LAKH
            for m in das_m:
                await agree(s, firm, m, await schedule(s, firm, f"D{m.name[-1]}", flat_fee=20_000))
            # Sen: a percentage schedule. Iyer: two of them. Bose: unconfirmed. Nair: no agreement. Empty: nothing at all.
            pct = await schedule(s, firm, "BPS", fee_type="flat_bps", flat_bps=100)
            tier = await schedule(s, firm, "TIER", fee_type="tiered_bps",
                                  tiers=[{"min_aum": 0, "max_aum": 5000000, "bps": 100}, {"min_aum": 5000000, "bps": 50}])
            sen, (sen_m,), _ = await home(s, firm, "Sen", cash=20 * LAKH, model=core)
            await agree(s, firm, sen_m, tier)
            iyer, iyer_m, _ = await home(s, firm, "Iyer", cash=20 * LAKH, model=core, people=2)
            for m in iyer_m:
                await agree(s, firm, m, pct)
            bose, (bose_m,), _ = await home(s, firm, "Bose", cash=20 * LAKH, model=etfs)
            await agree(s, firm, bose_m, flat, confirmed=False)
            nair, _, _ = await home(s, firm, "Nair", cash=20 * LAKH)
            rich, (rich_m,), _ = await home(s, firm, "Rich", cash=1 * CRORE, model=core)
            await agree(s, firm, rich_m, await schedule(s, firm, "HIGH", flat_fee=200_000))
            empty, _, _ = await home(s, firm, "Empty", model=core)
            gone, _, _ = await home(s, firm, "Gone", cash=20 * LAKH)
            gone.left_on = today - timedelta(days=2)
            theirs, _, _ = await home(s, mfd, "Distributed", cash=20 * LAKH, track="mutual_fund_distributor")
            abroad, _, _ = await home(s, us, "Abroad", cash=20 * LAKH)
            await s.commit()

            def ex(u):
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def count(model, *where):
                return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()

            async def compare(h, u=ann, **more):
                return await ex(u).execute("compare_program_costs", {"household_id": str(h.id), **more})

            def quote(program, **terms):
                base = {"program": program, "provider": f"{program} provider", "document": "Provider's proposal, filed",
                        "as_of": (today - timedelta(days=10)).isoformat()}
                return {**base, **terms}

            def full(program="pms", **more):
                return quote(program, **{"fixed_pct": 2, "custody_pct": 0.1, "other_amount": 5000, "performance_pct": 15, "hurdle_pct": 10,
                                         "high_water_mark": True, "exit_terms": "1% in the first year", "advice_fee_applies": True,
                                         "pays_third_party": False, **more})

            async def record(u, **terms):
                return await ex(u).execute("record_program_quote", terms)

            print("\n=== Nothing on file is not assessed, never zero ===")
            view = await compare(rao)
            check("columns in ladder order, one for each program with no document",
                  [s_["key"] for s_ in view["stacks"]], ["regular", "direct", "sif", "pms", "aif_1_2", "aif_3"])
            check("on the recorded assets", (view["amount"], view["amount_basis"].startswith("recorded financial assets")), (1 * CRORE, True))
            check("no column has a total yet", [s_["total"] for s_ in view["stacks"]], [None] * 6)
            check("no line without a figure carries a nought",
                  [l["line"] for s_ in view["stacks"] for l in s_["lines"] if l["state"] == "not_assessed" and l["amount"] is not None], [])
            check("custody with no document is not assessed", (line(col(view, "direct"), "custody")["state"], line(col(view, "direct"), "custody")["amount"]),
                  ("not_assessed", None))
            check("the expense ratios are worked: 60% at 0.50 and 40% at 0.20 on Rs 1 crore",
                  (line(col(view, "direct"), "product")["amount"], line(col(view, "direct"), "product")["pct"]), (38_000.0, 0.38))
            check("each scheme's ratio names its document and date",
                  [(d["symbol"], d["ter"], bool(d["document"]), bool(d["as_of"])) for d in line(col(view, "direct"), "product")["detail"]],
                  [("ALPHA-D", 0.5, True, True), ("BETA-D", 0.2, True, True)])
            check("the regular column reads the regular plans of the same schemes", line(col(view, "regular"), "product")["amount"], 114_000.0)
            check("the ratios' gap is shown, the all-in one is not assessed", (view["gap"]["ratios"], view["gap"]["all_in"]), (76_000.0, None))
            check("the advice fee is the agreed flat fee", (view["advice_fee"]["amount"], line(col(view, "direct"), "advice_fee")["amount"]), (50_000.0, 50_000.0))
            check("with its agreement named", "Fee agreement on file" in line(col(view, "direct"), "advice_fee")["source"]["document"], True)
            check("none in the regular column", line(col(view, "regular"), "advice_fee")["state"], "not_charged")
            check("the fee cap sits beside it, with its source",
                  (view["fee_cap"]["state"], view["fee_cap"]["cap"], view["fee_cap"]["over"], all(f.get("source") for f in view["fee_cap"]["figures"])),
                  ("read", 151_000.0, False, True))
            check("a fee over the cap is marked", (await compare(rich))["fee_cap"]["over"], True)
            check("exit loads are as recorded, and not recorded says so",
                  col(view, "direct")["exit_terms"], ["ALPHA-D: 1% within 365 days", "BETA-D: exit load not recorded"])
            check("a program with no document says so once", col(view, "pms")["missing"], ["No cost document is on file for Portfolio Management Service"])
            check("what is in no total is named", any("Performance fees" in n for n in view["not_included"]), True)
            check("it recommends nothing", "Nothing here recommends a program." in view["message"], True)

            print("\n=== Recording a cost document ===")
            ledger_before = await count(LedgerEntry)
            await refused("research cannot record", record(rita, **full()), "adviser or paraplanner")
            await refused("compliance cannot record", record(cora, **full()), "adviser or paraplanner")
            await refused("a client cannot record", record(cleo, **full()), "adviser or paraplanner")
            await refused("a client cannot compare", compare(rao, u=cleo), "read by advisers")
            await refused("research does not compare", compare(rao, u=rita), "read by advisers")
            await refused("no document", record(ann, **full(document="")), "name the document")
            await refused("a date ahead", record(ann, **full(as_of=(today + timedelta(days=2)).isoformat())), "cannot be ahead")
            await refused("no figure at all", record(ann, **quote("pms", advice_fee_applies=True, pays_third_party=False)), "what the document states")
            await refused("whether the advice fee applies is asked", record(ann, **full(advice_fee_applies=None)), "advice_fee_applies")
            await refused("whether it pays a third party is asked", record(ann, **full(pays_third_party=None)), "pays_third_party")
            await refused("a fee out of range", record(ann, **full(fixed_pct=45)), "between 0 and 20")
            await refused("a hurdle with no performance fee", record(ann, **full(performance_pct=None)), "goes with the performance fee")
            await refused("a plan on a PMS", record(ann, **full(plan="direct")), "no direct or regular")
            await refused("a typed management fee for the model", record(ann, **quote("mf_model", plan="direct", fixed_pct=1)), "scheme's recorded expense ratio")
            await refused("a model document with no plan", record(ann, **quote("mf_model", custody_amount=0)), "direct or regular")
            await refused("adviser-led direct is in direct plans", record(ann, **quote("ria_direct", plan="regular", custody_amount=0)), "direct plans")
            await refused("a household that has left", record(ann, **full(household_id=str(gone.id))), "has left")
            await refused("another firm's household", record(ann, **full(household_id=str(theirs.id))), "not in this firm")
            await refused("another firm's household is not compared", compare(theirs), "not in this firm")
            await refused("a US firm", record(uma, **full()), "indian firm")
            check("a US firm is told the comparison is not kept", (await compare(abroad, u=uma))["applies"], False)
            check("nothing refused was written", await count(ProgramQuote), 0)
            shown = {r["label"]: r["value"] for r in (await ex(ann).preview_change("record_program_quote", full(household_id=str(rao.id))))["rows"]}
            check("the card names whose, the program and every figure",
                  (shown["For"], shown["Program"], shown["Management fee or expense ratio"], shown["Custody"], shown["Other charges"]),
                  ("Rao", "Portfolio Management Service", "2% a year", "0.1% a year", "₹5,000.00 a year"))
            check("the performance terms, the advice fee, the document and what changes",
                  ("15%" in shown["Performance fee"] and "hurdle 10%" in shown["Performance fee"], shown["Advice fee beside it"], shown["Document"],
                   "places no order" in shown["Changes"]), (True, "Yes", "Provider's proposal, filed", True))
            gap_card = {r["label"]: r["value"] for r in (await ex(ann).preview_change("record_program_quote", full(custody_pct=None)))["rows"]}
            check("a line left out is said on the card", "will read not assessed" in gap_card["Custody"], True)
            await refused("the card refuses what recording would", ex(ann).preview_change("record_program_quote", full(document="")), "name the document")
            await refused("a research card is refused", ex(rita).preview_change("record_program_quote", full()), "adviser or paraplanner")
            check("showing it writes nothing", (await count(ProgramQuote), await count(LedgerEntry)), (0, ledger_before))

            print("\n=== The model columns: a total only when every line is on file ===")
            done = await record(ann, **quote("ria_direct", custody_amount=0, other_amount=1_180, other_label="Demat charge"))
            check("recorded, with the ledger entry", (done["quote"]["plan"], await count(ProgramQuote), await count(LedgerEntry)), ("direct", 1, ledger_before + 1))
            view = await compare(rao)
            direct = col(view, "direct")
            check("direct: 38,000 + 0 + 1,180 + 50,000", direct["total"], 89_180.0)
            check("the total is the sum of the lines", direct["total"], summed(direct))
            check("a recorded nought is the document's own", (line(direct, "custody")["state"], line(direct, "custody")["amount"]), ("none_stated", 0.0))
            check("every line with a figure has a document and a date",
                  [l["line"] for l in direct["lines"] if l["state"] != "not_assessed" and l["line"] != "product" and not (l["source"] or {}).get("as_of")], [])
            check("the regular column still has no total: its own custody is not on file", col(view, "regular")["total"], None)
            await record(pat, **quote("mf_model", plan="regular", custody_amount=0))
            view = await compare(rao)
            check("one other charge left out leaves it unassessed", (col(view, "regular")["total"], line(col(view, "regular"), "other")["state"]), (None, "not_assessed"))
            await record(ann, **quote("mf_model", plan="regular", custody_amount=0, other_amount=0, as_of=today.isoformat(),
                                      document="Platform terms, filed again"))
            view = await compare(rao)
            regular = col(view, "regular")
            check("regular: 1,14,000 and nothing else", (regular["total"], summed(regular)), (114_000.0, 114_000.0))
            check("direct plus the fee against regular", view["gap"]["all_in"], 24_820.0)
            check("a fee-only adviser does not offer the regular column", (regular["offered"], "third party" in regular["offered_note"]), (False, True))
            check("it offers the direct one", col(view, "direct")["offered"], True)
            await refused("an earlier document does not stand over a later one",
                          record(ann, **quote("mf_model", plan="regular", custody_amount=5, as_of=(today - timedelta(days=40)).isoformat())), "later one stands")
            await refused("the same document twice", record(ann, **quote("ria_direct", custody_amount=0, other_amount=1_180, other_label="Demat charge")),
                          "already on file")
            missing = await compare(rao, lines=[{"symbol": "ALPHA-D", "weight": 0.5}, {"symbol": "GAMMA-D", "weight": 0.5}])
            check("one ratio missing: that column is not assessed, with no total",
                  (col(missing, "regular")["total"], line(col(missing, "regular"), "product")["amount"],
                   "regular plan's expense ratio of Gamma Fund" in line(col(missing, "regular"), "product")["said"]), (None, None, True))
            check("the other column, complete, has its total", col(missing, "direct")["total"], round(45_000 + 1_180 + 50_000, 2))
            check("and no gap is made of one column", (missing["gap"]["ratios"], missing["gap"]["all_in"]), (None, None))
            percent = await compare(rao, lines=[{"symbol": "ALPHA-D", "weight": 60}, {"symbol": "BETA-D", "weight": 40}])
            check("a mix in percent reads the same", (percent["basis"]["kind"], col(percent, "direct")["total"]), ("stated_mix", 89_180.0))
            await refused("weights that do not add to one", compare(rao, lines=[{"symbol": "ALPHA-D", "weight": 0.5}]), "add to 1")
            await refused("an unknown symbol", compare(rao, lines=[{"symbol": "NONE", "weight": 1}]), "not an instrument")
            await refused("a scheme twice", compare(rao, lines=[{"symbol": "ALPHA-D", "weight": 0.5}, {"symbol": "alpha-d", "weight": 0.5}]), "twice")
            got = await compare(rao, model="ETF Model")
            check("a model line with no scheme has no ratio", (col(got, "direct")["total"], "ETF1 has no scheme" in line(col(got, "direct"), "product")["said"]),
                  (None, True))
            check("a named model is said, and said not approved", got["basis"]["said"], "ETF Model, not a committee-approved version")
            await refused("an unknown model", compare(rao, model="No Such Model"), "model")
            half = await compare(rao, amount=50 * LAKH)
            check("a stated amount is used, and said", (half["amount"], half["amount_basis"], col(half, "direct")["total"]),
                  (50 * LAKH, "the amount the person stated", round(19_000 + 1_180 + 50_000, 2)))
            await refused("an amount of nothing", compare(rao, amount=0), "above nothing")
            none = await compare(empty)
            check("no asset figure: nothing is worked on it", (none["amount"], [s_["total"] for s_ in none["stacks"]]), (None, [None] * 6))

            print("\n=== Two models, weighed by each mandate's value ===")
            view = await compare(das)
            check("three quarters core, one quarter debt", [(m["model"], m["share"]) for m in view["basis"]["models"]],
                  [("Core Funds", 0.75), ("Debt Funds", 0.25)])
            check("so Alpha 45% and Beta 55%", [(l["symbol"], l["weight"]) for l in view["basis"]["lines"]], [("ALPHA-D", 0.45), ("BETA-D", 0.55)])
            check("both flat fees", view["advice_fee"]["amount"], 40_000.0)
            check("direct total on Rs 40 lakh", col(view, "direct")["total"], round(9_000 + 4_400 + 1_180 + 40_000, 2))
            check("no model followed and none named is said", "name a model" in (await compare(nair))["basis"]["missing"], True)

            print("\n=== The advice fee ===")
            got = await compare(sen)
            check("a percentage schedule is worked on the amount compared", got["advice_fee"]["amount"], 20_000.0)
            check("through its bands", (await compare(sen, amount=1 * CRORE))["advice_fee"]["amount"], 75_000.0)
            two = await compare(iyer)
            check("two percentage agreements are not split by guesswork",
                  (two["advice_fee"]["state"], col(two, "direct")["total"]), ("not_assessed", None))
            check("an unconfirmed agreement is not a fee", "not yet confirmed" in (await compare(bose))["advice_fee"]["said"], True)
            got = await compare(nair)
            check("no agreement is not a fee of nothing", (got["advice_fee"]["state"], got["advice_fee"]["amount"]), ("not_assessed", None))

            print("\n=== PMS, and what pays a third party ===")
            await record(ann, **full(household_id=str(rao.id)))
            view = await compare(rao)
            pms = col(view, "pms")
            check("PMS: 2% + 0.1% + 5,000 + the advice fee", (pms["total"], summed(pms)), (265_000.0, 265_000.0))
            check("the performance fee is shown and in no total", (pms["performance"]["state"], pms["performance"]["pct"], pms["total_note"]),
                  ("terms", 15.0, "Before any performance fee"))
            check("exit terms as stated", pms["exit_terms"], ["1% in the first year"])
            check("another household does not see it", (col(await compare(sen), "pms")["provider"], col(await compare(sen), "pms")["total"]), (None, None))
            await record(ann, **full("sif", custody_pct=None, advice_fee_applies=False))
            sif = col(await compare(sen), "sif")
            check("a custody charge left out leaves the SIF unassessed", (sif["total"], line(sif, "custody")["state"]), (None, "not_assessed"))
            check("an advice fee recorded as not charged is not added", line(sif, "advice_fee")["state"], "not_charged")
            await record(ann, **full("aif_3", performance_pct=None, hurdle_pct=None, high_water_mark=None))
            aif = col(await compare(rao), "aif_3")
            check("unrecorded performance terms leave the column unassessed",
                  (aif["total"], aif["performance"]["state"], "Performance terms are not recorded" in aif["missing"]), (None, "not_recorded", True))
            await record(ann, **full("aif_1_2", performance_pct=0, hurdle_pct=None, high_water_mark=None, pays_third_party=True))
            got = col(await compare(rao), "aif_1_2")
            check("a stated nil performance fee reads so", (got["performance"]["state"], got["total_note"], got["total"] is not None), ("none", None, True))
            check("a column paying a third party is not offered by a fee-only adviser", (got["offered"], "fee-only" in got["offered_note"]), (False, True))
            shown = {r["label"]: r["value"] for r in (await ex(ann).preview_change(
                "record_program_quote", full("sif", provider="Another", pays_third_party=True)))["rows"]}
            check("and the card says so before it is recorded", "fee-only" in shown["Offered"], True)
            await record(ann, **full(provider="Second PMS", fixed_pct=1))
            stacks = [s_ for s_ in (await compare(rao))["stacks"] if s_["program"] == "pms"]
            check("two providers stand side by side, the household's own and one for any client",
                  sorted(s_["provider"] for s_ in stacks), ["Second PMS", "pms provider"])
            await record(ann, **full(provider="Second PMS", fixed_pct=3, household_id=str(rao.id), document="Their own offer"))
            stacks = [s_ for s_ in (await compare(rao))["stacks"] if s_["provider"] == "Second PMS"]
            check("a household's own document stands over the general one", [line(s_, "product")["amount"] for s_ in stacks], [300_000.0])

            await record(mira, **full("sif", pays_third_party=True))
            await record(mira, **quote("mf_model", plan="regular", custody_amount=0, other_amount=0))
            got = await compare(theirs, u=mira, lines=[{"symbol": "ALPHA-D", "weight": 1}])
            check("a firm that is also a distributor offers both", (col(got, "regular")["offered"], col(got, "sif")["offered"]), (True, True))
            check("it reads its own documents only", col(got, "regular")["total"], 30_000.0)

            print("\n=== The gap over years ===")
            got = await compare(rao, years=3)
            c = got["compounding"]
            rate = c["return"]

            def after(percent, flat_amount):
                value = float(got["amount"])
                for _ in range(3):
                    value = value * (1 + rate) - (value * percent + flat_amount)
                return round(value, 2)

            check("worked on the assumption set's return for the mix", (c["state"], c["assumptions"]["source"] is not None), ("worked", True))
            check("direct: the ratios, the demat charge and the flat fee each year", c["direct"], after(0.0038, 51_180))
            check("regular: the ratios alone", c["regular"], after(0.0114, 0))
            check("and the difference is one less the other", c["difference"], round(c["direct"] - c["regular"], 2))
            check("it is called arithmetic", "not a forecast" in c["said"], True)
            check("not asked, not worked", (await compare(rao))["compounding"], None)
            check("without both totals it is not assessed", (await compare(iyer, years=5))["compounding"]["state"], "not_assessed")
            await refused("too many years", compare(rao, years=99), "between 1 and 40")

            print("\n=== An approved model version is what is worked ===")
            await model_governance.propose(s, firm, rita, model=str(core.id), pack="A pack long enough to be read by the committee.",
                                           pack_document="Pack, filed", label="v1")
            await model_governance.decide(s, firm, paul, model=str(core.id), decision="approve", minutes_document="Minutes, filed")
            got = await compare(rao)
            check("the approved version is named", (got["basis"]["said"], got["basis"]["models"][0]["approved"]), ("Core Funds v1", True))
            check("and gives the same figure", col(got, "direct")["total"], 89_180.0)

            print("\n=== The selection file keeps the comparison it was recorded with ===")
            def ladder():
                return [{"program": p, "status": "chosen" if p == "mf_model" else "declined", "reason": f"Reason on file for {p}"} for p in ps.PROGRAMS]

            # Kept on the track with no pre-advice hold, so a version can be recorded here.
            kept_home, _, _ = await home(s, firm, "Kept", cash=1 * CRORE, track="pms_discretionary")
            await record(ann, **full(household_id=str(kept_home.id), provider="Kept PMS", advice_fee_applies=False))
            terms = {"household_id": str(kept_home.id), "programs": ladder(), "document": "Selection note, signed",
                     "cost_lines": [{"symbol": "ALPHA-D", "weight": 1}]}
            shown = {r["label"]: r["value"] for r in (await ex(ann).preview_change("record_program_selection", terms))["rows"]}
            kept_row = shown["Yearly costs kept with this version"]
            check("the Confirm card shows what will be kept", ("₹2,15,000 a year" in kept_row, "not assessed" in kept_row), (True, True))
            check("showing it keeps nothing", await count(ProgramSelection), 0)
            await refused("a cost input it cannot read stops the record",
                          ex(ann).execute("record_program_selection", {**terms, "cost_lines": [{"symbol": "NONE", "weight": 1}]}), "not an instrument")
            await ex(ann).execute("record_program_selection", terms)
            held = await ps.current(s, kept_home.id, firm_id=firm.id)
            kept = held["cost_comparison"]
            check("the version keeps the comparison", (kept["amount"], col(kept, "pms")["total"], kept["basis"]["kind"]), (1 * CRORE, 215_000.0, "stated_mix"))
            check("with the standing that version records", col(kept, "direct")["standing"], {"mf_model": "chosen", "ria_direct": "declined"})
            check("the column not offered carries no standing", col(kept, "regular")["standing"], {})
            await record(ann, **full(household_id=str(kept_home.id), provider="Kept PMS", fixed_pct=4, advice_fee_applies=False,
                                     as_of=today.isoformat(), document="A later offer"))
            await ds.record_ter(s, firm, R.RESEARCH_CIO, by="r", scheme="Alpha Fund", plan="direct", ter_pct=0.9, as_of=today, document="New document")
            await s.commit()
            async with async_sessionmaker(db, expire_on_commit=False)() as fresh:
                later = await ps.current(fresh, kept_home.id, firm_id=firm.id)
            live = await compare(kept_home, lines=[{"symbol": "ALPHA-D", "weight": 1}])
            check("today reads the later documents", (col(live, "pms")["total"], line(col(live, "direct"), "product")["amount"]), (415_000.0, 90_000.0))
            check("the version on file reads as it did",
                  (col(later["cost_comparison"], "pms")["total"], line(col(later["cost_comparison"], "direct"), "product")["amount"]), (215_000.0, 50_000.0))
            read = await ex(ann).execute("read_program_selection", {"household_id": str(kept_home.id)})
            check("reading the file says what it kept", "Yearly costs kept with it" in read["message"] and "₹2,15,000" in read["message"], True)

            print("\n=== Beside the conversation ===")
            turn = [{"tool_key": "compare_program_costs", "inputs": {}, "result": live}]
            opened = await ex(ann).open_view({"view": "advice_file", "tab": "programs", "household_id": str(kept_home.id)}, turn=turn)
            check("it opens the selection file on that client", opened["view"], f"/studio/advice-file?tab=programs&household={kept_home.id}")
            worst = []
            for column in ProgramQuote.__table__.columns:
                size = getattr(column.type, "length", None)
                if size:
                    longest = (await s.execute(select(func.max(func.length(column))))).scalar_one()
                    if longest and longest > size:
                        worst.append(column.name)
            check("every recorded string fits its column", worst, [])
    finally:
        await db.dispose()


async def seed_checks() -> None:
    print("\n=== The demonstration firm ===")
    from seed import india_demo, india_demo_backfill, india_mehta, india_program_costs, india_programs

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = await india_demo.build(s, quotes=None)
            await s.commit()
            home_ = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == india_mehta.HOME))).scalar_one()
            rows = (await s.execute(select(ProgramQuote).where(ProgramQuote.firm_id == firm.id))).scalars().all()
            check("a freshly built firm holds the demonstration documents",
                  sorted((r.program, r.plan or "") for r in rows), [("mf_model", "regular"), ("pms", ""), ("ria_direct", "direct")])
            check("each says it is a demonstration record, from the seed",
                  [r.program for r in rows if "demonstration" not in r.document.lower() or r.recorded_by != india_program_costs.BY], [])
            check("none is for a SIF or an AIF", [r.program for r in rows if r.program in ("sif", "aif_1_2", "aif_3")], [])
            now = await ps.current(s, home_.id, firm_id=firm.id)
            kept = (now or {}).get("cost_comparison")
            check("the Mehtas' selection keeps a comparison", kept is not None and kept["basis"]["kind"], "stated_mix")
            if not kept:
                return
            totals = {s_["key"].split(":")[0]: s_["total"] for s_ in kept["stacks"]}
            check("direct, regular and the bank's PMS have totals; SIF and AIF are not assessed",
                  {k: v is not None for k, v in totals.items()},
                  {"regular": True, "direct": True, "sif": False, "quote": True, "aif_1_2": False, "aif_3": False})
            check("each total is the sum of its lines", [s_["key"] for s_ in kept["stacks"] if s_["total"] is not None and s_["total"] != summed(s_)], [])
            check("the Mehtas' two agreed fees are the advice fee, under the cap",
                  (kept["advice_fee"]["amount"], kept["fee_cap"]["over"]), (140_000.0, False))
            live = await pc.compare(s, firm.id, household_id=home_.id)
            check("on the models they follow today the ETFs have no ratio: not assessed",
                  (col(live, "direct")["total"], live["basis"]["kind"]), (None, "household_models"))
            check("a second run adds nothing", (await india_program_costs.add(s, firm), await india_programs.add(s, firm)), (0, 0))
            for r in rows[1:]:
                await s.delete(r)
            rows[0].recorded_by = "adviser@astra-india.demo"
            await s.flush()
            check("a firm with a person's own document is given nothing",
                  (await india_program_costs.add(s, firm), (await s.execute(select(func.count()).select_from(ProgramQuote))).scalar_one()), (0, 1))
            await s.delete(rows[0])
            await s.flush()
            report: list[str] = []
            check("on a firm built before, the step adds them once",
                  (await india_program_costs.add(s, firm, report), report, await india_program_costs.add(s, firm)), (3, [], 0))
        source = Path(india_demo_backfill.__file__).read_text(encoding="utf-8")
        check("the backfill runs the step before the selection",
              0 < source.index("india_program_costs.add") < source.index("india_programs.add"), True)
    finally:
        await db.dispose()


async def main() -> int:
    catalogue()
    await db_checks()
    await seed_checks()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
