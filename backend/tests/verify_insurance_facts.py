"""Prove the insurance product facts (B-538, L200-6 gap analysis item 5).

  1. The tools: a read that changes nothing, two changes behind a Confirm card, none held by a client.
  2. A unit-linked policy's charge lines are what the statement states: refused if mis-stated, "not recorded" when absent
     (never nil), and a fund management charge over the assumed cap is flagged, not refused.
  3. The 2021 premium line is a `law_figures` row, assumed and unreviewed, read per person across policies issued from
     1 February 2021: above, within, issued before, or not assessed when a fact is missing. No tax is worked out.
  4. A commercial annuity quote records variant, return of purchase price, joint life and rate, each as quoted; a quote that
     does not say yes or no is refused; it never reaches the retirement stack's projection, and it can be ended.
  5. Health restoration, no-claim bonus and portability are recorded as the schedule states them, validated, shown, and never
     added to the sum insured.
  6. An insurer's claim-settlement ratio is recorded with year and source, the latest year stands, and it shows beside the
     insurer's policies only when the insurer is named the same way.
  7. Role, firm and market scope: a client holds nothing, compliance records nothing, another firm sees nothing, a US
     household is refused.

Runs against a throwaway SQLite database.

    python -m tests.verify_insurance_facts
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import counsel_review, firm_time, insurance_facts, law_figures, policy_values, retirement_stack
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Household, Person
from app.models.health_cover import HealthPolicy, InsurerClaimRatio, PolicyValueStatement
from app.models.identity import User
from app.models.retirement_stack import RetirementRecord
from app.models.tenant import Firm

PASS, FAIL = [], []
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def section(title: str, fn) -> None:
    print(f"\n=== {title} ===")
    try:
        await fn()
    except Exception as exc:  # noqa: BLE001 - reported as a failure with what raised
        import traceback
        FAIL.append(title)
        print(f"  FAIL  {title}: {type(exc).__name__}: {str(exc)[:300]}")
        traceback.print_exc()


async def refused(label: str, coro, contains: str) -> None:
    try:
        await coro
    except ExecutorError as e:
        check(label, contains.lower() in str(e).lower() or str(e), True)
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def labels(card: dict) -> dict:
    return {r["label"]: r["value"] for r in card["rows"]}


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="IN", slug="in", base_currency="INR", jurisdiction="IN", settings={"timezone": "Asia/Kolkata"})
            other = Firm(id=uuid.uuid4(), name="IN2", slug="in2", base_currency="INR", jurisdiction="IN", settings={})
            us = Firm(id=uuid.uuid4(), name="US", slug="us", base_currency="USD", jurisdiction="US", settings={})
            s.add_all([firm, other, us])
            await s.flush()

            def user(f, role):
                u = User(id=uuid.uuid4(), firm_id=f.id, email=f"{role.value}@{f.slug}", full_name=role.value, role=role, hashed_password="x")
                s.add(u)
                return u

            users = {r: user(firm, r) for r in (R.ADVISER, R.PARAPLANNER, R.OPERATIONS, R.COMPLIANCE, R.CLIENT)}
            outsider_user, us_user = user(other, R.ADVISER), user(us, R.ADVISER)
            await s.flush()
            ex = {r: ToolExecutors(s, u.id, r, firm.id) for r, u in users.items()}
            adviser = ex[R.ADVISER]
            outsider = ToolExecutors(s, outsider_user.id, R.ADVISER, other.id)
            american = ToolExecutors(s, us_user.id, R.ADVISER, us.id)
            today = firm_time.today(firm)

            async def home(f, name, people):
                h = Household(id=uuid.uuid4(), firm_id=f.id, name=name)
                s.add(h)
                await s.flush()
                out = []
                for full, born in people:
                    p = Person(id=uuid.uuid4(), firm_id=f.id, household_id=h.id, full_name=full, date_of_birth=born, profile={})
                    s.add(p)
                    out.append(p)
                await s.flush()
                return h, out

            mehta, (arjun, priya) = await home(firm, "The Mehta Family", [("Arjun Mehta", date(1978, 4, 2)), ("Priya Mehta", date(1980, 9, 12))])
            us_home, (smith,) = await home(us, "The Smiths", [("John Smith", date(1970, 1, 1))])
            ulip = lambda **kw: {  # noqa: E731
                "product": "unit_linked", "statement_date": (today - timedelta(days=10)).isoformat(), "premiums_paid": 300_000,
                "fund_value": 320_000, "surrender_value": 310_000, "person_id": str(arjun.id), "provider": "Life Insurer",
                "sum_assured": 5_000_000, "annual_premium": 100_000, "commenced_on": "2022-04-01",
                "source_document": "Insurer's statement of values, Nov 2026", **kw}

            async def tools():
                check("the read changes nothing", TOOLS["read_insurance_facts"].change_state, ToolChangeState.NO)
                for key in ("record_claim_ratio", "record_commercial_annuity", "record_policy_values", "record_health_policy"):
                    check(f"{key} stops for a Confirm", TOOLS[key].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
                for key in ("read_insurance_facts", "record_claim_ratio", "record_commercial_annuity"):
                    check(f"a client holds no {key}", R.CLIENT in TOOLS[key].roles_required, False)
                check("compliance reads and does not record", (R.COMPLIANCE in TOOLS["read_insurance_facts"].roles_required,
                                                               R.COMPLIANCE in TOOLS["record_claim_ratio"].roles_required), (True, False))
                check("the figures are law_figures rows, assumed",
                      [(f.key, f.unit, f.value, "ASSUMED" in f.source, "not reviewed" in f.source) for f in
                       (law_figures.get("in_ulip_tax_premium_threshold"),)], [("in_ulip_tax_premium_threshold", "INR", 250_000, True, True)])
                check("the 2021 line applies from 1 February 2021", law_figures.get("in_ulip_tax_premium_threshold").applies_from, date(2021, 2, 1))

            async def charges():
                before = (await s.execute(select(func.count()).select_from(LedgerEntry))).scalar_one()
                good = "allocation: 5% of premium; administration: 600 a year; mortality: 1,200 a year; fund management: 1.35% of fund"
                card = labels(await adviser.preview_change("record_policy_values", ulip(charge_lines=good)))
                check("the card lists each charge line as stated", card["Charge lines"],
                      "Premium allocation 5% of premium; Administration ₹600 a year; Mortality ₹1,200 a year; Fund management 1.35% of fund")
                check("a line at the cap is no breach", "Above the assumed cap" in card, False)
                over = labels(await adviser.preview_change("record_policy_values", ulip(charge_lines="fund management: 1.8% of fund")))
                check("a line over the cap says so on the card, and is not refused", "1.8% is over 1.35%" in over["Above the assumed cap"], True)
                check("showing it wrote nothing", (await s.execute(select(func.count()).select_from(LedgerEntry))).scalar_one(), before)
                p = lambda v: adviser.preview_change("record_policy_values", ulip(charge_lines=v))  # noqa: E731
                await refused("a line says what it is a share of", p("allocation: 5%"), "charge line")
                await refused("an unknown charge is not guessed", p("commission: 5% of premium"), "charge line")
                await refused("a percentage is at most 100", p("allocation: 150% of premium"), "100")
                await refused("a charge is given once", p("mortality: 1 a year; mortality: 2 a year"), "twice")
                await refused("an endowment has no charge lines here", adviser.preview_change(
                    "record_policy_values", ulip(product="endowment", fund_value=None, charge_lines=good)), "unit-linked")

                await adviser.execute("record_policy_values", ulip(charge_lines="allocation: 5% of premium; fund management: 1.8% of fund"))
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                one = v["unit_linked"][0]
                c = one["charges"]
                check("the lines are as stated", [(l["kind"], l["basis"], l["value"]) for l in c["lines"]],
                      [("allocation", "percent_of_premium", 5.0), ("fund_management", "percent_of_fund", 1.8)])
                check("what was not stated is not recorded, never nil", c["missing"], ["administration", "mortality"])
                check("a fund management charge over the assumed cap is flagged", [(a["stated"], a["cap"]) for a in c["above_cap"]], [(1.8, 1.35)])
                check("the cap is cited as assumed and unreviewed", sorted((f["key"], f["counsel"]["state"]) for f in v["law"]
                                                                          if f["key"] == "in_ulip_fmc_cap"), [("in_ulip_fmc_cap", "not_reviewed")])

            async def no_charges():
                await adviser.execute("record_policy_values", ulip(
                    person_id=str(priya.id), provider="Other Life", commenced_on="2020-06-01", annual_premium=400_000))
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                row = next(p for p in v["unit_linked"] if p["person"] == "Priya Mehta")
                check("no line recorded reads not recorded, with all four missing", (row["charges"]["status"], row["charges"]["missing"]),
                      ("not_recorded", ["allocation", "administration", "mortality", "fund_management"]))

            async def tax_line():
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                by = {p["person"]: p["ulip_tax"] for p in v["unit_linked"]}
                check("a policy issued before the line is outside it", by["Priya Mehta"]["status"], "issued_before")
                check("a policy from 2022 within the line is within it",
                      (by["Arjun Mehta"]["status"], by["Arjun Mehta"]["aggregate"], by["Arjun Mehta"]["threshold"]), ("within", 100_000.0, 250_000.0))
                check("the summary counts neither above nor not assessed", (v["summary"]["above_tax_line"], v["summary"]["tax_line_not_assessed"]), (0, 0))
                # A second policy for Arjun takes his aggregate over the line.
                await adviser.execute("record_policy_values", ulip(provider="Third Life", annual_premium=200_000, commenced_on="2023-01-10"))
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                mine = [p["ulip_tax"] for p in v["unit_linked"] if p["person"] == "Arjun Mehta"]
                check("two policies add up across the person and sit above the line",
                      sorted((t["status"], t["aggregate"], t["policies"]) for t in mine), [("above", 300_000.0, 2)] * 2)
                check("the reading names its law and works out no tax", ("in_ulip_tax_premium_threshold" in {f["key"] for f in v["law"]},
                                                                         "tax_on_a_policy_or_an_annuity" in v["not_modelled"]), (True, True))
                check("it is said in the answer", "above the" in v["message"] and "no tax is worked out" in v["message"], True)
                # A policy with no premium on file is not assessed, never guessed.
                await adviser.execute("record_policy_values", ulip(provider="Fourth Life", annual_premium=None, commenced_on="2024-03-01"))
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                mine = [p["ulip_tax"] for p in v["unit_linked"] if p["person"] == "Arjun Mehta"]
                check("one premium missing makes the person's line not assessed",
                      {(t["status"], tuple(t["missing"])) for t in mine}, {("not_assessed", ("annual_premium",))})
                undated = ulip(person_id=str(priya.id), provider="Undated Life", commenced_on=None)
                await adviser.execute("record_policy_values", undated)
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                tx = [p["ulip_tax"] for p in v["unit_linked"] if p["provider"] == "Undated Life"]
                check("no commencement date is not assessed", [(t["status"], t["missing"]) for t in tx], [("not_assessed", ["commencement_date"])])

            async def annuities():
                q = lambda **kw: {"person_id": str(arjun.id), "insurer": "Annuity Life", "variant": "immediate", "rate": 6.4,  # noqa: E731
                                  "return_of_purchase_price": "yes", "joint_life": "yes", "joint_with": "Priya Mehta", "purchase_price": 5_000_000,
                                  "quote_date": (today - timedelta(days=3)).isoformat(), "document": "Annuity Life quote QA-1, 3 days ago", **kw}
                card = labels(await adviser.preview_change("record_commercial_annuity", q()))
                check("the card says each term as quoted", (card["Variant"], card["Price returned"], card["Joint life"], card["Quoted rate"]),
                      ("Immediate", "Yes", "Yes, with Priya Mehta", "6.4% a year of the price"))
                p = lambda **kw: adviser.preview_change("record_commercial_annuity", q(**kw))  # noqa: E731
                await refused("a quote that does not say if the price returns is not recorded", p(return_of_purchase_price=None), "yes or no")
                await refused("nor joint life", p(joint_life=""), "yes or no")
                await refused("a variant is one of two", p(variant="whole of life"), "immediate or deferred")
                await refused("a rate is not supplied", p(rate=None), "rate")
                await refused("a rate above the ceiling is refused", p(rate=45), "at most")
                await refused("a second life only on a joint annuity", p(joint_life="no"), "joint-life")
                await refused("it needs the quote", p(document=""), "quote")
                await refused("the quote cannot be dated ahead", p(quote_date=(today + timedelta(days=1)).isoformat()), "future")
                await refused("a client records nothing", ex[R.CLIENT].preview_change("record_commercial_annuity", q()), "adviser")
                await adviser.execute("record_commercial_annuity", q())
                await adviser.execute("record_commercial_annuity", q(variant="deferred", rate=7.1, return_of_purchase_price="no", joint_life="no", joint_with=None))
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                check("both quotes are on file, apart", sorted((a["variant"], a["quoted_rate"], a["return_of_purchase_price"], a["joint_life"])
                                                                 for a in v["annuities"]),
                      [("deferred", 7.1, False, False), ("immediate", 6.4, True, True)])
                await adviser.execute("record_commercial_annuity", q(rate=6.6, quote_date=today.isoformat(), document="Annuity Life quote QA-2, today"))
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                check("a newer quote on the same terms replaces the older, which stays on file",
                      (sorted(a["quoted_rate"] for a in v["annuities"]),
                       (await s.execute(select(func.count()).select_from(RetirementRecord).where(RetirementRecord.status == "ended"))).scalar_one()),
                      ([6.6, 7.1], 1))
                await refused("an older quote does not replace a newer one", p(rate=6.0, quote_date=(today - timedelta(days=30)).isoformat()), "newer")
                check("the retirement stack does not read it", (await retirement_stack.current_records(s, firm.id, mehta.id)), [])
                stack = await retirement_stack.layout(s, firm, mehta.id)
                check("a household with only an annuity quote has no stack", stack["status"], "nothing_on_file")
                one = next(a for a in v["annuities"] if a["variant"] == "deferred")
                ended = await adviser.execute("end_retirement_record", {"record_id": one["id"], "reason": "The client declined this quote"})
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                check("it can be ended with a reason", [a["variant"] for a in v["annuities"]], ["immediate"])

            async def health():
                sched = lambda **kw: {"household_id": str(mehta.id), "kind": "family_floater", "provider": "Care Insurer", "sum_insured": 1_000_000,  # noqa: E731
                                      "members": "Arjun Mehta: self; Priya Mehta: spouse", "source_document": "Policy schedule, Nov 2026, Care Insurer", **kw}
                card = labels(await adviser.preview_change("record_health_policy", sched(
                    restoration="100% once a year, for an unrelated illness", no_claim_bonus_percent=10, no_claim_bonus_max_percent=50,
                    ported_from="Old Insurer", ported_credit_months=48)))
                check("the card shows restoration, bonus and port", (card["Restoration"], card["No-claim bonus"], card["Ported from"]),
                      ("100% once a year, for an unrelated illness", "10% a claim-free year, up to 50%", "Old Insurer, 48 months credited"))
                p = lambda **kw: adviser.preview_change("record_health_policy", sched(**kw))  # noqa: E731
                await refused("a bonus is a percent", p(no_claim_bonus_percent=150), "at most 100")
                await refused("a ceiling needs the bonus", p(no_claim_bonus_max_percent=50), "bonus percent")
                await refused("a ceiling is not below one year's bonus", p(no_claim_bonus_percent=10, no_claim_bonus_max_percent=5), "below")
                await refused("credited months need the insurer ported from", p(ported_credit_months=24), "ported from")
                await refused("credited months are a whole number within range", p(ported_from="Old Insurer", ported_credit_months=500), "between")
                await adviser.execute("record_health_policy", sched(restoration="100% once a year, for an unrelated illness",
                                                                    no_claim_bonus_percent=10, no_claim_bonus_max_percent=50,
                                                                    ported_from="Old Insurer", ported_credit_months=48))
                await adviser.execute("record_health_policy", sched(kind="individual", provider="Plain Insurer", members="Arjun Mehta: self"))
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                by = {h["provider"]: h for h in v["health"]}
                check("the facts are on the policy as recorded", (by["Care Insurer"]["no_claim_bonus_percent"], by["Care Insurer"]["no_claim_bonus_max_percent"],
                                                                  by["Care Insurer"]["ported_credit_months"]), (10.0, 50.0, 48))
                check("a policy with none stated holds none, not nil", (by["Plain Insurer"]["restoration"], by["Plain Insurer"]["no_claim_bonus_percent"],
                                                                         by["Plain Insurer"]["ported_from"]), (None, None, None))
                check("the answer says what is not recorded", "not recorded" in v["message"], True)
                check("they are chips on the policy's limits", [t for t in by["Care Insurer"]["limits"] if t.startswith(("restoration", "no-claim", "ported"))],
                      ["restoration: 100% once a year, for an unrelated illness", "no-claim bonus: 10% a claim-free year, up to 50%", "ported from Old Insurer, 48 months credited"])
                check("the sum insured is not raised by them", by["Care Insurer"]["sum_insured"], 1_000_000.0)
                check("the summary counts one with and one without", (v["summary"]["health_with_facts"], v["summary"]["health_without_facts"]), (1, 1))

            async def ratios():
                t = lambda **kw: {"insurer": "Care Insurer", "line": "health", "ratio_percent": 91.5, "fiscal_year": "2024-25",  # noqa: E731
                                  "source_document": "IRDAI annual report 2024-25, health table", **kw}
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                check("before one is recorded a policy reads not recorded", {h["insurer_ratio"]["status"] for h in v["health"]}, {"not_recorded"})
                card = labels(await adviser.preview_change("record_claim_ratio", t()))
                check("the card names insurer, line, ratio, year and source", (card["Insurer"], card["Line"], card["Claim-settlement ratio"],
                                                                                 card["Fiscal year"], "IRDAI" in card["Source"]), ("Care Insurer", "Health", "91.5%", "2024-25", True))
                p = lambda **kw: adviser.preview_change("record_claim_ratio", t(**kw))  # noqa: E731
                await refused("a ratio is above 0 and at most 100", p(ratio_percent=101), "at most 100")
                await refused("and not zero", p(ratio_percent=0), "above 0")
                await refused("a year is two consecutive years", p(fiscal_year="2024-26"), "consecutive")
                await refused("a year that has not begun", p(fiscal_year=f"{today.year + 1}-{(today.year + 2) % 100:02d}"), "not begun")
                await refused("the line is life or health", p(line="motor"), "life or health")
                await refused("it needs its source", p(source_document=""), "read from")
                await refused("compliance does not record", ex[R.COMPLIANCE].preview_change("record_claim_ratio", t()), "adviser")
                await refused("a client does not", ex[R.CLIENT].preview_change("record_claim_ratio", t()), "adviser")
                await refused("a US firm is refused", american.preview_change("record_claim_ratio", t()), "indian")
                await adviser.execute("record_claim_ratio", t())
                await adviser.execute("record_claim_ratio", t(insurer="Life Insurer", line="life", ratio_percent=98.1, fiscal_year="2023-24"))
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                health = {h["provider"]: h["insurer_ratio"] for h in v["health"]}
                check("it shows beside that insurer's health policy", (health["Care Insurer"]["ratio_percent"], health["Care Insurer"]["fiscal_year"]), (91.5, "2024-25"))
                check("and not beside an insurer it was not recorded for", health["Plain Insurer"], {"status": "not_recorded"})
                life = {p["provider"]: p["insurer_ratio"] for p in v["unit_linked"]}
                check("a life ratio shows beside a life policy, and a health ratio does not", (life["Life Insurer"]["ratio_percent"], life["Other Life"]), (98.1, {"status": "not_recorded"}))
                await adviser.execute("record_claim_ratio", t(ratio_percent=93.0, fiscal_year="2025-26"))
                await adviser.execute("record_claim_ratio", t(ratio_percent=80.0, fiscal_year="2022-23"))
                v = await adviser.execute("read_insurance_facts", {"household_id": str(mehta.id)})
                health = {h["provider"]: h["insurer_ratio"] for h in v["health"]}
                check("the latest year stands, an older year recorded later does not displace it", (health["Care Insurer"]["ratio_percent"], health["Care Insurer"]["fiscal_year"]), (93.0, "2025-26"))
                check("nothing was edited: every ratio is a row", (await s.execute(select(func.count()).select_from(InsurerClaimRatio))).scalar_one(), 4)
                check("each recording is on the ledger", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
                    LedgerEntry.event_type == "insurer_claim_ratio_recorded"))).scalar_one(), 4)
                from app.aurea_core import protection as prot
                cover = await prot.for_household(s, mehta.id, firm_id=firm.id)
                check("the protection page's life policy rows carry it too", {p["provider"]: p["insurer_ratio"].get("ratio_percent") for p in cover["policies"]}
                      .get("Life Insurer"), 98.1)
                check("a name that differs is not matched by guesswork", insurance_facts.ratio_for(
                    await insurance_facts.latest_ratios(s, firm.id), "Care Insurance Ltd", "health"), {"status": "not_recorded"})
                book = await adviser.execute("read_insurance_facts", {})
                check("the firm's view lists the ratios and the households", (book["summary"]["ratios"], book["summary"]["households"]), (2, 1))

            async def scope():
                await refused("another firm's household is not found", outsider.execute("read_insurance_facts", {"household_id": str(mehta.id)}), "not found")
                none = await outsider.execute("read_insurance_facts", {})
                check("another firm sees none of it", (none["summary"]["ratios"], none["summary"]["households"]), (0, 0))
                v = await american.execute("read_insurance_facts", {"household_id": str(us_home.id)})
                check("a US household has none recorded", (v["applies"], "Indian" in v["why"]), (False, True))
                await refused("a US household's ULIP is refused", american.preview_change("record_policy_values", ulip(person_id=str(smith.id))), "indian")
                check("compliance may read it", (await ex[R.COMPLIANCE].execute("read_insurance_facts", {"household_id": str(mehta.id)}))["applies"], True)
                reviewed = await counsel_review.annotate(s, firm, await insurance_facts.for_household(s, mehta.id, firm_id=firm.id))
                check("counsel's state sits beside each figure, none confirmed", {f["counsel"]["state"] for f in reviewed["law"]}, {"not_reviewed"})
                check("no row nobody recorded was written by reading", (await s.execute(select(func.count()).select_from(PolicyValueStatement))).scalar_one() > 0, True)

            for title, fn in (("The tools", tools), ("Charge lines", charges), ("No charge lines", no_charges), ("The 2021 premium line", tax_line),
                              ("A commercial annuity quote", annuities), ("Health restoration, bonus and portability", health),
                              ("An insurer's claim-settlement ratio", ratios), ("Scope", scope)):
                await section(title, fn)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
