"""The quarter close on the demonstration firm (B-516).

    python -m tests.verify_india_reporting

A fresh India demonstration firm on a throwaway SQLite database, with the whole backfill run offline (the price feed stood
in for) and the model refused. Checks that:

  - monthly price bars, dated the first, left a quarterly pack's returns "not assessed"; they are now read at month end;
  - the backfill's close step writes no holding, cash, lot, trade or order, no bill, report, consent or fund price, and
    every price it writes is synthetic; a second run adds nothing;
  - what a person recorded is left as it is;
  - what each screen reads after it, and that the clicks of the walkthrough work: confirm the fee change, draft the packs,
    accept the prices, release, record delivery, restate, bill and recalculate.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import sys
import tempfile
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select

from app.atlas import runtime
from app.conduit import service
from app.core.db import Base
from app.aurea_core import (advisers, billing, billing_run, fee_review, fee_terms, firm_time, quarter_close as qc,
                            quarterly_pack, report_release as rr)
from app.llm import service as llm_mod
from app.llm.embeddings import embedding_service
from app.llm.executors import ToolExecutors
from app.models.billing import FeeArrangement, Invoice
from app.models.consent_registry import ConsentRecord
from app.models.engagement import ClientReport
from app.models.enums import HumanAction, UserRole
from app.models.fee_terms import FeeTermsChange
from app.models.governance import Recommendation
from app.models.graph import Household
from app.models.identity import User
from app.models.portfolio import Instrument, Price
from app.models.quarter_close import CloseRecord
from app.models.report_release import ReturnBand
from app.models.tenant import Firm
from seed import india_demo, india_demo_backfill as backfill, india_reporting
from tests import verify_operations_story as base

embedding_service._tried = True

PASS, FAIL = [], []
R = UserRole
REAL_ADD = india_reporting.add


class Refused:
    async def complete(self, **_kw):
        raise RuntimeError("the model refused the call")


llm_mod.get_provider = lambda _name: Refused()


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}", flush=True)


def step(view: dict, key: str) -> dict:
    return next(s for s in view["steps"] if s["key"] == key)


def measure(view: dict, key: str) -> dict:
    return next(m for m in view["measures"] if m["key"] == key)


def figures(view: dict, key: str) -> list[tuple[int, int]]:
    return [(f["part"], f["whole"]) for f in measure(view, key)["figures"]]


def show(view: dict) -> None:
    for s in view["steps"]:
        print(f"    STEP {s['key']}: {s['state']} {s['part']}/{s['whole']}", flush=True)
        for r in s["rows"]:
            print(f"        {r['record']} | {r['result']} | {r['detail']}", flush=True)
    for m in view["measures"]:
        print(f"    MEASURE {m['key']}: {m['state']} {[(f['part'], f['whole']) for f in m['figures']]} {m['days']} {m['notes']}", flush=True)


async def home(s, firm, name: str) -> Household:
    return (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == name))).scalar_one()


async def pack_returns(s, firm, name: str) -> str:
    built = await quarterly_pack.build(s, (await home(s, firm, name)).id, firm_id=firm.id)
    return next(x for x in built["sections"] if x["key"] == "returns")["status"]


async def run_backfill(maker) -> str:
    """The whole backfill with the price feed stood in for: an instrument with no price gets one, and a price on file is left
    as it is, so what the seed wrote as synthetic stays synthetic. The firm-wide tax run is skipped."""
    async def prices(session, firm_id):
        firm = await session.get(Firm, firm_id)
        priced = {p.instrument_id for p in await base.rows(session, Price, Price.firm_id == firm_id)}
        added = 0
        for i in await base.rows(session, Instrument, Instrument.firm_id == firm_id):
            if i.id not in priced:
                session.add(Price(firm_id=firm_id, instrument_id=i.id, as_of=firm_time.today(firm), close=80, currency="INR",
                                  source="test", is_real=True))
                added += 1
        return {"resolved": added, "failed": []}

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
    return out.getvalue()


async def main() -> int:
    seen: dict = {}

    async def watched(s, firm, skipped):
        before, everything = await base.the_book(s), await base.everything(s)
        n = await REAL_ADD(s, firm, skipped)
        after = await base.everything(s)
        seen.setdefault("runs", []).append({"n": n, "skipped": list(skipped), "book": base.changed(before, await base.the_book(s)),
                                            "tables": base.changed(everything, after)})
        return n

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "demo.db"
        india_reporting.add = watched
        try:
            async with base.opened(path) as maker:
                async with maker.kw["bind"].begin() as conn:
                    await conn.run_sync(Base.metadata.create_all)
                async with maker() as s:
                    await india_demo.build(s, quotes=None)
                    await s.commit()
                first_said = await run_backfill(maker)
                said = await run_backfill(maker)
            print(chr(10).join("    " + line for line in first_said.splitlines()
                            if line.startswith(("SKIPPED", "Statement file", "Operations story", "Quarter close"))), flush=True)
        finally:
            india_reporting.add = REAL_ADD

        print("\n=== What the backfill writes ===", flush=True)
        first, second = seen["runs"]
        print(f"    first run: {first['n']} skipped={first['skipped']}", flush=True)
        check("every part is added", [k for k, n in first["n"].items() if not n], [])
        check("none is left out", first["skipped"], [])
        check("no cash, holding, lot, trade or order is written", first["book"], [])
        check("no bill, run, report, proposal, consent or release",
              [t for t in first["tables"] if t in ("invoice", "billing_run", "client_report", "recommendation", "consent_record",
                                                   "report_delivery", "report_restatement", "fee_arrangement")], [])
        check("a second run adds nothing", (sum(second["n"].values()), second["book"], second["tables"]), (0, [], []))
        check("and the backfill says so", "Quarter close demonstration: 0 prices" in said, True)

        async with base.opened(path) as maker:
            async with maker() as s:
                firm = await base.firm_of(s)
                today, q = firm_time.today(firm), qc.quarter_named(firm)
                instruments = {i.id: i for i in await base.rows(s, Instrument, Instrument.firm_id == firm.id)}
                made = [p for p in await base.rows(s, Price, Price.firm_id == firm.id) if p.source == "synthetic"]
                check("every price written is synthetic, never real", (bool(made), any(p.is_real for p in made)), (True, False))
                check("no fund is given a price",
                      [p for p in made if (instruments[p.instrument_id].values_tags or {}).get("amfi_code")], [])
                change = (await s.execute(select(FeeTermsChange))).scalar_one()
                check("the fee change waits for a second person", change.status, "waiting")
                record = (await s.execute(select(CloseRecord))).scalar_one()
                check("the close is opened and labelled", ("Demonstration" in record.note, record.recorded_by), (True, india_reporting.BY))

                print("\n=== What the close reads after the backfill ===", flush=True)
                view = await qc.view(s, firm, R.OPERATIONS)
                show(view)
                check("certificates: one per depository, each partial and naming households",
                      sorted((r["record"], "partial" in r["detail"]) for r in step(view, "certificate")["rows"]
                             if r["record"] in ("CDSL", "NSDL")), [("CDSL", True), ("NSDL", True)])
                check("every step but the tax pack has an owner and a day",
                      [x["key"] for x in view["steps"] if not (x["owner"] and x["due_on"])], [])
                returns = step(view, "returns")
                check("returns are read but for the household holding a fund with no month-end NAV",
                      [r["record"] for r in returns["rows"] if r["result"] != "pass"], ["The D'Souza Household"])
                check("billing and reports wait for a person", (step(view, "billing")["part"], step(view, "reports")["part"]), (0, 0))

                print("\n=== The walkthrough's clicks ===", flush=True)
                staff = {u.role: u for u in await base.rows(s, User, User.firm_id == firm.id, User.role != R.CLIENT)}
                ops, branch, adviser = staff[R.OPERATIONS], staff[R.BRANCH_LEADER], staff[R.ADVISER]
                await fee_terms.decide(s, firm.id, R.OPERATIONS, by=ops.full_name, change_id=change.id, decision="confirm")
                await s.commit()
                check("operations confirms the fee change", (await s.get(FeeTermsChange, change.id)).status, "confirmed")

                await ToolExecutors(s, branch.id, branch.role, firm.id).execute("draft_quarter_packs", {})
                await s.commit()
                recs = await base.rows(s, Recommendation, Recommendation.agent_key == "quarterly_pack")
                sharma = await home(s, firm, "The Sharma Family")
                rec = next(r for r in recs if str(r.subject_id) == str(sharma.id))
                report = await s.get(ClientReport, uuid.UUID(rec.payload["report_id"]))
                owner = await advisers.adviser_of(s, firm.id, sharma.id)
                print(f"    Sharma adviser: {owner.full_name if owner else None}; price check: "
                      f"{(await rr.price_check(s, firm, report))['state']}", flush=True)
                owner = owner or adviser
                check("the pack on demonstration prices is held", (await rr.price_check(s, firm, report))["state"], "held")
                await rr.accept_prices(s, firm, R.ADVISER, user_id=owner.id, by=owner.full_name, report_id=report.id,
                                       reason="Demonstration prices, accepted for the walkthrough")
                await runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=owner.id,
                                     actor_label=owner.full_name)
                await s.commit()
                await rr.record_delivery(s, firm, R.OPERATIONS, user_id=ops.id, by=ops.full_name, report_id=report.id,
                                         channel="email", status="delivered", on_date=today.isoformat(),
                                         recipient="Rajesh Sharma", evidence="Demonstration message reference 1")
                await rr.restate(s, firm, R.COMPLIANCE, user_id=staff[R.COMPLIANCE].id, by="Compliance", report_id=report.id,
                                 tier=2, cause="Demonstration restatement for the walkthrough")
                await s.commit()

                run_ = await billing_run.propose_run(s, firm.id, as_of=today)
                await s.commit()
                for i in await base.rows(s, Invoice, Invoice.firm_id == firm.id):
                    print(f"    BILL {i.mandate_name}: {i.status} {i.period_start}..{i.period_end} "
                          f"{[c['code'] for c in i.checks or []]}", flush=True)
                await billing_run.approve_run(s, run_, approved_by=ops.email, acknowledge=list(billing.PRICE_BLOCKS),
                                              reason="Demonstration prices accepted for the walkthrough")
                await s.commit()
                try:
                    await fee_review.run(s, firm.id, R.OPERATIONS, by=ops.full_name)
                    await s.commit()
                except fee_review.FeeReviewError as exc:
                    print(f"    fee review refused for operations: {exc}", flush=True)
                    await fee_review.run(s, firm.id, R.COMPLIANCE, by=staff[R.COMPLIANCE].full_name)
                    await s.commit()

                view = await qc.view(s, firm, R.OPERATIONS)
                show(view)
                check("the released pack counts, with delivery proven and its restatement",
                      (step(view, "reports")["part"], figures(view, "delivery"), figures(view, "restatement_rate")),
                      (1, [(1, 1)], [(1, 1)]))
                check("its two returns are labelled in the pack", figures(view, "dual_metric"), [(1, 1)])
                check("billing moves", step(view, "billing")["part"] > 0, True)
                check("the fee recalculation is read", measure(view, "fee_accuracy")["state"], "assessed")
                check("the quarter closed has no advance bill, so hygiene is not assessed",
                      measure(view, "advance_refund")["state"], "not_assessed")
                review = await fee_review._latest(s, firm.id)
                for f in review.families or []:
                    print(f"    REVIEW {f['name']}: {f['status']}", flush=True)
                running = await qc.view(s, firm, R.OPERATIONS, quarter=qc.quarters(firm)[0]["label"])
                print(f"    RUNNING QUARTER hygiene {figures(running, 'advance_refund')}", flush=True)
                check("the advance bill is counted in the running quarter", figures(running, "advance_refund")[0][1] > 0, True)

                # A termination and its refund: the client ends the advance terms today.
                meera = (await s.execute(select(FeeArrangement).where(
                    FeeArrangement.firm_id == firm.id, FeeArrangement.billing_method == "advance",
                    FeeArrangement.status == "active"))).scalar_one()
                await fee_terms.record(s, firm.id, R.ADVISER, kind="end", by=adviser.full_name, mandate_id=meera.mandate_id,
                                       last_day=today, document="Demonstration termination letter", reason="Walkthrough termination")
                ending = (await s.execute(select(FeeTermsChange).where(FeeTermsChange.status == "waiting"))).scalar_one()
                await fee_terms.decide(s, firm.id, R.OPERATIONS, by=ops.full_name, change_id=ending.id, decision="confirm")
                await s.commit()
                past = (await s.execute(select(Invoice).where(
                    Invoice.firm_id == firm.id, Invoice.mandate_id == meera.mandate_id, Invoice.kind == "invoice",
                    Invoice.period_end > today, Invoice.status.in_(billing.STANDING)))).scalar_one()
                await fee_terms.rebill(s, firm.id, R.OPERATIONS, by=ops.full_name, invoice_id=past.id)
                await s.commit()
                owed = await fee_terms.refunds(s, firm.id)
                print(f"    REFUNDS {[(r['household_name'], r['state'], r['invoice_number']) for r in owed]}; unexpired "
                      f"{len(await fee_terms.unexpired(s, firm.id))}", flush=True)
                check("the termination leaves a refund to repay", len(owed) > 0, True)

        print("\n=== A person's own record stands ===", flush=True)
        async with base.opened(path) as maker:
            async with maker() as s:
                firm = await base.firm_of(s)
                band = (await s.execute(select(ReturnBand))).scalar_one()
                band.recorded_by = "A person"
                await s.commit()
                skipped: list[str] = []
                again = await REAL_ADD(s, firm, skipped)
                check("with a person's band, terms and close on file nothing is added again",
                      (again["return band"], again["fee terms change"], again["close"], again["disclosure blocks"]), (0, 0, 0, 0))
                firm.settings = {**firm.settings, "demonstration": False}
                check("a firm not marked a demonstration gets nothing", sum((await REAL_ADD(s, firm, [])).values()), 0)
                await s.rollback()

        print("\n=== Monthly bars are read at their month's end ===", flush=True)
        async with base.opened(path) as maker:
            async with maker() as s:
                firm = await base.firm_of(s)
                q = qc.quarter_named(firm)
                # As a deployed firm holds history from the feed: one bar a month, dated the first, with the month's close.
                held = {p.instrument_id for p in await base.rows(s, Price, Price.firm_id == firm.id, Price.source == "synthetic")}
                for p in await base.rows(s, Price, Price.firm_id == firm.id, Price.source == "synthetic"):
                    p.as_of, p.source, p.is_real = p.as_of.replace(day=1), "yahoo_history", True
                    p.created_at = datetime.now(timezone.utc)
                await s.flush()
                from app.aurea_core import performance

                banerjee = await home(s, firm, "The Banerjee Household")
                accounts = [a.id for a in await rr._accounts(s, firm, banerjee.id)]
                plain = await performance.performance_for_accounts(s, accounts, firm_id=firm.id, with_flows=True)
                check("as bars dated the first, the quarter does not run unbroken (the defect)",
                      quarterly_pack.quarter_reading(plain, q["from"], q["to"])[0], None)
                check("the pack now reads them at month end", await pack_returns(s, firm, "The Banerjee Household"), "assessed")
                check("and so does the close",
                      next(r["result"] for r in step(await qc.view(s, firm, R.OPERATIONS), "returns")["rows"]
                           if r["record"] == "The Banerjee Household"), "pass")
                check("(instruments with bars)", bool(held), True)
                await s.rollback()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed", flush=True)
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
