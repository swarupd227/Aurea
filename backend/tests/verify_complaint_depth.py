"""Prove B-567: complaint depth, and the three defects it closes.

E4: Annexure C's overall average is the days of every complaint resolved over their number, not a mean of the groups' means, and
a withdrawn complaint is counted apart from the resolved. E5: the product distribution report reads the register where one is kept.
E6: compliance records the acknowledgement period and an internal target, with a reason, on the audit log; there is no target by
default and the 21-day limit does not move. Also the SCORES review and ODR stages in their order, the transmission category, the
records a complaint is linked to, the share resolved before any outside forum, and the demonstration firm's 14-day target seeded
once and never over what a person recorded.

Runs against a throwaway SQLite database.

    python -m tests.verify_complaint_depth
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import complaints as C
from app.aurea_core import firm_time, product_distribution
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.advice_file import AdviceRecommendation
from app.models.billing import BillingRun, Invoice
from app.models.complaints import ComplaintEvent
from app.models.enums import UserRole
from app.models.error_register import ErrorRecord
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.india_family import AssetNomination
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from app.models.trading import Order
from seed import india_row10

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str, exc=(C.ComplaintError, ExecutorError)) -> None:
    try:
        await coro
    except exc as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:110]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = Firm(id=uuid.uuid4(), name="IN", slug="in", base_currency="INR", jurisdiction="IN", settings={"timezone": "Asia/Kolkata"})
            nz = Firm(id=uuid.uuid4(), name="NZ", slug="nz", base_currency="NZD", jurisdiction="NZ")
            s.add_all([firm, nz])
            await s.flush()
            users = {r: User(id=uuid.uuid4(), firm_id=firm.id, email=f"{r.value}@in", full_name=r.value.title(), role=r, hashed_password="x")
                     for r in (UserRole.ADVISER, UserRole.COMPLIANCE, UserRole.BRANCH_LEADER, UserRole.OPERATIONS)}
            s.add_all(users.values())
            home = Household(id=uuid.uuid4(), firm_id=firm.id, name="The Sharmas")
            other = Household(id=uuid.uuid4(), firm_id=firm.id, name="The Iyers")
            s.add_all([home, other])
            await s.flush()
            today = firm_time.today(firm)
            back = lambda n: today - timedelta(days=n)    # noqa: E731
            neha = users[UserRole.COMPLIANCE]

            async def new(source="email", category="fees", received=None, household=home, **more) -> str:
                out = await C.record_complaint(s, firm, UserRole.COMPLIANCE, by="neha", complainant="Meera Sharma", source=source,
                                               category=category, summary="Something was not as I was told it would be.",
                                               received_on=received or today, household_id=household.id if household else None,
                                               scores_reference="SCORES-1" if source == "scores" else None, **more)
                return out["recorded"]

            async def step(ref, kind, role=UserRole.COMPLIANCE, **more):
                return await C.record_event(s, firm, role, by="neha", complaint=ref, kind=kind, **more)

            async def one(ref) -> dict:
                return next(c for c in (await C.overview(s, firm))["complaints"] if c["reference"] == ref)

            print("\n=== E4: the Annexure C average is over the complaints resolved ===")
            first = date(2026, 10, 1)
            for source, days in (("scores", 20), ("email", 4), ("email", 4), ("email", 4)):
                ref = await new(source=source, received=first, household=None)
                await step(ref, "resolved", outcome="upheld", note="Refunded.", happened_on=first + timedelta(days=days))
            gone = await new(received=first, household=None)
            await step(gone, "withdrawn", note="They said it was settled.", happened_on=first + timedelta(days=28))
            t = await C.annexure_c(s, firm, "2026-10")
            by_group = {r["group"]: r for r in t["rows"]}
            check("each group's own average", (by_group["scores"]["average_days"], by_group["direct"]["average_days"]), (20.0, 4.0))
            check("the total is (20+4+4+4)/4, not the mean of 20 and 4", t["average_days"], 8.0)
            check("a withdrawn complaint is not resolved and adds no days", (t["total"]["resolved"], t["total"]["withdrawn"]), (4, 1))
            check("the month still adds up", t["total"]["received"] - t["total"]["resolved"] - t["total"]["withdrawn"], t["total"]["pending_at_end"])
            check("the calendar's counts carry the withdrawn apart", (await C.period_counts(s, firm, "2026-10"))["withdrawn"], 1)

            print("\n=== E6: the firm's days are compliance's to record ===")
            clock = C.clocks(firm, today)
            check("by default: 21 days, an assumed acknowledgement and no internal target",
                  (clock["resolve_days"], clock["ack_days"], clock["ack_assumed"], clock["target_days"]), (21, 3, True, None))
            check("the tool stops for a Confirm and is compliance's alone",
                  (TOOLS["set_complaint_targets"].change_state, set(TOOLS["set_complaint_targets"].roles_required)),
                  (ToolChangeState.PAUSE_FOR_CONFIRMATION, {UserRole.COMPLIANCE}))
            ex = ToolExecutors(s, neha.id, neha.role, firm.id)
            ops_ex = ToolExecutors(s, users[UserRole.OPERATIONS].id, UserRole.OPERATIONS, firm.id)
            args = {"target_days": 14, "ack_days": 2, "reason": "Answer ahead of the limit"}
            await refused("operations does not record them", ops_ex.preview_change("set_complaint_targets", args), "compliance's")
            await refused("nor an adviser at Confirm", ToolExecutors(s, users[UserRole.ADVISER].id, UserRole.ADVISER, firm.id).set_complaint_targets(args), "compliance's")
            await refused("a target is ahead of the limit", ex.preview_change("set_complaint_targets", {**args, "target_days": 21}), "from 1 to 20")
            await refused("whole days", ex.preview_change("set_complaint_targets", {**args, "target_days": 2.5}), "whole number")
            await refused("with a reason", ex.preview_change("set_complaint_targets", {**args, "reason": ""}), "reason")
            card = {r["label"]: r["value"] for r in (await ex.preview_change("set_complaint_targets", args))["rows"]}
            check("the card shows before and after and that the limit stays",
                  (card["Acknowledgement"], card["Internal target"], card["Resolution limit"]),
                  ("Assumed to 2 days", "None to 14 days", "21 days, unchanged"))
            check("showing it wrote nothing", C.clocks(firm, today)["target_days"], None)
            done = await ex.set_complaint_targets(args)
            check("recorded: the firm's own, and the limit unchanged",
                  (done["clocks"]["ack_days"], done["clocks"]["ack_assumed"], done["clocks"]["target_days"], done["clocks"]["resolve_days"]), (2, False, 14, 21))
            audit = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "complaints.targets_set"))).scalars().one()
            check("on the audit log with who and why", (audit.actor_email, audit.detail["reason"], audit.detail["before"]["target_days"]),
                  (neha.email, "Answer ahead of the limit", None))
            await refused("the same figures again are no change", ex.preview_change("set_complaint_targets", args), "differs")
            late = await new(received=back(15))
            fresh = await new(received=back(14))
            check("past the target on day 15 and not on day 14", ((await one(late))["past_target"], (await one(fresh))["past_target"]), (True, False))
            check("the target changes no state: 6 days from the limit is still open", (await one(late))["status"], "open")
            check("counted", (await C.overview(s, firm))["counts"]["past_target"], 1)
            await ex.set_complaint_targets({"ack_days": 0, "reason": "No standard of our own"})
            check("0 clears one and leaves the other", (C.clocks(firm, today)["ack_assumed"], C.clocks(firm, today)["target_days"]), (True, 14))

            print("\n=== SCORES review and ODR stages, in their order ===")
            ref = await new(received=back(10))
            await refused("no first review before it is in SCORES", step(ref, "scores_review_first", reference="R1"), "follows")
            await refused("no arbitration before conciliation", step(ref, "odr_arbitration", reference="A1"), "follows")
            await refused("an adviser records no stage", step(ref, "odr_conciliation", UserRole.ADVISER, reference="C1"), "compliance")
            await step(ref, "escalated_scores", reference="SC-9", happened_on=back(8))
            await refused("a stage is not dated before the step it follows", step(ref, "scores_review_first", reference="R1", happened_on=back(9)), "before")
            await refused("a stage carries its reference", step(ref, "scores_review_first"), "reference")
            await refused("no second review before the first", step(ref, "scores_review_second", reference="R2"), "follows")
            await step(ref, "scores_review_first", reference="R1", happened_on=back(7))
            await step(ref, "resolved", outcome="not_upheld", note="Explained with the bill.", happened_on=back(6))
            await step(ref, "scores_review_second", reference="R2", happened_on=back(5))
            await step(ref, "escalated_odr", reference="ODR-9", happened_on=back(4))
            await step(ref, "odr_conciliation", reference="CON-9", happened_on=back(3))
            await step(ref, "odr_arbitration", reference="ARB-9", happened_on=back(2))
            row = await one(ref)
            check("the stages are on the complaint, after its resolution too",
                  [x["kind"] for x in row["stages"]], ["scores_review_first", "scores_review_second", "odr_conciliation", "odr_arbitration"])
            await refused("a stage once", step(ref, "odr_arbitration", reference="ARB-10"), "already")
            direct = await new(source="scores", received=back(3))
            await step(direct, "scores_review_first", reference="R3")
            check("one that came in through SCORES may go to review", [x["kind"] for x in (await one(direct))["stages"]], ["scores_review_first"])

            print("\n=== Transmission, and the record each complaint is answered from ===")
            person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Meera Sharma")
            s.add(person)
            await s.flush()
            advice = AdviceRecommendation(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, category="investment", recommendation="x",
                                          facts="x", data_as_of=back(90), assumption_version="v", recommended_on=back(90), recorded_by="a",
                                          recorded_by_role="adviser", alternatives=[])
            theirs = AdviceRecommendation(id=uuid.uuid4(), firm_id=firm.id, household_id=other.id, category="tax", recommendation="x",
                                          facts="x", data_as_of=back(90), assumption_version="v", recommended_on=back(90), recorded_by="a",
                                          recorded_by_role="adviser", alternatives=[])
            run = BillingRun(id=uuid.uuid4(), firm_id=firm.id, as_of=back(30))
            s.add_all([advice, theirs, run])
            await s.flush()
            bill = Invoice(id=uuid.uuid4(), firm_id=firm.id, run_id=run.id, invoice_number="INV-7", household_id=home.id, mandate_name="M",
                           period_start=back(120), period_end=back(30))
            error = ErrorRecord(id=uuid.uuid4(), firm_id=firm.id, reference="ERR-2026-0001", error_class="other", summary="x", found_on=back(5),
                                household_id=home.id, recorded_by="ops", source_evidence={})
            nomination = AssetNomination(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, person_id=person.id, asset_kind="demat",
                                         label="Demat 1201", status="nominated", nominees=[], source_document="d", recorded_by="ops")
            fund = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="ABC", name="Abc Fund", asset_class="equity", currency="INR")
            s.add_all([bill, error, nomination, fund])
            await s.flush()
            trans = await new(category="transmission")
            check("transmission is a category, not about advice, and names the record it lacks",
                  ((await one(trans))["category_label"], (await one(trans))["about_advice"], (await one(trans))["record_missing"]),
                  ("Transmission or nomination", False, "Nomination"))
            await refused("an adviser links nothing", step(trans, "linked", UserRole.ADVISER, link_kind="nomination", link="Demat 1201"), "operations")
            await refused("the kind is one of the list", step(trans, "linked", link_kind="email", link="x"), "link_kind")
            await refused("the record is named", step(trans, "linked", link_kind="bill"), "id or reference")
            await refused("and on file", step(trans, "linked", link_kind="bill", link="INV-404"), "on file")
            await refused("another client's record is not linked", step(trans, "linked", link_kind="advice", link=str(theirs.id)), "another client")
            await step(trans, "linked", UserRole.OPERATIONS, link_kind="nomination", link="Demat 1201")
            check("linked by the folio's label, and nothing is missing",
                  ([x["label"] for x in (await one(trans))["links"]], (await one(trans))["record_missing"]), (["Demat 1201 (nominated)"], None))
            await refused("once", step(trans, "linked", link_kind="nomination", link=str(nomination.id)), "already linked")
            fees = await new()
            card = {r["label"]: r["value"] for r in (await ex.preview_change(
                "record_complaint_step", {"complaint": fees, "kind": "linked", "link_kind": "bill", "link": "INV-7"}))["rows"]}
            check("the Confirm card names the record", (card["Links"], card["Reference"].startswith("INV-7")), ("Bill", True))
            check("  and wrote nothing", (await one(fees))["links"], [])
            await ex.record_complaint_step({"complaint": fees, "kind": "linked", "link_kind": "bill", "link": "INV-7"})
            await step(fees, "linked", link_kind="advice", link=str(advice.id))
            await step(fees, "linked", link_kind="error", link="ERR-2026-0001")
            await step(fees, "linked", link_kind="product", link="abc")
            check("a bill, an advice record, an error and a product",
                  [x["kind"] for x in (await one(fees))["links"]], ["bill", "advice", "error", "product"])
            check("nothing on the bill or the error changed", (bill.status, error.reference), ("draft", "ERR-2026-0001"))

            mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name="Meera", mandate_type="advisory",
                              suitability={}, constraints={})
            s.add(mandate)
            await s.flush()
            account = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="A/C", custodian="C", currency="INR", cash_balance=0)
            s.add(account)
            await s.flush()
            order = Order(id=uuid.uuid4(), firm_id=firm.id, account_id=account.id, instrument_id=fund.id, mandate_id=mandate.id, quantity=1)
            s.add(order)
            await s.flush()
            theirs_too = await new(category="unauthorised_trade", household=other)
            await refused("an order of another client is not linked", step(theirs_too, "linked", link_kind="order", link=str(order.id)), "another client")
            mine = await new(category="unauthorised_trade")
            await step(mine, "linked", link_kind="order", link=str(order.id))
            check("their own order is", [x["kind"] for x in (await one(mine))["links"]], ["order"])

            print("\n=== The share resolved before any outside forum ===")
            inside = (await C.overview(s, firm))["internal"]
            # The four of October (one came through SCORES) and the one just taken to SCORES and ODR.
            check("3 of 5 resolved never reached SCORES, an exchange or ODR", (inside["resolved"], inside["internally"], inside["share"]), (5, 3, 0.6))
            check("and how many met today's target: all but the 20-day one", inside["within_target"], 4)

            print("\n=== E5: the distribution report reads the register ===")
            report = await product_distribution.report(s, firm, fund, role=UserRole.COMPLIANCE)
            check("it no longer says no register is kept", "no complaints register" in report["complaints"].lower(), False)
            check("the complaint that names the product is counted",
                  (report["complaint_figures"]["naming_product"], report["complaint_figures"]["from_buyers"], report["complaint_figures"]["open"]), (1, 0, 1))
            adviser_view = await product_distribution.report(s, firm, fund, role=UserRole.ADVISER)
            check("an adviser is told a register is kept, and no count",
                  (adviser_view["complaint_figures"], "register is kept" in adviser_view["complaints"]), (None, True))
            nz_fund = Instrument(id=uuid.uuid4(), firm_id=nz.id, symbol="NZF", name="Nz Fund", asset_class="equity", currency="NZD")
            s.add(nz_fund)
            await s.flush()
            check("a firm outside India keeps none, said",
                  (await product_distribution.report(s, nz, nz_fund, role=UserRole.COMPLIANCE))["complaints"], "No complaints register is kept here.")
            check("through the tool, by role",
                  (await ex.read_distribution({"symbol": "ABC"}))["complaint_figures"]["naming_product"], 1)
            read = await ex.read_complaints({})
            check("the register's message says the target and the share", ("target is 14 days" in read["message"], "3 of 5" in read["message"]), (True, True))
            await refused("a firm outside India records no days", ToolExecutors(s, neha.id, neha.role, nz.id).preview_change("set_complaint_targets", args), "indian firm")

            print("\n=== The demonstration firm's target: 14, once, never over a person's ===")
            demo = Firm(id=uuid.uuid4(), name="Demo", slug="demo-in", base_currency="INR", jurisdiction="IN", settings={})
            s.add(demo)
            await s.flush()
            check("no compliance person, nothing recorded", await india_row10.add_target(s, demo), 0)
            officer = User(id=uuid.uuid4(), firm_id=demo.id, email="c@demo", full_name="C", role=UserRole.COMPLIANCE, hashed_password="x")
            s.add(officer)
            await s.flush()
            events = (await s.execute(select(func.count()).select_from(ComplaintEvent))).scalar_one()
            check("a firm with its register already gets the target",
                  (await india_row10.add_target(s, demo), C.clocks(demo, today)["target_days"]), (1, 14))
            check("and not twice", await india_row10.add_target(s, demo), 0)
            await C.set_targets(s, demo, actor=officer, target_days=0, reason="We keep none")
            check("a target a person cleared stays cleared", (await india_row10.add_target(s, demo), C.clocks(demo, today)["target_days"]), (0, None))
            check("the step writes no complaint step", (await s.execute(select(func.count()).select_from(ComplaintEvent))).scalar_one(), events)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
