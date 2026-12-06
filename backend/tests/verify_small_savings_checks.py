"""Prove the small-savings and deposit checks (B-540): the contribution caps read against recorded deposits, Sukanya eligibility from the child's
recorded date of birth, the new deposit kinds, and the deposit insurer's limit per bank and depositor.

Covers each limit as a law figure that reads assumed and not reviewed; a deposit recorded from a passbook (added never edited, a reversal takes one
out), PPF read per person per financial year, Sukanya per account, SCSS across every account; a scheme with no deposit recorded "not assessed", and
never read as zero; a total over a cap shown and not corrected; the Sukanya age condition at the tenth birthday, the girl-child condition only as a
person states it, and "ineligible" recorded only where the check says so; bank deposits grouped per bank and capacity against the insurer's limit,
a joint account's total never split, another currency left out; the new kinds needing an account label so a second deposit is not a newer statement
of the first; every refusal; and the tools, their cards and who may hold them.

Builds the Indian demonstration firm (invented prices, no network) on a throwaway SQLite database.

    python -m tests.verify_small_savings_checks
"""
from __future__ import annotations

import asyncio
import sys
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import counsel_review, firm_time, india_savings, law_figures, markets, savings_checks
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import UserRole
from app.models.graph import Household, Person
from app.models.identity import User
from app.models.savings_checks import SavingsContribution, SsyConsideration
from seed import india_demo

