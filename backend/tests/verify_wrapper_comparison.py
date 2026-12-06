"""Prove the wrapper comparison for hedged and alternative strategies (B-534, L200-6 section 4 and R16): a Specialised Investment
Fund, a Category III AIF and an advisory-implemented hedge on one yearly return the adviser states, after the tax each wrapper's own
rule gives, with the rule and its source beside it.

  - without a stated return nothing is worked, and the return is labelled stated by the adviser, not a forecast;
  - a SIF is taxed by its recorded tax class (the recorded one over one stated), and with none, or any other, it is not assessed;
  - a Category III fund is taxed at the rate the adviser states from its document, and what the investor owes on redemption is
    never assessed; with no rate stated it is not assessed;
  - an advisory hedge splits the gain by the derivative share the adviser states: equity gain and slab business income;
  - a taxpayer with no slab rate on file is not assessed; a trust is not modelled;
  - each wrapper carries its rule, source and as-of date, assumed and unreviewed; costs stand beside and are not taken off;
  - recording is behind a Confirm card, refuses what it would refuse, writes nothing by being shown, is added and never edited, and is
    kept with the program-selection version in force, on the ledger;
  - no client holds a tool, route or view of it, and one firm never reads or records on another's.

Runs against a throwaway SQLite database.

    python -m tests.verify_wrapper_comparison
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
from app.aurea_core import firm_time, india_after_tax as ia, law_figures, program_costs as pc, program_selection as ps, wrapper_comparison as wc
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import MarketType, UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Person
from app.models.portfolio import Instrument
from app.models.program_selection import ProgramSelection
from app.models.tenant import Firm
from app.models.wrapper_comparison import WrapperComparison
from tests.verify_program_costs import build, home, user

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
KEYS = ("read_wrapper_comparison", "record_wrapper_comparison")
LAKH = 100_000


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def near(label: str, got, want, tol=0.02) -> None:
    ok = got is not None and abs(got - want) <= tol
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, wc.WrapperError, ps.ProgramError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def catalogue() -> None:
    print("\n=== The tools, who holds them, and where it opens ===")
    check("reading changes nothing", TOOLS["read_wrapper_comparison"].change_state, ToolChangeState.NO)
    check("recording stops for a Confirm", TOOLS["record_wrapper_comparison"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
    check("read by those who read the selection file", {r.value for r in TOOLS["read_wrapper_comparison"].roles_required},
          {str(r) for r in ps.READERS})
    check("recorded by an adviser or paraplanner", TOOLS["record_wrapper_comparison"].roles_required, {R.ADVISER, R.PARAPLANNER})
    check("a client holds neither", [k for k in KEYS if k in CLIENT_TOOLS or k in tools_for_role(R.CLIENT)], [])
    view = (ROOT / "backend" / "app" / "aurea_core" / "client_view.py").read_text(encoding="utf-8")
    check("the client's own view reads none of it", "wrapper_comparison" in view, False)
    canvas = (ROOT / "backend" / "app" / "api" / "canvas.py").read_text(encoding="utf-8")
    check("the canvas reads none of it", "wrapper_comparison" in canvas, False)
    route = (ROOT / "backend" / "app" / "api" / "program_selection.py").read_text(encoding="utf-8")
    check("the route is read by the selection file's readers",
          ('@router.get("/wrappers")' in route, "user: User = ReaderDep" in route.split('"/wrappers"', 1)[1]), (True, True))
    module = (ROOT / "backend" / "app" / "aurea_core" / "wrapper_comparison.py").read_text(encoding="utf-8")
    check("nothing in the module edits or deletes a record", any(w in module for w in ("session.delete", "setattr(", "flag_modified")), False)
    check("the module holds no default return", "DEFAULT_RATE" in module, False)
    front = ROOT / "frontend"
    read = lambda p: (front / p).read_text(encoding="utf-8")  # noqa: E731
    renderer, panes = read("app/workspace/components/artifacts/ArtifactRenderer.tsx"), read("lib/paneViews.ts")
    check("each tool draws a card and opens the view", [k for k in KEYS if f'case "{k}":' not in renderer or f'case "{k}":' not in panes], [])
    card = read("app/workspace/components/artifacts/WrapperComparisonCard.tsx")
    check("the card shows the stated label, each wrapper, its rule and what is not assessed",
          [w for w in ("wrapper-table", "wrapper-stated", "wrapper-rule", "wrapper-missing", "wrapper-costs") if w not in card], [])
    page = read("components/views/ProgramSelectionView.tsx")
    check("it sits inside the selection file, live and as kept",
          [w for w in ("WrapperComparisonTable", "wrapper-kept", "program-compare-wrappers", "program-record-wrappers") if w not in page], [])
    check("no menu entry of its own", "wrapper" in read("lib/nav.ts"), False)


async def db_checks() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = await build(s, ["investment_adviser", "pms_discretionary"], "wrap-in")
            other = await build(s, ["investment_adviser"], "wrap-other")
            us = Firm(id=uuid.uuid4(), name="US", slug="wrap-us", base_currency="USD", jurisdiction="US", settings={})
            s.add(us)
            await s.flush()
            today = firm_time.today(firm)
            ann, pat = user(s, firm, "Ann Adviser", R.ADVISER), user(s, firm, "Pat Para", R.PARAPLANNER)
            cora, cleo = user(s, firm, "Cora Compliance", R.COMPLIANCE), user(s, firm, "Cleo Client", R.CLIENT)
            olga, uma = user(s, other, "Olga Adviser", R.ADVISER), user(s, us, "Uma Adviser", R.ADVISER)

            def instrument(symbol, tax_class=None, document=None):
                tags = {"tax_class": tax_class, "tax_class_document": document} if tax_class else {}
                i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=f"{symbol} strategy", asset_class="equity",
                               market_type=MarketType.PUBLIC, currency="INR", values_tags=tags)
                s.add(i)
                return i

            instrument("SIF-EQ", "equity_fund", "SIF-EQ strategy document")
            instrument("SIF-DEBT", "specified_fund", "SIF-DEBT strategy document")
            instrument("SIF-OTHER", "mld", "Debenture document")
            instrument("SIF-NONE")
            await s.flush()

            async def holder(h, slab=0.30, income=3_000_000):
                p = (await s.execute(select(Person).where(Person.household_id == h.id))).scalars().first()
                p.profile = {"tax": {k: v for k, v in (("marginal_rate", slab), ("annual_income", income)) if v is not None}}
                await s.flush()

            rao, _, _ = await home(s, firm, "Rao", cash=1 * 100 * LAKH, track="pms_discretionary")
            await holder(rao)
            bare, _, _ = await home(s, firm, "Bare", cash=20 * LAKH, track="pms_discretionary")    # a person with no slab rate on file
            await holder(bare, slab=None, income=None)
            theirs, _, _ = await home(s, other, "Theirs", cash=20 * LAKH)
            abroad, _, _ = await home(s, us, "Abroad", cash=20 * LAKH)
            await s.commit()

            def ex(u):
                return ToolExecutors(s, u.id, u.role, u.firm_id)

            async def count(model, *where):
                return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()

            async def read(h, u=ann, **more):
                return await ex(u).execute("read_wrapper_comparison", {"household_id": str(h.id), **more})

            full = {"rate_percent": 12, "document": "House note on the long-short strategy, filed", "sif_symbol": "SIF-EQ",
                    "aif_fund_tax_percent": 35, "hedge_derivative_share_percent": 20}

            print("\n=== The return is the adviser's, and nothing is worked without it ===")
            got = await read(rao)
            check("no return stated: nothing worked", (got["stated"], got["taxpayers"], got["recorded"]), (None, [], []))
            check("and it says to state one", "not a forecast" in got["message"], True)
            check("the tool never suggests a return", ("never suggest one" in TOOLS["read_wrapper_comparison"].description,
                  "rate_percent" in [i.name for i in TOOLS["read_wrapper_comparison"].inputs]), (True, True))
            await refused("a return above the ceiling is refused", read(rao, rate_percent=60), "0 to 30")
            await refused("a return that is not a number is refused", read(rao, rate_percent="lots"), "number")
            abroad_view = await ex(uma).execute("read_wrapper_comparison", {"household_id": str(abroad.id), "rate_percent": 10})
            check("a firm outside India is told so", (abroad_view["applies"], abroad_view["message"]), (False, wc.NOT_INDIA))

            print("\n=== The three wrappers on one return, each by its own rule ===")
            got = await read(rao, **full)
            check("the return is labelled", (got["stated"]["rate"], got["stated"]["label"]), (12.0, "stated by the adviser, not a forecast"))
            check("a default amount and period are named as assumed", (got["amount"], got["months"], got["amount_assumed"], got["months_assumed"]),
                  (1_000_000.0, 36, True, True))
            t = got["taxpayers"][0]
            check("one taxpayer, assessed", (len(got["taxpayers"]), t["state"], t["slab_rate"]), (1, "assessed", 0.3))
            rates = ia.effective_rates(0.30, t["surcharge_rate"])
            before = 1_000_000 * 1.12 ** 3
            gain = before - 1_000_000
            sif = t["wrappers"]["sif"]
            long_term = 36 > int(law_figures.value("in_cg_equity_months"))
            borne = rates["equity_long" if long_term else "equity_short"]
            near("a SIF recorded as equity-oriented is taxed as an equity gain", sif["after_tax_value"], before - gain * borne)
            check("with where its class came from", (sif["tax_class"], sif["class_from"], sif["class_document"]),
                  ("equity_fund", "recorded", "SIF-EQ strategy document"))
            near("the before-tax value is the same for every wrapper", t["wrappers"]["aif_3"]["before_tax_value"], sif["before_tax_value"])
            aif = t["wrappers"]["aif_3"]
            near("a Category III fund pays its stated rate on each year's return", aif["after_tax_value"], 1_000_000 * (1 + 0.12 * 0.65) ** 3)
            check("and the investor's own tax on redemption is not assessed", aif["investor_level"], "not_assessed")
            hedge = t["wrappers"]["advisory_hedge"]
            near("the hedge splits the gain: equity for the rest, slab for the derivative leg", hedge["after_tax_value"],
                 before - (gain * 0.8 * borne + gain * 0.2 * rates["slab"]))
            near("the tax each takes, by wrapper", sif["tax_takes"] + aif["tax_takes"] + hedge["tax_takes"],
                 gain * borne + (before - 1_000_000 * (1 + 0.12 * 0.65) ** 3) + gain * 0.8 * borne + gain * 0.2 * rates["slab"])
            check("the document is named on the stated return", got["stated"]["document"], full["document"])

            print("\n=== A wrapper with a fact missing is not assessed ===")
            lean = (await read(rao, rate_percent=12))["taxpayers"][0]["wrappers"]
            check("no SIF named: not assessed", (lean["sif"]["state"], lean["sif"]["short"]), ("not_assessed", "Tax class not on file"))
            check("no fund rate: not assessed", (lean["aif_3"]["state"], lean["aif_3"]["short"]), ("not_assessed", "Fund's tax rate not stated"))
            check("no derivative share: not assessed", (lean["advisory_hedge"]["state"], lean["advisory_hedge"]["short"]),
                  ("not_assessed", "Derivative share not stated"))
            none_class = (await read(rao, rate_percent=12, sif_symbol="SIF-NONE"))["taxpayers"][0]["wrappers"]["sif"]
            check("a product with no class recorded: not assessed", none_class["state"], "not_assessed")
            stated = (await read(rao, rate_percent=12, sif_symbol="SIF-NONE", sif_tax_class="specified_fund"))["taxpayers"][0]["wrappers"]["sif"]
            near("the class the adviser states is read, and says it was stated", stated["after_tax_value"], before - gain * rates["slab"])
            check("with where it came from", stated["class_from"], "stated")
            over = await read(rao, rate_percent=12, sif_symbol="SIF-EQ", sif_tax_class="specified_fund")
            check("the recorded class stands over a stated one, and says they differ",
                  (over["taxpayers"][0]["wrappers"]["sif"]["tax_class"], over["strategy"]["differs"]), ("equity_fund", True))
            other_class = (await read(rao, rate_percent=12, sif_symbol="SIF-OTHER"))["taxpayers"][0]["wrappers"]["sif"]
            check("any other recorded class is not worked", (other_class["state"], other_class["short"]), ("not_assessed", "Tax class not worked"))
            await refused("a class the document cannot state is refused", read(rao, rate_percent=12, sif_tax_class="listed_equity"), "equity_fund")
            await refused("a strategy not on the shelf is refused", read(rao, rate_percent=12, sif_symbol="NOPE"), "no product")
            await refused("a fund tax above 100 is refused", read(rao, rate_percent=12, aif_fund_tax_percent=140), "0 to 100")
            bare_view = await read(bare, rate_percent=12)
            check("a taxpayer with no slab rate on file is not assessed", (bare_view["taxpayers"][0]["state"], "slab" in bare_view["taxpayers"][0]["needs"].lower()),
                  ("not_assessed", True))

            print("\n=== Each wrapper's rule and its source stand beside it ===")
            rules = {w["key"]: w["rule"] for w in got["wrappers"]}
            check("the rules read", {k: v["key"] for k, v in rules.items()},
                  {"sif": "in_sif_tax_rule", "aif_3": "in_aif_cat3_tax_rule", "advisory_hedge": "in_derivative_income_rule"})
            check("each names its source and as-of date", all(v["source"] and v["as_of"] for v in rules.values()), True)
            check("each is assumed", all(law_figures.get(v["key"]).source.startswith("ASSUMED") for v in rules.values()), True)
            mine = {v["key"] for v in rules.values()}
            check("and unreviewed until counsel says", {f["key"]: f["counsel"]["state"] for f in got["figures"] if f["key"] in mine},
                  {k: "not_reviewed" for k in mine})
            check("what is not modelled is named", any("redemption" in n for n in got["not_modelled"]), True)

            print("\n=== Costs stand beside, never taken off ===")
            check("no cost document: not assessed", {c["wrapper"]: c["state"] for c in got["costs"]}.get("sif"), "not_assessed")
            await ex(ann).execute("record_program_quote", {
                "program": "sif", "provider": "SIF house", "document": "SIF proposal, filed", "as_of": (today - timedelta(days=5)).isoformat(),
                "fixed_pct": 1.5, "custody_pct": 0.1, "other_pct": 0.2, "performance_pct": 0, "exit_terms": "1% in year one",
                "advice_fee_applies": False, "pays_third_party": False})
            costed = await read(rao, **full)
            sif_cost = next(c for c in costed["costs"] if c["wrapper"] == "sif")
            check("a cost document brings the cost", (sif_cost["state"], sif_cost["total_pct"]), ("on_file", 1.8))
            near("and the figures are the same with or without it", costed["taxpayers"][0]["wrappers"]["sif"]["after_tax_value"], sif["after_tax_value"], 0.001)

            print("\n=== The Confirm card and the record ===")
            check("a client holds no tool", [k for k in KEYS if k in tools_for_role(R.CLIENT)], [])
            await refused("a client cannot read it", ex(cleo).execute("read_wrapper_comparison", {"household_id": str(rao.id)}), "advisers")
            await refused("compliance does not record", ex(cora).execute("record_wrapper_comparison", {"household_id": str(rao.id), **full}), "adviser")
            await refused("the card refuses no return", ex(ann).preview_change("record_wrapper_comparison", {"household_id": str(rao.id), "document": "A filed note"}),
                          "state the yearly return")
            await refused("the card refuses no document", ex(ann).preview_change("record_wrapper_comparison", {"household_id": str(rao.id), "rate_percent": 12}),
                          "what the stated return")
            await refused("the card refuses a household nobody is assessed in", ex(ann).preview_change(
                "record_wrapper_comparison", {"household_id": str(bare.id), **full}), "slab rate")
            await refused("another firm's household is not in this firm", ex(olga).execute("read_wrapper_comparison", {"household_id": str(rao.id)}), "not in this firm")
            await refused("another firm cannot record on it", ex(olga).execute("record_wrapper_comparison", {"household_id": str(rao.id), **full}), "not in this firm")
            card = await ex(ann).preview_change("record_wrapper_comparison", {"household_id": str(rao.id), **full})
            shown = {r["label"]: r["value"] for r in card["rows"]}
            check("the card names the return as stated, the document, the wrappers and the effect",
                  ("not a forecast" in shown["Stated return"], shown["Stated from"] == full["document"], "Specialised Investment Fund" in shown,
                   "Category III AIF" in shown, "sends nothing" in shown["Effect"]), (True, True, True, True, True))
            check("with no selection on file, it says so", shown["Kept with"], "No program selection on file: it is kept without one")
            check("showing it writes nothing", await count(WrapperComparison), 0)

            first = await ex(ann).execute("record_wrapper_comparison", {"household_id": str(rao.id), **full})
            check("recorded as the first version, with no selection", (first["kept"]["version"], first["kept"]["selection_version"]), (1, None))
            check("the result carries it", ("Kept as version 1" in first["message"], len(first["recorded"])), (True, 1))
            ledger = (await s.execute(select(LedgerEntry).where(LedgerEntry.event_type == "wrapper_comparison_recorded"))).scalars().all()
            check("on the ledger", (len(ledger), ledger[0].content["stated_rate"], ledger[0].content["label"]),
                  (1, 12.0, "stated by the adviser, not a forecast"))

            ladder = [{"program": p, "status": "chosen" if p == "sif" else "declined", "reason": f"Reason on file for {p}",
                       **({"derivative_statement": "The strategy uses derivatives to hedge and to go short.",
                           "shorting_understood": True, "interval_liquidity_understood": True, "product": "SIF-EQ strategy"} if p == "sif" else {})}
                      for p in ps.PROGRAMS]
            await ex(ann).execute("record_program_selection", {"household_id": str(rao.id), "programs": ladder, "document": "Selection note, signed"})
            sel = await ps.current(s, rao.id, firm_id=firm.id)
            card = await ex(pat).preview_change("record_wrapper_comparison", {"household_id": str(rao.id), **full, "rate_percent": 9})
            check("with a selection, the card names its version", "version 1" in {r["label"]: r["value"] for r in card["rows"]}["Kept with"], True)
            second = await ex(pat).execute("record_wrapper_comparison", {"household_id": str(rao.id), **full, "rate_percent": 9})
            check("the next comparison is kept with the selection in force", (second["kept"]["version"], second["kept"]["selection_version"]), (2, sel["version"]))
            check("and the reading lists both, newest first", [r["version"] for r in second["recorded"]], [2, 1])
            rows = (await s.execute(select(WrapperComparison).where(WrapperComparison.household_id == rao.id)
                                    .order_by(WrapperComparison.version))).scalars().all()
            check("the earlier comparison stays as it was", (rows[0].rate, rows[0].selection_id), (12.0, None))
            check("the later one is tied to the selection row", rows[1].selection_id, (await s.execute(select(ProgramSelection.id))).scalar_one())
            before_kept = rows[0].comparison["taxpayers"][0]["wrappers"]["sif"]["after_tax_value"]
            await ex(ann).execute("record_program_quote", {
                "program": "aif_3", "provider": "Cat III house", "document": "Cat III proposal, filed", "as_of": today.isoformat(), "fixed_pct": 2,
                "custody_pct": 0.1, "other_pct": 0, "performance_pct": 0, "exit_terms": "Close ended", "advice_fee_applies": False, "pays_third_party": False})
            await s.commit()
            async with async_sessionmaker(db, expire_on_commit=False)() as fresh:
                again = (await fresh.execute(select(WrapperComparison).where(WrapperComparison.household_id == rao.id, WrapperComparison.version == 1))).scalar_one()
            check("a later document does not change what was kept", again.comparison["taxpayers"][0]["wrappers"]["sif"]["after_tax_value"], before_kept)
            via_api = await ex(ann).execute("read_wrapper_comparison", {"household_id": str(rao.id)})
            check("reading with no return shows what is kept, with its comparison", (len(via_api["recorded"]), "taxpayers" in via_api["recorded"][0]["comparison"]), (2, True))

            print("\n=== Beside the conversation ===")
            turn = [{"tool_key": "read_wrapper_comparison", "inputs": {}, "result": got}]
            opened = await ex(ann).open_view({"view": "advice_file", "tab": "programs", "household_id": str(rao.id)}, turn=turn)
            check("it opens the selection file on that client", opened["view"], f"/studio/advice-file?tab=programs&household={rao.id}")
            worst = []
            for column in WrapperComparison.__table__.columns:
                size = getattr(column.type, "length", None)
                if size:
                    longest = (await s.execute(select(func.max(func.length(column))))).scalar_one()
                    if longest and longest > size:
                        worst.append(column.name)
            check("no text outruns its column", worst, [])
    finally:
        await db.dispose()


async def main() -> int:
    catalogue()
    await db_checks()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
