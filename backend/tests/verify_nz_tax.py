"""New Zealand: the tax report says what the law says, and names what it does not model.

B-700  bright-line status reads the right way round.
B-701  bright-line is 2 years from title registration; no registration date is "not assessed"; a main home is a
       recorded fact.
B-702  KiwiSaver member rates are the ones in force (3.5, 4, 6, 8, 10; 3% only as a temporary reduction).
B-703  no tax saving is shown on a share loss: a capital-account loss is not deductible.
B-704  the gain budget is off for a New Zealand taxpayer.
B-714  the report names what it does not model, and its inputs are recorded through a tool behind a Confirm card.
B-717  the recorded PIR is used, none reads "not on file", and the "7%" PIE saving is gone.
B-718  KiwiSaver is not "locked until 65": the NZ Super age, with the grounds for earlier access.

Runs against a throwaway SQLite database.

    python -m tests.verify_nz_tax
"""
from __future__ import annotations

import asyncio
import inspect
import sys
import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.agents import tax_intelligence as tax_agent
from app.aurea_core import law_figures, markets, tax_intelligence as ti
from app.compliance import rules
from app.compliance.rules import CheckContext
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import UserRole
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

PASS, FAIL = [], []
TODAY = date(2026, 12, 26)


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


def attempt(label: str, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - before the fix the thing asked for may not exist
        FAIL.append(label)
        print(f"  FAIL  {label}: raised {type(exc).__name__}: {exc}")


async def refused(label: str, coro, contains: str | None = None) -> None:
    try:
        await coro
    except ExecutorError as e:
        ok = contains is None or contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:110]}")
    except Exception as e:  # noqa: BLE001
        FAIL.append(label)
        print(f"  FAIL  {label}: raised {type(e).__name__}: {e}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def brain(*people, mandates=(), accounts=()) -> dict:
    return {"household": {"id": "h", "name": "Test", "values": {}}, "persons": list(people), "mandates": list(mandates),
            "accounts": list(accounts), "totals": {"total_value": 0}}


def person(name="Ana", tax=None, properties=None, pid="p1") -> dict:
    return {"id": pid, "full_name": name, "preferred_name": None, "is_next_gen": False,
            "profile": {"tax": tax or {}, "properties": properties or []}}


def lot(symbol="FNZ", cost=10.0, price=4.0, qty=2000.0) -> dict:
    return {"lot_id": "l1", "account_id": "a", "account_name": "A", "mandate_id": "m", "mandate_name": "M", "symbol": symbol,
            "instrument_name": symbol, "quantity": qty, "cost_per_unit": cost, "current_price": price, "acquired_on": "2025-01-10",
            "holding_days": 700, "wash_sale_risk": False, "wash_sale_disallowed_loss": 0.0, "wash_sale_conflicts": []}


def bright(*props) -> dict:
    return ti._bright_line_check(brain(person(properties=list(props))), today=TODAY)


def by_address(result: dict) -> dict:
    return {p["property_address"]: p for p in result.get("properties", result.get("flags", []))}


def pure() -> None:
    print("\n=== B-700: the status reads the right way round ===")
    past = bright({"address": "1 Past St", "title_registered_on": "2024-11-15", "acquired_on": "2024-11-15"})
    check("title registered 15 Nov 2024, read on 26 Dec 2026: the 2-year period has ended, so it is not a flag",
          [f["property_address"] for f in past["flags"]], [])
    check("and it is listed as outside the period", by_address(past).get("1 Past St", {}).get("status"), "outside")
    inside = bright({"address": "2 Inside St", "title_registered_on": "2026-01-10", "acquired_on": "2026-01-10"})
    check("title registered 10 Jan 2026: inside the period, so it is a flag",
          [(f["property_address"], f["status"]) for f in inside["flags"]], [("2 Inside St", "within")])
    check("the period ends two years after registration", by_address(inside).get("2 Inside St", {}).get("period_ends_on"), "2028-01-10")

    print("\n=== B-701: one 2-year test from title registration, whatever the property's place in the list ===")
    two = bright({"address": "First", "title_registered_on": "2026-06-01"},
                 {"address": "Second, 2019", "title_registered_on": "2019-03-01"},
                 {"address": "Third", "title_registered_on": "2025-09-01"})
    rows = by_address(two)
    check("no 10-year test on a second property: one registered in 2019 is outside",
          (rows.get("Second, 2019", {}).get("status"), rows.get("Second, 2019", {}).get("test_years")), ("outside", 2))
    check("every property is on the 2-year test", sorted({p.get("test_years") for p in rows.values()}), [2])
    check("the flags are the ones inside it, soonest to end first", [f["property_address"] for f in two["flags"]], ["Third", "First"])
    undated = bright({"address": "No title date", "acquired_on": "2026-02-01"})
    check("a date held that is not known to be the registration date is not assessed",
          (by_address(undated).get("No title date", {}).get("status"), undated["count"], undated.get("not_assessed")), ("not_assessed", 0, 1))
    check("and the date on file is shown as what it is", by_address(undated).get("No title date", {}).get("acquired_on"), "2026-02-01")
    home = bright({"address": "Home", "title_registered_on": "2026-03-01", "main_home": True})
    check("a main home a person recorded is not flagged, and says why",
          (home["count"], by_address(home).get("Home", {}).get("status"), by_address(home).get("Home", {}).get("main_home")),
          (0, "main_home_recorded", "recorded"))
    unknown = bright({"address": "Unknown use", "title_registered_on": "2026-03-01"})
    check("with no main-home fact the exclusion is not assumed", by_address(unknown).get("Unknown use", {}).get("main_home"), "not on file")
    check("the period is the law figure's, cited",
          ([c["key"] for c in inside.get("law", [])][:2], law_figures.VERSIONS.get("nz_bright_line_years", [None])[0] is not None),
          (["nz_bright_line_years", "nz_bright_line_start"], True))
    check("nothing says a sale is safe", [f for f in inside["flags"] + list(by_address(past).values()) if "safe" in str(f).lower()], [])

    print("\n=== B-702: KiwiSaver member rates in force ===")
    ks = ti._kiwisaver_optimisation(brain(person(tax={"marginal_rate": 0.33, "kiwisaver_rate": 0.03, "annual_income": 90000})), today=TODAY)
    rec = (ks["recommendations"] or [{}])[0]
    check("the rates a member may choose", [r["rate_pct"] for r in rec.get("rate_analysis", [])], [3.5, 4, 6, 8, 10])
    check("3% on file is named as a temporary reduction only", rec.get("current_rate_status"), "temporary_reduction_only")
    check("the rates carry their source", "nz_ks_member_rates" in [c["key"] for c in rec.get("law", [])], True)
    attempt("the default steps to 4% on 1 Apr 2028", lambda: check(
        "the default steps to 4% on 1 Apr 2028",
        (law_figures.value("nz_ks_default_rate", TODAY), law_figures.value("nz_ks_default_rate", date(2028, 4, 1))), (0.035, 0.04)))

    print("\n=== B-703: no saving on a share loss ===")
    report = ti._nz_tax_report(brain(person(tax={"marginal_rate": 0.33})), [lot()], today=TODAY)
    lh = report["loss_harvest"]
    check("no harvest is offered", (lh["count"], lh["opportunities"], lh["total_harvestable_loss"]), (0, [], 0))
    check("no saving at any rate", ("estimated_tax_saving_at_top_pir" in lh, report["summary"]["estimated_tax_saving"]), (False, 0))
    check("the lots below cost are counted as what they are", (lh.get("unrealised_losses") or {}).get("count"), 1)
    check("and it says the loss is not deductible on capital account", (lh.get("deductible"), "IS 24/10" in str(lh.get("source"))),
          ("not_assessed", True))
    check("no 28% in the module's arithmetic", "* 0.28" in inspect.getsource(ti), False)
    say = lambda v: markets.money(v, "NZD")  # noqa: E731
    found = " ".join(tax_agent._nz_findings(report, say))
    check("the agent's findings offer no loss harvest and no saving", ("harvest" in found.lower(), "saving" in found.lower()), (False, False))

    print("\n=== B-704: the gain budget is off for a New Zealand taxpayer ===")
    def budget():
        from app.aurea_core import nz_tax_inputs
        check("off in New Zealand, on elsewhere",
              [nz_tax_inputs.gain_budget_applies(j) for j in ("NZ", "US", "UK", "IN")], [False, True, True, True])
        check("the reason names its source", "IS 24/10" in nz_tax_inputs.GAIN_BUDGET_OFF["source"], True)
    attempt("off in New Zealand, on elsewhere", budget)
    from app.agents import drift_rebalancing
    check("the rebalancer asks before it carries a budget", "gain_budget_applies" in inspect.getsource(drift_rebalancing), True)
    c = CheckContext(agent_key="drift_rebalancing", rationale="x" * 50, text="", confidence=0.9,
                     payload={"estimated_realised_gain": 50000, "cgt_budget": None}, evidence={"cgt_budget": None}, citations=[],
                     mandate_type="discretionary", policy={})
    check("with no budget carried the rule does not fail a large gain", rules.cgt_budget(c).status, "na")

    print("\n=== B-717: the recorded PIR, and no 7% formula ===")
    m = {"id": "m1", "name": "Direct", "person_id": "p1", "mandate_type": "advisory", "constraints": {"account_type": "direct"}}
    a = {"id": "a1", "mandate_id": "m1", "total_value": 500000}
    pie = ti._pie_optimisation(brain(person(tax={"marginal_rate": 0.33}), mandates=[m], accounts=[a]))
    flag = (pie["flags"] or [{}])[0]
    check("no PIR on file reads not on file, never 28%", (flag.get("pir_pct"), flag.get("pir_on_file")), (None, False))
    check("no saving is worked out", (flag.get("estimated_annual_saving"), pie.get("total_annual_saving"), pie.get("saving")),
          (None, 0, "not_assessed"))
    check("nothing recommends a restructure", ("recommended_treatment" in flag, "restructure" in str(flag).lower()), (False, False))
    check("the 7% return is gone", hasattr(ti, "_ASSUMED_GROSS_RETURN"), False)
    pie = ti._pie_optimisation(brain(person(tax={"marginal_rate": 0.33, "pir": 0.28}), mandates=[m], accounts=[a]))
    flag = (pie["flags"] or [{}])[0]
    check("a recorded PIR is used, with the gap in points", (flag.get("pir_pct"), flag.get("pir_on_file"), flag.get("rate_gap_points")),
          (28.0, True, 5.0))
    pie = ti._pie_optimisation(brain(person(tax={"marginal_rate": 0.175, "pir": 0.175}), mandates=[m], accounts=[a]))
    check("no gap at or under the 28% cap, so no flag", pie["count"], 0)

    print("\n=== B-718: KiwiSaver access ===")
    w = ti._withdrawal_sequencing_nz(brain(mandates=[{"id": "k", "name": "KS", "mandate_type": "discretionary",
                                                       "constraints": {"account_type": "kiwisaver"}}]))
    said = str(w)
    check("not 'locked until 65'", "locked until 65" in said, False)
    check("the NZ Super age is named", "NZ Super age" in said, True)
    check("the grounds for earlier access are listed", len(w.get("kiwisaver_early_access") or []) >= 7, True)
    check("no advice to realise losses or rebuy in a PIE", ("realise losses" in said.lower(), "rebuy" in said.lower()), (False, False))

    print("\n=== B-714: what the report does not model ===")
    nm = " ".join(report.get("not_modelled") or []).lower()
    check("it names FIF, RWT, imputation, the trustee rate and provisional tax",
          [w_ for w_ in ("foreign investment fund", "resident withholding tax", "imputation", "trustee", "provisional tax") if w_ not in nm], [])
    check("and says every figure is an estimate", report.get("estimate_only"), True)
    check("the member rates and PIRs are read from the law figures, not a list in the module",
          ("_KIWISAVER_RATES = [" in inspect.getsource(ti), "0.28)" in inspect.getsource(ti._pie_optimisation)), (False, False))


async def stored() -> None:
    print("\n=== B-714: the inputs are recorded through a tool with a Confirm card ===")
    tool = TOOLS.get("record_nz_tax_inputs")
    check("the tool exists and stops for a Confirm card",
          (tool is not None, tool.change_state == ToolChangeState.PAUSE_FOR_CONFIRMATION if tool else None), (True, True))
    check("an adviser or a paraplanner records, and nobody else", tool.roles_required if tool else None, {UserRole.ADVISER, UserRole.PARAPLANNER})
    if tool is None:
        return
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            firm = Firm(id=uuid.uuid4(), name="Kea", slug="kea", base_currency="NZD", jurisdiction="NZ", regulator="FMA", settings={})
            other = Firm(id=uuid.uuid4(), name="Other", slug="other-nz", base_currency="NZD", jurisdiction="NZ", regulator="FMA", settings={})
            s.add_all([firm, other])
            await s.flush()
            adviser = User(id=uuid.uuid4(), firm_id=firm.id, email="a@kea.test", full_name="Aroha", role=UserRole.ADVISER, hashed_password="x")
            ops = User(id=uuid.uuid4(), firm_id=firm.id, email="o@kea.test", full_name="Ops", role=UserRole.OPERATIONS, hashed_password="x")
            s.add_all([adviser, ops])
            h = Household(id=uuid.uuid4(), firm_id=firm.id, name="Ngata")
            us = Household(id=uuid.uuid4(), firm_id=firm.id, name="Smith", values={"jurisdiction": "US"})
            s.add_all([h, us])
            await s.flush()
            p = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=h.id, full_name="Mere Ngata",
                       profile={"tax": {"marginal_rate": 0.33, "annual_income": 120000}})
            american = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=us.id, full_name="Sam Smith", profile={})
            s.add_all([p, american])
            mandate = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=p.id, name="Mere direct", mandate_type="advisory",
                              suitability={}, constraints={"account_type": "direct"})
            s.add(mandate)
            await s.flush()
            s.add(Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mandate.id, name="Mere A/C", custodian="Custody Co",
                          currency="NZD", cash_balance=400000))
            await s.flush()

            ex = ToolExecutors(s, adviser.id, adviser.role, firm.id)
            args = {"person_id": str(p.id), "pir": 0.28, "kiwisaver_rate": 0.04, "employer_contribution_rate": 0.035,
                    "properties": [{"address": "12 Kowhai Rd", "title_registered_on": "2026-02-02", "main_home": False}],
                    "source_document": "IR PIR letter and title search, Dec 2026"}
            before = (await s.execute(select(func.count()).select_from(AuditEvent))).scalar()
            preview = await ex.preview_change("record_nz_tax_inputs", args)
            shown = {r["label"]: r["value"] for r in (preview or {}).get("rows", [])}
            check("the card names who, each figure and the document",
                  (shown.get("Person"), shown.get("PIR"), shown.get("KiwiSaver rate"), shown.get("Employer rate"), shown.get("Document")),
                  ("Mere Ngata", "28%", "4%", "3.5%", "IR PIR letter and title search, Dec 2026"))
            check("and the property with its registration date", [v for k, v in shown.items() if k.startswith("Property")],
                  ["12 Kowhai Rd · title registered 2026-02-02 · not the main home"])
            await s.refresh(p)
            check("showing the card writes nothing", ((p.profile.get("tax") or {}).get("pir"),
                                                     (await s.execute(select(func.count()).select_from(AuditEvent))).scalar() - before), (None, 0))
            await refused("a PIR that is not one", ex.preview_change("record_nz_tax_inputs", {**args, "pir": 0.2}), "10.5%, 17.5% or 28%")
            await refused("3% without a temporary reduction", ex.preview_change("record_nz_tax_inputs", {**args, "kiwisaver_rate": 0.03}), "temporary")
            await refused("no document", ex.preview_change("record_nz_tax_inputs", {**args, "source_document": " "}), "document")
            await refused("a registration date in the future", ex.preview_change("record_nz_tax_inputs", {
                **args, "properties": [{"address": "x", "title_registered_on": "2031-01-01"}]}), "future")
            await refused("nothing to record", ex.preview_change("record_nz_tax_inputs", {"person_id": str(p.id), "source_document": "d"}), "nothing")
            await refused("a household taxed elsewhere", ex.preview_change("record_nz_tax_inputs", {**args, "person_id": str(american.id)}), "New Zealand")
            await refused("another firm's person", ToolExecutors(s, adviser.id, adviser.role, other.id).preview_change("record_nz_tax_inputs", args))
            await refused("operations does not record them", ToolExecutors(s, ops.id, ops.role, firm.id).preview_change("record_nz_tax_inputs", args),
                          "adviser or paraplanner")

            out = await ex.execute("record_nz_tax_inputs", args)
            await s.flush()
            await s.refresh(p)
            tax = p.profile.get("tax") or {}
            check("recorded on the person", (tax.get("pir"), tax.get("kiwisaver_rate"), tax.get("employer_contribution_rate"),
                                             [(x["address"], x["title_registered_on"], x["main_home"]) for x in p.profile.get("properties") or []]),
                  (0.28, 0.04, 0.035, [("12 Kowhai Rd", "2026-02-02", False)]))
            check("what was on file before is kept", (tax.get("marginal_rate"), tax.get("annual_income")), (0.33, 120000))
            history = p.profile.get("nz_tax_inputs") or []
            check("with who, when and from what", (len(history), history[-1].get("by") if history else None,
                                                   history[-1].get("document") if history else None), (1, "Aroha", args["source_document"]))
            events = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "nz_tax_inputs.recorded"))).scalars().all()
            check("and on the audit log", (len(events), events[0].actor_email if events else None), (1, "a@kea.test"))
            check("the result is figures for a card", (out.get("person"), out.get("pir_pct"), out.get("kiwisaver_rate_pct"), len(out.get("properties") or [])),
                  ("Mere Ngata", 28.0, 4.0, 1))

            report = await ti.for_household(s, h.id, firm.jurisdiction, firm_id=firm.id)
            check("the report reads the recorded PIR", [(f["pir_pct"], f["pir_on_file"]) for f in report["pie_optimisation"]["flags"]], [(28.0, True)])
            today = date.fromisoformat(report["generated_at"])
            want = "within" if today < date(2028, 2, 2) else "outside"
            check("and the recorded registration date", [(f["property_address"], f["status"]) for f in report["bright_line"]["properties"]],
                  [("12 Kowhai Rd", want)])
            check("a recorded temporary reduction is accepted", bool(await ex.preview_change("record_nz_tax_inputs", {
                "person_id": str(p.id), "kiwisaver_rate": 0.03, "kiwisaver_temporary_reduction": True, "source_document": "IR letter"})), True)

            book = await ti.for_firm(s, firm.id, firm.jurisdiction)
            check("the firm's book offers no New Zealand harvest and no saving",
                  (book["loss_harvest"]["count"], book["loss_harvest"]["estimated_tax_saving"], book["pie_optimisation"]["total_annual_saving"]), (0, 0, 0))
            check("and still counts the household under its market", book["jurisdictions"]["NZ"], 1)
    finally:
        await db.dispose()

    print("\n=== The card and the page it opens ===")
    from pathlib import Path

    front = Path(__file__).resolve().parents[2] / "frontend"
    renderer = (front / "app/workspace/components/artifacts/ArtifactRenderer.tsx").read_text(encoding="utf-8")
    panes = (front / "lib/paneViews.ts").read_text(encoding="utf-8")
    check("the tool has a card and opens the tax page", ['case "record_nz_tax_inputs":' in t for t in (renderer, panes)], [True, True])


def main() -> int:
    pure()
    asyncio.run(stored())
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print(f"  FAILED: {label}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
