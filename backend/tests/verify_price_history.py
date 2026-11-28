"""Prove price history loaded from a file a person supplies (B-444).

  - the file is read by its own headings; what cannot be read is counted, never guessed, and a code not on the firm's
    list is counted and skipped;
  - a date after today refuses the file; a reload adds nothing;
  - a price the product holds is never overwritten: a differing file figure is reported and not stored, and a real price
    that arrives later wins and shows the disagreement;
  - a supplied figure values no holding, fills no order and changes no row of `price`;
  - each file says who loaded it, when and from what; a mistaken one is withdrawn with a reason and stays on record;
  - the series read for a measure holds only dates somebody has, each with its basis, within one firm;
  - staff read, a client never does; operations, the portfolio team, research and administrators write, on the tool and
    the route alike, behind a Confirm card that names every figure and runs once;
  - nothing is downloaded.

Every figure below is a test figure. Runs against a throwaway SQLite database.

    python -m tests.verify_price_history
"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
import uuid
from datetime import date, timedelta
from pathlib import Path

import structlog
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import price_history as api
from app.aurea_core import firm_time, price_history as ph
from app.aurea_core.valuation import latest_prices, revalue_firm
from app.conduit.execution import PaperVenue, VenueError
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, OPEN_VIEWS, TOOLS, ToolChangeState, tools_for_role, validate_tool_call
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.gateway import Gateway, GatewayError
from app.models.enums import UserRole as R
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.portfolio import Holding, Instrument, Price
from app.models.price_history import PriceHistoryPoint, PriceImport
from app.models.tenant import Firm
from app.models.thread import MessageRole, PendingAction, Thread, ThreadKind, ThreadMessage, ToolCall

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
KEYS = ("read_price_history", "load_price_history", "withdraw_price_history")
WRITES = KEYS[1:]
LOADERS = {R.OPERATIONS, R.PORTFOLIO_TEAM, R.RESEARCH_CIO, R.ADMIN}
STAFF = {r for r in R if r not in (R.CLIENT, R.SUPERADMIN)}
AMFI_HEAD = ("Scheme Code;Scheme Name;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;"
             "Repurchase Price;Sale Price;Date")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, ph.PriceHistoryError, VenueError, GatewayError) as e:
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


def dmy(d: date) -> str:
    return d.strftime("%d-%b-%Y")


def amfi(*rows: tuple) -> str:
    """An AMFI-shaped file: (code, scheme name, nav, date) rows under its section and fund-house titles."""
    lines = [AMFI_HEAD, "", "Open Ended Schemes ( Equity Scheme - Test )", "", "Test Mutual Fund"]
    lines += [f"{code};{name};INF000TEST01;;{nav};;;{dmy(on) if isinstance(on, date) else on}" for code, name, nav, on in rows]
    return "\n".join(lines)


def csv_of(head: str, *rows: str) -> str:
    return "\n".join([head, *rows])


def catalogue() -> None:
    print("\n=== The tools, who holds them, and where they show ===")
    check("reading changes nothing", TOOLS["read_price_history"].change_state, ToolChangeState.NO)
    check("both writes stop for a Confirm", [TOOLS[k].change_state for k in WRITES], [ToolChangeState.PAUSE_FOR_CONFIRMATION] * 2)
    check("every staff role reads", set(TOOLS["read_price_history"].roles_required), STAFF)
    check("operations, portfolio, research and admin write", [set(TOOLS[k].roles_required) for k in WRITES], [LOADERS] * 2)
    check("the module and the catalogue agree", (ph.LOADERS == {str(r) for r in LOADERS}, ph.READERS == {str(r) for r in STAFF}), (True, True))
    check("a client holds none", [k for k in KEYS if k in CLIENT_TOOLS or k in tools_for_role(R.CLIENT)], [])
    check("an adviser's call to load is refused by the gateway's check",
          validate_tool_call(R.ADVISER, "load_price_history", {"csv_text": "x", "source": "y"})[0], False)
    check("the prices view opens beside the conversation", OPEN_VIEWS["prices"][0], "/studio/prices")

    app = ROOT / "backend" / "app"
    readers = sorted(p.relative_to(app).as_posix() for p in app.rglob("*.py")
                     if re.search(r"PriceHistoryPoint|price_history_point", p.read_text(encoding="utf-8")))
    check("only the module reads the supplied points, so nothing values or fills from them",
          readers, ["aurea_core/price_history.py", "models/price_history.py"])
    module = (app / "aurea_core" / "price_history.py").read_text(encoding="utf-8")
    check("nothing is downloaded", [w for w in ("httpx", "http://", "https://", "fetch_", "requests", "urllib") if w in module], [])
    check("the module deletes no record and writes no price", [w for w in ("session.delete", "delete(", "Price(") if re.search(rf"(?<![A-Za-z_]){re.escape(w)}", module)], [])
    uses = re.compile(r"aurea_core\.price_history|from app\.aurea_core import[^\n]*\bprice_history\b|PriceHistoryPoint|PriceImport\b")
    check("no seed or simulation invents history", [p.name for d in (ROOT / "backend" / "seed", app / "simulations")
                                                    for p in d.rglob("*.py") if uses.search(p.read_text(encoding="utf-8"))], [])
    check("a client's own view reads none of it", "price_history" in (app / "aurea_core" / "client_view.py").read_text(encoding="utf-8"), False)

    front = ROOT / "frontend"
    read = lambda p: (front / p).read_text(encoding="utf-8")  # noqa: E731
    renderer, panes = read("app/workspace/components/artifacts/ArtifactRenderer.tsx"), read("lib/paneViews.ts")
    check("each tool draws a card and opens the view", [k for k in KEYS if f'case "{k}":' not in renderer or f'case "{k}":' not in panes], [])
    check("the panel is on the Prices page", "<PriceHistoryPanel />" in read("components/views/PricesView.tsx"), True)
    panel = read("components/views/PriceHistoryPanel.tsx")
    check("the page previews before it loads, and asks Astra to withdraw", all(w in panel for w in
          ("/api/price-history/preview", "price-history-load", "price-history-file", "price-history-source", "nav.say")), True)


async def build(s, slug: str, country: str = "IN", currency: str = "INR"):
    firm = Firm(id=uuid.uuid4(), name=slug.title(), slug=slug, base_currency=currency, jurisdiction=country, settings={})
    s.add(firm)
    await s.flush()
    return firm


def user(s, firm, name, role):
    u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{uuid.uuid4().hex}@x.test", full_name=name, role=role, hashed_password="x", is_active=True)
    s.add(u)
    return u


def instrument(s, firm, symbol, name, *, currency="INR", market="public", **tags):
    i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=name, asset_class="equity", market_type=market,
                   currency=currency, values_tags=tags)
    s.add(i)
    return i


async def count(s, model, *where) -> int:
    return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def book(s, firm) -> list[tuple]:
    """Every row of `price` and every holding's value and lineage, to prove a load leaves them alone."""
    prices = (await s.execute(select(Price.instrument_id, Price.as_of, Price.close, Price.source, Price.is_real)
                              .where(Price.firm_id == firm.id).order_by(Price.instrument_id, Price.as_of))).all()
    holdings = (await s.execute(select(Holding.id, Holding.market_value, Holding.lineage, Holding.confidence)
                                .where(Holding.firm_id == firm.id).order_by(Holding.id))).all()
    latest = await latest_prices(s, firm.id)
    return [tuple(map(str, r)) for r in prices] + [tuple(map(str, r)) for r in holdings] + sorted(
        (str(k), str(v.as_of), str(v.close)) for k, v in latest.items())


