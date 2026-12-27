"""New Zealand: the rule pack cites what was read, and a New Zealand firm runs under New Zealand's rules.

B-705  the Code standards carry their numbers as version 2 has them (3 suitable advice, 4 understanding).
B-706  unsubstantiated representations are FMC Act s 23, not s 22.
B-707  the records rule stops citing s 446, and says its duty is not yet sourced.
B-708  a rule nothing evaluates reads "not checked", never "pass".
B-710  a firm created without a regulator is not SEBI's: the regulator comes from the firm's market
       (B-460, B-461).

Each renamed rule id keeps resolving, because a firm's saved configuration and stored assessments name the old one.

Runs against a throwaway SQLite database.

    python -m tests.verify_nz_rules
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from types import SimpleNamespace as N

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.aurea_core import law_figures, markets
from app.compliance import engine, ontology, rules
from app.compliance.rules import CheckContext
from app.core.db import Base
from app.models.tenant import Firm

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


def attempt(label: str, fn):
    """Run a check that may raise before the fix exists; a raise is a failure with its reason."""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        FAIL.append(label)
        print(f"  FAIL  {label}: raised {type(exc).__name__}: {exc}")


def ctx(agent="drift_rebalancing", **over) -> CheckContext:
    base = dict(agent_key=agent, rationale="Trim equities and add bonds to bring the mandate back inside its band.",
                text="", confidence=0.9, payload={}, evidence={}, citations=[], mandate_type="discretionary", policy={})
    return CheckContext(**{**base, **over})


def pure() -> None:
    nz = {r.id: r for r in ontology.FRAMEWORKS["NZ-FMA"].rules}

    print("\n=== B-710: the regime comes from the firm's market ===")
    check("a New Zealand firm built with no regulator runs under NZ-FMA",
          ontology.framework_for(Firm(jurisdiction="NZ", settings={})).regime, "NZ-FMA")
    check("and one whose stored regulator is the old default, SEBI, still does",
          ontology.framework_for(N(jurisdiction="NZ", regulator="SEBI")).regime, "NZ-FMA")
    check("a US firm with the old default is not India's either",
          ontology.framework_for(N(jurisdiction="US", regulator="SEBI")).regime, "US-SEC")
    check("an Indian firm is unchanged", ontology.framework_for(N(jurisdiction="IN", regulator=None)).regime, "IN-SEBI")
    check("a country with no market is still read by its regulator's name",
          ontology.framework_for(N(jurisdiction="XX", regulator="Securities and Exchange Board of India")).regime, "IN-SEBI")
    check("and with neither, refused", ontology.framework_for(N(jurisdiction="AU", regulator="ASIC")).regime, "NOT-SUPPORTED")
    attempt("each market names its regulator", lambda: check(
        "each market names its regulator",
        {c: markets.MARKETS[c].regulator for c in ("NZ", "US", "UK", "IN")},
        {"NZ": "FMA", "US": "SEC", "UK": "FCA", "IN": "SEBI"}))
    attempt("a firm with none on file is read from its market", lambda: check(
        "a firm with none on file is read from its market",
        (markets.regulator_of(Firm(jurisdiction="NZ")), markets.regulator_of(N(jurisdiction="SG", regulator=None)),
         markets.regulator_of(N(jurisdiction="NZ", regulator="Financial Markets Authority"))),
        ("FMA", None, "Financial Markets Authority")))

    print("\n=== B-705: the Code's standards, as version 2 numbers them ===")
    by_eval = {}
    for r in ontology.FRAMEWORKS["NZ-FMA"].rules:
        by_eval.setdefault(r.eval, []).append(r.code)
    check("suitability is Standard 3", sorted(set(by_eval.get("mandate_suitability", []) + by_eval.get("within_guardrails", [])
                                                  + by_eval.get("suitability_complete", []) + by_eval.get("confidence", [])
                                                  + by_eval.get("target_market", []))), ["Code Std 3"])
    check("the client understanding the advice is Standard 4",
          sorted(set(by_eval.get("explainable", []) + by_eval.get("narrative_instrument_check", []))), ["Code Std 4"])
    check("fair treatment is Standard 1 and integrity Standard 2", (by_eval.get("turnover"), by_eval.get("grounding")),
          (["Code Std 1"], ["Code Std 2"]))
    check("nothing cites Standard 5 (protect client information) or 6 (general competence) for tax or suitability",
          [r.id for r in nz.values() if r.code in ("Code Std 5", "Code Std 6")], [])
    code_rules = [r for r in nz.values() if r.code.startswith("Code Std")]
    check("every Code citation names version 2 and its date",
          [r.id for r in code_rules if "version 2" not in r.citation or "1 November 2025" not in r.citation], [])
    attempt("the version's start date is a law figure with its source", lambda: check(
        "the version's start date is a law figure with its source",
        (law_figures.get("nz_code_conduct_v2_start").applies_from.isoformat(),
         "Code of Professional Conduct" in law_figures.get("nz_code_conduct_v2_start").source),
        ("2025-11-01", True)))

    print("\n=== B-706: unsubstantiated representations are s 23 ===")
    overpromise = [r for r in nz.values() if r.eval == "no_overpromise"]
    check("one rule, citing s 23", [(r.id, r.code, "s 23" in r.citation, "s22" in r.citation or "s 22 " in r.citation) for r in overpromise],
          [("fmc.s23.no_unsubstantiated", "FMC Act s 23", True, False)])

    print("\n=== B-707: the records rule does not cite s 446 ===")
    rec = [r for r in nz.values() if r.eval == "records"]
    check("one records rule", len(rec), 1)
    if rec:
        check("it names no s 446", "446" in rec[0].code + rec[0].citation + rec[0].id, False)
        check("and says the duty is not yet sourced", "not yet sourced" in rec[0].citation.lower(), True)

    print("\n=== B-705 to B-707: an old id still resolves ===")
    renamed = getattr(ontology, "RENAMED", {})
    old_ids = ["fmc.s22.no_unsubstantiated", "code.std3.understandable", "code.std6.suitability", "code.std6.product_target_market",
               "code.std6.guardrails", "code.std3.narrative_groundedness", "code.std6.data_confidence", "code.std6.suitability_inputs",
               "fmc.s446.records"]
    check("every id that changed maps to a rule in the pack", [o for o in old_ids if renamed.get(o) not in nz], [])
    check("an id that did not change is left alone", [i for i in ("code.std1.fair_dealing", "code.std2.grounding", "aml.cft.cdd",
                                                                    "disclosure.material", "best_interest.cgt_budget") if i not in nz], [])
    attempt("a rule a firm switched off under its old id stays off", lambda: check(
        "a rule a firm switched off under its old id stays off",
        "code.std4.understandable" in {r["rule_id"] for r in engine.evaluate(
            ontology.FRAMEWORKS["NZ-FMA"], ctx(), disabled=ontology.current_ids({"code.std3.understandable"}))["results"]}, False))
    attempt("a severity saved under an old id is still applied", lambda: check(
        "a severity saved under an old id is still applied",
        next(r["severity"] for r in engine.evaluate(
            ontology.FRAMEWORKS["NZ-FMA"], ctx(), severity_overrides=ontology.current_ids({"code.std6.guardrails": "low"}))["results"]
            if r["rule_id"] == "code.std3.guardrails"), "low"))

    print("\n=== B-708: a rule nothing evaluates is not a pass ===")
    check("disclosure: not checked", rules.disclosure(ctx()).status, "not_checked")
    check("even with a breach in evidence", rules.disclosure(ctx(evidence={"guardrail_breaches": ["x"]})).status, "not_checked")
    check("records: not checked", rules.records(ctx()).status, "not_checked")
    out = engine.evaluate(ontology.FRAMEWORKS["NZ-FMA"], ctx())
    status = {r["rule_id"]: r["status"] for r in out["results"]}
    check("the assessment shows both as not checked", (status.get("disclosure.material"), status.get(getattr(rec[0], "id", None) if rec else None)),
          ("not_checked", "not_checked"))
    check("and counts neither as passed", (out.get("not_checked"), out["passed"] + out["failed"] + out.get("not_checked", 0)
                                           + sum(1 for r in out["results"] if r["status"] == "na")), (2, out["evaluated"]))
    check("the findings say so, and do not say compliant", [r["finding"] for r in out["results"] if r["status"] == "not_checked" and
                                                           ("not checked" not in r["finding"].lower() or "compliant" in r["finding"].lower())], [])
    check("not checked is no failure: it neither blocks nor flags", [r["rule_id"] for r in out["fails"] if r["status"] == "not_checked"], [])
    for regime in ("UK-FCA", "US-SEC", "EU-MiFID", "IN-SEBI"):
        got = engine.evaluate(ontology.FRAMEWORKS[regime], ctx())
        check(f"{regime}: no always-pass either",
              [r["rule_id"] for r in got["results"] if r["status"] == "pass" and r["rule_id"] in
               {x.id for x in ontology.FRAMEWORKS[regime].rules if x.eval in ("disclosure", "records")}], [])


async def stored() -> None:
    print("\n=== B-710, B-461: what is stored for a firm created without a regulator ===")
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            nz = Firm(id=uuid.uuid4(), name="NZ", slug="nz-r", jurisdiction="NZ", base_currency="NZD", settings={})
            us = Firm(id=uuid.uuid4(), name="US", slug="us-r", jurisdiction="US", base_currency="USD", settings={})
            ind = Firm(id=uuid.uuid4(), name="IN", slug="in-r", jurisdiction="IN", base_currency="INR", settings={})
            sg = Firm(id=uuid.uuid4(), name="SG", slug="sg-r", jurisdiction="SG", base_currency="SGD", settings={})
            said = Firm(id=uuid.uuid4(), name="Said", slug="said-r", jurisdiction="NZ", regulator="Financial Markets Authority",
                        base_currency="NZD", settings={})
            s.add_all([nz, us, ind, sg, said])
            await s.flush()
            for f in (nz, us, ind, sg, said):
                await s.refresh(f)
            check("each firm stores its own market's regulator, and one said is kept",
                  (nz.regulator, us.regulator, ind.regulator, sg.regulator, said.regulator),
                  ("FMA", "SEC", "SEBI", None, "Financial Markets Authority"))
            check("the stored New Zealand firm runs under NZ-FMA", ontology.framework_for(nz).regime, "NZ-FMA")

            from app.api import superadmin

            body = superadmin.FirmCreate(name="Kea Wealth", jurisdiction="NZ", base_currency="NZD",
                                         admin_email="admin@kea.test", admin_name="Kea Admin")
            check("the superadmin API's request carries no SEBI default", body.regulator, None)
            actor = N(id=uuid.uuid4(), email="owner@platform.test", firm_id=ind.id, role="superadmin", full_name="Owner")
            try:
                await superadmin.create_firm(body, actor=actor, db=s)
            except Exception as exc:  # noqa: BLE001 - the audit or mail step may need more than this harness has
                print(f"  note  create_firm raised after the firm row: {type(exc).__name__}: {exc}")
            from sqlalchemy import select

            made = (await s.execute(select(Firm).where(Firm.name == "Kea Wealth"))).scalar_one_or_none()
            check("a New Zealand firm made through the superadmin API is the FMA's", made.regulator if made else "no firm", "FMA")
    finally:
        await db.dispose()


def main() -> int:
    pure()
    asyncio.run(stored())
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print(f"  FAILED: {label}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
