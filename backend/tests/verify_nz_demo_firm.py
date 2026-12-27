"""New Zealand: what the demonstration firm, the planning labels and the trust wording got wrong before stage 0.

    B-711  the README no longer claims CoFI coverage
    B-712  the New Zealand demonstration firm is seeded with no US account type (401(k) rollover, Roth IRA, LLC) and no
           ACAT, a New Zealand firm is not offered an LLC, and the backfill closes the ones a deployed database holds
           without deleting anything, once
    B-719  the planning defaults say what they are: 65 is the NZ Super age, and 95 and 2.5% are assumed
    B-720  the trust wording stops citing Trusts Act s 23 for a review duty

Run from backend/:  .venv\\Scripts\\python.exe -m tests.verify_nz_demo_firm
"""
from __future__ import annotations

import asyncio
import pathlib
import sys
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.agents import estate_succession
from app.aurea_core import assumptions, estate, onboarding_start, planning
from app.core.db import Base
from app.models.identity import AuditEvent
from app.models.onboarding import OnboardingCase, TransferRequest
from app.models.tenant import Firm

PASS, FAIL = [], []
ROOT = pathlib.Path(__file__).resolve().parents[2]
US_ONLY = {"employer_rollover", "roth_ira", "traditional_ira", "entity_llc"}


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