async def db_checks() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = await build(s, "oak-in")
            other = await build(s, "elm-in")
            today = firm_time.today(firm)
            day = lambda back: today - timedelta(days=back)  # noqa: E731
            ops = user(s, firm, "Opal Ops", R.OPERATIONS)
            res = user(s, firm, "Rae Research", R.RESEARCH_CIO)
            adv = user(s, firm, "Ann Adviser", R.ADVISER)
            cli = user(s, firm, "Cleo Client", R.CLIENT)
            them = user(s, other, "Odo Ops", R.OPERATIONS)
            fund = instrument(s, firm, "FUND1", "Test Flexi Cap Direct", amfi_code="100001", isin="INFTEST00001")
            second = instrument(s, firm, "FUND2", "Test Short Duration Direct", amfi_code="100002")
            nofeed = instrument(s, firm, "NOFEED", "Test Placeholder Fund", amfi_code="100003")
            pe = instrument(s, firm, "PRIV", "Test Private Fund", market="private", amfi_code="100004")
            usd = instrument(s, firm, "ABC", "Test US ETF", currency="USD")
            instrument(s, firm, "TWIN1", "Test Twin One", amfi_code="100009")
            instrument(s, firm, "TWIN2", "Test Twin Two", amfi_code="100009")
            theirs = instrument(s, other, "FUND1", "Their Fund", amfi_code="100001")
            await s.flush()
            for i, on, close, source, real in ((fund, day(3), 101.2345, "amfi", True), (fund, day(2), 102.5, "amfi", True),
                                               (nofeed, day(40), 10.0, "synthetic", False), (pe, day(30), 25.0, "declared_valuation", False),
                                               (theirs, day(9), 999.0, "amfi", True)):
                s.add(Price(firm_id=i.firm_id, instrument_id=i.id, as_of=on, close=close, currency="INR", source=source, is_real=real))
            h = Household(id=uuid.uuid4(), firm_id=firm.id, name="Test Family")
            s.add(h)
            await s.flush()
            p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name="Test Person")
            s.add(p)
            await s.flush()
            m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name="m", mandate_type="advisory", suitability={}, constraints={})
            s.add(m)
            await s.flush()
            acct = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name="a", currency="INR", cash_balance=0)
            s.add(acct)
            await s.flush()
            for i in (fund, nofeed, second):
                s.add(Holding(id=uuid.uuid4(), firm_id=firm.id, account_id=acct.id, instrument_id=i.id, quantity=10, market_value=0, cost_basis=0))
            await s.flush()
            await revalue_firm(s, firm.id)
            await s.commit()

            def ex(u, f=firm):
                return ToolExecutors(s, u.id, u.role, f.id)

            print("\n=== Reading the file ===")
            text = amfi(("100001", "Test Flexi Cap - Direct - Growth", "100.0001", day(5)),
                        ("100001", "Test Flexi Cap - Direct - Growth", "100.5000", day(4)),
                        ("100001", "Test Flexi Cap - Direct - Growth", "101.2345", day(3)),   # agrees with the fetched
                        ("100001", "Test Flexi Cap - Direct - Growth", "150.0000", day(2)),   # differs from the fetched
                        ("100001", "Test Flexi Cap - Direct - Growth", "N.A.", day(1)),
                        ("100002", "Test Short Duration", "20.1000", day(5)),
                        ("100003", "Test Placeholder", "11.0000", day(40)),
                        ("100003", "Test Placeholder", "12.0000", day(1)),
                        ("100004", "Test Private", "30.0000", day(5)),
                        ("100009", "Test Twin", "30.0000", day(5)),
                        ("999999", "A scheme not on file", "1.0000", day(5)),
                        ("999999", "A scheme not on file", "1.1000", day(4))) + "\n100002;short;row"
            before = await book(s, firm)
            plan = await ph.prepare(s, firm.id, role=R.OPERATIONS, text=text, source_note="Downloaded by Opal from AMFI's history page")
            c = plan.counts
            check("every data row is counted", c["rows"], 13)
            check("what it would add", c["added"], 5)
            check("agrees with, and differs from, a fetched price", (c["agrees_with_fetched"], c["differs_from_fetched"]), (1, 1))
            check("skipped rows say why", c["skipped"], {"unreadable_value": 1, "wrong_columns": 1, "private": 1, "matches_two": 1, "unknown_code": 2})
            check("unknown codes are named once", (c["unknown_codes"], plan.unknown), (1, [{"code": "999999", "name": "A scheme not on file"}]))
            check("a figure beside a placeholder is said", c["beside_placeholder"], 1)
            check("the file's own name for a scheme is shown beside ours",
                  [(r["symbol"], r["name_in_file"]) for r in plan.instruments][0], ("FUND1", "Test Flexi Cap - Direct - Growth"))
            check("the difference names both figures", [(d["symbol"], d["file_value"], d["held_value"], d["held_source"]) for d in plan.differences],
                  [("FUND1", "150.00", "102.50", "amfi")])
            check("preparing writes nothing", (await count(s, PriceImport), await count(s, PriceHistoryPoint)), (0, 0))
            daily = "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date\n" \
                    f"100002;-;-;Test Short Duration;20.2;{dmy(day(6))}"
            check("AMFI's daily layout reads by its headings too", [(str(r.value), r.on) for r in ph.parse(daily)[1]], [("20.200000", day(6))])
            odd = ph.parse(csv_of("date,close", "01/02/2024,10", "2024-01-02,\"12,5\"", "2024-01-03,0", "2024-01-04,-3", "2024-01-05,1e3",
                                  "2024-13-01,4", "1850-01-01,4", "2024-01-06,10.5"))
            check("an ambiguous date or figure is never guessed", (len(odd[1]), dict(odd[2])), (1, {"unreadable_date": 3, "unreadable_value": 4}))
            check("a byte order mark and Windows line ends are read", len(ph.parse(chr(0xFEFF) + "Date,Close\r\n2024-01-02,3\r\n")[1]), 1)
            for label, bad_text, why in (("no recognised columns", "when,what\n1,2", "not recognised"),
                                         ("two value columns", "date,close,nav\n2024-01-02,1,2", "not recognised"),
                                         ("two instrument columns", "date,close,symbol,isin\n2024-01-02,1,A,B", "not recognised"),
                                         ("a semicolon file without AMFI's headings", "date;nav\n2024-01-02;1", "not recognised"),
                                         ("an empty file", "   ", "empty"), ("a header alone", "date,close", "no rows")):
                await refused(label, ph.prepare(s, firm.id, role=R.OPERATIONS, text=bad_text, source_note="a source"), why)

            print("\n=== Refusals before anything is written ===")
            future = amfi(("100001", "x", "100.0", day(8)), ("100002", "x", "20.0", today + timedelta(days=1)))
            await refused("a date after today refuses the whole file", ph.load(s, firm.id, by=ops, role=ops.role, text=future, source_note="a source"),
                          "after today", "FUND2")
            await refused("with no source said", ph.load(s, firm.id, by=ops, role=ops.role, text=text, source_note=" "), "where the file came from")
            await refused("a source too long for the column", ph.load(s, firm.id, by=ops, role=ops.role, text=text, source_note="x" * 301), "300")
            await refused("an adviser cannot load", ph.load(s, firm.id, by=adv, role=adv.role, text=text, source_note="a source"), "operations")
            await refused("nor through the tool", ex(adv).load_price_history({"csv_text": text, "source": "a source"}), "operations")
            await refused("nor see its card", ex(adv).preview_change("load_price_history", {"csv_text": text, "source": "a source"}), "operations")
            await refused("a client cannot read", ex(cli).read_price_history({}), "staff")
            await refused("a file naming no instrument needs one said",
                          ph.load(s, firm.id, by=ops, role=ops.role, text=f"date,close\n{day(9)},5", source_note="a source"), "symbol")
            await refused("a symbol not on the list", ph.load(s, firm.id, by=ops, role=ops.role, text=f"date,close\n{day(9)},5",
                                                              source_note="a source", symbol="NOPE"), "no instrument")
            check("nothing was written by any of them", (await count(s, PriceImport), await count(s, PriceHistoryPoint), await count(s, AuditEvent)), (0, 0, 0))

            print("\n=== Loading, and what it leaves alone ===")
            out = await ph.load(s, firm.id, by=ops, role=ops.role, text=text, source_note="Downloaded by Opal from AMFI's history page",
                                file_name="history.txt")
            await s.commit()
            check("the dates are stored", await count(s, PriceHistoryPoint), 5)
            check("who, when, from what", (out["loaded_by"], out["loaded_on"], out["source_note"], out["file_name"], out["channel"], out["format"]),
                  ("Opal Ops", today.isoformat(), "Downloaded by Opal from AMFI's history page", "history.txt", "page", "amfi_history"))
            audit = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "price.history_loaded"))).scalars().all()
            check("on the audit log with the person", [(a.actor_id, a.detail["counts"]["added"]) for a in audit], [(ops.id, 5)])
            check("the unknown code created no instrument and no price", await count(s, Instrument, Instrument.firm_id == firm.id), 7)
            await revalue_firm(s, firm.id)
            await s.commit()
            check("no price row, latest price or holding changed, even after revaluing", await book(s, firm) == before, True)
            order = type("O", (), {"instrument_id": nofeed.id})()
            await refused("an order does not fill on a newer figure from a file", PaperVenue()._price(s, order), "synthetic")
            bare = type("O", (), {"instrument_id": second.id})()
            await refused("nor where the file is the only figure there is", PaperVenue()._price(s, bare), "no price")
            await refused("reloading the same file adds nothing",
                          ph.load(s, firm.id, by=ops, role=ops.role, text=text, source_note="a source"), "nothing", "5 are already loaded")
            check("and records nothing", (await count(s, PriceImport), await count(s, PriceHistoryPoint)), (1, 5))

            more = amfi(("100001", "x", "100.0001", day(5)),          # already loaded
                        ("100001", "x", "100.9000", day(4)),          # differs from the loaded file
                        ("100001", "x", "99.0000", day(7)),           # new
                        ("100001", "x", "99.0000", day(7)),           # repeated
                        ("100002", "x", "19.0000", day(8)),           # two figures for one date
                        ("100002", "x", "19.5000", day(8)))
            out2 = await ph.load(s, firm.id, by=res, role=res.role, text=more, source_note="Rae's copy")
            await s.commit()
            c = out2["counts"]
            check("only the new date is added", (c["added"], c["already_on_file"], c["repeated_in_file"], c["differs_from_loaded"], c["two_values_in_file"]),
                  (1, 1, 1, 1, 2))
            check("what disagreed is reported", sorted((d["kind"], d["symbol"], d["file_value"], d["held_value"]) for d in out2["differences"]),
                  [("differs_from_loaded", "FUND1", "100.90", "100.50"), ("two_values_in_file", "FUND2", "19.00 and 19.50", None)])
            held = (await s.execute(select(PriceHistoryPoint.value).where(PriceHistoryPoint.instrument_id == fund.id,
                                                                          PriceHistoryPoint.as_of == day(4)))).scalars().all()
            check("the first loaded figure stands", [float(v) for v in held], [100.5])

            rounded = await ph.prepare(s, firm.id, role=R.OPERATIONS, text=f"date,close\n{day(3)},101.23", source_note="a sheet", symbol="FUND1")
            check("a figure to fewer places agrees if the fetched one rounds to it", rounded.counts["agrees_with_fetched"], 1)
            by_isin = await ph.prepare(s, firm.id, role=R.OPERATIONS, text=f"isin,date,nav\nINFTEST00001,{day(11)},90", source_note="a sheet")
            check("an ISIN names the instrument", [(r["symbol"], r["add"]) for r in by_isin.instruments], [("FUND1", 1)])
            wrong = await ph.prepare(s, firm.id, role=R.OPERATIONS, text=f"symbol,date,close,currency\nABC,{day(9)},5,INR\nFUND1,{day(11)},5,\nFUND2,{day(11)},5,INR",
                                     source_note="a sheet", symbol="FUND2")
            check("another currency and another instrument are left out", wrong.counts["skipped"], {"other_instrument": 2})
            cur = await ph.prepare(s, firm.id, role=R.OPERATIONS, text=f"symbol,date,close,currency\nABC,{day(9)},5,INR", source_note="a sheet")
            check("a figure in another currency is not stored", (cur.counts["added"], cur.counts["skipped"]), (0, {"other_currency": 1}))

            print("\n=== The series a measure reads ===")
            series = await ph.read_series(s, [fund.id, second.id, nofeed.id, pe.id, theirs.id], firm_id=firm.id)
            f = series[fund.id]
            check("ascending, one per date, only dates somebody has", [p.on for p in f.points], [day(7), day(5), day(4), day(3), day(2)])
            check("each says its basis", [(p.basis, p.source) for p in f.points],
                  [("supplied_file", "supplied_file")] * 3 + [("fetched", "amfi")] * 2)
            check("the values", [p.value for p in f.points], [99.0, 100.0001, 100.5, 101.2345, 102.5])
            check("coverage", f.coverage(), {"points": 5, "first": day(7).isoformat(), "last": day(2).isoformat(), "fetched": 2, "from_file": 3})
            check("a file point leads to who loaded it", sorted(v["loaded_by"] for v in f.imports.values()), ["Opal Ops", "Rae Research"])
            check("a placeholder is never part of a series", [(p.on, p.value) for p in series[nofeed.id].points], [(day(40), 11.0), (day(1), 12.0)])
            check("nor is a stated valuation", series[pe.id].points, [])
            check("another firm's instrument is left out", theirs.id in series, False)
            clipped = (await ph.read_series(s, [fund.id], firm_id=firm.id, start=day(5), end=day(3)))[fund.id]
            check("start and end bound it", [p.on for p in clipped.points], [day(5), day(4), day(3)])
            check("the other firm sees none of ours", (await ph.read_series(s, [fund.id], firm_id=other.id), (await ph.for_firm(s, other.id))["imports"]), ({}, []))

            s.add(Price(firm_id=firm.id, instrument_id=fund.id, as_of=day(5), close=107.0, currency="INR", source="amfi", is_real=True))
            await s.flush()
            f = (await ph.read_series(s, [fund.id], firm_id=firm.id))[fund.id]
            check("a real price that arrives later wins", [(p.value, p.basis) for p in f.points if p.on == day(5)], [(107.0, "fetched")])
            check("and the disagreement shows", [(d["on"], d["file_value"], d["fetched_value"]) for d in f.differences],
                  [(day(5).isoformat(), 100.0001, 107.0)])
            s.add(Price(firm_id=firm.id, instrument_id=fund.id, as_of=day(20), close=1.0, currency="USD", source="yahoo", is_real=True))
            await s.flush()
            f = (await ph.read_series(s, [fund.id], firm_id=firm.id))[fund.id]
            check("a price in another currency is not mixed in", (f.other_currency, day(20) in [p.on for p in f.points]), (1, False))
            for later in (await s.execute(select(Price).where(Price.instrument_id == fund.id,
                                                              Price.as_of.in_([day(5), day(20)])))).scalars().all():
                await s.delete(later)
            await s.commit()

            print("\n=== The tools, their cards, and once ===")
            rows_text = f"date,close\n{day(15)},98.1\n{day(14)},98.2\n{day(3)},777"
            inputs = {"csv_text": rows_text, "source": "Rows Rae read from the fund house's sheet", "symbol": "FUND1"}
            n_before = (await count(s, PriceImport), await count(s, PriceHistoryPoint))
            card = {r["label"]: r["value"] for r in (await ex(res).preview_change("load_price_history", inputs))["rows"]}
            shown = " ".join(card.values())
            check("the card names every figure it would add", all(w in shown for w in (f"{day(15)} INR 98.10", f"{day(14)} INR 98.20")), True)
            check("and what is not stored", card.get("Not stored"), f"FUND1 {day(3)}: file 777.00, held 101.2345 (amfi)")
            check("its source, and that it values and fills nothing", (card.get("From"), card.get("Changes")), (inputs["source"], ph.NO_EFFECT))
            check("the card writes nothing", (await count(s, PriceImport), await count(s, PriceHistoryPoint)), n_before)
            long = "date,close\n" + "\n".join(f"{day(100 + k)},{50 + k}" for k in range(61))
            await refused("more rows than a card can show go to the page",
                          ex(res).preview_change("load_price_history", {**inputs, "csv_text": long}), "Prices page")
            page_plan = await ph.prepare(s, firm.id, role=R.RESEARCH_CIO, text=long, source_note="a sheet", symbol="FUND1")
            check("where they load", page_plan.counts["added"], 61)
            await refused("a card is refused when nothing would be added",
                          ex(res).preview_change("load_price_history", {**inputs, "csv_text": f"date,close\n{day(3)},101.2345"}), "nothing")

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

            res_id, res_role, firm_id, fund_id = res.id, res.role, firm.id, fund.id
            gw = Gateway(s, res_id, res_role, firm_id)
            action = await pend(res, "load_price_history", inputs)
            done = await gw.confirm_pending_action(action, True)
            check("confirmed, it loads through the conversation", (done["status"], done["result"]["counts"]["added"], done["result"]["channel"]),
                  ("confirmed", 2, "conversation"))
            check("and says what it does not do", "value no holding" in done["result"]["message"], True)
            await refused("a second Confirm runs nothing", gw.confirm_pending_action(action, True), "already")
            check("one file, two dates", (await count(s, PriceImport), await count(s, PriceHistoryPoint)), (n_before[0] + 1, n_before[1] + 2))
            declined = await pend(res, "load_price_history", {**inputs, "csv_text": f"date,close\n{day(17)},97"})
            await gw.confirm_pending_action(declined, False)
            check("Not now writes nothing", await count(s, PriceImport), n_before[0] + 1)

            reading = await ex(adv).read_price_history({"symbol": "fund1"})
            check("an adviser reads one series with each value's basis",
                  (reading["from_file"], reading["fetched"], {p["basis"] for p in reading["latest"]}), (5, 2, {"fetched", "supplied_file"}))
            check("the rows that were not stored are listed", sorted(d["file_value"] for d in reading["not_stored"]), ["100.90", "150.00", "777.00"])
            check("and the message separates the two", "5 from a supplied file" in reading["message"] and "2 fetched" in reading["message"], True)
            listing = await ex(adv).read_price_history({})
            check("and the firm's files", (len(listing["imports"]), [r["symbol"] for r in listing["instruments"]]),
                  (3, ["FUND1", "FUND2", "NOFEED"]))

            print("\n=== Withdrawing a file ===")
            first_id = next(i["import_id"] for i in listing["imports"] if i["loaded_by"] == "Opal Ops")
            await refused("with no reason", ex(res).preview_change("withdraw_price_history", {"import_id": first_id, "reason": ""}), "reason")
            await refused("an adviser cannot", ex(adv).withdraw_price_history({"import_id": first_id, "reason": "wrong file"}), "operations")
            await refused("another firm cannot", ph.withdraw(s, first_id, firm_id=other.id, by=them, role=them.role, reason="wrong file"), "no such file")
            card = {r["label"]: r["value"] for r in (await ex(res).preview_change(
                "withdraw_price_history", {"import_id": first_id, "reason": "wrong file"}))["rows"]}
            check("the card names the file and what stops being read",
                  (card["File"], card["FUND1"], card["Reason"]),
                  ("history.txt", f"2 date(s), {day(5)} to {day(4)}", "wrong file"))
            action = await pend(res, "withdraw_price_history", {"import_id": first_id, "reason": "wrong file"})
            done = await gw.confirm_pending_action(action, True)
            check("withdrawn, with who and why", (done["result"]["withdrawn"]["reason"], done["result"]["withdrawn"]["on"]), ("wrong file", today.isoformat()))
            check("the record and its points stay", (await count(s, PriceImport), await count(s, PriceHistoryPoint)), (3, 8))
            f = (await ph.read_series(s, [fund_id], firm_id=firm_id))[fund_id]
            check("its dates are no longer read", [p.on for p in f.points], [day(15), day(14), day(7), day(3), day(2)])
            res = await s.get(User, res_id, populate_existing=True)
            firm = await s.get(Firm, firm_id, populate_existing=True)
            await refused("not twice", ph.withdraw(s, first_id, firm_id=firm_id, by=res, role=res.role, reason="again"), "already withdrawn")
            fixed = await ph.load(s, firm_id, by=res, role=res.role, text=amfi(("100001", "x", "100.9000", day(4))), source_note="Corrected file")
            await s.commit()
            f = (await ph.read_series(s, [fund_id], firm_id=firm_id))[fund_id]
            check("a corrected file can then be loaded", (fixed["counts"]["added"], [p.value for p in f.points if p.on == day(4)]), (1, [100.9]))
            check("both changes are on the audit log", await count(s, AuditEvent, AuditEvent.event_type == "price.history_withdrawn"), 1)

            print("\n=== The routes ===")
            ops = await s.get(User, ops.id, populate_existing=True)
            adv = await s.get(User, adv.id, populate_existing=True)
            cli = await s.get(User, cli.id, populate_existing=True)
            for label, who in (("a client reads no route", cli),):
                await refused(label, api.ReaderDep.dependency(user=who), "insufficient")
            await refused("an adviser cannot write through the route", api.LoaderDep.dependency(user=adv), "insufficient")
            check("an adviser may read it", (await api.ReaderDep.dependency(user=adv)).id, adv.id)
            check("every write route is the loaders'", sorted(
                r.path for r in api.router.routes if "POST" in r.methods
                and any(d.call is api.LoaderDep.dependency for d in r.dependant.dependencies)),
                ["/api/price-history", "/api/price-history/preview", "/api/price-history/{import_id}/withdraw"])
            body = api.FileIn(csv_text=f"date,close\n{day(25)},80", symbol="FUND2")
            looked = await api.preview(body, user=ops, firm=firm, session=s)
            check("the page previews before the source is said", (looked["preview"], looked["counts"]["added"], looked["can_load"]), (True, 1, True))
            await refused("and does not load without it", api.load(body, user=ops, firm=firm, session=s), "where the file came from")
            body.source = "A sheet from the fund house"
            loaded = await api.load(body, user=ops, firm=firm, session=s)
            await s.commit()
            check("the route loads through the same module", (loaded["channel"], loaded["counts"]["added"]), ("page", 1))
            view = await api.read(symbol=None, user=adv, firm=firm, session=s)
            check("the page knows who may load", view["can_load"], False)
            gone = await api.withdraw(uuid.UUID(loaded["import_id"]), api.WithdrawIn(reason="entered in error"), user=ops, firm=firm, session=s)
            check("and withdraws", gone["withdrawn"]["reason"], "entered in error")
    finally:
        await db.dispose()


def main() -> int:
    catalogue()
    asyncio.run(db_checks())
    print(f"\n{'=' * 64}\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