PASS, FAIL = [], []
ERRORS = (savings_checks.CheckError, india_savings.SavingsError, ExecutorError, ValueError)
NEW_KEYS = ("in_ssy_annual_cap", "in_scss_deposit_cap", "in_dicgc_limit", "in_po_deposit_rule", "in_frsb_rule", "in_bank_deposit_rule")
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, contains: str | None = None) -> None:
    try:
        await coro
    except ERRORS as e:
        ok = contains is None or contains.lower() in str(e).lower()
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:120]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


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
            people = {p.full_name: p for p in (await s.execute(select(Person).where(Person.firm_id == firm.id))).scalars().all()}
            homes = {h.name: h for h in (await s.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
            iyer, banerjee = homes["The Iyer Family"], homes["The Banerjee Household"]
            karthik, lakshmi, subir = people["Karthik Iyer"], people["Lakshmi Iyer"], people["Subir Banerjee"]
            girl = Person(firm_id=firm.id, household_id=iyer.id, full_name="Test Child Young", date_of_birth=date(today.year - 6, 3, 1))
            old = Person(firm_id=firm.id, household_id=iyer.id, full_name="Test Child Older", date_of_birth=date(today.year - 12, 3, 1))
            nodob = Person(firm_id=firm.id, household_id=iyer.id, full_name="Test Child Undated", is_next_gen=True)
            s.add_all([girl, old, nodob])
            await s.flush()
            year = markets.tax_year(markets.for_firm(firm), today)
            this_year = year["start"] + timedelta(days=10)
            last_year = year["start"] - timedelta(days=30)
            if this_year > today:
                this_year = today

            print("\n=== The figures: assumed, not reviewed, and counsel's tracker lists them ===")
            states = {r["key"]: r["counsel"]["state"] for r in (await counsel_review.overview(s, firm))["figures"]}
            check("each new figure is in the counsel tracker, not reviewed", [states.get(k) for k in NEW_KEYS], ["not_reviewed"] * len(NEW_KEYS))
            check("each says it is assumed", all("ASSUMED" in law_figures.get(k).source for k in NEW_KEYS), True)
            check("the caps are the amounts the scheme rules give, and the insurer's limit is five lakh",
                  (law_figures.value("in_ssy_annual_cap"), law_figures.value("in_scss_deposit_cap"), law_figures.value("in_dicgc_limit")), (150_000, 3_000_000, 500_000))
            check("a post office kind carries no cap figure of its own", law_figures.get("in_po_deposit_rule").value, None)

            print("\n=== The new kinds, and why they need a label ===")
            for kind in ("bank_deposit", "po_td", "po_rd", "po_mis", "frsb"):
                check(f"{kind} is a kind with a rule", (kind in india_savings.KINDS, bool(india_savings.KINDS[kind]["rules"])), (True, True))
            check("a floating-rate bond's rate is administered, a bank deposit's is its own", (india_savings.KINDS["frsb"]["administered"], india_savings.KINDS["bank_deposit"]["administered"]), (True, False))
            await refused("a bank deposit with no account label is refused", india_savings.prepare(
                s, firm, R.ADVISER, household_id=iyer.id, kind="bank_deposit", institution="Bank One (invented)", value=100_000, value_on=today, document="Statement, filed"), "label")

            print("\n=== Caps: PPF per person per year ===")
            terms = dict(household_id=iyer.id, person_id=karthik.id, kind="ppf", paid_on=this_year, amount=100_000, document="PPF passbook, filed")
            n0 = (await s.execute(select(func.count()).select_from(SavingsContribution))).scalar_one()
            p = await savings_checks.prepare_contribution(s, firm, R.ADVISER, **terms)
            check("a card shows the total after and the room left", (p["after"]["recorded"], p["after"]["headroom"], p["after"]["state"]), (100_000.0, 50_000.0, "within"))
            check("showing it writes nothing", (await s.execute(select(func.count()).select_from(SavingsContribution))).scalar_one(), n0)
            await refused("compliance does not record a deposit", savings_checks.prepare_contribution(s, firm, R.COMPLIANCE, **terms), "records")
            await refused("a deposit dated ahead is refused", savings_checks.prepare_contribution(s, firm, R.ADVISER, **{**terms, "paid_on": today + timedelta(days=1)}), "not been made")
            await refused("no amount is refused", savings_checks.prepare_contribution(s, firm, R.ADVISER, **{**terms, "amount": None}), "number")
            await refused("a negative amount is refused", savings_checks.prepare_contribution(s, firm, R.ADVISER, **{**terms, "amount": -5}), "above zero")
            await refused("no document is refused", savings_checks.prepare_contribution(s, firm, R.ADVISER, **{**terms, "document": ""}), "passbook")
            await refused("an NSC has no limit to read against", savings_checks.prepare_contribution(s, firm, R.ADVISER, **{**terms, "kind": "nsc"}), "no yearly limit")
            await refused("a depositor from another household is refused", savings_checks.prepare_contribution(s, firm, R.ADVISER, **{**terms, "person_id": subir.id}), "not in this household")
            await refused("a firm outside India is refused", savings_checks.prepare_contribution(
                s, type("F", (), {"jurisdiction": "NZ", "settings": {}, "id": firm.id, "base_currency": "NZD"})(), R.ADVISER, **terms), "Indian firm")
            first = await savings_checks.record_contribution(s, firm, R.ADVISER, by="adv", **terms)
            check("recorded, it reads 100,000 of 150,000", (first["after"]["recorded"], first["after"]["cap"]), (100_000.0, 150_000))
            second = await savings_checks.record_contribution(s, firm, R.ADVISER, by="adv", **{**terms, "amount": 70_000, "paid_on": this_year})
            check("a second deposit takes the year over: shown as recorded, over by 20,000", (second["after"]["state"], second["after"]["over_by"]), ("over", 20_000.0))
            lastyear = await savings_checks.record_contribution(s, firm, R.ADVISER, by="adv", **{**terms, "amount": 150_000, "paid_on": last_year})
            check("the year before is its own year, within its cap", (lastyear["after"]["state"], lastyear["after"]["recorded"]), ("within", 150_000.0))
            lak = await savings_checks.record_contribution(s, firm, R.OPERATIONS, by="ops", **{**terms, "person_id": lakshmi.id, "amount": 10_000})
            check("another person's PPF is read on its own", lak["after"]["recorded"], 10_000.0)
            rev = await savings_checks.record_contribution(s, firm, R.ADVISER, by="adv", household_id=iyer.id, person_id=karthik.id, kind="ppf",
                                                           reverses_id=second["id"], reason="The bank returned the excess", document="Bank letter, filed")
            check("a reversal takes the deposit out of the year's total", (rev["reversal"], rev["after"]["recorded"], rev["after"]["state"]), (True, 100_000.0, "within"))
            await refused("it cannot be reversed twice", savings_checks.prepare_contribution(s, firm, R.ADVISER, household_id=iyer.id, person_id=karthik.id, kind="ppf",
                                                                                          reverses_id=second["id"], reason="Again, for a test", document="Letter, filed"), "already been reversed")
            await refused("a reversal needs its reason", savings_checks.prepare_contribution(s, firm, R.ADVISER, household_id=iyer.id, person_id=karthik.id, kind="ppf",
                                                                                          reverses_id=first["id"], document="Letter, filed"), "why")

            print("\n=== Caps: Sukanya per account, SCSS across accounts ===")
            await refused("a Sukanya deposit needs its account", savings_checks.prepare_contribution(s, firm, R.ADVISER, household_id=iyer.id, person_id=karthik.id, kind="ssy",
                                                                                                  paid_on=this_year, amount=1_000, document="Passbook, filed", beneficiary_id=girl.id), "account")
            await refused("and the child it is in the name of", savings_checks.prepare_contribution(s, firm, R.ADVISER, household_id=iyer.id, person_id=karthik.id, kind="ssy",
                                                                                                 paid_on=this_year, amount=1_000, document="Passbook, filed", account_label="SSY-1"), "child")
            ssy = dict(household_id=iyer.id, person_id=karthik.id, kind="ssy", paid_on=this_year, document="Passbook, filed", beneficiary_id=girl.id)
            a = await savings_checks.record_contribution(s, firm, R.ADVISER, by="adv", account_label="SSY-1", amount=120_000, **ssy)
            b = await savings_checks.record_contribution(s, firm, R.ADVISER, by="adv", account_label="SSY-2", amount=120_000, **ssy)
            check("two accounts are each read against their own cap", (a["after"]["state"], b["after"]["state"], b["after"]["recorded"]), ("within", "within", 120_000.0))
            c = await savings_checks.record_contribution(s, firm, R.ADVISER, by="adv", account_label="SSY-1", amount=40_000, **ssy)
            check("the first account over its cap is over by 10,000", (c["after"]["state"], c["after"]["over_by"]), ("over", 10_000.0))
            s1 = dict(household_id=banerjee.id, person_id=subir.id, kind="scss", document="SCSS passbook, filed")
            x = await savings_checks.record_contribution(s, firm, R.ADVISER, by="adv", paid_on=last_year, amount=2_000_000, account_label="PO-1", **s1)
            y = await savings_checks.record_contribution(s, firm, R.ADVISER, by="adv", paid_on=this_year, amount=1_500_000, account_label="PO-2", **s1)
            check("SCSS is a total across years and accounts: 35 lakh against 30 lakh", (y["after"]["recorded"], y["after"]["over_by"], y["after"]["basis"]),
                  (3_500_000.0, 500_000.0, "per person, across every account"))

            print("\n=== The reading: what is not assessed is said so ===")
            ppf_line = await india_savings.record(s, firm, R.ADVISER, by="adv", household_id=banerjee.id, kind="ppf", institution="A demonstration bank (invented)", value=900_000,
                                                  value_on=today, document="PPF statement, filed", person_id=subir.id, rate=7.1)
            scss_line = await india_savings.record(s, firm, R.ADVISER, by="adv", household_id=banerjee.id, kind="scss", institution="A demonstration post office (invented)", value=3_100_000,
                                                   value_on=today, document="SCSS statement, filed", person_id=subir.id, rate=8.2)
            read = await savings_checks.reading(s, firm, banerjee.id)
            states = {(n["kind"]): n for n in read["not_assessed"]}
            check("a PPF held with no deposit recorded this year reads not assessed, and says it is not nothing",
                  (states["ppf"]["state"], "does not mean none was made" in states["ppf"]["said"]), ("not_assessed", True))
            check("an SCSS balance above its limit is a prompt to read the passbook, not a finding", (states["scss"]["state"], "includes interest" in states["scss"]["balance_note"]), ("prompt", True))
            check("the caps in the book carry the figures with their counsel state", sorted(f["key"] for f in read["cap_figures"]), ["in_ppf_annual_cap", "in_scss_deposit_cap", "in_ssy_annual_cap"])
            check("the year is the Indian financial year", read["year"], year["label"])
            book = await savings_checks.reading(s, firm)
            check("the whole book reads every household's totals", len(book["caps"]) >= 6, True)

            print("\n=== Sukanya eligibility from the date of birth ===")
            view = {r["person"]: r for r in await savings_checks.ssy_view(s, firm, iyer.id, today)}
            check("a child of six: the age condition is met, and the girl-child condition is not on file", (view["Test Child Young"]["age_condition"], view["Test Child Young"]["status"]),
                  ("met", "age_met_girl_not_assessed"))
            check("the last day to open is the day before the tenth birthday", view["Test Child Young"]["last_day_to_open"], (date(today.year - 6 + 10, 3, 1) - timedelta(days=1)).isoformat())
            check("a child of twelve is ineligible on age alone", (view["Test Child Older"]["status"], view["Test Child Older"]["age_condition"]), ("ineligible", "not_met"))
            check("a child with no date of birth is not assessed", view["Test Child Undated"]["status"], "not_assessed")
            check("an adult is not listed", "Karthik Iyer" in view, False)
            check("the rule is the law figure, assumed", [f["key"] for f in view["Test Child Young"]["law"]], ["in_ssy_rule"])
            on_day = savings_checks.ssy_check(Person(full_name="X", date_of_birth=today.replace(year=today.year - 10) + timedelta(days=1)), today, stated_girl=True)
            check("a child whose tenth birthday is tomorrow may still open, today", on_day["status"], "eligible")
            on_day = savings_checks.ssy_check(Person(full_name="X", date_of_birth=today.replace(year=today.year - 10)), today, stated_girl=True)
            check("on the tenth birthday itself it is too late", on_day["status"], "ineligible")
            check("a child stated not to be a girl is ineligible", savings_checks.ssy_check(girl, today, stated_girl=False)["status"], "ineligible")
            check("a girl child under ten, as stated, is eligible on the facts stated", savings_checks.ssy_check(girl, today, stated_girl=True)["status"], "eligible")

            print("\n=== Recording what was considered ===")
            c_terms = dict(household_id=iyer.id, person_id=old.id, outcome="ineligible", document="Birth certificate, filed", girl_child="yes", reason="Over ten when the question arose")
            await refused("compliance does not record it", savings_checks.prepare_consideration(s, firm, R.COMPLIANCE, **c_terms), "records")
            await refused("ineligible is refused where the check says eligible", savings_checks.prepare_consideration(
                s, firm, R.ADVISER, household_id=iyer.id, person_id=girl.id, outcome="ineligible", document="Birth certificate, filed", girl_child="yes", reason="No reason"), "does not say ineligible")
            await refused("opened is refused for an ineligible child", savings_checks.prepare_consideration(
                s, firm, R.ADVISER, household_id=iyer.id, person_id=old.id, outcome="opened", document="Birth certificate, filed", girl_child="yes"), "ineligible")
            await refused("not opened needs a reason", savings_checks.prepare_consideration(
                s, firm, R.ADVISER, household_id=iyer.id, person_id=girl.id, outcome="not_opened", document="Birth certificate, filed"), "reason")
            await refused("an unknown outcome is refused", savings_checks.prepare_consideration(s, firm, R.ADVISER, **{**c_terms, "outcome": "maybe"}), "outcome")
            await refused("a girl-child answer that is neither yes nor no is refused", savings_checks.prepare_consideration(s, firm, R.ADVISER, **{**c_terms, "girl_child": "perhaps"}), "yes or no")
            n0 = (await s.execute(select(func.count()).select_from(SsyConsideration))).scalar_one()
            done = await savings_checks.record_consideration(s, firm, R.ADVISER, by="adv", **c_terms)
            check("an ineligible child is recorded as considered and ineligible", (done["outcome"], done["check"]["status"]), ("ineligible", "ineligible"))
            check("one row was added", (await s.execute(select(func.count()).select_from(SsyConsideration))).scalar_one(), n0 + 1)
            view = {r["person"]: r for r in await savings_checks.ssy_view(s, firm, iyer.id, today)}
            check("the view shows the record beside the check", (view["Test Child Older"]["record"]["label"], view["Test Child Older"]["record"]["check_then"]), ("Considered and ineligible", "ineligible"))
            await savings_checks.record_consideration(s, firm, R.ADVISER, by="adv", household_id=iyer.id, person_id=girl.id, outcome="opened", document="Birth certificate, filed", girl_child="yes")
            again = await savings_checks.record_consideration(s, firm, R.ADVISER, by="adv", household_id=iyer.id, person_id=girl.id, outcome="not_opened",
                                                              document="Family decision, filed", reason="The family chose a different route")
            check("a fact once stated stands until another is stated", again["check"]["girl_condition"], "stated_yes")
            view = {r["person"]: r for r in await savings_checks.ssy_view(s, firm, iyer.id, today)}
            check("the latest record stands, and the earlier stays on file", (view["Test Child Young"]["record"]["outcome"],
                  (await s.execute(select(func.count()).select_from(SsyConsideration).where(SsyConsideration.person_id == girl.id))).scalar_one()), ("not_opened", 2))

            print("\n=== The deposit insurer's limit ===")
            async def deposit(home, who, bank, label, value, **kw):
                return await india_savings.record(s, firm, R.ADVISER, by="adv", household_id=home.id, kind="bank_deposit", institution=bank, value=value, value_on=today,
                                                  document="Bank statement, filed", person_id=who.id if who else None, account_label=label, **kw)
            await deposit(iyer, karthik, "Bank One (invented)", "FD-1", 300_000)
            await deposit(iyer, karthik, "bank  one (invented)", "FD-2", 350_000)
            await deposit(iyer, karthik, "Bank Two (invented)", "FD-3", 200_000)
            await deposit(iyer, lakshmi, "Bank One (invented)", "SB-1", 400_000)
            await deposit(iyer, None, "Bank One (invented)", "JT-1", 900_000)
            ins = (await savings_checks.reading(s, firm, iyer.id))["deposit_insurance"]
            by = {(r["bank"].lower().replace("  ", " "), r["depositor"]): r for r in ins["readings"]}
            one = by[("bank one (invented)", "Karthik Iyer")]
            check("two deposits at one bank, written two ways, add: 650,000 against 500,000", (one["total"], one["over_by"], one["state"], len(one["accounts"])), (650_000.0, 150_000.0, "over", 2))
            check("another bank is its own: within, with the room left", (by[("bank two (invented)", "Karthik Iyer")]["state"], by[("bank two (invented)", "Karthik Iyer")]["headroom"]), ("within", 300_000.0))
            check("another depositor at the same bank is on their own", (by[("bank one (invented)", "Lakshmi Iyer")]["state"], by[("bank one (invented)", "Lakshmi Iyer")]["total"]), ("within", 400_000.0))
            joint = by[("bank one (invented)", None)]
            check("a joint account is a total only: its holders' shares are not recorded", (joint["capacity"], joint["state"], "shares are not recorded" in joint["said"]), ("joint", "not_assessed", True))
            check("one depositor is over", ins["over"], 1)
            check("each bank's share of the household's recorded deposits adds to one", round(sum(b["share"] for b in ins["banks"]), 4), 1.0)
            check("the limit is the law figure with its counsel state", [f["key"] for f in ins["law"]], ["in_dicgc_limit"])
            check("it says no deposit on file does not mean none is held", "does not mean none is held" in ins["note"], True)
            empty = (await savings_checks.reading(s, firm, banerjee.id))["deposit_insurance"]
            check("a household with none recorded reads nothing, not a clean bill", (empty["readings"], empty["total"]), ([], 0.0))
            abroad = await india_savings.record(s, firm, R.ADVISER, by="adv", household_id=banerjee.id, kind="bank_deposit", institution="A bank abroad (invented)", value=10_000_000,
                                                value_on=today, document="Statement, filed", person_id=subir.id, account_label="X-1")
            from app.models.held_away import HeldAwayHolding
            row = (await s.execute(select(HeldAwayHolding).where(HeldAwayHolding.household_id == banerjee.id, HeldAwayHolding.instrument_name == "Bank deposit"))).scalars().one()
            row.currency = "USD"
            await s.flush()
            ins2 = (await savings_checks.reading(s, firm, banerjee.id))["deposit_insurance"]
            check("a deposit in another currency is listed and left out of every sum", (ins2["readings"], len(ins2["left_out"])), ([], 1))

            print("\n=== The goals page no longer says Sukanya is not assessed without a way to assess ===")
            from app.aurea_core import goal_vehicles
            rows = goal_vehicles.for_goal("education", 9, today)["rows"]
            check("the Sukanya row points to the check", any("check_ssy_eligibility" in (r["condition"] or "") for r in rows), True)

            print("\n=== The tools, their cards and who holds them ===")
            for key in ("record_savings_contribution", "record_ssy_consideration"):
                check(f"{key} stops for a Confirm card, for staff who record", (TOOLS[key].change_state, UserRole.CLIENT in TOOLS[key].roles_required, UserRole.COMPLIANCE in TOOLS[key].roles_required),
                      (ToolChangeState.PAUSE_FOR_CONFIRMATION, False, False))
            check("read_savings_checks changes nothing and no client holds it", (TOOLS["read_savings_checks"].change_state, UserRole.CLIENT in TOOLS["read_savings_checks"].roles_required), (ToolChangeState.NO, False))
            adv = ToolExecutors(s, users[R.ADVISER].id, R.ADVISER, firm.id)
            comp = ToolExecutors(s, users[R.COMPLIANCE].id, R.COMPLIANCE, firm.id)
            n0 = (await s.execute(select(func.count()).select_from(SavingsContribution))).scalar_one()
            t = {"household_id": str(iyer.id), "person_id": str(lakshmi.id), "kind": "ppf", "paid_on": this_year.isoformat(), "amount": 145_000, "document": "PPF passbook, filed"}
            card = await adv.preview_change("record_savings_contribution", t)
            labels = {r["label"]: r["value"] for r in card["rows"]}
            check("the deposit card names the scheme, the year and the total against the limit", (labels["Scheme"], labels["Financial year"], labels["Then recorded"].startswith("155,000") or "1,55,000" in labels["Then recorded"]),
                  ("Public Provident Fund", year["label"], True))
            check("it says it is over, and that the limit is unreviewed", ("Over by" in labels["Against the limit"], "has not reviewed" in labels["Against the limit"]), (True, True))
            check("a card writes nothing by being shown", (await s.execute(select(func.count()).select_from(SavingsContribution))).scalar_one(), n0)
            await refused("compliance's card is refused: not its to record", comp.preview_change("record_savings_contribution", t), "records")
            done = await adv.execute("record_savings_contribution", t)
            check("confirmed, it is recorded once and the message names the figures", ((await s.execute(select(func.count()).select_from(SavingsContribution))).scalar_one(), "over by" in done["message"]), (n0 + 1, True))
            card = await adv.preview_change("record_ssy_consideration", {"household_id": str(iyer.id), "person_id": str(nodob.id), "outcome": "not_opened", "document": "Note, filed", "reason": "No date of birth yet"})
            labels = {r["label"]: r["value"] for r in card["rows"]}
            check("the Sukanya card names the check and what it stood on", (labels["Date of birth"], labels["Age condition"], labels["Girl child"]), ("Not on file", "Not assessed", "Not on file"))
            await refused("an ineligible card for an undated child is refused", adv.preview_change("record_ssy_consideration", {
                "household_id": str(iyer.id), "person_id": str(nodob.id), "outcome": "ineligible", "document": "Note, filed", "reason": "None"}), "does not say ineligible")
            read = await comp.execute("read_savings_checks", {"household_id": str(iyer.id)})
            check("compliance reads it, and the message says the limits are unreviewed", ("unreviewed" not in read["message"] and "not reviewed" in read["message"], len(read["ssy"]) >= 3), (True, True))
            book = await comp.execute("read_savings_checks", {})
            check("the book's reading has no per-child list", book["ssy"], [])
            await refused("another firm's household is not found", comp.execute("read_savings_checks", {"household_id": "00000000-0000-0000-0000-000000000001"}), "not found")
            check("the pane's licences reading carries the checks", (await india_savings.overview(s, firm))["checks"]["applies"], True)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
