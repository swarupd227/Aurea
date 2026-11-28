"""Prove the scheme screen (B-445).

  - rolling returns, drawdown and downside capture equal hand-worked values on month-ends somebody actually holds;
  - an unfinished month, a month with no value near its end, a synthetic price and a stated valuation measure nothing,
    and history from a supplied file counts and is said;
  - too little history, a missing month, no reference or a reference that never fell is "not assessed", with the reason,
    and a scheme with no history shows no figure;
  - a window that starts before the recorded manager took over is flagged;
  - expense trend, assets and inflows are only what was recorded from documents;
  - style drift is flagged only against a limit recorded from the scheme document, and a share not stated is not zero;
  - a reference is an instrument the firm lists, named, never called a benchmark; held-away performance for that scheme
    is read against it; nothing is scored or ranked;
  - research and the portfolio team write, on a Confirm card that runs once; a client reads nothing; one firm only;
  - the demonstration seed writes a labelled reference and nothing about a real scheme.

Every figure and name below is a test figure. Runs against a throwaway SQLite database, with no network.

    python -m tests.verify_scheme_screen
"""
from __future__ import annotations

import asyncio
import calendar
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
from app.api import scheme_screen as api
from app.aurea_core import distribution_separation, firm_time, held_away, price_history, scheme_facts, scheme_screen as sc
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState, validate_tool_call
from app.llm import follow_ups
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.gateway import Gateway, GatewayError
from app.models.enums import MarketType, UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Household, Person
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, Price
from app.models.scheme_screen import SchemePortfolio, SchemeScreenBasis
from app.models.shelf import ProductDecision
from app.models.tenant import Firm
from app.models.thread import MessageRole, PendingAction, Thread, ThreadKind, ThreadMessage, ToolCall
from seed import india_scheme_screen

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
KEYS = ("read_scheme_screen", "record_scheme_portfolio", "record_scheme_basis")
WRITES = KEYS[1:]


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, sc.ScreenError, GatewayError) as e:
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


def bad(label: str, call, *contains: str) -> None:
    try:
        call()
    except sc.ScreenError as e:
        check(label, all(c.lower() in str(e).lower() for c in contains), True)
    else:
        check(label, "accepted", "refused")


def end_of(key: int) -> date:
    year, month = key // 12, key % 12 + 1
    return date(year, month, calendar.monthrange(year, month)[1])


def monthly(values: list[float], first_key: int = 2020 * 12) -> list[tuple[date, float]]:
    return [(end_of(first_key + n), v) for n, v in enumerate(values)]


def grown(rate: float, months: int, start: float = 100.0) -> list[float]:
    return [start * (1 + rate) ** n for n in range(months)]


def held_of(points) -> dict:
    return sc.month_ends(points, date(2040, 1, 1))


