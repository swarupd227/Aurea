"""Surveillance cases and scenario values (B-568): whether an alert or flag was substantiated, the quality check on that,
and the values a scenario runs on, changed only by a second person after seeing what the change would raise.

    python -m tests.verify_surveillance_cases

Against a throwaway SQLite database. Checks that:

  - the product's values are what the scenarios ran on before, and say they are not calibrated;
  - closing or resolving records no outcome unless a person says one, and none recorded is not assessed;
  - an outcome is added once, by the roles that own the case, and an escalated one waits for its investigation;
  - the quality sample is drawn as outcomes are recorded, checked by someone else, and an overturn reopens a closed alert;
  - a change of values is previewed, applies only when a second person approves it, and closes no open alert;
  - another module can add a scenario; no client or adviser holds any of it, and another firm reads nothing.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import firm_time, scenario_book, txn_monitoring
from app.core.db import Base
from app.core.tools import OPEN_VIEWS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.cash_movement import CashRequest
from app.models.engagement import Task
from app.models.enums import UserRole
from app.models.governance import SurveillanceFlag
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.onboarding import OnboardingCase
from app.models.portfolio import Transaction
from app.models.surveillance_cases import CaseEntry, ScenarioChange
from app.models.tenant import Firm
from seed.ai_governance_backfill import _TOOLS

PASS, FAIL = [], []
R = UserRole
READS = ("read_surveillance_cases", "read_surveillance_scenarios")
WRITES = ("record_case_outcome", "record_case_check", "propose_scenario_values", "decide_scenario_values")
WHY = "The invoice and the bank letter on file explain the payment"


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except ExecutorError as e:
        ok = contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:110]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def card(ex: ToolExecutors, tool: str, **inputs) -> dict:
    return {r["label"]: r["value"] for r in (await ex.preview_change(tool, inputs))["rows"]}


def gating() -> None:
    print("\n=== Who holds what ===")
    inventory = [t[0] for t in _TOOLS]
    for key in (*READS, *WRITES):
        check(f"{key}: in the AI inventory, held by no client or adviser",
              (key in inventory, any(key in tools_for_role(r) for r in (R.CLIENT, R.ADVISER, R.PARAPLANNER))), (True, False))
    check("every write stops for a Confirm card", {TOOLS[k].change_state for k in WRITES}, {ToolChangeState.PAUSE_FOR_CONFIRMATION})
    check("only compliance proposes values", TOOLS["propose_scenario_values"].roles_required, {R.COMPLIANCE})
    check("compliance or a branch leader decides them", TOOLS["decide_scenario_values"].roles_required, {R.COMPLIANCE, R.BRANCH_LEADER})
    check("the page is compliance's, operations' and the branch leader's", OPEN_VIEWS["surveillance"][2],
          {R.COMPLIANCE, R.OPERATIONS, R.BRANCH_LEADER})
    check("the product's values are the ones the scenarios ran on",
          {k: scenario_book.defaults(k) for k in ("under_threshold", "in_and_out", "above_baseline")},
          {"under_threshold": {"near_pct": 80, "window_days": 7, "min_count": 2}, "in_and_out": {"paid_out_pct": 80, "window_days": 14},
           "above_baseline": {"times_expected": 2, "extra_payments": 2, "lookback_days": 90}})


async def household(s, firm, name: str, moves: list[tuple[str, int, int]], third_party: int | None = None) -> Household:
    today = firm_time.today(firm)
    h = Household(id=uuid.uuid4(), firm_id=firm.id, name=name)
    s.add(h)
    await s.flush()
    p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name=name, date_of_birth=date(1970, 1, 1))
    s.add(p)
    await s.flush()
    m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name=name, mandate_type="advisory", suitability={}, constraints={})
    s.add(m)
    await s.flush()
    a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=name, currency="INR", cash_balance=0, registration_type="individual")
    s.add(a)
    s.add(OnboardingCase(firm_id=firm.id, prospect_name=name, registration_type="individual", materialized={"household_id": str(h.id)},
                         intake={"cdd": {"wires_per_year": 12, "third_party_payments": False}}))
    await s.flush()
    for kind, amount, days in moves:
        s.add(Transaction(firm_id=firm.id, account_id=a.id, txn_type=kind, amount=amount, trade_date=today - timedelta(days=days)))
    if third_party:
        s.add(CashRequest(firm_id=firm.id, account_id=a.id, kind="withdrawal", amount=third_party, payee="J Rao", third_party=True,
                          reason="client instruction", status="paid", requested_by="adv@t", paid_on=today - timedelta(days=3)))
    await s.flush()
    return h


async def behaviour() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="T", slug="t", base_currency="INR", jurisdiction="IN", settings={})
            other = Firm(id=uuid.uuid4(), name="O", slug="o", base_currency="INR", jurisdiction="IN", settings={})
            s.add_all([firm, other])
            await s.flush()
            users = {}
            for key, role, f in (("comp", R.COMPLIANCE, firm), ("comp2", R.COMPLIANCE, firm), ("ops", R.OPERATIONS, firm),
                                 ("branch", R.BRANCH_LEADER, firm), ("theirs", R.COMPLIANCE, other)):
                u = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t", full_name=key, role=role, hashed_password="x")
                s.add(u)
                users[key] = u
            await s.flush()
            ex = {k: ToolExecutors(s, u.id, u.role, u.firm_id) for k, u in users.items()}
            # Money in and straight back out in 10 days (raised on the product's 14), and again over 20 days (not raised).
            await household(s, firm, "Iyer", [("deposit", 2_000_000, 30), ("withdrawal", 1_900_000, 20)])
            await household(s, firm, "Menon", [("deposit", 2_000_000, 40), ("withdrawal", 1_900_000, 20)])
            await household(s, firm, "Shah", [], third_party=50_000)

            print("\n=== The queue runs on the values in force ===")
            q = await ex["comp"].read_transaction_monitoring({})
            by = {(a["household"], a["scenario"]): a for a in q["alerts"]}
            check("two alerts on the product's values", sorted(by), [("Iyer", "in_and_out"), ("Shah", "undeclared_third_party")])
            check("each carries the values it was raised on", by[("Iyer", "in_and_out")]["values"], {"paid_out_pct": 80, "window_days": 14})
            book = await ex["comp"].read_surveillance_scenarios({})
            row = next(x for x in book["scenarios"] if x["key"] == "in_and_out")
            check("and they say they are the product's, not calibrated", (row["version"], row["basis"]), (None, scenario_book.PRODUCT_DEFAULT))
            iyer, shah = by[("Iyer", "in_and_out")]["key"], by[("Shah", "undeclared_third_party")]["key"]

            print("\n=== A change of values ===")
            tested = await ex["comp"].read_surveillance_scenarios({"scenario": "in_and_out", "values": "window_days=25"})
            p = tested["preview"]
            check("testing above the line shows what it would raise", (p["raises_now"], p["would_raise"], [a["household"] for a in p["new"]]),
                  (1, 2, ["Menon"]))
            p = (await ex["comp"].read_surveillance_scenarios({"scenario": "in_and_out", "values": "window_days=5"}))["preview"]
            check("and below it, what it would stop raising", (p["would_raise"], [a["household"] for a in p["dropped_open"]]), (0, ["Iyer"]))
            p = (await ex["branch"].read_surveillance_scenarios({"scenario": "in_and_out", "values": "window_days=5"}))["preview"]
            check("a branch leader sees the count and no household", (p["dropped_open_count"], p["dropped_open"]), (1, []))
            check("testing writes nothing", (await s.execute(select(func.count()).select_from(ScenarioChange))).scalar_one(), 0)
            terms = {"scenario": "in_and_out", "values": "window_days=5", "reason": "Back-tested: ten days is ordinary rebalancing cash"}
            await refused("a value out of range is refused", ex["comp"].preview_change("propose_scenario_values", {**terms, "values": "window_days=90"}), "from 1 to 30")
            await refused("an unknown value is refused", ex["comp"].preview_change("propose_scenario_values", {**terms, "values": "amount=5"}), "no value")
            await refused("a change needs its reason", ex["comp"].preview_change("propose_scenario_values", {**terms, "reason": "tune"}), "reason")
            await refused("the same values are not a change", ex["comp"].preview_change("propose_scenario_values", {**terms, "values": "window_days=14"}), "already")
            await refused("operations does not propose", ex["ops"].preview_change("propose_scenario_values", terms), "compliance")
            c = await card(ex["comp"], "propose_scenario_values", **terms)
            check("the card names the change and its effect", (c["Change"], c["Raises now"].split(" on ")[0], c["Would raise"], c["Open alerts no longer raised"]),
                  ("window days 14 to 5", "1", "0", "1, kept open until decided"))
            await ex["comp"].propose_scenario_values(terms)
            q = await ex["comp"].read_transaction_monitoring({})
            check("proposed is not in force", next(a for a in q["alerts"] if a["key"] == iyer)["values"]["window_days"], 14)
            await refused("one change waits at a time", ex["comp2"].preview_change("propose_scenario_values", {**terms, "values": "window_days=6"}), "already waiting")
            decide = {"scenario": "in_and_out", "decision": "approve", "reason": "Reviewed the back-test and agree"}
            await refused("the proposer does not approve it", ex["comp"].preview_change("decide_scenario_values", decide), "second person")
            await refused("operations does not approve", ex["ops"].preview_change("decide_scenario_values", decide), "compliance or a branch leader")
            out = await ex["branch"].decide_scenario_values(decide)
            row = next(x for x in out["scenarios"] if x["key"] == "in_and_out")
            check("approved: version 1 in force with its approver", (row["version"], row["approved_by"], row["values"][1]["value"], row["waiting"]),
                  (1, "branch@t", 5, None))
            q = await ex["comp"].read_transaction_monitoring({})
            kept = next((a for a in q["alerts"] if a["key"] == iyer), None)
            check("the open alert the new values would not raise stays open", (kept is not None and kept.get("carried"), kept and kept["decision"]), (True, None))

            print("\n=== Outcomes ===")
            cases = await ex["comp"].read_surveillance_cases({})
            check("nothing recorded is not assessed, never nought", (cases["alerts"]["substantiation_pct"], cases["alerts"]["open"]), (None, 2))
            await refused("an open alert has no outcome", ex["comp"].preview_change("record_case_outcome", {"case": iyer, "outcome": "substantiated", "reason": WHY}), "decided first")
            await refused("an escalation takes no outcome at once", ex["ops"].preview_change("decide_monitoring_alert",
                          {"alert_key": shah, "decision": "escalated", "outcome": "substantiated", "reason": WHY}), "investigation")
            c = await card(ex["ops"], "decide_monitoring_alert", alert_key=iyer, decision="closed", reason=WHY)
            check("closing without one says it is not recorded", c["Outcome"], "Not recorded")
            await ex["ops"].decide_monitoring_alert({"alert_key": iyer, "decision": "closed", "reason": WHY})
            cases = await ex["comp"].read_surveillance_cases({})
            check("a closed alert waits for its outcome", (cases["alerts"]["decided"], cases["alerts"]["not_recorded"]), (1, 1))
            await refused("the outcome needs a reason", ex["ops"].preview_change("record_case_outcome", {"case": iyer, "outcome": "not_substantiated", "reason": "ok"}), "reason")
            await refused("a branch leader records none on an alert", ex["branch"].preview_change("record_case_outcome",
                          {"case": iyer, "outcome": "not_substantiated", "reason": WHY}), "compliance or operations")
            c = await card(ex["ops"], "record_case_outcome", case=iyer, outcome="not_substantiated", reason=WHY)
            check("the card names the case and the outcome", (c["Outcome"], "Iyer" in c["Case"]), ("Not substantiated", True))
            out = await ex["ops"].record_case_outcome({"case": iyer, "outcome": "not_substantiated", "reason": WHY})
            mine = next(x for x in out["cases"] if x["ref"] == iyer)
            check("the first one is drawn for a check", (mine["outcome"], mine["sampled"], out["quality"]["waiting"]), ("not_substantiated", True, 1))
            check("nought of one is 0%, which is assessed", out["alerts"]["substantiation_pct"], 0.0)
            await refused("an outcome is recorded once", ex["comp"].preview_change("record_case_outcome", {"case": iyer, "outcome": "substantiated", "reason": WHY}), "already recorded")

            print("\n=== The quality check ===")
            await ex["comp"].decide_monitoring_alert({"alert_key": shah, "decision": "closed", "outcome": "not_substantiated", "reason": WHY})
            cases = await ex["comp2"].read_surveillance_cases({})
            check("said at the close, and the second of ten is not drawn",
                  [(x["outcome"], x["sampled"]) for x in cases["cases"] if x["ref"] == shah], [("not_substantiated", False)])
            over = {"case": iyer, "result": "overturned", "reason": "The payee on the invoice is not the account paid"}
            await refused("operations does not check", ex["ops"].preview_change("record_case_check", over), "compliance")
            await refused("not the person who recorded or closed it", ex["comp"].preview_change("record_case_check", {**over, "case": shah}), "neither")
            c = await card(ex["comp2"], "record_case_check", **over)
            check("the card says the alert reopens", c["Effect"], "Voids the outcome and reopens the alert; raises a task")
            out = await ex["comp2"].record_case_check(over)
            mine = next(x for x in out["cases"] if x["ref"] == iyer)
            check("overturned: open again, no outcome, history kept",
                  (mine["status"], mine["outcome"], mine["overturned_before"], [h["kind"] for h in mine["history"]]),
                  ("open", None, True, ["outcome", "qa"]))
            check("the overturn rate is read from the checks", (out["quality"]["checked"], out["quality"]["overturned_pct"]), (1, 100.0))
            tasks = (await s.execute(select(Task).where(Task.firm_id == firm.id, Task.source == "surveillance_qa"))).scalars().all()
            check("a task for who recorded it, naming no household", [(t.assigned_to == users["ops"].id, "Iyer" in t.title, t.household_id) for t in tasks],
                  [(True, False, None)])
            q = await ex["comp"].read_transaction_monitoring({})
            again = next(a for a in q["alerts"] if a["key"] == iyer)
            check("the queue offers it to be decided again", (again["decision"], again.get("reopened")), (None, True))
            out = await ex["comp"].decide_monitoring_alert({"alert_key": iyer, "decision": "escalated", "reason": "The payee does not match the invoice on file"})
            inv = out["investigations"][0]["id"]
            say = {"case": iyer, "outcome": "substantiated", "reason": "The payee is a company nobody declared"}
            await refused("its outcome waits for the investigation", ex["comp"].preview_change("record_case_outcome", say), "still open")
            await ex["comp"].record_investigation_step({"investigation_id": inv, "step": "closed", "note": "Weighed the payee and the file in full"})
            out = await ex["comp"].record_case_outcome(say)
            check("one of two recorded substantiated", (out["alerts"]["with_outcome"], out["alerts"]["substantiation_pct"]), (2, 50.0))
            line = next(x for x in out["by_scenario"] if x["scenario"] == "in_and_out")
            check("and by scenario", (line["substantiated"], line["substantiation_pct"]), (1, 100.0))

            print("\n=== Conduct flags ===")
            flags = []
            for text, paused in (("Recommended equities to a cautious client", True), ("Unclear fee wording", False)):
                f = SurveillanceFlag(id=uuid.uuid4(), firm_id=firm.id, target_agent_key="next_best_action", severity="high",
                                     category="suitability", finding=text, auto_paused_agent=paused)
                s.add(f)
                flags.append(str(f.id))
            await s.flush()
            await refused("an open flag has no outcome", ex["branch"].preview_change("record_case_outcome",
                          {"case": flags[0], "outcome": "substantiated", "reason": WHY}), "still open")
            await refused("an outcome needs more than a word of reason", ex["branch"].preview_change("resolve_surveillance_flag",
                          {"flag_id": flags[0], "note": "fixed", "outcome": "substantiated"}), "examiner")
            c = await card(ex["branch"], "resolve_surveillance_flag", flag_id=flags[0], note=WHY, outcome="substantiated")
            check("the resolve card names the outcome", c["Outcome"], "Substantiated")
            await ex["branch"].resolve_surveillance_flag({"flag_id": flags[0], "note": WHY, "outcome": "substantiated"})
            await ex["branch"].resolve_surveillance_flag({"flag_id": flags[1], "note": "Wording changed"})
            out = await ex["branch"].read_surveillance_cases({})
            check("the branch leader reads flags and no alerts", (out["alerts"], sorted({x["kind"] for x in out["cases"]})), (None, ["flag"]))
            check("resolved with none said is not recorded", (out["flags"]["with_outcome"], out["flags"]["not_recorded"], out["flags"]["substantiation_pct"]), (1, 1, 100.0))
            check("operations reads alerts and no flags", (await ex["ops"].read_surveillance_cases({}))["flags"], None)
            listed = (await ex["branch"].read_provenance({}))["surveillance"]
            check("a flag with an outcome stays resolved", listed["open"], 0)
            await ex["comp"].record_case_check({"case": flags[0], "result": "overturned", "reason": "The client's profile was balanced, not cautious"})
            out = await ex["comp"].read_surveillance_cases({})
            mine = next(x for x in out["cases"] if x["ref"] == flags[0])
            check("an overturned flag outcome is voided and the flag stays resolved", (mine["status"], mine["outcome"]), ("resolved", None))

            print("\n=== The sample's rate is a value like any other ===")
            await ex["comp"].propose_scenario_values({"scenario": "qa_sampling", "values": "one_in=1", "reason": "Every outcome checked this quarter"})
            await ex["comp2"].decide_scenario_values({"scenario": "qa_sampling", "decision": "approve", "reason": "Agreed for the quarter"})
            await ex["comp"].record_case_outcome({"case": flags[1], "outcome": "not_substantiated", "reason": WHY})
            row = (await s.execute(select(CaseEntry).where(CaseEntry.subject_ref == flags[1]))).scalar_one()
            check("one in one: drawn", (row.sampled, row.sample_one_in), (True, 1))
            await ex["comp"].propose_scenario_values({"scenario": "under_threshold", "values": "near_pct=70", "reason": "Test deposits further below the line"})
            await ex["comp2"].decide_scenario_values({"scenario": "under_threshold", "decision": "reject", "reason": "Not tested on enough history"})
            book = await ex["comp"].read_surveillance_scenarios({})
            row = next(x for x in book["scenarios"] if x["key"] == "under_threshold")
            check("a rejected change leaves the values and stays on record", (row["version"], row["values"][0]["value"], row["history"][0]["status"]),
                  (None, 80, "rejected"))

            print("\n=== Another module's scenario ===")

            def large(data: scenario_book.Data, v: dict):
                return [{"scenario": "test_large", "moves": [m], "figures": {"amount": m["amount"]}}
                        for m in data.moves if m["amount"] >= v["at_least"]], []

            scenario_book.register(scenario_book.Scenario("test_large", "A large movement", (
                scenario_book.Value("at_least", "From this amount", 1_950_000, 1, 10_000_000, "count"),), large))
            try:
                q = await ex["comp"].read_transaction_monitoring({})
                check("is run, listed and tunable", (sum(a["scenario"] == "test_large" for a in q["alerts"]),
                                                     "test_large" in [x["key"] for x in (await ex["comp"].read_surveillance_scenarios({}))["scenarios"]]), (2, True))
            finally:
                scenario_book.REGISTRY.pop("test_large")

            print("\n=== Firm scope ===")
            theirs = await ex["theirs"].read_surveillance_cases({})
            check("another firm reads no case", theirs["cases"], [])
            check("nor this firm's values", next(x for x in (await ex["theirs"].read_surveillance_scenarios({}))["scenarios"] if x["key"] == "in_and_out")["version"], None)
            await refused("nor records on one", ex["theirs"].preview_change("record_case_outcome", {"case": flags[1], "outcome": "substantiated", "reason": WHY}), "not found")
            check("the original scenario function still takes the product's values",
                  [a["scenario"] for a in txn_monitoring.scenarios(
                      [{"id": "1", "on": date(2026, 1, 1), "amount": 100.0, "direction": "in"},
                       {"id": "2", "on": date(2026, 1, 12), "amount": 90.0, "direction": "out"}], None, threshold=10_000, today=date(2026, 2, 1))[0]],
                  ["in_and_out"])
    finally:
        await db.dispose()


async def main() -> int:
    gating()
    await behaviour()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