def attempt(label: str, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        FAIL.append(label)
        print(f"  FAIL  {label}: raised {type(exc).__name__}: {exc}")


def firm(jurisdiction: str, slug: str | None = None) -> Firm:
    return Firm(id=uuid.uuid4(), name=f"{jurisdiction} firm", slug=slug or f"{jurisdiction.lower()}-{uuid.uuid4().hex[:6]}",
                jurisdiction=jurisdiction, regulator={"NZ": "FMA", "US": "SEC", "IN": "SEBI"}[jurisdiction],
                base_currency={"NZ": "NZD", "US": "USD", "IN": "INR"}[jurisdiction], settings={})


def pure() -> None:
    print("\n=== B-711: the README claims no CoFI coverage ===")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    check("CoFI is not claimed", "CoFI" in readme, False)
    check("the New Zealand row is still there", "**NZ FMA**" in readme, True)

    print("\n=== B-712: a New Zealand firm is offered no US account type ===")
    nz, us = firm("NZ"), firm("US")
    check("no LLC, 401(k) rollover or IRA for a New Zealand firm", sorted(US_ONLY & set(onboarding_start.types_for(nz))), [])
    check("a company and a trust are still offered", {"entity_corp", "trust", "individual"} <= set(onboarding_start.types_for(nz)), True)
    check("a US firm keeps all of them", sorted(US_ONLY & set(onboarding_start.types_for(us))), sorted(US_ONLY))

    print("\n=== B-719: the planning defaults say what they are ===")
    aset = planning.assumption_set({}, "NZ")
    basis = aset.get("platform_basis") or {}
    check("65 is named as the NZ Super age", "NZ Super age" in (basis.get("retirement_age") or ""), True)
    check("and not as a retirement age any source sets", "no source" in (basis.get("retirement_age") or "").lower(), True)
    check("95 is named as assumed", "assumed" in (basis.get("plan_to_age") or "").lower(), True)
    check("2.5% is named as assumed", "assumed" in (basis.get("cpi_inflation") or "").lower(), True)
    check("the figures themselves are unchanged", (aset["retirement_age"], aset["plan_to_age"], aset["inflation"]["cpi"]), (65, 95, 0.025))
    own = planning.assumption_set({"retirement_age": 67, "plan_to_age": 92, "inflation": 0.02}, "NZ").get("platform_basis") or {}
    check("a firm's own figure carries no such note", sorted(k for k in own if k in ("retirement_age", "plan_to_age", "cpi_inflation")), [])
    check("India's suggestions are untouched", (planning.assumption_set({}, "IN").get("platform_basis") or {}).get("retirement_age"), None)
    figures = assumptions.figures_now(firm("NZ"), None)
    check("the assumption set's source says NZ Super age", "NZ Super age" in figures["retirement_age"]["source"], True)
    check("and says assumed for the plan-to age", "assumed" in figures["plan_to_age"]["source"].lower(), True)
    check("and for inflation", "assumed" in figures["inflation.cpi"]["source"].lower(), True)
    check("a US firm's reads as before", assumptions.figures_now(firm("US"), None)["retirement_age"]["source"], "Platform default")

    print("\n=== B-720: the trust wording cites no s 23 for a review duty ===")
    words = [estate.TRUST_NOTES["NZ"], estate_succession._trust_review_recommendation("NZ"),
             estate_succession._trust_governance_recommendation("NZ")]
    check("no section 23", [w for w in words if "§23" in w or "s 23" in w or "§ 23" in w], [])
    check("no three-yearly review nobody sourced", [w for w in words if "hree-yearly" in w], [])
    check("the note names a default duty the deed may modify", ("default duty" in words[0], "deed" in words[0]), (True, True))
    check("the review wording does too", "default duty" in words[1], True)
    check("the Act is still named", all("Trusts Act 2019" in w for w in words), True)
    check("the UK and US notes are unchanged", (estate.TRUST_NOTES["UK"].startswith("UK Trustee Act 2000"), "pour-over" in estate.TRUST_NOTES["US"]), (True, True))


async def seeded() -> None:
    print("\n=== B-712: what the seed gives a New Zealand firm ===")
    from seed.run import _acquire_onboard

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        nz = firm("NZ", "demo")
        s.add(nz)
        await s.flush()
        await _acquire_onboard(s, nz)
        await s.flush()
        cases = (await s.execute(select(OnboardingCase).where(OnboardingCase.firm_id == nz.id))).scalars().all()
        offered = set(onboarding_start.types_for(nz))
        check("it seeds cases", len(cases) >= 8, True)
        check("every seeded case is a type the firm's market offers", sorted({c.registration_type for c in cases} - offered), [])
        text = " ".join(f"{c.prospect_name} {c.intake}" for c in cases)
        check("none speaks of a 401(k) or a Roth", [w for w in ("401(k)", "Roth", "LLC") if w in text], [])
        transfers = (await s.execute(select(TransferRequest).where(TransferRequest.firm_id == nz.id))).scalars().all()
        check("no ACAT is seeded", [t.transfer_type for t in transfers if t.transfer_type == "acat"], [])
        check("the funding-in-flight case still has a transfer in transit", [t.status for t in transfers if t.status == "in_transit"], ["in_transit"])

        print("\n=== B-803: the seed deepens the firm with the backfill's own code ===")
        from app.aurea_core import licences, nz_licence
        from app.models.nz_custody import CustodianAccountRecord
        from seed import nz_demo_depth_backfill as depth

        check("a firm not marked a demonstration is given nothing", depth.changed(await depth.add(s, nz)), False)
        nz.settings = {"demonstration": True}      # as seed/run.py creates it
        out = await depth.add(s, nz)
        await s.flush()
        check("both licences are on file, as an invented record", ([l.key for l in licences.in_market(nz, "NZ")], "(invented)" in nz_licence.on_file(nz)["document"]),
              (["nz_fap", "nz_dims"], True))
        opened = [c for c in cases if c.custodian_push_status == "active"]
        records = (await s.execute(select(CustodianAccountRecord).where(CustodianAccountRecord.firm_id == nz.id))).scalars().all()
        check("each seeded case that reads as opened has the custodian's account on record", (len(records), out["custodian_accounts"]), (len(opened),) * 2)
        check("under an invented custodian's name, and no real one", sorted({c.custodian_name for c in opened}), [depth.CUSTODIAN])
        check("the references the seed gave are kept", sorted(r.account_reference for r in records), sorted(c.custodian_account_id for c in opened))
        check("no case that is not opened is given a custodian", [c.prospect_name for c in cases if c.custodian_push_status != "active" and c.custodian_name], [])
        check("a second pass adds nothing", depth.changed(await depth.add(s, nz)), False)
    await engine.dispose()


async def backfilled() -> None:
    print("\n=== B-712: the backfill on a database seeded before ===")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        nz, us = firm("NZ", "demo"), firm("US")
        s.add_all([nz, us])
        await s.flush()

        def case(f, name, reg, **over):
            c = OnboardingCase(firm_id=f.id, prospect_name=name, registration_type=reg, is_entity=reg.startswith("entity"),
                               intake={"source_of_wealth": "as seeded"}, **over)
            s.add(c)
            return c

        rollover = case(nz, "Priya Raman", "employer_rollover")
        roth = case(nz, "Emma Whitfield", "roth_ira")
        llc = case(nz, "Meridian Capital Partners LLC", "entity_llc")
        acted = case(nz, "Opened Already", "roth_ira", status="approved")
        plain = case(nz, "Daniel Okonkwo", "individual")
        brennan = case(nz, "The Brennan Family", "individual", status="approved")
        other = case(us, "A US Roth", "roth_ira")
        await s.flush()
        s.add(TransferRequest(firm_id=nz.id, case_id=brennan.id, transfer_type="acat", direction="in", amount=1_240_000,
                              asset_description="Full ACAT — mixed equity and fixed income", status="in_transit", provider="mock",
                              provider_ref="ACAT-770123", custodian="schwab", delivering_firm="Jarden Securities"))
        s.add(TransferRequest(firm_id=nz.id, case_id=plain.id, transfer_type="acat", direction="in", amount=5_000,
                              status="settled", provider="mock", provider_ref="ACAT-OTHER"))
        await s.commit()

        try:
            from seed import nz_demo_us_cases_backfill as backfill
        except ImportError as exc:
            FAIL.append("the backfill exists")
            print(f"  FAIL  the backfill exists: {exc}")
            await engine.dispose()
            return
        out = await backfill.apply(s)
        await s.commit()
        for c in (rollover, roth, llc, acted, plain, other):
            await s.refresh(c)
        check("it closes the three open cases its market does not offer", sorted(out["closed"]),
              ["Emma Whitfield", "Meridian Capital Partners LLC", "Priya Raman"])
        check("as rejected, the status that already closes a case", (str(rollover.status), str(roth.status), str(llc.status)),
              ("rejected", "rejected", "rejected"))
        check("each says why, and that a backfill did it", ("only" in (roth.intake.get("closed") or {}).get("reason", ""),
                                                           (roth.intake.get("closed") or {}).get("by")), (True, backfill.BY))
        check("what was on the case is kept", roth.intake.get("source_of_wealth"), "as seeded")
        check("one a person already opened is left, and reported", (str(acted.status), out["left"]), ("approved", ["Opened Already"]))
        check("a case the market offers is untouched", (str(plain.status), "closed" in (plain.intake or {})), ("intake", False))
        check("another firm's is untouched", str(other.status), "intake")
        check("nothing is deleted", len((await s.execute(select(OnboardingCase))).scalars().all()), 7)
        transfers = {t.provider_ref: t for t in (await s.execute(select(TransferRequest))).scalars().all()}
        check("the seeded ACAT in transit becomes the wire the seed now writes",
              (out["transfers"], "ACAT-770123" in transfers, transfers.get("WIRE-770123") and transfers["WIRE-770123"].transfer_type), (1, False, "wire"))
        check("a transfer a person moved on is left", transfers["ACAT-OTHER"].transfer_type, "acat")
        audits = (await s.execute(select(AuditEvent).where(AuditEvent.firm_id == nz.id))).scalars().all()
        check("each change is on the audit log", len(audits), 4)
        again = await backfill.apply(s)
        await s.commit()
        check("a second run changes nothing", (again["closed"], again["transfers"]), ([], 0))
        check("and adds nothing to the audit log", len((await s.execute(select(AuditEvent).where(AuditEvent.firm_id == nz.id))).scalars().all()), 4)
    await engine.dispose()


async def main() -> int:
    attempt("the pure checks ran", pure)
    try:
        await seeded()
    except Exception as exc:  # noqa: BLE001
        FAIL.append("the seed ran")
        print(f"  FAIL  the seed ran: raised {type(exc).__name__}: {exc}")
    await backfilled()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