def pure() -> None:
    print("\n=== Month-ends ===")
    pts = [(date(2024, 1, 10), 9.0), (date(2024, 1, 30), 10.0), (date(2024, 2, 15), 11.0), (date(2024, 3, 25), 12.0),
           (date(2024, 4, 22), 13.0), (date(2024, 5, 31), 14.0)]
    got = sc.month_ends(pts, date(2024, 5, 31))
    check("the last value within seven days of a finished month's end, and no other month",
          [(v[0].isoformat(), v[1]) for _, v in sorted(got.items())], [("2024-01-30", 10.0), ("2024-03-25", 12.0)])

    print("\n=== Rolling returns ===")
    series = held_of(monthly(grown(0.01, 25)))
    one = sc.rolling(series, 1)
    check("one percent a month is 12.68% in every one-year window", (one["assessed"], one["windows"], one["median"], one["low"], one["high"]),
          (True, 13, 0.1268, 0.1268, 0.1268))
    check("the window set says what it covers", (one["from_on"], one["to_on"], one["latest"]["from_on"]), ("2020-01-31", "2022-01-31", "2021-01-31"))
    short = sc.rolling(held_of(monthly(grown(0.01, 23))), 1)
    check("eleven windows are not enough", (short["assessed"], short["windows"], "median" in short), (False, 11, False))
    check("and the reason says what is held", short["reason"], "11 of the 12 1-year windows needed: 23 month-end(s) held, Jan 2020 to Nov 2021")
    check("no history, no figure", (sc.rolling({}, 3)["assessed"], sc.rolling({}, 3)["reason"].endswith("no month-end is held")), (False, True))
    ends = [90, 95, 100, 101, 102, 103, 104, 105, 106, 107, 108, 120]       # against 100 a year earlier
    mixed = sc.rolling(held_of(monthly([100.0] * 12 + [float(v) for v in ends])), 1)
    check("median, range and windows below nothing, by hand",
          (mixed["median"], mixed["low"], mixed["high"], mixed["negative"], mixed["latest"]["return"]), (0.035, -0.1, 0.2, 2, 0.2))
    three = sc.rolling(held_of(monthly([100.0] * 36 + [133.1] * 12)), 3)
    check("33.1% over three years is 10% a year", (three["windows"], three["median"], three["high"]), (12, 0.1, 0.1))
    holed = dict(series)
    del holed[2020 * 12 + 14]
    gone = sc.rolling(holed, 1)
    check("a month not held drops its windows and nothing is filled", (gone["assessed"], gone["windows"], gone["possible"]), (True, 12, 13))
    against = sc.rolling(series, 1, held_of(monthly(grown(0.005, 25))))["against"]
    check("a reference is read over the same windows", (against["assessed"], against["windows"], against["median"], against["reference_median"],
                                                       against["ahead"]), (True, 13, 0.1268, 0.0617, 13))
    thin = sc.rolling(series, 1, held_of(monthly(grown(0.005, 15))))["against"]
    check("a reference covering too few of them is not compared", (thin["assessed"], thin["windows"], "reference_median" in thin), (False, 3, False))
    since = sc.rolling(series, 1, None, date(2020, 7, 1))
    check("windows before the manager took over are flagged and counted", (since["predates_manager"], since["under_manager"]), (True, 7))
    check("none before", sc.rolling(series, 1, None, date(2019, 1, 1))["predates_manager"], False)

    print("\n=== Drawdown ===")
    values = [100.0, 110, 120, 90, 96, 108, 121, 115, 118, 119, 122, 125, 126]
    points = monthly(values)
    fall = sc.drawdown(points, held_of(points), 1)
    check("the deepest fall from a high, by hand", (fall["depth"], fall["peak_on"], fall["trough_on"], fall["recovered_on"]),
          (-0.25, "2020-03-31", "2020-04-30", "2020-07-31"))
    inside = points + [(date(2020, 4, 14), 80.0)]
    deeper = sc.drawdown(inside, held_of(inside), 1, held_of(monthly([100.0, 100, 100, 90, 95, 100, 100, 100, 100, 100, 100, 100, 100])))
    check("a date inside a month counts, the month-end figure stays apart",
          (deeper["depth"], deeper["month_end"], deeper["reference_month_end"], deeper["dates"]), (-0.3333, -0.25, -0.1, 14))
    lost = sc.drawdown(monthly([100.0] * 12 + [70.0]), held_of(monthly([100.0] * 12 + [70.0])), 1)
    check("a fall not yet made back says so", (lost["depth"], lost["recovered_on"]), (-0.3, None))
    only = sc.drawdown(points[1:], held_of(points[1:]), 1)
    check("history shorter than the window is not assessed", (only["assessed"], only["reason"], "depth" in only),
          (False, "history starts Feb 2020: shorter than 1 year(s) to Jan 2021", False))
    gap = [p for p in points if p[0] != date(2020, 6, 30)]
    holes = sc.drawdown(gap, held_of(gap), 1)
    check("nor is a window with a month not held", (holes["assessed"], holes["reason"]), (False, "1 of 13 month-ends not held: Jun 2020"))
    check("a reference with gaps is not compared", sc.drawdown(points, held_of(points), 1, held_of(points[2:]))["reference_month_end"], None)

    print("\n=== Downside capture ===")
    mine = [-0.08, 0.02, -0.03, 0.01, -0.01, 0.02, 0.03, 0.01, 0.02, 0.01, 0.02, 0.01]
    theirs = [-0.10, 0.01, -0.05, 0.02, -0.02, 0.01, 0.02, 0.01, 0.01, 0.02, 0.01, 0.02]

    def path(moves):
        out = [100.0]
        for m in moves:
            out.append(out[-1] * (1 + m))
        return held_of(monthly(out))

    got = sc.downside_capture(path(mine), path(theirs), 1)
    hand = round(((0.92 * 0.97 * 0.99) ** (1 / 3) - 1) / ((0.90 * 0.95 * 0.98) ** (1 / 3) - 1), 4)
    check("geometric mean month over the reference's falling months, by hand", (got["capture"], got["down_months"], got["months"]), (hand, 3, 12))
    check("which comes to 70.67%", got["capture"], 0.7067)
    check("the same path captures all of it", sc.downside_capture(path(theirs), path(theirs), 1)["capture"], 1.0)
    calm = sc.downside_capture(path(mine), path([0.01] * 10 + [-0.01, -0.01]), 1)
    check("two falling months are too few", (calm["assessed"], calm["down_months"], "capture" in calm), (False, 2, False))
    check("no reference, no capture", sc.downside_capture(path(mine), None, 1)["reason"], "no reference is named for this scheme")
    check("a longer window than held is not assessed", sc.downside_capture(path(mine), path(theirs), 3)["assessed"], False)

    print("\n=== What a person gives ===")
    check("a split in percent becomes fractions", sc.parse_split("Large cap 62%; mid 14.5%; international: 12%; cash 3%"),
          {"large": 0.62, "mid": 0.145, "international": 0.12, "cash": 0.03})
    bad("a share twice", lambda: sc.parse_split("large 60%; large cap 5%"), "once")
    bad("a share with no percent sign", lambda: sc.parse_split("large 60"), "once")
    bad("more than the whole", lambda: sc.parse_split("large 80%; mid 30%"), "more than 100%")
    check("an all-equity total is not counted twice", sc.parse_split("equity 96%; large 70%; mid 20%; cash 4%")["equity"], 0.96)
    check("holdings with an ISIN where given", sc.parse_holdings("Beta Motors Ltd (INE000X01010) 6.1%; Alpha Bank, Ltd 8.2%"),
          [{"name": "Alpha Bank, Ltd", "isin": None, "weight": 0.082}, {"name": "Beta Motors Ltd", "isin": "INE000X01010", "weight": 0.061}])
    bad("a holding twice", lambda: sc.parse_holdings("Alpha 5%; alpha 4%"), "twice")
    bad("a holding with no share", lambda: sc.parse_holdings("Alpha Bank"), "semicolons")
    check("limits as stated", sc.parse_limits("large min 80%; international at most 35%"),
          [{"bucket": "large", "bound": "min", "share": 0.8}, {"bucket": "international", "bound": "max", "share": 0.35}])
    check("none is a statement, nothing given is not", (sc.parse_limits("none"), sc.parse_limits("")), ([], None))
    bad("a limit with no bound", lambda: sc.parse_limits("large 80%"), "as the scheme document states")
    bad("a minimum above its maximum", lambda: sc.parse_limits("mid min 40%; mid max 20%"), "above its maximum")

    print("\n=== The catalogue ===")
    read, portfolio, basis = (TOOLS[k] for k in KEYS)
    check("reading changes nothing and both writes stop at a card", (read.change_state, portfolio.change_state, basis.change_state),
          (ToolChangeState.NO, ToolChangeState.PAUSE_FOR_CONFIRMATION, ToolChangeState.PAUSE_FOR_CONFIRMATION))
    check("research and the portfolio team write", (portfolio.roles_required, basis.roles_required),
          ({R.RESEARCH_CIO, R.PORTFOLIO_TEAM}, {R.RESEARCH_CIO, R.PORTFOLIO_TEAM}))
    check("staff read as they read a scheme", read.roles_required, TOOLS["read_scheme"].roles_required)
    check("no client holds any", [k for k in KEYS if k in CLIENT_TOOLS or validate_tool_call(R.CLIENT, k, {})[0]], [])
    check("no return, rating or score is an input", [i.name for k in KEYS for i in TOOLS[k].inputs
                                                    if i.name in ("return", "returns", "score", "rating", "household_id")], [])
    for rel, token in (("frontend/app/workspace/components/artifacts/ArtifactRenderer.tsx", "SchemeScreenCard"),
                       ("frontend/lib/paneViews.ts", '"record_scheme_basis"'),
                       ("frontend/components/views/ProductsView.tsx", "/screen`")):
        check(f"wired in {Path(rel).name}", token in (ROOT / rel).read_text(encoding="utf-8"), True)
    renderer = (ROOT / "frontend/app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (ROOT / "frontend/lib/paneViews.ts").read_text(encoding="utf-8")
    check("each tool has its card and opens beside the conversation", [k for k in KEYS if f'"{k}"' not in renderer or f'"{k}"' not in panes], [])
    check("a read leads on to the scheme's documents", follow_ups.FOLLOWS["read_scheme_screen"]({}, {"symbol": "FLEX"}),
          [("read_scheme", "What do the documents of FLEX state?")])


async def db_checks() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="I", slug="i", base_currency="INR", jurisdiction="IN",
                        settings={"demonstration": True, "timezone": "Asia/Kolkata"})
            other = Firm(id=uuid.uuid4(), name="J", slug="j", base_currency="INR", jurisdiction="IN", settings={})
            kiwi = Firm(id=uuid.uuid4(), name="K", slug="k", base_currency="NZD", jurisdiction="NZ", settings={})
            s.add_all([firm, other, kiwi])
            await s.flush()
            today = firm_time.today(firm)
            now_key = today.year * 12 + today.month - 1
            users = {}
            for role in (R.RESEARCH_CIO, R.PORTFOLIO_TEAM, R.ADVISER, R.COMPLIANCE, R.CLIENT):
                users[role] = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{role.value}@i", full_name=role.value, role=role,
                                   hashed_password="x")
            s.add_all(users.values())

            def instrument(symbol, name, cls="equity", f=firm, currency="INR", tags=None, market=MarketType.PUBLIC):
                i = Instrument(id=uuid.uuid4(), firm_id=f.id, symbol=symbol, name=name, asset_class=cls, market_type=market,
                               currency=currency, values_tags=tags or {})
                s.add(i)
                return i

            def fund(code, scheme):
                return {"amfi_code": code, "scheme": scheme, "fund_plan": "direct", "tax_class": "equity_fund"}

            flex = instrument("FLEX", "Invented Flexi Fund - Direct", tags=fund("990001", "Invented Flexi Fund"))
            empty = instrument("EMPTY", "Invented New Fund - Direct", tags=fund("990002", "Invented New Fund"))
            etf = instrument("IDXETF", "Invented Index ETF")
            instrument("GILT", "Invented Gilt ETF", cls="fixed_income")
            instrument("USD1", "Invented US ETF", currency="USD")
            instrument("PVT", "Invented Private Fund", market=MarketType.PRIVATE)
            theirs = instrument("THEIRS", "Their Fund", f=other, tags=fund("990009", "Their Fund"))
            await s.flush()

            # 49 finished months ending last month. Every fourth month the reference falls 2% and the fund 1%.
            months = 49
            first = now_key - months
            fv, rv = [100.0], [200.0]
            for n in range(1, months):
                down = n % 4 == 0
                fv.append(fv[-1] * (0.99 if down else 1.015))
                rv.append(rv[-1] * (0.98 if down else 1.01))

            def price(inst, on, close, source="amfi", real=True):
                s.add(Price(firm_id=inst.firm_id, instrument_id=inst.id, as_of=on, close=close, currency="INR", source=source, is_real=real))

            from_file = 6      # the oldest six months come from a file a person loaded
            for n in range(from_file, months):
                price(flex, end_of(first + n), round(fv[n], 6))
            for n in range(months):
                price(etf, end_of(first + n), round(rv[n], 6), source="yahoo")
            price(flex, end_of(first + 20) - timedelta(days=10), 999999, source="synthetic", real=False)
            price(flex, end_of(first + 30) - timedelta(days=9), 0.01, source="declared_valuation", real=False)
            await s.flush()
            rows = "date,close\n" + "\n".join(f"{end_of(first + n).isoformat()},{fv[n]:.6f}" for n in range(from_file))
            await price_history.load(s, firm.id, by=users[R.RESEARCH_CIO], role=R.RESEARCH_CIO, text=rows, symbol="FLEX",
                                     source_note="Invented history file")
            await s.commit()

            user_ids, firm_id = {role: u.id for role, u in users.items()}, firm.id

            def ex(role):
                return ToolExecutors(s, user_ids[role], role, firm_id)

            research, adviser = ex(R.RESEARCH_CIO), ex(R.ADVISER)

            print("\n=== The screen on what is held ===")
            got = await adviser.read_scheme_screen({"symbol": "FLEX"})
            h = got["history"]
            check("49 month-ends, six of them from a file", (h["month_ends"], h["fetched"], h["from_file"], h["months_missing"]), (49, 43, 6, 0))
            check("the file and the feed are named", (h["files"][0]["source_note"], sorted(h["sources"])),
                  ("Invented history file", ["amfi", "supplied_file"]))
            check("a synthetic price and a stated valuation are in no figure", h["dates"], 49)
            w = {x["years"]: x for x in got["windows"]}
            check("one and three years are read, five is not",
                  [(y, w[y]["rolling"]["assessed"], w[y]["drawdown"]["assessed"]) for y in (1, 3, 5)],
                  [(1, True, True), (3, True, True), (5, False, False)])
            by_hand = sorted(fv[n + 12] / fv[n] - 1 for n in range(months - 12))
            check("37 one-year windows, median and range from the file and the prices together",
                  (w[1]["rolling"]["windows"], w[1]["rolling"]["median"], w[1]["rolling"]["low"], w[1]["rolling"]["high"]),
                  (37, round(by_hand[18], 4), round(by_hand[0], 4), round(by_hand[-1], 4)))
            check("a year of three rises and one fall, by hand", round(by_hand[0], 4), round(1.015 ** 9 * 0.99 ** 3 - 1, 4))
            check("three years: 13 windows, annualised", (w[3]["rolling"]["windows"], w[3]["rolling"]["median"]),
                  (13, round((1.015 ** 27 * 0.99 ** 9) ** (1 / 3) - 1, 4)))
            check("five years says what is missing", w[5]["rolling"]["reason"].startswith("0 of the 12 5-year windows needed: 49 month-end(s)"), True)
            check("the deepest fall is one down month", w[3]["drawdown"]["depth"], -0.01)
            check("nothing compared while no reference is named", (got["reference"], w[1]["capture"]["reason"], w[1]["rolling"]["against"]),
                  (None, "no reference is named for this scheme", None))
            check("manager, expense, assets and drift read not recorded",
                  (got["manager"]["recorded"], got["expense"]["assessed"], got["capacity"]["aum_change"], got["drift"]["assessed"],
                   w[1]["predates_manager"]), (False, False, None, False, None))
            check("the message says what is not assessed", "not assessed" in got["message"] and "No reference is named" in got["message"], True)
            nothing = await adviser.read_scheme_screen({"symbol": "EMPTY"})
            check("a scheme with no history has no figure at all",
                  [(x["rolling"]["assessed"], x["drawdown"]["assessed"], x["capture"]["assessed"], "median" in x["rolling"]) for x in nothing["windows"]],
                  [(False, False, False, False)] * 3)
            price(empty, today, 10.0)
            await s.flush()
            check("an unfinished month is no month-end", (await adviser.read_scheme_screen({"symbol": "EMPTY"}))["history"]["month_ends"],
                  0)

            print("\n=== Documents: the manager, expenses, assets ===")
            took_over = today - timedelta(days=730)
            for as_of, name, since, crore, inflow in ((today - timedelta(days=900), "A. Invented", today - timedelta(days=2000), 1000, "open"),
                                                      (today - timedelta(days=40), "B. Invented", took_over, 1500, "suspended")):
                await scheme_facts.record_facts(s, firm, R.RESEARCH_CIO, by="rae", symbol="FLEX", document=f"Factsheet {as_of}",
                                                as_of=as_of, manager_name=name, manager_since=since, aum_crore=crore, aum_on=as_of,
                                                inflow_status=inflow, benchmark_name="Invented Index TRI")
            for as_of, ter in ((today - timedelta(days=700), 0.60), (today - timedelta(days=30), 0.72)):
                await distribution_separation.record_ter(s, firm, R.RESEARCH_CIO, by="rae", scheme="Invented Flexi Fund", plan="direct",
                                                         ter_pct=ter, as_of=as_of, document=f"Disclosure {as_of}")
            got = await adviser.read_scheme_screen({"symbol": "FLEX"})
            m = got["manager"]
            check("the manager standing, and who came before", (m["name"], m["years"], [x["name"] for x in m["history"]]),
                  ("B. Invented", 2.0, ["B. Invented", "A. Invented"]))
            check("windows starting before they took over are flagged", [x["predates_manager"] for x in got["windows"]], [False, True, True])
            check("and the rolling set counts those wholly theirs",
                  (got["windows"][0]["rolling"]["predates_manager"], 0 < got["windows"][0]["rolling"]["under_manager"] < 37), (True, True))
            e = got["expense"]
            check("the expense trend is the recorded ratios", ([x["ter_pct"] for x in e["series"]], e["change_points"]), ([0.6, 0.72], 0.12))
            c = got["capacity"]
            check("assets rose by half and inflows are suspended", ([x["aum"] for x in c["aum"]], c["aum_change"], c["inflow_status"]),
                  ([1e10, 1.5e10], 0.5, "suspended"))
            check("capacity is not judged", c["limit"], "no strategy capacity figure is on file")
            check("the document's benchmark is shown as a name only", got["document_benchmark"], "Invented Index TRI")

            print("\n=== The reference and the limits ===")
            terms = {"symbol": "FLEX", "document": "Research note on comparison", "as_of": (today - timedelta(days=5)).isoformat(),
                     "reference": "IDXETF", "limits": "large min 80%; international max 10%; mid max 20%; small max 10%"}
            for label, change, words in (("a scheme as its own reference", {"reference": "FLEX"}, "own reference"),
                                         ("another asset class", {"reference": "GILT"}, "same asset class"),
                                         ("another currency", {"reference": "USD1"}, "currency"),
                                         ("a private holding", {"reference": "PVT"}, "private"),
                                         ("an instrument not listed", {"reference": "NOSUCH"}, "no instrument"),
                                         ("another firm's instrument", {"reference": "THEIRS"}, "no instrument"),
                                         ("nothing to record", {"reference": "", "limits": ""}, "name a reference"),
                                         ("no document", {"document": ""}, "document"), ("a date ahead", {"as_of": (today + timedelta(days=2)).isoformat()}, "ahead"),
                                         ("an unknown scheme", {"symbol": "NOSUCH"}, "no scheme")):
                await refused(f"the card refuses {label}", research.preview_change("record_scheme_basis", {**terms, **change}), words)
            for role in (R.ADVISER, R.COMPLIANCE, R.CLIENT):
                await refused(f"{role.value} cannot record, on the card", ex(role).preview_change("record_scheme_basis", terms), "research team")
                await refused(f"{role.value} cannot record, on the write", ex(role).record_scheme_basis(terms), "research team")
            await refused("nor a portfolio", adviser.record_scheme_portfolio({"symbol": "FLEX", "cap_split": "large 50%"}), "research team")
            await refused("a firm outside India records none", sc.prepare_basis(s, kiwi, R.RESEARCH_CIO, symbol="FLEX"), "Indian firm")
            card = {r["label"]: r["value"] for r in (await research.preview_change("record_scheme_basis", terms))["rows"]}
            check("the card names the reference, its history and the limits",
                  (card["Reference"], card["Reference history"], card["Limits"].startswith("No limit becomes Large cap at least 80%")),
                  ("None named becomes IDXETF · Invented Index ETF", "49 month-end(s) of real history held", True))
            check("and writes nothing", (await s.execute(select(func.count()).select_from(SchemeScreenBasis))).scalar(), 0)

            async def pend(who, tool_key, tool_inputs):
                thread = Thread(id=uuid.uuid4(), firm_id=firm.id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=who.id)
                s.add(thread)
                await s.flush()
                msg = ThreadMessage(thread_id=thread.id, role=MessageRole.ASTRA, text="", suggestions=[])
                s.add(msg)
                await s.flush()
                call = ToolCall(message_id=msg.id, tool_key=tool_key, inputs=tool_inputs)
                s.add(call)
                await s.flush()
                action = PendingAction(thread_id=thread.id, tool_call_id=call.id, confirmation_text="?", requires_user_id=who.id)
                s.add(action)
                await s.commit()
                return action.id

            rae = users[R.RESEARCH_CIO]
            gw = Gateway(s, rae.id, rae.role, firm.id)
            declined = await pend(rae, "record_scheme_basis", terms)
            await gw.confirm_pending_action(declined, False)
            check("Not now writes nothing", (await s.execute(select(func.count()).select_from(SchemeScreenBasis))).scalar(), 0)
            action = await pend(rae, "record_scheme_basis", terms)
            done = await gw.confirm_pending_action(action, True)
            check("confirmed, it is recorded", (done["status"], done["result"]["reference"]["symbol"]), ("confirmed", "IDXETF"))
            await refused("a second Confirm runs nothing", gw.confirm_pending_action(action, True), "already")
            check("once, and on the ledger", ((await s.execute(select(func.count()).select_from(SchemeScreenBasis))).scalar(),
                  (await s.execute(select(func.count()).select_from(LedgerEntry).where(LedgerEntry.event_type == "scheme_screen_basis_recorded"))).scalar()), (1, 1))
            firm = await s.get(Firm, firm_id, populate_existing=True)
            users = {role: await s.get(User, i, populate_existing=True) for role, i in user_ids.items()}
            for i in (flex, empty, etf, theirs, other, kiwi):
                await s.refresh(i)

            got = await adviser.read_scheme_screen({"symbol": "FLEX"})
            w = {x["years"]: x for x in got["windows"]}
            check("the reference is named and never called the benchmark",
                  (got["reference"]["symbol"], "not a benchmark" in got["message"]), ("IDXETF", True))
            check("it falls twice as far in each falling month: half is captured", (w[1]["capture"]["capture"], w[1]["capture"]["down_months"]), (0.5, 3))
            check("over three years too", (w[3]["capture"]["capture"], w[3]["capture"]["down_months"]), (0.5, 9))
            check("five years stays not assessed", w[5]["capture"]["assessed"], False)
            check("ahead of it in every window both cover", (w[1]["rolling"]["against"]["ahead"], w[1]["rolling"]["against"]["windows"],
                  w[1]["rolling"]["against"]["reference_median"] < w[1]["rolling"]["median"]), (37, 37, True))
            check("month-end fall beside the reference's", (w[1]["drawdown"]["month_end"], w[1]["drawdown"]["reference_month_end"]), (-0.01, -0.02))
            check("limits alone flag nothing without a disclosure", (got["drift"]["assessed"], got["drift"]["outside"], got["drift"]["reason"]),
                  (False, [], "no portfolio split is recorded from a disclosure"))

            print("\n=== Disclosures and style drift ===")
            priced = (await s.execute(select(func.count()).select_from(Price))).scalar()
            def disclosed(days, split, holdings=None):
                return {"symbol": "FLEX", "document": f"Monthly portfolio {days}", "as_of": (today - timedelta(days=days)).isoformat(),
                        "cap_split": split, **({"holdings": holdings} if holdings else {})}

            await refused("a portfolio with neither split nor holdings", research.preview_change("record_scheme_portfolio", disclosed(10, "")), "split, the holdings")
            await research.record_scheme_portfolio(disclosed(90, "large 85%; mid 10%; international 4%", "Alpha Bank 9%; Gamma Steel 5%"))
            await research.record_scheme_portfolio(disclosed(60, "large 78%; mid 15%; international 5%", "Alpha Bank 8%; Gamma Steel 4%"))
            last = disclosed(30, "large 74%; mid 18%; international 5%", "Alpha Bank 10%; Delta Power 6%")
            card = {r["label"]: r["value"] for r in (await research.preview_change("record_scheme_portfolio", last))["rows"]}
            check("the card reads the disclosure against the limits",
                  (card["Large cap at least 80%"], card["Mid cap at most 20%"], card["Small cap at most 10%"]), ("Below", "Within", "Not stated"))
            check("and writes nothing", (await s.execute(select(func.count()).select_from(SchemePortfolio))).scalar(), 2)
            out = await research.record_scheme_portfolio(last)
            d = out["drift"]
            check("below the recorded minimum, since the first of the unbroken run",
                  [(o["bucket"], o["state"], o["share"], o["since"]) for o in d["outside"]],
                  [("large", "below", 0.74, (today - timedelta(days=60)).isoformat())])
            check("a share the disclosure does not state is not stated, never nothing",
                  ([(x["bucket"], x["state"], x["share"]) for x in d["limits"]], d["not_stated"]),
                  ([("large", "below", 0.74), ("mid", "within", 0.18), ("small", "not_stated", None), ("international", "within", 0.05)], 1))
            hold = d["holdings"]
            check("what changed among the holdings",
                  ([(x["name"], x["new"], x["change"]) for x in hold["listed"]], [x["name"] for x in hold["not_in_list_now"]], hold["listed_share"]),
                  ([("Alpha Bank", False, 0.02), ("Delta Power", True, None)], ["Gamma Steel"], 0.16))
            check("and the message names it", "Outside a recorded limit: Large cap 74% against at least 80%" in out["message"], True)
            await refused("a correction of a date must restate what it held",
                          research.preview_change("record_scheme_portfolio", disclosed(30, "large 81%")), "holdings")
            await research.record_scheme_portfolio(disclosed(30, "large 81%; mid 12%; international 5%", "Alpha Bank 10%; Delta Power 6%"))
            d = (await adviser.read_scheme_screen({"symbol": "FLEX"}))["drift"]
            check("the later record of the date stands, and both are kept",
                  (d["outside"], len(d["disclosures"]), (await s.execute(select(func.count()).select_from(SchemePortfolio))).scalar()), ([], 3, 4))
            await research.record_scheme_basis({"symbol": "FLEX", "document": "Older scheme document", "as_of": (today - timedelta(days=400)).isoformat(),
                                                "limits": "large min 99%", "reference": "none"})
            seen = await adviser.read_scheme_screen({"symbol": "FLEX"})
            check("an older document stands over nothing newer", (len(seen["drift"]["limits"]), seen["reference"]["symbol"]), (4, "IDXETF"))
            await research.record_scheme_portfolio({"symbol": "EMPTY", "document": "Monthly portfolio", "as_of": today.isoformat(), "cap_split": "small 10%"})
            check("with no recorded limit nothing is flagged",
                  (lambda x: (x["assessed"], x["outside"], x["reason"]))((await adviser.read_scheme_screen({"symbol": "EMPTY"}))["drift"]),
                  (False, [], "no limit is recorded from the scheme document"))

            check("recording changes no price, shelf decision or holding",
                  [(await s.execute(select(func.count()).select_from(t))).scalar() for t in (Price, ProductDecision, Holding)], [priced, 0, 0])

            print("\n=== The list, the read API and the route ===")
            listing = await adviser.read_scheme_screen({})
            check("by symbol, with what can be read", [(r["symbol"], r["rolling_years"], r["reference"]) for r in listing["schemes"]],
                  [("EMPTY", [], None), ("FLEX", [1, 3], "IDXETF")])
            check("no return, score or rank is listed side by side",
                  sorted(k for r in listing["schemes"] for k in r if any(t in k for t in ("return", "median", "score", "rank", "capture"))), [])
            both = await sc.screens(s, firm_id=firm.id)
            check("the read API gives each of the firm's schemes", sorted(v["symbol"] for v in both.values()), ["EMPTY", "FLEX"])
            check("and its references", {k: v.symbol for k, v in (await sc.references(s, firm_id=firm.id)).items()}, {flex.id: "IDXETF"})
            check("another firm's scheme is not read", (await sc.screen_of(s, firm_id=firm.id, instrument_id=theirs.id),
                  await sc.references(s, firm_id=other.id)), (None, {}))
            await refused("nor by name", ex(R.ADVISER).read_scheme_screen({"symbol": "THEIRS"}), "no scheme")
            nz = await sc.overview(s, kiwi)
            check("a firm outside India reads none", (nz["applies"], nz["schemes"]), (False, []))
            seen = await api.read_scheme_screen("FLEX", user=users[R.ADVISER], firm=firm, session=s)
            check("the page reads the same screen", (seen["scheme"], seen["view"]["windows"][0]["capture"]["capture"]), (True, 0.5))
            check("and nothing for a product that is no scheme", await api.read_scheme_screen("IDXETF", user=users[R.ADVISER], firm=firm, session=s),
                  {"scheme": False})
            await refused("a client reads no route", api.ReaderDep.dependency(user=users[R.CLIENT]), "insufficient")
            check("the route only reads", {m for r in api.router.routes for m in r.methods}, {"GET"})

            print("\n=== Held away reads the named reference ===")
            home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Invented household")
            s.add(home)
            await s.flush()
            who = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Invented Person")
            s.add(who)
            await s.flush()
            # The reference jumps in the last month, so the fund trails it over the year.
            latest = (await s.execute(select(Price).where(Price.instrument_id == etf.id, Price.as_of == end_of(now_key - 1)))).scalar_one()
            latest.close = float(latest.close) * 1.2
            await held_away.record_holding(s, home.id, firm_id=firm.id, by="a", institution="Broker", instrument_name="Invented Flexi Fund",
                                           value=100000, value_on=today, source_document="Statement", symbol="FLEX", person_id=who.id)
            line = (await held_away.for_household(s, home.id, firm_id=firm.id))["holdings"][0]
            check("compared with the instrument named, by name",
                  (line["reference"]["symbol"], line["reference"]["named"], "benchmark" in line["reference"]["label"].lower()), ("IDXETF", True, False))
            check("and trails it", (line["gap"] is not None and line["gap"] <= -0.05, line["underperforming"]), (True, True))
            await research.record_scheme_basis({"symbol": "FLEX", "document": "Research withdraws the comparison", "as_of": today.isoformat(),
                                                "reference": "none"})
            line = (await held_away.for_household(s, home.id, firm_id=firm.id))["holdings"][0]
            check("withdrawn, it goes back to the class reference, which this firm does not price",
                  (line["reference"]["symbol"], line["reference"]["return"], line["underperforming"]), ("SPY", None, False))
            check("and the screen compares with nothing", (await adviser.read_scheme_screen({"symbol": "FLEX"}))["reference"], None)

            print("\n=== The demonstration seed ===")
            demo = Firm(id=uuid.uuid4(), name="D", slug="d", base_currency="INR", jurisdiction="IN", settings={"demonstration": True})
            s.add(demo)
            await s.flush()
            made = {sym: instrument(sym, f"{sym} name", f=demo, tags=fund(str(991000 + n), sym))
                    for n, sym in enumerate(india_scheme_screen.SCHEMES)}
            instrument(india_scheme_screen.REFERENCE, "Nifty ETF", f=demo)
            await s.flush()
            mine = made["PPFAS-FLEXI-DIRECT"]
            await sc.record_basis(s, demo, R.RESEARCH_CIO, by="a person", symbol=mine.symbol, document="A person's own document",
                                  as_of=firm_time.today(demo), limits="mid max 30%")
            check("added where nothing is on file", await india_scheme_screen.add(s, demo), 3)
            check("a second run adds nothing", await india_scheme_screen.add(s, demo), 0)
            rows_ = (await s.execute(select(SchemeScreenBasis).where(SchemeScreenBasis.firm_id == demo.id))).scalars().all()
            seeded = [r for r in rows_ if r.recorded_by.startswith("seed:")]
            check("what a person recorded is not overwritten", ([r.recorded_by for r in rows_ if r.instrument_id == mine.id]), ["a person"])
            check("each seeded record says it is a demonstration, and states no limit",
                  [(r.document.startswith("Demonstration record"), r.limits) for r in seeded], [(True, None)] * 3)
            check("no disclosure is seeded", (await s.execute(select(func.count()).select_from(SchemePortfolio).where(SchemePortfolio.firm_id == demo.id))).scalar(), 0)
            check("a firm that is not a demonstration gets nothing", await india_scheme_screen.add(s, other), 0)
    finally:
        await db.dispose()


def main() -> int:
    pure()
    asyncio.run(db_checks())
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
