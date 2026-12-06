"""Prove the PMS tax drag (B-546, India L200-6 R18).

  - a client's realised gains for a completed tax year and the manager's turnover are recorded from a statement, behind a Confirm card, added and never
    edited, the latest row for a year standing; a bucket not stated is not zero; a year still running, an unstated everything, a bad year name,
    a missing document and a role outside the recorders are refused;
  - the tax is `tax_india`'s own on the four buckets, per taxpayer: one person's two mandates net, a husband's loss never reaches a wife, and an
    HUF stands alone;
  - the drag reads in rupees beside the reported return, in points of the opening value only where the statement gives it; a client with no
    statement is "not assessed", with no estimate, and what is not modelled travels with the figure;
  - the book's sales this tax year are listed beside the statements and added to nothing;
  - the quarter report carries the drag; the tools and the Licences route are staff's, and a client holds none.

Every figure and name below is a test figure. Runs against a throwaway SQLite database, with no network.

    python -m tests.verify_pms_tax_drag
"""
from __future__ import annotations

import asyncio
import sys
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import firm_time, law_figures, markets, pms, pms_tax_drag as ptd, tax_india
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import MandateType, UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.identity import User
from app.models.pms_tax_drag import PmsRealisedYear
from app.models.portfolio import Transaction
from app.models.tenant import Firm
from seed import india_demo

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def truth(label: str, got) -> None:
    check(label, bool(got), True)


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except (ptd.DragError, ExecutorError, ValueError) as exc:
        ok = contains.lower() in str(exc).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: {exc}")
        return
    FAIL.append(label)
    print(f"  FAIL  {label}: was not refused")


