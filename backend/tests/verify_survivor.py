"""Survivor readiness: if either of a couple dies first (B-584).

    python -m tests.verify_survivor

The demo firm from seed/run.py in a throwaway SQLite file (the Morrisons, a US couple):
  - not assessed for a household that is not a couple, or with a date of birth missing;
  - the survivor keeps their own income; the one who died stops being paid, except that the survivor's Social Security
    becomes the law's survivor benefit where larger; a single-life pension stops with what its joint option would keep
    beside it; rental income is not assessed;
  - the plan is run again for the survivor alone, no higher than the couple's, and higher with life cover paid in;
  - the deceased's accounts name their beneficiaries or say the estate; a will on file is named;
  - it changes nothing, the plan itself still names survivor income as not in it, and the conversation reads it.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import uuid
from datetime import date

_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_sv_"), "sv.db")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + _DB.replace("\\", "/")

import sqlalchemy.ext.asyncio as sa_async  # noqa: E402

_real_engine = sa_async.create_async_engine


def _engine(url, **kw):
    if str(url).startswith("sqlite"):
        for k in ("pool_size", "max_overflow", "pool_pre_ping"):
            kw.pop(k, None)
    return _real_engine(url, **kw)


sa_async.create_async_engine = _engine

from sqlalchemy import func, select  # noqa: E402

import app.models  # noqa: F401,E402
from app.aurea_core import financial_plan, firm_time, protection, survivor  # noqa: E402
from app.core.db import Base, SessionLocal, engine  # noqa: E402
from app.core.tools import TOOLS, ToolChangeState  # noqa: E402
from app.llm.executors import ToolExecutors  # noqa: E402
from app.models.client_file import EstateDocument  # noqa: E402
from app.models.enums import UserRole  # noqa: E402
from app.models.financial_plan import IncomeStream  # noqa: E402
from app.models.graph import Account, AccountBeneficiary, Goal, Household, Mandate, Person  # noqa: E402
from app.models.identity import User  # noqa: E402
from app.models.tenant import Firm  # noqa: E402

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def main() -> int:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    from seed import run as seed_run
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).order_by(Firm.created_at))).scalars().first()
        adviser = (await s.execute(select(User).where(User.firm_id == firm.id, User.role == UserRole.ADVISER))).scalars().first()
        today = firm_time.today(firm)
        us = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name.like("%Morrison%")))).scalars().first()
        people = (await s.execute(select(Person).where(Person.household_id == us.id, Person.is_next_gen.is_(False)).order_by(Person.full_name))).scalars().all()
        pat, rob = people[0], people[1]
        check("the Morrisons are a couple with dates of birth", (len(people), all(p.date_of_birth for p in people)), (2, True))

        print("\n=== Not a couple ===")
        solo = Household(id=uuid.uuid4(), firm_id=firm.id, name="Solo")
        s.add(solo)
        await s.flush()
        s.add(Person(id=uuid.uuid4(), firm_id=firm.id, household_id=solo.id, full_name="Sam Solo", date_of_birth=date(1960, 1, 1)))
        await s.flush()
        one = await survivor.for_household(s, solo.id, firm_id=firm.id)
        check("one adult is not assessed, and the read does not apply", (one["status"], one["applies"]), ("not_assessed", False))
        pat_dob = pat.date_of_birth
        pat.date_of_birth = None
        await s.flush()
        nodob = await survivor.for_household(s, us.id, firm_id=firm.id)
        check("a couple with a date of birth missing is told why: the read applies", (nodob["status"], nodob["applies"], pat.full_name in nodob["reason"]),
              ("not_assessed", True, True))
        pat.date_of_birth = pat_dob
        await s.flush()

        print("\n=== Recorded: statements, a pension, rent, cover, an account and a will ===")
        await financial_plan.record_stream(s, rob.id, firm_id=firm.id, by="t", kind="social_security", name="Social Security", annual_amount=48_000, start_age=70,
                                           source_document="SSA statement, Robert, test")
        await financial_plan.record_stream(s, pat.id, firm_id=firm.id, by="t", kind="social_security", name="Social Security", annual_amount=14_400, start_age=67,
                                           source_document="SSA statement, Patricia, test")
        await financial_plan.record_stream(s, rob.id, firm_id=firm.id, by="t", kind="employer_pension", name="Acme pension", annual_amount=30_000, start_age=65,
                                           joint_annual=26_000, joint_survivor_share=0.5, source_document="Acme pension statement, test")
        await financial_plan.record_stream(s, rob.id, firm_id=firm.id, by="t", kind="rental", name="Lake house rent", annual_amount=12_000, start_age=60,
                                           source_document="Lease, test")
        await protection.record_policy(s, firm.id, person_id=rob.id, kind="life", provider="Allied", source_document="Allied life schedule, test", recorded_by="t",
                                       sum_insured=1_500_000)
        m = (await s.execute(select(Mandate).where(Mandate.person_id == rob.id))).scalars().first()
        acct = (await s.execute(select(Account).where(Account.mandate_id == m.id))).scalars().first() if m else None
        s.add(EstateDocument(id=uuid.uuid4(), firm_id=firm.id, person_id=rob.id, kind="will", signed_on=date(2019, 5, 1), source_document="Will, test", recorded_by="t"))
        await s.commit()
        before = ((await s.execute(select(func.count(IncomeStream.id)))).scalar(), [(g.name, float(g.target_amount)) for g in (await s.execute(select(Goal))).scalars().all()])

        out = await survivor.for_household(s, us.id, firm_id=firm.id)
        check("assessed, one scenario for each", (out["status"], sorted(x["dies"] for x in out["scenarios"])), ("assessed", sorted([rob.full_name, pat.full_name])))
        rob_dies = next(x for x in out["scenarios"] if x["dies_id"] == str(rob.id))
        pat_dies = next(x for x in out["scenarios"] if x["dies_id"] == str(pat.id))

        print("\n=== If Robert dies first ===")
        rows = {r["name"] + "/" + r["person"]: r for r in rob_dies["income"]}
        ss_r = next(r for r in rob_dies["income"] if r["kind"] == "social_security" and r["person"] == rob.full_name)
        ss_p = next(r for r in rob_dies["income"] if r["kind"] == "social_security" and r["person"] == pat.full_name)
        check("his Social Security is replaced by her survivor benefit", (ss_r["after"], ss_r["status"]), (0.0, "replaced_by_the_survivor_benefit"))
        check("her benefit rises to the survivor benefit, the larger", (ss_p["status"], ss_p["after"] == rob_dies["social_security"]["survivor_benefit"], ss_p["after"] > ss_p["before"]),
              ("raised_to_the_survivor_benefit", True, True))
        check("the survivor benefit is at least his own paid benefit", rob_dies["social_security"]["survivor_benefit"] >= ss_r["before"], True)
        pen = rows["Acme pension/" + rob.full_name]
        check("his single-life pension stops, with what the joint option would keep beside it", (pen["status"], pen["after"], pen["joint_option_would_keep"]),
              ("stops_on_a_single_life", 0.0, 13_000.0))
        rent = rows["Lake house rent/" + rob.full_name]
        check("the rent is not assessed, never assumed to stop or continue", (rent["status"], rent["after"]), ("not_assessed", None))
        check("so one stream is not assessed, and left out of the sum", (rob_dies["income_not_assessed"], rob_dies["income_after"]),
              (1, round(sum(r["after"] for r in rob_dies["income"] if r["after"] is not None), 2)))
        p = rob_dies["plan"]
        check("the plan for her alone is no higher than the couple's", p["after"] <= p["before"], True)
        check("and the life cover on file paid in lifts it", (rob_dies["life_cover_paid"], p["after_with_cover"] >= p["after"]), (1_500_000.0, True))
        check("his will is on file", rob_dies["will"], {"on_file": True, "signed_on": "2019-05-01"})
        if acct is not None:
            check("his accounts are listed, each with where it passes", all(a["passes"] for a in rob_dies["accounts"]), True)
            named_before = [a for a in rob_dies["accounts"] if a["account"] == acct.name][0]["beneficiaries"]
            if not named_before:
                check("one with no beneficiary passes through the estate", [a for a in rob_dies["accounts"] if a["account"] == acct.name][0]["passes"].startswith("through the estate"), True)
            s.add(AccountBeneficiary(firm_id=firm.id, account_id=acct.id, beneficiary_name=pat.full_name, percentage=100, designation_class="primary"))
            await s.flush()
            again = next(x for x in (await survivor.for_household(s, us.id, firm_id=firm.id))["scenarios"] if x["dies_id"] == str(rob.id))
            check("a beneficiary on file is named, and passes to them", [a for a in again["accounts"] if a["account"] == acct.name][0]["beneficiaries"][-1], pat.full_name)

        print("\n=== If Patricia dies first ===")
        her = next(r for r in pat_dies["income"] if r["kind"] == "social_security" and r["person"] == pat.full_name)
        his = next(r for r in pat_dies["income"] if r["kind"] == "social_security" and r["person"] == rob.full_name)
        check("her benefit is replaced; his own is larger, so it continues", (her["status"], his["status"]), ("replaced_by_the_survivor_benefit", "continues"))
        check("his own streams continue in full", next(r for r in pat_dies["income"] if r["name"] == "Acme pension")["status"], "continues")
        check("with no life cover on her, none is paid in", (pat_dies["life_cover_paid"], pat_dies["plan"]["after_with_cover"]), (0.0, None))

        print("\n=== It changes nothing ===")
        after = ((await s.execute(select(func.count(IncomeStream.id)))).scalar(), [(g.name, float(g.target_amount)) for g in (await s.execute(select(Goal))).scalars().all()])
        check("no stream or goal changed", after, before)
        check("the plan itself still names survivor income as not in it", "survivor_income_drop_in_the_plan_itself" in financial_plan.NOT_MODELLED, True)
        check("single-filer tax is named as not modelled", "single_filer_tax_after_the_death" in out["not_modelled"], True)

        print("\n=== The conversation ===")
        check("it is a read", TOOLS["read_survivor_readiness"].change_state, ToolChangeState.NO)
        check("no client holds it", UserRole.CLIENT in TOOLS["read_survivor_readiness"].roles_required, False)
        read = await ToolExecutors(s, adviser.id, adviser.role, firm.id).read_survivor_readiness({"household_id": str(us.id)})
        check("Astra says each, and that it decides nothing", (read["message"].count("dies first"), "decides nothing" in read["message"]), (2, True))
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
