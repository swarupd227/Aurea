"""Prove category checks and the expense ratio slab (B-544, India L200-6 section 2).

  - the figures are `law_figures` rows, assumed and unreviewed, and only the number the document states is held: 35 percent in each of large and mid
    caps for a "large and mid cap" scheme. No expense cap and no B-30 allowance is held as a value;
  - a scheme's recorded ratio reads "no cap on file"; with a cap row (a test row, put in and taken out) it is read against the band its recorded assets
    fall in, and a scheme with no recorded ratio or no recorded assets is "not assessed";
  - a large and mid cap scheme's latest disclosed split is read against the minimum, a share a disclosure does not state is "not stated", a later
    disclosure stands, and a scheme in another segment has no category minimum;
  - the client-weighted ratio is each fund's recorded ratio weighted by the value held at a real price, beside the lowest recorded for the same category
    and plan on the shelf; a fund with no ratio, no plan or no real price is left out and counted;
  - the scoreboard's direct-plan measure carries it for investment adviser mandates; the tool reads, writes nothing, and is for staff;
  - the anchor map lists the rows and what is applied.

Every figure and name below is a test figure. Runs against a throwaway SQLite database, with no network.

    python -m tests.verify_ter_slab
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
from app.aurea_core import anchor_map, category_checks as cc, construction_scoreboard as cs, firm_time, law_figures, scheme_facts, scheme_screen
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import FOLLOWS
from app.models.enums import UserRole as R
from app.models.governance import LedgerEntry
from app.models.india_batch_c import SchemeTer
from app.models.scheme_facts import SchemeFact
from app.models.scheme_screen import SchemePortfolio
from app.models.tenant import Firm
from tests.verify_construction_scoreboard import Book

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
LARGE_MID = "Equity Scheme - Large & Mid Cap Fund"
FLEXI = "Equity Scheme - Flexi Cap Fund"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, cc.CategoryError, HTTPException) as e:
        ok = all(c.lower() in str(getattr(e, "detail", e)).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(getattr(e, 'detail', e))[:150]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def figures_checks() -> None:
    today = date(2026, 12, 6)
    print("\n=== The figures ===")
    minimum = law_figures.get(cc.MIN_KEY, today)
    check("the one number the document gives is 35 percent in each", (minimum.value, minimum.unit), (0.35, "rate"))
    check("it is assumed, from the learning document, and read nowhere as confirmed",
          ("ASSUMED" in minimum.label, "L200-6" in minimum.source, "counsel has not reviewed" in minimum.source), (True, True, True))
    slab, b30 = law_figures.get(cc.SLAB_KEY, today), law_figures.get(cc.B30_KEY, today)
    check("the slab and the B-30 allowance hold no value", (slab.value, b30.value), (None, None))
    check("the B-30 row says its status is unconfirmed and needs counsel", ("unconfirmed" in b30.label, "counsel" in b30.source), (True, True))
    check("no expense cap figure is held", [k for k in law_figures.VERSIONS if k == cc.CAP_KEY or "_ter_" in k], [])
    check("the module's view of its rows says unreviewed", [(f["assumed"], f["reviewed"]) for f in cc.figures(today)], [(True, False)] * 3)

    print("\n=== A cap by assets, when one is recorded ===")
    check("with no row, no cap is on file", cc.expense_cap(5e9, today)["state"], "no_cap")
    check("and it says why", "no cap on file" in cc.expense_cap(5e9, today)["reason"], True)
    test_row = law_figures.LawFigure(cc.CAP_KEY, "TEST cap by assets", ((1_000_000_000, 2.25), (None, 1.75)), "bands", "TEST row", date(2026, 12, 6))
    law_figures.VERSIONS[cc.CAP_KEY] = (test_row,)
    try:
        small, big = cc.expense_cap(500_000_000, today), cc.expense_cap(5_000_000_000, today)
        check("the band the assets fall in sets the cap", (small["cap_pct"], big["cap_pct"]), (2.25, 1.75))
        check("no recorded assets is not assessed", cc.expense_cap(None, today)["state"], "not_assessed")
    finally:
        del law_figures.VERSIONS[cc.CAP_KEY]
    check("taken out, no cap is on file again", cc.expense_cap(5e9, today)["state"], "no_cap")


class Row:
    def __init__(self, **kw):
        self.__dict__.update(kw)


async def db_checks() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await scenario(s)
    finally:
        await db.dispose()


async def scenario(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="Oak", slug="oak-in", base_currency="INR", jurisdiction="IN",
                settings={"licences": ["investment_adviser", "pms_discretionary"]})
    us = Firm(id=uuid.uuid4(), name="US", slug="us-t", base_currency="USD", jurisdiction="US", settings={})
    s.add_all([firm, us])
    await s.flush()
    today = firm_time.today(firm)
    b = Book(s, firm, today)
    rita, pm, ann = b.user("Rita Research", R.RESEARCH_CIO), b.user("Pia Manager", R.PORTFOLIO_TEAM), b.user("Ann Adviser", R.ADVISER)
    cleo, uma = b.user("Cleo Client", R.CLIENT), b.user("Uma Adviser", R.ADVISER, us)
    await s.flush()

    def ex(u, firm_id=None):
        return ToolExecutors(s, u.id, u.role, firm_id or u.firm_id)

    def fund(symbol, scheme, plan, category, *, real=True, code):
        tags = {"amfi_code": code, "scheme": scheme, "amfi_category": category, "tax_class": "equity_fund"}
        if plan:
            tags["fund_plan"] = plan
        return b.product(symbol, "equity", real=real, **tags)

    alpha_d = fund("ALPHAD", "Invented Alpha Fund", "direct", LARGE_MID, code="880001")
    alpha_r = fund("ALPHAR", "Invented Alpha Fund", "regular", LARGE_MID, code="880002")
    beta_d = fund("BETAD", "Invented Beta Fund", "direct", LARGE_MID, code="880003")
    gamma_d = fund("GAMMAD", "Invented Gamma Fund", "direct", FLEXI, code="880004")
    delta_d = fund("DELTAD", "Invented Delta Fund", "direct", FLEXI, real=False, code="880005")
    noplan = fund("NOPLAN", "Invented Plain Fund", None, FLEXI, code="880006")
    await s.flush()

    def ter(scheme, plan, pct, on, doc="Invented factsheet"):
        s.add(SchemeTer(firm_id=firm.id, scheme=scheme, plan=plan, ter_pct=pct, as_of=on, source_document=doc, recorded_by="Rita"))

    ter("Invented Alpha Fund", "direct", 0.40, today - timedelta(days=400))
    ter("Invented Alpha Fund", "direct", 0.45, today - timedelta(days=30))     # the later document stands
    ter("Invented Alpha Fund", "regular", 1.00, today - timedelta(days=30))
    ter("Invented Beta Fund", "direct", 0.30, today - timedelta(days=30))
    ter("Invented Delta Fund", "direct", 0.90, today - timedelta(days=30))
    await s.flush()
    await scheme_facts.record_facts(s, firm, R.RESEARCH_CIO, by="Rita", symbol="ALPHAD", document="Invented scheme document", as_of=today - timedelta(days=60),
                                    cap_segment="large_and_mid", aum_crore=500, aum_on=today - timedelta(days=60))
    await scheme_facts.record_facts(s, firm, R.RESEARCH_CIO, by="Rita", symbol="BETAD", document="Invented scheme document", as_of=today - timedelta(days=60),
                                    cap_segment="large_and_mid")
    await scheme_facts.record_facts(s, firm, R.RESEARCH_CIO, by="Rita", symbol="GAMMAD", document="Invented scheme document", as_of=today - timedelta(days=60),
                                    cap_segment="flexi_or_multi")

    def portfolio(inst, split, on):
        s.add(SchemePortfolio(firm_id=firm.id, instrument_id=inst.id, as_of=on, document="Invented disclosure", cap_split=split, recorded_by="Rita",
                              recorded_by_role="research_cio"))

    portfolio(alpha_d, {"large": 0.50, "mid": 0.30}, today - timedelta(days=60))
    portfolio(beta_d, {"large": 0.40}, today - timedelta(days=60))
    await s.flush()

    adv_h, adv_p = await b.home("Adviser house", adviser=ann)
    pms_h, pms_p = await b.home("Pms house")
    await b.mandate(adv_p, "Advised", [(alpha_d, 500000), (beta_d, 500000), (alpha_r, 200000), (gamma_d, 50000), (delta_d, 100000), (noplan, 10000)])
    await b.mandate(pms_p, "Pms", [(beta_d, 500000)], track="pms_discretionary")
    await s.commit()

    print("\n=== A scheme's ratio, and its cap ===")
    seen = await cc.view(s, firm, role=R.RESEARCH_CIO)
    by = {r["symbol"]: r for r in seen["schemes"]}
    check("the later document's ratio stands", (by["ALPHAD"]["ter"]["ter_pct"], by["ALPHAD"]["ter"]["document"]), (0.45, "Invented factsheet"))
    check("every recorded ratio reads no cap on file", {k: by[k]["cap"]["state"] for k in ("ALPHAD", "ALPHAR", "BETAD", "DELTAD")},
          {k: "no_cap" for k in ("ALPHAD", "ALPHAR", "BETAD", "DELTAD")})
    check("a scheme with no recorded ratio is not assessed, with the reason",
          (by["GAMMAD"]["ter"], by["GAMMAD"]["cap"]["state"], "no expense ratio is recorded" in by["GAMMAD"]["cap"]["reason"]), (None, "not_assessed", True))
    check("a plan with no ratio of its own is not given the other plan's", (by["NOPLAN"]["ter"], by["NOPLAN"]["plan"]), (None, None))
    check("the recorded assets are in rupees", by["ALPHAD"]["aum"], 500 * 10_000_000)
    law_figures.VERSIONS[cc.CAP_KEY] = (law_figures.LawFigure(cc.CAP_KEY, "TEST cap", ((1_000_000_000, 0.40), (None, 0.35)), "bands", "TEST row", date(2026, 12, 6)),)
    try:
        capped = {r["symbol"]: r for r in (await cc.view(s, firm, role=R.RESEARCH_CIO))["schemes"]}
        check("with a test cap, recorded assets and ratio decide above or within",
              (capped["ALPHAD"]["cap"]["state"], capped["ALPHAD"]["cap"]["cap_pct"]), ("above", 0.35))
        check("a scheme with a ratio and no recorded assets is not assessed against a cap", capped["BETAD"]["cap"]["state"], "not_assessed")
    finally:
        del law_figures.VERSIONS[cc.CAP_KEY]

    print("\n=== A category's minimum holdings ===")
    check("large and mid cap: large within, mid below", [(x["bucket"], x["state"]) for x in by["ALPHAD"]["minimum"]["lines"]],
          [("large", "within"), ("mid", "below")])
    check("the minimum read is the figure's", by["ALPHAD"]["minimum"]["minimum"], 0.35)
    check("a share the disclosure does not state is not stated, not zero", [(x["bucket"], x["state"]) for x in by["BETAD"]["minimum"]["lines"]],
          [("large", "within"), ("mid", "not_stated")])
    check("another segment has no category minimum on file", (by["GAMMAD"]["minimum"]["applies"], by["GAMMAD"]["minimum"]["reason"]),
          (False, "no category minimum is held for this segment"))
    check("a scheme with no segment recorded says so", by["ALPHAR"]["minimum"]["reason"], "the scheme's cap segment is not recorded")
    check("a large and mid scheme with no disclosure is not assessed", by["ALPHAR"]["minimum"]["assessed"], False)
    portfolio(alpha_d, {"large": 0.45, "mid": 0.36}, today - timedelta(days=5))
    await s.commit()
    later = {r["symbol"]: r for r in (await cc.view(s, firm, role=R.RESEARCH_CIO))["schemes"]}
    check("a later disclosure stands over the earlier", [(x["bucket"], x["state"]) for x in later["ALPHAD"]["minimum"]["lines"]],
          [("large", "within"), ("mid", "within")])
    check("the counts are the shelf's", (seen["counts"]["schemes"], seen["counts"]["no_ratio"], seen["counts"]["minimum_below"], seen["counts"]["above_cap"]),
          (6, 2, 1, 0))
    screen = await scheme_screen.screen_of(s, firm_id=firm.id, instrument_id=alpha_d.id)
    check("the scheme screen carries the same reading", (screen["category"]["cap"]["state"], screen["category"]["ter"]["ter_pct"]), ("no_cap", 0.45))

    print("\n=== What holders pay, against the lowest on the shelf ===")
    cost = seen["cost_position"]
    direct = next(c for c in cost["categories"] if c["plan"] == "direct" and c["category"] == LARGE_MID)
    regular = next(c for c in cost["categories"] if c["plan"] == "regular")
    check("direct, large and mid cap: (500000 at 0.45 and 1000000 at 0.30) over 1.5 million is 0.35", (direct["weighted_ter_pct"], direct["value"]), (0.35, 1500000.0))
    check("beside the lowest recorded for that category and plan", (direct["lowest"]["symbol"], direct["lowest"]["ter_pct"]), ("BETAD", 0.30))
    check("gap in points and rupees a year", (direct["gap_points"], direct["excess_cost"]), (0.05, 750.0))
    check("regular is its own group, its own floor", (regular["weighted_ter_pct"], regular["lowest"]["symbol"], regular["gap_points"]), (1.0, "ALPHAR", 0.0))
    check("left out and counted: no ratio, no real price, no plan", cost["left_out"], {"no_ratio": 1, "no_price": 1, "no_plan": 1})
    check("the whole book's weighted ratio is the cost over the value", (cost["value"], cost["weighted_ter_pct"]), (1700000.0, 0.426))
    check("a flexi cap scheme with no ratio makes no group", [c["category"] for c in cost["categories"]], [LARGE_MID, LARGE_MID])

    print("\n=== The construction scoreboard carries it for investment adviser mandates ===")
    board = await cs.view(s, firm, role=R.PORTFOLIO_TEAM, user_id=pm.id)
    dp = next(m for m in board["metrics"] if m["key"] == "direct_plan_share")
    sc_cost = dp["data"]["cost_position"]
    check("the advised mandate only, not the PMS holding", (sc_cost["value"], sc_cost["weighted_ter_pct"]), (1200000.0, 0.479))
    check("a chip says it, and the direct share is unchanged", (any("Client-weighted expense ratio" in c for c in dp["chips"]), dp["rate_pct"]),
          (True, 84.0))
    check("this item adds no measure: the catalogue is the document's eight and B-550's five", len(board["metrics"]), 13)

    print("\n=== The tool, who holds it, and what it writes ===")
    tool = TOOLS["read_category_checks"]
    check("reading changes nothing", (tool.change_state, tool.confirmation), (ToolChangeState.NO, None))
    check("no client tool and no client holds it", ("read_category_checks" in CLIENT_TOOLS,
          "read_category_checks" in [getattr(t, "key", t) for t in tools_for_role(R.CLIENT)]), (False, False))
    check("staff roles hold it", [str(r) for r in cc.READERS if r not in tool.roles_required], [])
    check("the conversation offers next steps", "read_category_checks" in FOLLOWS, True)
    before = [(await s.execute(select(func.count()).select_from(m))).scalar_one() for m in (SchemeTer, SchemeFact, SchemePortfolio, LedgerEntry)]
    got = await ex(pm).execute("read_category_checks", {})
    check("the message says no cap on file, assumed and not reviewed",
          ("no cap on file" in got["message"].lower() or "No expense cap is on file" in got["message"], "counsel has not reviewed" in got["message"]), (True, True))
    check("and does not apply the B-30 allowance", "B-30 allowance is not applied" in got["message"], True)
    one = await ex(pm).execute("read_category_checks", {"symbol": "ALPHAD"})
    check("one scheme by symbol", [r["symbol"] for r in one["schemes"]], ["ALPHAD"])
    adv = await ex(ann).execute("read_category_checks", {})
    check("an adviser reads the shelf but is pointed to the scoreboard for their clients' weighted ratio",
          (len(adv["schemes"]), adv["cost_position"]["assessed"], "scoreboard" in adv["cost_position"]["reason"]), (6, False, True))
    check("B-556: marked as the role's limit, not a gap in the data", (adv["cost_position"]["own_clients_only"], "left_out" in adv["cost_position"]), (True, False))
    check("B-556: and the conversation says why", "not assessed: an adviser's weighted ratio is on the construction scoreboard" in adv["message"], True)
    theirs = next(m for m in (await cs.view(s, firm, role=R.ADVISER, user_id=ann.id))["metrics"] if m["key"] == "direct_plan_share")
    check("B-556: the place it names reads an adviser's own clients' weighted ratio",
          (theirs["data"]["cost_position"]["weighted_ter_pct"], any("Client-weighted expense ratio" in c for c in theirs["chips"])), (0.479, True))
    check("B-556: nothing held says so, apart from funds held and all left out",
          (cc.weigh([], [], [])["reason"], cc.weigh([{"instrument": alpha_d, "value": 10.0, "real": False}], [], [])["reason"],
           cc.weigh([{"instrument": alpha_d, "value": 10.0, "real": False}], [], [])["left_out"]),
          (cc.NO_FUND, cc.NONE_WEIGHABLE, {"no_ratio": 0, "no_price": 1, "no_plan": 0}))
    await refused("a client is refused", ex(cleo).execute("read_category_checks", {}), "")
    await refused("an unknown scheme is refused", ex(pm).execute("read_category_checks", {"symbol": "NOSUCH"}), "")
    foreign = await ex(uma).execute("read_category_checks", {})
    check("a US firm is told it is kept for an Indian firm", (foreign["applies"], foreign["schemes"]), (False, []))
    after = [(await s.execute(select(func.count()).select_from(m))).scalar_one() for m in (SchemeTer, SchemeFact, SchemePortfolio, LedgerEntry)]
    check("reading wrote nothing", after, before)

    print("\n=== The anchor map and the places it shows ===")
    anchors = {a.key: a for a in anchor_map.ANCHORS}
    check("the three rows are the mutual fund anchor's and are applied in category checks",
          [(r.key, r.applied_in) for r in anchors["mutual_funds"].rules if r.key in cc.FIGURE_KEYS], [(k, ("Category checks",)) for k in cc.FIGURE_KEYS])
    check("expense ratio caps stay listed as not yet read", "Expense ratio caps" in [u.topic for u in anchors["mutual_funds"].unread], True)
    read_ = lambda p: (ROOT / p).read_text(encoding="utf-8")  # noqa: E731
    check("the tool draws a card and opens the shelf", ['case "read_category_checks":' in read_("frontend/app/workspace/components/artifacts/ArtifactRenderer.tsx"),
          'case "read_category_checks":' in read_("frontend/lib/paneViews.ts"), "CategoryChecksSection" in read_("frontend/components/views/ProductsView.tsx")],
          [True, True, True])
    card = read_("frontend/app/workspace/components/artifacts/CategoryChecksCard.tsx")
    check("the card shows no cap, assumed, the B-30 note, not assessed and the weighted ratio",
          [w for w in ("category-no-cap", "category-assumed", "category-b30", "category-ter-missing", "category-weighted", "category-gap") if w not in card], [])
    check("no soft opacity on a status colour", [w for w in ("ok/", "warn/", "crit/", "info/") if f"text-{w}" in card or f"bg-{w}" in card], [])
    check("B-556: with no figure the card still says why, in chips",
          [w for w in ("<WhyNot cost={cost} />", "category-cost-role", "category-cost-own", "category-cost-none", "category-left-price") if w not in card], [])
    route = read_("backend/app/api/category_checks.py")
    check("the route only reads and is registered", ([w for w in ("router.post", "router.put", "router.delete") if w in route],
          "category_checks_api.router" in read_("backend/app/api/router.py")), ([], True))


def main() -> int:
    figures_checks()
    asyncio.run(db_checks())
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