async def new_pms_holder(s, firm, household, name: str, *, tax: dict | None = None, entity: bool = False) -> Mandate:
    owner = {}
    if entity:
        e = LegalEntity(firm_id=firm.id, household_id=household.id, name=name, entity_type="huf", governance={"tax": tax or {}})
        s.add(e)
        await s.flush()
        owner = {"entity_id": e.id}
    else:
        p = Person(firm_id=firm.id, household_id=household.id, full_name=name, date_of_birth=date(1975, 1, 1), kyc={"status": "verified"},
                   profile={"risk_profile": "balanced", "tax": tax or {}})
        s.add(p)
        await s.flush()
        owner = {"person_id": p.id}
    m = Mandate(firm_id=firm.id, name=f"{name} - PMS test", mandate_type=MandateType.DISCRETIONARY,
                suitability={"risk_profile": "balanced", "capacity_for_loss": "high", "values_exclusions": []},
                constraints={"service_track": "pms_discretionary"}, **owner)
    s.add(m)
    await s.flush()
    s.add(Account(firm_id=firm.id, mandate_id=m.id, name=f"{name} demat", custodian="CDSL", currency="INR", cash_balance=0, registration_type="individual"))
    await s.flush()
    return m


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = await india_demo.build(s)
            await s.commit()
            today = firm_time.today(firm)
            users = {u.role: u for u in (await s.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
            pm, ops, adv = users[UserRole.PORTFOLIO_TEAM], users[UserRole.OPERATIONS], users[UserRole.ADVISER]
            sharma = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == "The Sharma Family"))).scalars().first()
            ex = lambda u: ToolExecutors(s, u.id, u.role, firm.id)  # noqa: E731
            this_year = markets.tax_year(markets.MARKETS["IN"], today)
            began = int(this_year["label"][:4])
            y1, y2 = f"{began - 2}-{(began - 1) % 100:02d}", f"{began - 1}-{began % 100:02d}"

            husband = await new_pms_holder(s, firm, sharma, "Drag Husband", tax={"marginal_rate": 0.30, "annual_income": 4_000_000})
            wife = await new_pms_holder(s, firm, sharma, "Drag Wife", tax={"marginal_rate": 0.30, "annual_income": 2_000_000})
            huf = await new_pms_holder(s, firm, sharma, "Drag HUF", tax={}, entity=True)
            quiet = await new_pms_holder(s, firm, sharma, "Drag Quiet", tax={})
            await s.commit()

            print("\n=== The figures are the law's, held once ===")
            st, lt, ex_, cess = (law_figures.value("in_cg_equity_st_rate", today), law_figures.value("in_cg_equity_lt_rate", today),
                                 law_figures.value("in_cg_equity_lt_exemption", today), law_figures.value("in_cess", today))
            check("the module takes tax_india's own buckets", ptd.BUCKETS, tax_india.BUCKETS)
            truth("what is not modelled includes tax_india's list and the rates-by-year caveat",
                  all(n in ptd.NOT_MODELLED for n in tax_india.NOT_MODELLED) and any("rates of the year" in n for n in ptd.NOT_MODELLED))

            print("\n=== Recording: from a statement, refused where it must be ===")
            good = dict(mandate_id=wife.id, tax_year=y2, document="Manager's capital gains statement, filed", st_equity=1_000_000, lt_equity=500_000,
                        turnover_ratio=2.4, reported_return_pct=14.0, opening_value=10_000_000)
            await refused("a role outside the recorders may not record", ptd.record_realised_year(s, firm, UserRole.ADVISER, by=adv.email, **good), "portfolio team")
            await refused("a year still running is refused", ptd.record_realised_year(s, firm, UserRole.OPERATIONS, by=ops.email, **{**good, "tax_year": this_year["label"]}), "has not ended")
            await refused("a tax year is named as India names it", ptd.record_realised_year(s, firm, UserRole.OPERATIONS, by=ops.email, **{**good, "tax_year": "2025"}), "2025-26")
            await refused("two years that do not follow are refused", ptd.record_realised_year(s, firm, UserRole.OPERATIONS, by=ops.email, **{**good, "tax_year": "2024-27"}), "tax year")
            await refused("a statement is named", ptd.record_realised_year(s, firm, UserRole.OPERATIONS, by=ops.email, **{**good, "document": "x"}), "filed")
            await refused("a statement that states nothing is refused", ptd.record_realised_year(
                s, firm, UserRole.OPERATIONS, by=ops.email, mandate_id=wife.id, tax_year=y2, document="Statement, filed"), "at least one")
            await refused("a gain is a number", ptd.record_realised_year(s, firm, UserRole.OPERATIONS, by=ops.email, **{**good, "st_equity": "lots"}), "number")
            await refused("a turnover cannot be negative", ptd.record_realised_year(s, firm, UserRole.OPERATIONS, by=ops.email, **{**good, "turnover_ratio": -1}), "negative")
            await refused("a source is the manager's or the demat's", ptd.record_realised_year(s, firm, UserRole.OPERATIONS, by=ops.email, **{**good, "source": "guess"}), "statement or demat")
            await refused("a mandate that is not a PMS client is refused", ptd.record_realised_year(
                s, firm, UserRole.OPERATIONS, by=ops.email, **{**good, "mandate_id": "00000000-0000-0000-0000-000000000000"}), "not a PMS client")
            check("none of that wrote a row", (await s.execute(select(func.count()).select_from(PmsRealisedYear))).scalar(), 0)

            card = await ex(ops).preview_change("record_pms_realised", {**{k: str(v) for k, v in good.items()}})
            labels = {r["label"]: r["value"] for r in card["rows"]}
            truth("the card names the client, the year, every bucket, the evidence and the effect",
                  all(k in labels for k in ("Client", "Tax year", "Short-term equity", "Long-term equity", "Turnover", "Evidence", "Effect")))
            check("a bucket not stated reads not stated on the card, never zero", labels["Short-term, slab-taxed"], "Not stated")
            check("nothing was written by the card", (await s.execute(select(func.count()).select_from(PmsRealisedYear))).scalar(), 0)
            done = await ex(ops).record_pms_realised(good)
            await s.commit()
            check("recorded through the tool", len(done["taxpayers"]), 1)
            check("and on the ledger", (await s.execute(select(func.count()).select_from(LedgerEntry).where(LedgerEntry.event_type == "pms_realised_year_recorded"))).scalar(), 1)
            await refused("the same statement is not recorded twice", ptd.record_realised_year(s, firm, UserRole.OPERATIONS, by=ops.email, **good), "already recorded")

            print("\n=== The tax is tax_india's, on the taxpayer alone ===")
            row = done["taxpayers"][0]
            expect_st = 1_000_000 * st * (1 + cess)
            expect_lt = (500_000 - ex_) * lt * (1 + cess)
            check("the gains stand by bucket and a bucket not stated is not added", row["gains"], {"st_equity": 1_000_000.0, "lt_equity": 500_000.0, "st_slab": 0.0, "lt_other": 0.0})
            check("the tax is the short-term rate and the long-term rate above the exemption, with cess", row["tax"], round(expect_st + expect_lt, 2))
            check("the unstated buckets are listed", sorted(x.split(": ")[1] for x in row["not_stated"]), ["long-term, other", "short-term, slab-taxed"])
            check("the exemption is used once", row["set_off"]["exempt_used"], ex_)
            check("the effective rate is the tax over the gain", row["effective_rate"], round(row["tax"] / 1_500_000, 4))
            check("beside it the reported return in rupees", row["reported_return_rupees"], 1_400_000.0)
            check("and the drag in points of the opening value", row["drag_points"], round(row["tax"] / 10_000_000, 6))
            check("after tax is the return less the drag", row["after_tax_return"], round(0.14 - row["tax"] / 10_000_000, 6))
            truth("it says the figure is an estimate", done["estimate_only"] and done["not_modelled"])
            check("the turnover is the statement's, per client", row["clients"][0]["turnover_ratio"], 2.4)

            print("\n=== Per taxpayer: a loss never crosses a family ===")
            await ptd.record_realised_year(s, firm, UserRole.PORTFOLIO_TEAM, by=pm.email, mandate_id=husband.id, tax_year=y2, document="Statement, filed",
                                           st_equity=-2_000_000, lt_equity=-100_000, turnover_ratio=5.0)
            await ptd.record_realised_year(s, firm, UserRole.PORTFOLIO_TEAM, by=pm.email, mandate_id=huf.id, tax_year=y2, document="Statement, filed", st_equity=300_000)
            view = await ptd.overview(s, firm)
            by = {t["taxpayer"]: t for t in view["taxpayers"] if t["tax_year"] == y2}
            check("the wife's tax is untouched by her husband's loss", by["Drag Wife"]["tax"], row["tax"])
            check("the husband's loss is his own and carries forward, with no tax", (by["Drag Husband"]["tax"], by["Drag Husband"]["set_off"]["carry_forward"]),
                  (0.0, {"short_term": 2_000_000.0, "long_term": 100_000.0}))
            check("an HUF stands alone", (by["Drag HUF"]["tax"], by["Drag HUF"]["taxpayer_kind"]), (round(300_000 * st * (1 + cess), 2), "entity"))
            check("a drag with no opening value is not assessed in points", (by["Drag HUF"]["drag_points"], by["Drag HUF"]["after_tax_return"]), (None, None))
            check("the husband's tax with no reported return has no return beside it", by["Drag Husband"]["reported_return"], None)
            check("a strategy's turnover is listed by year, lowest and highest, never averaged", all(set(y) == {"tax_year", "clients", "lowest", "highest"}
                                                                                                for st_ in view["strategies"] for y in st_["years"]), True)

            print("\n=== One taxpayer's two mandates net ===")
            second = await new_pms_holder(s, firm, sharma, "Drag Wife Second", tax={})
            second.person_id = wife.person_id
            await s.flush()
            await ptd.record_realised_year(s, firm, UserRole.PORTFOLIO_TEAM, by=pm.email, mandate_id=second.id, tax_year=y2, document="Statement, filed", st_equity=-400_000)
            by = {t["taxpayer"]: t for t in (await ptd.overview(s, firm))["taxpayers"] if t["tax_year"] == y2}
            check("a second mandate of the same person sets off against the first", by["Drag Wife"]["gains"]["st_equity"], 600_000.0)
            check("so the tax is on the net", by["Drag Wife"]["tax"], round(600_000 * st * (1 + cess) + (500_000 - ex_) * lt * (1 + cess), 2))
            check("the drag in points needs every mandate's opening value, so it is not assessed here", by["Drag Wife"]["drag_points"], None)
            only = await ptd.overview(s, firm, mandate_id=second.id)
            check("asking for one client reads the whole taxpayer", [t["taxpayer"] for t in only["taxpayers"]], ["Drag Wife"])

            print("\n=== A later statement stands and nothing is edited ===")
            await ptd.record_realised_year(s, firm, UserRole.OPERATIONS, by=ops.email, **{**good, "mandate_id": second.id, "tax_year": y2, "st_equity": -100_000, "lt_equity": None,
                                                                                         "turnover_ratio": None, "reported_return_pct": None, "opening_value": None, "source": "demat"})
            by = {t["taxpayer"]: t for t in (await ptd.overview(s, firm))["taxpayers"] if t["tax_year"] == y2}
            check("the corrected row stands", by["Drag Wife"]["gains"]["st_equity"], 900_000.0)
            check("both rows are kept", (await s.execute(select(func.count()).select_from(PmsRealisedYear).where(PmsRealisedYear.mandate_id == second.id))).scalar(), 2)
            await ptd.record_realised_year(s, firm, UserRole.OPERATIONS, by=ops.email, mandate_id=wife.id, tax_year=y1, document="Statement, filed", lt_other=250_000)
            check("a second year shows beside the first", sorted({t["tax_year"] for t in (await ptd.overview(s, firm))["taxpayers"]}), [y1, y2])

            print("\n=== A missing statement is not assessed ===")
            clients = {c["client"]: c for c in (await ptd.overview(s, firm))["clients"]}
            check("a client with no statement reads not assessed, with no estimate", (clients["Drag Quiet - PMS test"]["state"], clients["Drag Quiet - PMS test"]["years"]),
                  ("not_assessed", []))
            truth("and says so", "not assessed" in clients["Drag Quiet - PMS test"]["message"])
            q = (await ptd.brief(s, firm, quiet))
            check("the quarter report's brief is not assessed for that client", q["state"], "not_assessed")
            check("a firm with no Portfolio Manager licence has nothing", (await ptd.overview(s, Firm(id=firm.id, name="x", jurisdiction="NZ", base_currency="NZD", settings={})))["applies"], False)

            print("\n=== The book's sales are listed and added to nothing ===")
            truth("a client with no sale this year has no book reading", clients["Drag Wife - PMS test"]["book_to_date"] is None)
            account = (await s.execute(select(Account).where(Account.mandate_id == wife.id))).scalars().first()
            sold = this_year["start"] if this_year["start"] <= today else today
            s.add(Transaction(firm_id=firm.id, account_id=account.id, txn_type="sell", quantity=100, price=200, amount=20_000, trade_date=sold,
                              lineage={"fees": 0, "lots": [{"acquired_on": (sold - timedelta(days=60)).isoformat(), "quantity": 100, "cost": 15_000}]}))
            await s.flush()
            after = await ptd.overview(s, firm)
            book = {c["client"]: c for c in after["clients"]}["Drag Wife - PMS test"]["book_to_date"]
            check("a sale in the book this year is listed in its bucket (an instrument with no class is other listed), first in first out", (book["tax_year"], book["gains"]["st_slab"]), (this_year["label"], 5_000.0))
            check("and added to no recorded year's tax", {t["tax_year"]: t["tax"] for t in after["taxpayers"] if t["taxpayer"] == "Drag Wife"}[y2],
                  round(900_000 * st * (1 + cess) + (500_000 - ex_) * lt * (1 + cess), 2))

            print("\n=== The quarter report carries it ===")
            report = await pms.client_report(s, firm, wife.id)
            check("the report names the latest year on file", (report["tax_drag"]["state"], report["tax_drag"]["tax_year"]), ("recorded", y2))
            truth("and the tax is an estimate", "qualified person" in report["tax_drag"]["said"])

            print("\n=== Tools, roles and the page ===")
            check("recording pauses for confirmation", TOOLS["record_pms_realised"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
            check("reading changes nothing", TOOLS["read_pms_tax_drag"].change_state, ToolChangeState.NO)
            check("a client holds neither", [k for k in ("record_pms_realised", "read_pms_tax_drag") if UserRole.CLIENT in TOOLS[k].roles_required], [])
            check("recording is the portfolio team's and operations'", {r.value for r in TOOLS["record_pms_realised"].roles_required}, {"portfolio_team", "operations"})
            read = await ex(adv).read_pms_tax_drag({})
            truth("an adviser reads it, with a message that says estimate and not advised on", "estimate" in read["message"] and "not advised" in read["message"])
            await refused("an adviser cannot record", ex(adv).execute("record_pms_realised", {**good, "tax_year": y1}), "")
            from app.api import licences as licences_api
            routes = {(r.path, tuple(sorted(r.methods))) for r in licences_api.router.routes if "tax-drag" in r.path}
            check("the route reads and records", len(routes), 2)
            check("the module's recorders are the ledger's", ptd.RECORDERS, __import__("app.aurea_core.pms_ledger", fromlist=["x"]).RECORDERS)

            print("\n=== Column lengths: Postgres enforces String(n) ===")
            await s.commit()
            longest = (await s.execute(select(func.max(func.length(PmsRealisedYear.tax_year))))).scalar()
            truth("a tax year fits its column", longest <= 9)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
