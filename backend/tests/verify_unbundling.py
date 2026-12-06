"""Prove the unbundling comparison (B-539, L200-6 gap analysis item 6, Figure 2).

  1. The tools: a read that changes nothing, a record behind a Confirm card, neither held by a client; compliance reads only.
  2. A unit-linked policy's charge lines come out in rupees only where the statement gives what each percentage is of; an
     endowment states none, and none is invented for it.
  3. The term-plus-fund path is worked on stated figures only: at a stated return of 0 it is the surrender value plus the
     premiums redirected, exactly; the level return reproduces the benefit; the policy's own implied return is the one
     `policy_values` gives. A missing fact, or a missing stated figure, reads "not assessed" and names what is needed.
  4. What the adviser stated is validated and labelled "stated by the adviser, not a forecast"; nothing is defaulted.
  5. Keeping one is a Confirm card that writes nothing, then an added-never-edited row with its inputs and a ledger entry.
  6. Surrendered proceeds and a SIP: how many instalments the surrender value covers and the goal the SIP saves towards, from the
     household's own running SIPs only; nothing on the SIP changes, and `link_sip_goal` still records its goal.
  7. Scope: another firm sees nothing, a US household is refused, reading writes nothing.

Runs against a throwaway SQLite database.

    python -m tests.verify_unbundling
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import firm_time, policy_values, unbundling
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.enums import MarketType, UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, Goal, Household, Mandate, Person
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.sip import Sip
from app.models.tenant import Firm
from app.models.unbundling import UnbundlingComparison

PASS, FAIL = [], []
R = UserRole


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def near(label: str, got, want, tol: float) -> None:
    ok = got is not None and abs(got - want) <= tol
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r} +- {tol}")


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
            rao, (kiran,) = await home(firm, "The Rao Family", [("Kiran Rao", date(1975, 1, 1))])
            us_home, (smith,) = await home(us, "The Smiths", [("John Smith", date(1970, 1, 1))])
            maturity_on = (today + timedelta(days=3650)).isoformat()
            statement = lambda **kw: {  # noqa: E731
                "product": "unit_linked", "statement_date": (today - timedelta(days=10)).isoformat(), "premiums_paid": 300_000,
                "fund_value": 320_000, "surrender_value": 310_000, "person_id": str(arjun.id), "provider": "Life Insurer",
                "sum_assured": 5_000_000, "annual_premium": 100_000, "commenced_on": "2022-04-01", "premium_years_left": 8,
                "maturity_on": maturity_on, "maturity_value": 2_500_000, "maturity_basis": "illustrated",
                "charge_lines": "allocation: 5% of premium; administration: 600 a year; mortality: 1,200 a year; fund management: 1.35% of fund",
                "source_document": "Insurer's statement of values, Nov 2026", **kw}
            ulip = await adviser.execute("record_policy_values", statement())
            endow = await adviser.execute("record_policy_values", statement(
                product="endowment", provider="Endow Life", person_id=str(priya.id), fund_value=None, charge_lines=None, maturity_basis="guaranteed",
                maturity_value=1_800_000, annual_premium=90_000, surrender_value=250_000))
            bare = await adviser.execute("record_policy_values", statement(
                provider="Bare Life", charge_lines=None, maturity_value=None, maturity_basis=None, maturity_on=None, premium_years_left=None))
            ULIP, ENDOW, BARE = ulip["policy_id"], endow["policy_id"], bare["policy_id"]
            ask = lambda policy=ULIP, **kw: {"household_id": str(mehta.id), "policy_id": policy, "term_premium": 20_000,  # noqa: E731
                                              "term_cover": 5_000_000, "fund_return_percent": 0, "document": "Term quote, 2 Dec", **kw}

            async def tools():
                check("the read changes nothing", TOOLS["read_unbundling_comparison"].change_state, ToolChangeState.NO)
                check("recording stops for a Confirm", TOOLS["record_unbundling_comparison"].change_state, ToolChangeState.PAUSE_FOR_CONFIRMATION)
                for key in ("read_unbundling_comparison", "record_unbundling_comparison"):
                    check(f"a client holds no {key}", R.CLIENT in TOOLS[key].roles_required, False)
                check("compliance reads and does not record", (R.COMPLIANCE in TOOLS["read_unbundling_comparison"].roles_required,
                                                               R.COMPLIANCE in TOOLS["record_unbundling_comparison"].roles_required), (True, False))
                check("the return is described as the adviser's, not a forecast", "not a forecast" in TOOLS["read_unbundling_comparison"].description, True)

            async def charges():
                v = await adviser.execute("read_unbundling_comparison", ask())
                c = v["policy"]["charges"]
                check("each stated line is worked on what the statement gives", [(l["kind"], l["yearly"]) for l in c["lines"]],
                      [("allocation", 5000.0), ("administration", 600.0), ("mortality", 1200.0), ("fund_management", 4320.0)])
                check("the yearly total and its share of the premium", (c["yearly"], c["share_of_premium"], c["complete"]), (11120.0, 11.12, True))
                e = (await adviser.execute("read_unbundling_comparison", ask(ENDOW)))["policy"]
                check("an endowment has no charge lines and none is invented", e["charges"], None)
                check("it says so", "states no charge lines" in (await adviser.execute("read_unbundling_comparison", ask(ENDOW)))["message"], True)
                part = unbundling.charges_in_rupees({"product": "unit_linked", "annual_premium": 100_000, "fund_value": None,
                                                     "charge_lines": [{"kind": "fund_management", "basis": "percent_of_fund", "value": 1.35},
                                                                      {"kind": "allocation", "basis": "percent_of_premium", "value": 4}]})
                check("a percentage of a fund with no fund value is not worked, never guessed",
                      ([(l["kind"], l["yearly"]) for l in part["lines"]], part["yearly"], part["complete"], part["needs"]),
                      ([("fund_management", None), ("allocation", 4000.0)], 4000.0, False, ["fund_value"]))
                none = unbundling.charges_in_rupees({"product": "unit_linked", "annual_premium": 1, "fund_value": 1, "charge_lines": None})
                check("no line recorded is not recorded, never nil", (none["status"], none["yearly"], len(none["missing"])), ("not_recorded", None, 4))

            async def arithmetic():
                a = (await adviser.execute("read_unbundling_comparison", ask()))["alternative"]
                check("assessed", a["state"], "assessed")
                check("at a stated 0% the fund path is the surrender value plus the premiums redirected, exactly",
                      a["fund_value_at_maturity"], 310_000 + 80_000 * 8)
                check("the gap in rupees against the illustrated benefit", (a["gap"], a["gap_reading"]), (950_000 - 2_500_000, "fund path ends lower"))
                check("what goes in", (a["yearly"], a["put_in"]["premiums_to_the_fund"], a["put_in"]["term_premiums"]),
                      ({"policy_premium": 100_000, "term_premium": 20_000, "to_the_fund": 80_000.0}, 640_000.0, 160_000.0))
                check("the benefit's basis is carried", a["policy_benefit"]["basis"], "illustrated")
                check("the stated figures are labelled", a["stated"]["label"], "stated by the adviser, not a forecast")
                check("cover is laid beside the policy's, level here", (a["cover"]["reading"], a["cover"]["term_minus_policy"]), ("level", 0.0))
                low = (await adviser.execute("read_unbundling_comparison", ask(term_cover=2_000_000)))["alternative"]["cover"]
                check("a lower term cover says so", (low["reading"], low["term_minus_policy"]), ("term cover lower", -3_000_000.0))
                one = (await adviser.execute("read_unbundling_comparison", ask()))["policy"]["continuing_return"]["rate"]
                check("the policy's implied return is the one policy_values gives", a["policy_return"], one)
                near("the level return reproduces the benefit", unbundling.future_value(
                    opening=310_000, invest=80_000, years_left=8, years=a["years"] if False else (date.fromisoformat(maturity_on) - (today - timedelta(days=10))).days / 365.25,
                    rate=a["level_return"]), 2_500_000, 500)
                hi = (await adviser.execute("read_unbundling_comparison", ask(fund_return_percent=12)))["alternative"]
                check("a higher stated return ends higher and may pass the policy", (hi["fund_value_at_maturity"] > 950_000, hi["stated"]["fund_return_percent"]), (True, 12.0))
                neg = (await adviser.execute("read_unbundling_comparison", ask(fund_return_percent=-2)))["alternative"]
                check("a stated negative return is allowed and worked", neg["fund_value_at_maturity"] < 950_000, True)
                e = (await adviser.execute("read_unbundling_comparison", ask(ENDOW, term_premium=10_000)))["alternative"]
                check("an endowment is worked from its own statement", (e["state"], e["fund_value_at_maturity"]), ("assessed", 250_000 + 80_000 * 8))

            async def not_assessed():
                v = await adviser.execute("read_unbundling_comparison", {"household_id": str(mehta.id), "policy_id": ULIP})
                check("with nothing stated, the alternative is not assessed and names what is needed",
                      (v["alternative"]["state"], v["alternative"]["missing"]), ("not_assessed", ["term_premium", "term_cover", "fund_return_percent"]))
                check("the policy's own side is still laid out", v["policy"]["charges"]["yearly"], 11120.0)
                part = await adviser.execute("read_unbundling_comparison", ask(fund_return_percent=None))
                check("a missing fund return is not defaulted", (part["alternative"]["state"], part["alternative"]["missing"]), ("not_assessed", ["fund_return_percent"]))
                no = (await adviser.execute("read_unbundling_comparison", ask(BARE)))["alternative"]
                check("a statement with no maturity benefit is not assessed",
                      (no["state"], sorted(no["missing"])), ("not_assessed", ["maturity_on", "maturity_value", "premium_years_left"]))
                paid = unbundling.alternative({"product": "endowment", "surrender_value": 1, "annual_premium": None, "premium_years_left": 0,
                                               "maturity_value": 5, "maturity_on": maturity_on, "statement_date": today.isoformat(),
                                               "maturity_basis": "guaranteed"}, term_premium=1, term_cover=1, fund_return=5, sum_assured=None)
                check("premiums all paid leaves nothing to redirect", (paid["state"], paid["missing"]), ("not_assessed", ["premium_years_left_above_zero"]))
                lst = await adviser.execute("read_unbundling_comparison", {"household_id": str(mehta.id)})
                check("without a policy, the candidates are listed", sorted(c["provider"] for c in lst["candidates"]), ["Bare Life", "Endow Life", "Life Insurer"])

            async def stated():
                r = lambda **kw: adviser.execute("read_unbundling_comparison", ask(**kw))  # noqa: E731
                await refused("a term premium above the policy's leaves nothing to put in the fund", r(term_premium=120_000), "nothing is left")
                await refused("a fund return is bounded", r(fund_return_percent=31), "from -50 to 30")
                await refused("a term premium of zero is not a quote", r(term_premium=0), "above 0")
                await refused("a term premium must be a number", r(term_premium="cheap"), "number")
                await refused("another household's policy is not found", adviser.execute("read_unbundling_comparison", ask(household_id=str(rao.id))), "statement")
                await refused("a household must be named", adviser.execute("read_unbundling_comparison", {"policy_id": ULIP}), "household")
                await refused("a client may not read", ex[R.CLIENT].execute("read_unbundling_comparison", ask()), "")

            async def recording():
                before = (await s.execute(select(func.count()).select_from(LedgerEntry))).scalar_one()
                card = labels(await adviser.preview_change("record_unbundling_comparison", ask(fund_return_percent=6)))
                check("the card names both stated figures as the adviser's", ("not a forecast" in card["Term premium"], "not a forecast" in card["Fund return"]), (True, True))
                check("the card gives rupees for both paths", ("₹" in card["Policy at maturity"], "₹" in card["Term plus fund at maturity"]), (True, True))
                check("the card says what it does not do", "surrenders nothing" in card["Effect"], True)
                check("showing it wrote nothing", ((await s.execute(select(func.count()).select_from(UnbundlingComparison))).scalar_one(),
                                                   (await s.execute(select(func.count()).select_from(LedgerEntry))).scalar_one()), (0, before))
                p = lambda **kw: adviser.preview_change("record_unbundling_comparison", ask(**kw))  # noqa: E731
                await refused("a missing term premium is refused, never defaulted", p(term_premium=None), "state")
                await refused("a missing fund return is refused", p(fund_return_percent=""), "state")
                await refused("the source is needed", p(document="x"), "come from")
                await refused("a comparison that cannot be worked is not kept", p(policy=BARE), "not assessed")
                await refused("compliance does not record", ex[R.COMPLIANCE].preview_change("record_unbundling_comparison", ask()), "adviser")
                await refused("a client does not", ex[R.CLIENT].preview_change("record_unbundling_comparison", ask()), "adviser")
                await refused("a US household is refused", american.preview_change("record_unbundling_comparison", ask(household_id=str(us_home.id))), "")
                first = await adviser.execute("record_unbundling_comparison", ask(fund_return_percent=6))
                check("kept as version 1", first["kept"]["version"], 1)
                second = await ex[R.PARAPLANNER].execute("record_unbundling_comparison", ask(fund_return_percent=8))
                check("a second is version 2 and the first stays", (second["kept"]["version"],
                      sorted(k["fund_return_percent"] for k in second["recorded"])), (2, [6.0, 8.0]))
                row = (await s.execute(select(UnbundlingComparison).where(UnbundlingComparison.version == 1))).scalar_one()
                check("it keeps its inputs and the statement it read", (float(row.term_premium), float(row.term_cover), float(row.fund_return_percent),
                      str(row.statement_id) == first["kept"]["comparison"]["policy"]["statement_id"], row.document), (20_000.0, 5_000_000.0, 6.0, True, "Term quote, 2 Dec"))
                check("two rows, nothing edited", (await s.execute(select(func.count()).select_from(UnbundlingComparison))).scalar_one(), 2)
                check("each is on the ledger", (await s.execute(select(func.count()).select_from(LedgerEntry).where(
                    LedgerEntry.event_type == "unbundling_comparison_recorded"))).scalar_one(), 2)
                firmwide = await unbundling.kept_for_firm(s, firm.id)
                check("the firm's list holds both", len(firmwide["recorded"]), 2)
                other_policy = await adviser.execute("record_unbundling_comparison", ask(ENDOW, term_premium=10_000))
                check("versions count per policy", other_policy["kept"]["version"], 1)

            async def sip_link():
                m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=arjun.id, name="M", mandate_type="advisory", suitability={}, constraints={})
                mr = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=kiran.id, name="M", mandate_type="advisory", suitability={}, constraints={})
                s.add_all([m, mr])
                await s.flush()
                acc = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name="A", custodian="C", currency="INR", cash_balance=0)
                racc = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=mr.id, name="R", custodian="C", currency="INR", cash_balance=0)
                inst = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol="NIFTYFUND", name="Nifty Index Fund", asset_class="equity",
                                  market_type=MarketType.PUBLIC, currency="INR")
                s.add_all([acc, racc, inst])
                await s.flush()
                mk = lambda a, amt: Sip(id=uuid.uuid4(), firm_id=firm.id, account_id=a.id, instrument_id=inst.id, amount=amt, day_of_month=5,  # noqa: E731
                                         starts_on=today, recorded_by="t", evidence_ref="signed registration", history=[])
                running, ended, theirs = mk(acc, 25_000), mk(acc, 10_000), mk(racc, 5_000)
                ended.ended_on = today
                goal = Goal(id=uuid.uuid4(), firm_id=firm.id, household_id=mehta.id, name="Education", kind="education", target_amount=3_000_000)
                s.add_all([running, ended, theirs, goal])
                await s.flush()
                v = await adviser.execute("read_unbundling_comparison", ask(sip_id=str(running.id)))
                link = v["proceeds"]
                check("the surrender value is the proceeds and covers whole instalments", (link["state"], link["proceeds"], link["instalments_covered"]),
                      ("linked", 310_000.0, 12))
                check("the SIP is named, saving towards no goal yet, and says what to use", (link["sip"]["fund"], link["goal_linked"], "link_sip_goal" in link["next"]),
                      ("Nifty Index Fund", False, True))
                check("only running SIPs of the household are offered", [x["id"] for x in v["sips"]], [str(running.id)])
                await refused("a SIP of another household is refused", adviser.execute("read_unbundling_comparison", ask(sip_id=str(theirs.id))), "not one of this household")
                await refused("an ended SIP takes nothing", adviser.execute("read_unbundling_comparison", ask(sip_id=str(ended.id))), "not one of this household")
                card = labels(await adviser.preview_change("record_unbundling_comparison", ask(sip_id=str(running.id))))
                check("the card names the SIP and the instalments", "12 instalments" in card["Surrender proceeds for"], True)
                kept = await adviser.execute("record_unbundling_comparison", ask(sip_id=str(running.id)))
                row = (await s.execute(select(UnbundlingComparison).where(UnbundlingComparison.id == uuid.UUID(kept["kept"]["id"])))).scalar_one()
                check("the kept comparison carries the SIP", str(row.sip_id), str(running.id))
                await s.refresh(running)
                check("the SIP is unchanged by it", (float(running.amount), running.goal_id, running.ended_on, running.history), (25_000.0, None, None, []))
                await adviser.execute("link_sip_goal", {"sip_id": str(running.id), "goal_id": str(goal.id)})
                again = (await adviser.execute("read_unbundling_comparison", ask(sip_id=str(running.id))))["proceeds"]
                check("the existing tool records the goal, and the comparison then names it", (again["sip"]["goal"], again["goal_linked"], again["next"]),
                      ("Education", True, None))
                check("money was never moved", float(acc.cash_balance), 0.0)

            async def scope():
                await refused("another firm's household is not found", outsider.execute("read_unbundling_comparison", ask()), "not in this firm")
                check("another firm sees nothing kept", (await unbundling.kept_for_firm(s, other.id))["recorded"], [])
                us_read = await american.execute("read_unbundling_comparison", {"household_id": str(us_home.id)})
                check("a US firm gets no comparison, and is told why", (us_read["applies"], "Indian" in us_read["message"]), (False, True))
                check("compliance may read", (await ex[R.COMPLIANCE].execute("read_unbundling_comparison", ask()))["applies"], True)
                n = (await s.execute(select(func.count()).select_from(UnbundlingComparison))).scalar_one()
                await adviser.execute("read_unbundling_comparison", ask())
                check("reading wrote nothing", (await s.execute(select(func.count()).select_from(UnbundlingComparison))).scalar_one(), n)
                check("the policy statement was not touched", (await policy_values.for_household(s, mehta.id, firm_id=firm.id))["summary"]["policies"], 3)

            for title, fn in (("The tools", tools), ("Charges in rupees", charges), ("The two paths", arithmetic), ("Not assessed", not_assessed),
                              ("What the adviser stated", stated), ("Keeping one", recording), ("Surrender proceeds and a SIP", sip_link),
                              ("Scope", scope)):
                await section(title, fn)
    finally:
        await db.dispose()

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
