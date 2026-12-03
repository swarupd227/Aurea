"""The quarter-end close and its measures (B-514).

    python -m tests.verify_quarter_close

Against a throwaway SQLite database holding the India demonstration firm, with prices, statements and fee terms invented
for this suite, and the model refused. Checks that:

  - an empty denominator reads not assessed, the trail measure reads not built, and nothing is set by hand;
  - a close is opened and planned only by its roles, through a Confirm card that writes nothing by being shown;
  - a source with no certificate names its households, and a certificate moves the step from evidence;
  - bills move the billing step, and each pass and miss names its record;
  - packs are drafted in bulk, once, each stopping at a proposal for its adviser; releasing them moves the reports step;
  - cycle time is given only for an opened close whose every household has its pack, in business days;
  - restatement and delivery measures follow the records; clients, research and another firm are refused or see nothing.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.atlas import runtime
from app.aurea_core import (advisers, billing, billing_run, firm_time, quarter_close as qc, recon_queue, reconciliation,
                            report_release as rr)
from app.aurea_core.valuation import revalue_firm
from app.core.db import Base
from app.core.tools import OPEN_VIEWS, TOOLS, ToolChangeState
from app.llm import service as llm_mod
from app.llm.embeddings import embedding_service
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.quarter_close_executors import QUARTER_CLOSE_TOOLS, WRITES
from app.models.engagement import ClientReport
from app.models.enums import HumanAction, UserRole
from app.models.governance import LedgerEntry, Recommendation
from app.models.graph import Account, Household
from app.models.identity import User
from app.models.portfolio import Holding, Instrument, Price
from app.models.quarter_close import CloseRecord, CloseStep
from app.models.tenant import Firm
from seed import india_demo

embedding_service._tried = True     # no model is downloaded

PASS, FAIL = [], []
R = UserRole


class Refused:
    async def complete(self, **_kw):
        raise RuntimeError("the model refused the call")


llm_mod.get_provider = lambda _name: Refused()


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}", flush=True)


async def refused(label: str, call, says: str | None = None) -> None:
    try:
        await call
    except (ExecutorError, qc.CloseError) as exc:
        check(label, "refused", "refused")
        if says:
            check(f"  and says: {says}", says.lower() in str(exc).lower() or str(exc), True)
    else:
        check(label, "allowed", "refused")


def month_ends(today: date, n: int) -> list[date]:
    out, d = [], today.replace(day=1) - timedelta(days=1)
    for _ in range(n):
        out.append(d)
        d = d.replace(day=1) - timedelta(days=1)
    return sorted(out)


def step(view: dict, key: str) -> dict:
    return next(s for s in view["steps"] if s["key"] == key)


def measure(view: dict, key: str) -> dict:
    return next(m for m in view["measures"] if m["key"] == key)


def figures(view: dict, key: str) -> list[tuple[int, int]]:
    return [(f["part"], f["whole"]) for f in measure(view, key)["figures"]]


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
            q = qc.quarter_named(firm)
            staff = {u.role: u for u in (await s.execute(select(User).where(User.firm_id == firm.id, User.role != R.CLIENT))).scalars().all()}

            def user(name, role, firm_id=firm.id):
                u = User(id=uuid.uuid4(), firm_id=firm_id, email=f"{uuid.uuid4().hex}@x.test", full_name=name,
                         hashed_password="x", role=role, is_active=True)
                s.add(u)
                return u
            ops = user("Olu Ops", R.OPERATIONS)
            branch = user("Bo Branch", R.BRANCH_LEADER)
            research, client = user("Rae Search", R.RESEARCH_CIO), user("A Client", R.CLIENT)
            stranger = Firm(id=uuid.uuid4(), name="Other", slug="other-firm", base_currency="INR", jurisdiction="IN")
            s.add(stranger)
            their_ops = user("Their Ops", R.OPERATIONS, stranger.id)
            await s.commit()

            def ex(who, firm_id=firm.id):
                return ToolExecutors(s, who.id, who.role, firm_id)

            async def rows_in(model) -> int:
                return (await s.execute(select(func.count()).select_from(model))).scalar_one()

            async def card(who, tool, **inputs) -> dict:
                tables = (CloseRecord, CloseStep, ClientReport, Recommendation, LedgerEntry)
                before = [await rows_in(t) for t in tables]
                got = await ex(who).preview_change(tool, inputs)
                check(f"  the {tool} card writes nothing", [await rows_in(t) for t in tables], before)
                return {r["label"]: r["value"] for r in got["rows"]}

            async def run(who, tool, **inputs) -> dict:
                out = await ex(who).execute(tool, inputs)
                await s.commit()
                return out

            async def read(who=ops, **inputs) -> dict:
                return await run(who, "read_quarter_close", **inputs)

            print("\n=== Wiring ===", flush=True)
            check("every close tool is registered", [k in TOOLS for k in QUARTER_CLOSE_TOOLS], [True] * len(QUARTER_CLOSE_TOOLS))
            check("every write pauses for confirmation",
                  {TOOLS[k].change_state for k in WRITES}, {ToolChangeState.PAUSE_FOR_CONFIRMATION})
            check("no client or research role on any", {R.CLIENT, R.RESEARCH_CIO} & set().union(
                *(set(TOOLS[k].roles_required) for k in QUARTER_CLOSE_TOOLS)), set())
            check("the page opens beside the conversation", OPEN_VIEWS["quarter_close"][0], "/studio/quarter-close")

            print("\n=== The quarter ===", flush=True)
            check("the last finished quarter by default", (q["finished"], q["to"] < today), (True, True))
            check("by label or by last day", (qc.quarter_named(firm, q["label"])["to"], qc.quarter_named(firm, q["to"].isoformat())["label"]),
                  (q["to"], q["label"]))
            await refused("a quarter it does not know", read(quarter="1999 Q1"), "label")
            running = await read(quarter=qc.quarters(firm)[0]["label"])
            check("a quarter in progress has no step state", {x["state"] for x in running["steps"]}, {"not_due"})

            march = await read(quarter="2025-26 Q4")
            check("the quarter closing the tax year has the tax pack step", [x["key"] for x in march["steps"]][-1], "tax_pack")
            check("  not done with nothing released", step(march, "tax_pack")["state"] != "done", True)

            print("\n=== Nothing on file ===", flush=True)
            view = await read()
            check("four steps outside the year end", [x["key"] for x in view["steps"]], ["certificate", "returns", "billing", "reports"])
            check("no statement: not assessed; terms on file and no bill: open", (step(view, "certificate")["state"], step(view, "billing")["state"]),
                  ("not_assessed", "open"))
            check("eight measures", len(view["measures"]), 8)
            check("empty denominators are not assessed",
                  {k: measure(view, k)["state"] for k in ("cycle_time", "dual_metric", "restatement_rate", "delivery", "advance_refund", "fee_accuracy")},
                  {k: "not_assessed" for k in ("cycle_time", "dual_metric", "restatement_rate", "delivery", "advance_refund", "fee_accuracy")})
            check("the trail measure is not built", measure(view, "trail")["state"], "not_built")
            check("cycle time needs an opened close", measure(view, "cycle_time")["notes"], ["The close was not opened"])
            due = view["households"]
            check("households are due a package", due > 0, True)

            print("\n=== Opening and planning ===", flush=True)
            note = "The September quarter close"
            await refused("an adviser does not open a close", run(staff[R.ADVISER], "open_quarter_close", note=note), "operations")
            await refused("a note is needed", run(ops, "open_quarter_close", note=""), "note")
            await refused("no step is planned before opening",
                          run(ops, "plan_close_step", step="billing", owner="Bo Branch", due_on=(q["to"] + timedelta(days=5)).isoformat()), "open")
            shown = await card(ops, "open_quarter_close", note=note)
            check("the card names the households", shown["Households due a package"], str(due))
            out = await run(ops, "open_quarter_close", note=note)
            check("opened", (out["opened"]["households"], bool(out["opened"]["by"])), (due, True))
            await refused("opened once", run(ops, "open_quarter_close", note=note), "already open")
            check("not finished while a household is without its pack", (measure(out, "cycle_time")["days"],
                  measure(out, "cycle_time")["notes"][0]), (None, f"Not finished: {due} of {due} not released"))

            day = q["to"] + timedelta(days=5)
            await refused("the owner is a colleague", run(ops, "plan_close_step", step="billing", owner="Nobody", due_on=day.isoformat()), "colleague")
            await refused("a client cannot own a step", run(ops, "plan_close_step", step="billing", owner="A Client", due_on=day.isoformat()), "colleague")
            await refused("the day follows the quarter",
                          run(ops, "plan_close_step", step="billing", owner="Bo Branch", due_on=q["to"].isoformat()), "after the quarter")
            await refused("no tax pack outside the year end",
                          run(ops, "plan_close_step", step="tax_pack", owner="Bo Branch", due_on=day.isoformat()), "one of")
            out = await run(ops, "plan_close_step", step="billing", owner="Bo Branch", due_on=day.isoformat())
            weekdays = sum(1 for n in range(1, 6) if (q["to"] + timedelta(days=n)).weekday() < 5)
            billed = step(out, "billing")
            check("owner, day and business day", (billed["owner"], billed["due_on"], billed["due_day"]), ("Bo Branch", day.isoformat(), weekdays))
            check("a planned day gone by is overdue", billed["overdue"], day < today)
            check("with no list recorded the days are weekdays", "weekdays" in out["calendar"], True)
            moved = (day + timedelta(days=1)).isoformat()
            await refused("changing a plan needs a reason", run(ops, "plan_close_step", step="billing", owner="Bo Branch", due_on=moved), "why")
            await run(ops, "plan_close_step", step="billing", owner="Bo Branch", due_on=moved, reason="The run waits for statements")
            check("the earlier plan stays on record", await rows_in(CloseStep), 2)

            print("\n=== The certificate ===", flush=True)
            account = (await s.execute(select(Account).join(Holding, Holding.account_id == Account.id).where(
                Account.firm_id == firm.id).order_by(Account.name))).scalars().first()
            held = (await s.execute(select(Holding, Instrument).join(Instrument, Instrument.id == Holding.instrument_id)
                                    .where(Holding.account_id == account.id))).all()
            await reconciliation.import_statement(
                s, firm.id, account_id=account.id, as_of=q["to"], custodian="Demo Custody",
                positions=[{"symbol": i.symbol, "quantity": float(h.quantity)} for h, i in held],
                cash_balance=float(account.cash_balance), currency=account.currency,
                source_document="Invented statement for this suite", imported_by="suite")
            await s.commit()
            view = await read()
            cert = step(view, "certificate")
            check("a source with no certificate names its households",
                  (cert["state"], "No certificate" in cert["rows"][0]["detail"], bool(cert["held"])), ("open", True, True))
            source = (await recon_queue.queue(s, firm))["sources"][0]["key"]
            await recon_queue.issue_certificate(s, firm, R.OPERATIONS, by="Olu Ops", source=source,
                                                period_start=q["from"].isoformat(), period_end=q["to"].isoformat())
            await s.commit()
            cert = step(await read(), "certificate")
            row = cert["rows"][0]
            check("the certificate is read, and traces to its reference", "RC-" in row["detail"], True)
            check("accounts no source speaks for are named", any(r["record"] == "No source" for r in cert["rows"]), True)
            check("the step is not set done while any is missing", cert["state"] == "done", False)

            print("\n=== Billing ===", flush=True)
            bill = step(await read(), "billing")
            check("confirmed terms with no bill are misses", (bill["state"], bill["part"], {r["detail"] for r in bill["rows"]}),
                  ("open", 0, {"Not billed"}))
            run_ = await billing_run.propose_run(s, firm.id, as_of=today)
            await s.commit()
            drafted = step(await read(), "billing")
            check("a drafted or held bill is still a miss, saying which",
                  (drafted["part"], all(r["detail"].startswith(("Drafted", "Held", "Not billed")) for r in drafted["rows"])), (0, True))
            await billing_run.approve_run(s, run_, approved_by="ops@test", acknowledge=list(billing.PRICE_BLOCKS),
                                          reason="Invented prices accepted for this suite", post_debits=False)
            await s.commit()
            bill = step(await read(), "billing")
            print(f"  billing after approval: {bill['part']} of {bill['whole']}: {[r['detail'] for r in bill['rows']]}", flush=True)
            check("passes are counted from the bills", bill["part"], sum(r["result"] == "pass" for r in bill["rows"]))
            check("each pass names its invoice", all(r["detail"] and not r["detail"].startswith(("Not", "Held", "Drafted"))
                                                     for r in bill["rows"] if r["result"] == "pass"), True)

            print("\n=== Packs ===", flush=True)
            # Prices invented for this suite and marked real, so a quarter can be measured.
            ends = month_ends(today, 7)
            for inst in (await s.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all():
                await s.execute(delete(Price).where(Price.instrument_id == inst.id))
                for d in [*ends, today - timedelta(days=1)]:
                    s.add(Price(firm_id=firm.id, instrument_id=inst.id, as_of=d, close=100, currency="INR", source="yahoo", is_real=True))
            await s.flush()
            await revalue_firm(s, firm.id)
            await s.commit()
            returns = step(await read(), "returns")
            check("with no band recorded returns are not validated", returns["part"], 0)
            await rr.record_band(s, firm, R.COMPLIANCE, by="Comp", low_pct=-5, high_pct=5, reason="The committee's monthly band")
            await s.commit()
            view = await read()
            returns = step(view, "returns")
            check("the coverage is the step's households", figures(view, "return_validation"), [(returns["part"], returns["whole"])])
            check("every household has its record", len(returns["rows"]), returns["whole"])

            await refused("operations does not draft packs", run(ops, "draft_quarter_packs"))
            await refused("an older quarter is not drafted", run(branch, "draft_quarter_packs", quarter=qc.quarters(firm)[2]["label"]), "last finished")
            shown = await card(branch, "draft_quarter_packs")
            check("the card names every household and publishes nothing",
                  (shown["Packs to draft"], shown["Publishes"].startswith("Nothing")), (str(due), True))
            out = await run(branch, "draft_quarter_packs")
            check("each drafted, none released", (len(out["drafted"]["drafted"]), step(out, "reports")["funnel"]["released"]), (due, 0))
            await refused("drafted once", run(branch, "draft_quarter_packs"), "without a pack")
            recs = (await s.execute(select(Recommendation).where(Recommendation.agent_key == "quarterly_pack"))).scalars().all()
            check("each stops at a proposal", ({str(r.status) for r in recs}, len(recs)), ({"proposed"}, due))

            async def release(rec) -> None:
                adviser = await advisers.adviser_of(s, firm.id, rec.subject_id)
                if adviser is None:
                    adviser = staff[R.ADVISER]
                    await advisers_assign(rec.subject_id, adviser)
                report = await s.get(ClientReport, uuid.UUID(rec.payload["report_id"]), populate_existing=True)
                if (await rr.price_check(s, firm, report))["state"] == "held":
                    await rr.accept_prices(s, firm, R.ADVISER, user_id=adviser.id, by=adviser.full_name,
                                           report_id=report.id, reason="Prices invented for this suite")
                await runtime.decide(s, firm=firm, recommendation=rec, action=HumanAction.APPROVE, actor_id=adviser.id,
                                     actor_label=adviser.full_name)
                await s.commit()

            async def advisers_assign(household_id, adviser) -> None:
                await ex(user("Adm", R.ADMIN)).execute("assign_adviser", {
                    "household_id": str(household_id), "adviser": adviser.email, "reason": "Assigned for this suite"})
                await s.commit()

            # One household whose paperwork is complete releases its pack; the others stay with their advisers.
            home = (await s.execute(select(Household).where(Household.firm_id == firm.id,
                                                            Household.name == "The D'Souza Household"))).scalar_one()
            theirs_ = next(r for r in recs if str(r.subject_id) == str(home.id))
            await release(theirs_)
            released = [theirs_]
            view = await read()
            reports_step = step(view, "reports")
            check("releases move the step", (reports_step["part"], reports_step["whole"]), (len(released), due))
            check("restatement and delivery count released packs",
                  (figures(view, "restatement_rate"), figures(view, "delivery")), ([(0, len(released))], [(0, len(released))]))
            check("dual-metric counts the same packs", figures(view, "dual_metric")[0][1], len(released))
            check("no cycle time while one is out", measure(view, "cycle_time")["days"], None)

            print("\n=== A finished close ===", flush=True)
            record = (await s.execute(select(CloseRecord))).scalar_one()
            done_for = {str(r.subject_id) for r in released}
            record.households = [h for h in record.households if h in done_for]     # the suite narrows who is due
            await s.commit()
            view = await read()
            cycle = measure(view, "cycle_time")
            business = sum(1 for n in range(1, (today - q["to"]).days + 1) if (q["to"] + timedelta(days=n)).weekday() < 5)
            check("cycle time in business days", (cycle["state"], cycle["days"]), ("assessed", business))
            check("  and it names the steps that are not green", any(n.startswith("Not green") for n in cycle["notes"]), True)
            check("each household traces to a release", {r["result"] for r in cycle["rows"]}, {"pass"})

            first = await s.get(ClientReport, uuid.UUID(released[0].payload["report_id"]))
            await rr.restate(s, firm, R.COMPLIANCE, user_id=staff[R.COMPLIANCE].id, by="Comp", report_id=first.id, tier=1,
                             cause="A wrong price in the pack")
            await rr.record_delivery(s, firm, R.OPERATIONS, user_id=ops.id, by="Olu Ops", report_id=first.id, channel="email",
                                     status="delivered", on_date=today.isoformat(), recipient="The client", evidence="msg-0001")
            await s.commit()
            view = await read()
            check("a restatement and a proven delivery are counted",
                  (figures(view, "restatement_rate"), figures(view, "delivery")), ([(1, len(released))], [(1, len(released))]))

            print("\n=== Who reads it ===", flush=True)
            for label, who in (("a client", client), ("research", research)):
                await refused(f"{label} does not read the close", ex(who).execute("read_quarter_close", {}))
            theirs = await qc.view(s, stranger, R.OPERATIONS)
            check("another firm sees none of it", (theirs["opened"], theirs["households"], step(theirs, "reports")["rows"]), (None, 0, []))
            await refused("nor opens a close on nothing", ex(their_ops, stranger.id).execute("open_quarter_close", {"note": note}), "no household")
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed", flush=True)
    for f in FAIL:
        print(f"  FAILED: {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
