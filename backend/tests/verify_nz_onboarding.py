"""New Zealand onboarding and AML: what the product got wrong before stage 0 of the NZ plan, and that it no longer does.

    B-709  a New Zealand trust's or company's tax id is an IRD number, checked by Inland Revenue's own algorithm with the
           specification's three test cases, not as a US EIN
    B-715  a trust is an enhanced-due-diligence floor for a New Zealand firm (AML/CFT Act 2009 s 22(1)(a)(i)), with the
           s 24(4) relief named and not applied
    B-716  the suspicious activity report's days, the cash and wire lines of a prescribed transaction and its 20 working
           days are law figures the monitor reads; the report goes to the Commissioner of Police, and the Department of
           Internal Affairs is named as the AML/CFT supervisor

Run from backend/:  .venv\\Scripts\\python.exe -m tests.verify_nz_onboarding
"""
from __future__ import annotations

import asyncio
import sys
import types
import uuid
from datetime import date

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.aurea_core import aml_risk, document_matrix, law_figures, txn_monitoring
from app.core.db import Base
from app.models.tenant import Firm

PASS, FAIL = [], []
TODAY = date(2026, 12, 26)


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


def firm(jurisdiction: str, regulator: str | None) -> Firm:
    return Firm(name=f"{jurisdiction} firm", slug=f"{jurisdiction.lower()}-{uuid.uuid4().hex[:6]}", jurisdiction=jurisdiction,
                regulator=regulator, base_currency={"NZ": "NZD", "US": "USD", "IN": "INR"}.get(jurisdiction, "USD"), settings={})


def case(reg, detail=None):
    return types.SimpleNamespace(registration_type=reg, custodian_name=None, intake={"registration": detail or {}})


def tax_id_issues(f: Firm, tax_id: str, reg: str = "trust") -> list[str]:
    out = document_matrix.check(case(reg, {"tax_id": tax_id, "tax_id_type": "ein"}), [], [], firm=f, today=TODAY)
    return [i["description"] for i in out["issues"] if i["field"] == "tax_id"]


def ird() -> None:
    print("\n=== B-709: an IRD number is checked as one ===")
    nz, us = firm("NZ", "FMA"), firm("US", "SEC")

    def algorithm():
        from app.aurea_core import ird_number

        check("the specification's first case, 49091850, is valid", ird_number.valid("49091850"), True)
        check("its second, 35901981, is valid", ird_number.valid("35901981"), True)
        check("its third, 49098576, is valid on the secondary weights", ird_number.valid("49098576"), True)
        check("a wrong check digit is not", ird_number.valid("49091851"), False)
        check("written with its dashes, it is still read", ird_number.valid("049-091-850"), True)
        check("below the range is not", ird_number.valid("9999999"), False)
        check("above the range is not", ird_number.valid("200000001"), False)
        check("a US EIN is not an IRD number", ird_number.valid("12-3456789"), False)
        check("letters are not", ird_number.valid("4909185O"), False)
        check("the range is the law figures'", (ird_number.RANGE[0], ird_number.RANGE[1]),
              (int(law_figures.value("nz_ird_number_min")), int(law_figures.value("nz_ird_number_max"))))
        check("it is shown masked", ird_number.masked("49091850"), "•••••850")

    attempt("the IRD algorithm exists", algorithm)

    check("a New Zealand trust with a valid IRD number raises nothing on it", tax_id_issues(nz, "49091850"), [])
    check("and is not told to write it as an EIN", [d for d in tax_id_issues(nz, "49098576") if "EIN" in d], [])
    bad = tax_id_issues(nz, "49091851")
    check("a wrong check digit is an issue", len(bad), 1)
    check("that names the IRD number", bool(bad) and "IRD number" in bad[0], True)
    ein = tax_id_issues(nz, "12-3456789")
    check("a US EIN on a New Zealand trust is an issue", len(ein), 1)
    check("for a company too", len(tax_id_issues(nz, "12-3456789", "entity_corp")), 1)
    check("a US trust's EIN is checked as before", (tax_id_issues(us, "12-3456789"), len(tax_id_issues(us, "49091850"))), ([], 1))

    fields = document_matrix.requirements("trust", firm=nz)["fields"]
    check("a New Zealand trust is not asked EIN or SSN", "tax_id_type" in fields, False)
    check("and is still asked its tax id", "tax_id" in fields, True)
    rows = {r["registration_type"]: r for r in document_matrix.matrix(nz)["registrations"]}
    check("the matrix calls it an IRD number", ("IRD number" in rows["trust"]["fields"], "EIN" in rows["trust"]["fields"]), (True, False))
    us_rows = {r["registration_type"]: r for r in document_matrix.matrix(us)["registrations"]}
    check("a US firm's matrix still says EIN", "EIN" in us_rows["trust"]["fields"], True)
    missing = [i["description"] for i in document_matrix.check(case("trust", {}), [], [], firm=nz, today=TODAY)["issues"] if i["field"] == "tax_id"]
    check("not recorded reads as the IRD number", missing, ["Not recorded: IRD number."])

    def clean():
        check("recording refuses a bad IRD number for a New Zealand firm",
              _refused(lambda: document_matrix.clean_for(nz, "tax_id", "12-3456789", "trust"), "IRD number"), True)
        check("and keeps a good one as its digits", document_matrix.clean_for(nz, "tax_id", "49-091-850", "trust"), "49091850")
        check("a US firm's is kept as written", document_matrix.clean_for(us, "tax_id", "12-3456789", "trust"), "12-3456789")

    attempt("recording checks it too", clean)


def _refused(fn, *contains: str) -> bool:
    try:
        fn()
    except document_matrix.MatrixError as exc:
        return all(c in str(exc) for c in contains)
    return False


FACTS = {"residence_country": "NZ", "wealth_source": "employment", "channel": "face_to_face"}


def trust() -> None:
    print("\n=== B-715: a trust is an enhanced-due-diligence floor in New Zealand ===")
    nz = aml_risk.score(FACTS, registration_type="trust", firm_country="NZ", monitored=set(), pep=False, adverse=False)
    path = next((p for p in nz["paths"] if p["path"] == "trust"), None)
    check("a New Zealand trust has a designed path", path is not None, True)
    check("its floor is medium, which is enhanced due diligence", (path or {}).get("floor"), "medium")
    check("so a trust that scores low is not rated low", (nz["score"] < 25, nz["model_band"], nz["floor"]), (True, "medium", "medium"))
    check("and medium means EDD", aml_risk.CONSEQUENCES[nz["model_band"]]["due_diligence"].startswith("EDD"), True)
    needs = " ".join((path or {}).get("requires") or [])
    check("it asks for the source of wealth or funds and the beneficiaries", ("ource of" in needs, "eneficiar" in needs), (True, True))
    law = (path or {}).get("law") or ""
    check("it cites s 22(1)(a)(i)", "s 22(1)(a)(i)" in law, True)
    check("and names the s 24(4) relief as the firm's to judge", "s 24(4)" in law, True)
    person = aml_risk.score(FACTS, registration_type="individual", firm_country="NZ", monitored=set(), pep=False, adverse=False)
    check("a New Zealand individual has no such path", [p["path"] for p in person["paths"]], [])
    us = aml_risk.score({**FACTS, "residence_country": "US"}, registration_type="trust", firm_country="US", monitored=set(), pep=False, adverse=False)
    check("a US trust is rated as before", ([p["path"] for p in us["paths"]], us["model_band"]), ([], "low"))
    india = aml_risk.score({**FACTS, "residence_country": "IN"}, registration_type="trust", firm_country="IN", monitored=set(), pep=False, adverse=False)
    check("and so is an Indian one", [p["path"] for p in india["paths"]], [])
    pep = aml_risk.score(FACTS, registration_type="trust", firm_country="NZ", monitored=set(), pep=True, adverse=False)
    check("a higher floor still wins", pep["floor"], "high")


def reporting() -> None:
    print("\n=== B-716: the reporting figures are the law's, and say whose ===")
    nz = txn_monitoring.REGIMES["NZ"]
    check("the SAR's days are the law figure", nz["working_days"], int(law_figures.value("nz_aml_sar_days")))
    check("the report goes to the Commissioner of Police", "Commissioner of Police" in nz["to"], True)
    check("the FIU is named as the channel, through goAML", "goAML" in nz["to"], True)
    check("the three days are an outer limit", nz.get("as_soon_as_practicable"), True)
    check("it carries its source", "s 40(1)" in (nz.get("source") or ""), True)
    check("the supervisor is the Department of Internal Affairs", nz.get("aml_supervisor"), "Department of Internal Affairs")
    check("the cash line is the law figure", txn_monitoring.THRESHOLD["NZ"], int(law_figures.value("nz_aml_ptr_cash_threshold")))

    def prescribed():
        p = txn_monitoring.PRESCRIBED["NZ"]
        check("a prescribed transaction's cash line", p["cash_threshold"], 10000)
        check("its wire line", p["wire_threshold"], int(law_figures.value("nz_aml_ptr_wire_threshold")))
        check("its report is due in 20 working days", p["report_working_days"], int(law_figures.value("nz_aml_ptr_days")))
        check("at or above the line, not over it", p["test"], "at or above")
        check("with its sources", ("reg 6" in p["source"], "s 48A(1)" in p["source"]), (True, True))
        check("no other market is given New Zealand's", sorted(txn_monitoring.PRESCRIBED), ["NZ"])

    attempt("prescribed transactions are described", prescribed)
    check("the US regime is unchanged", txn_monitoring.REGIMES["US"],
          {"report": "SAR", "to": "FinCEN", "from": "detection", "days": 30, "no_subject_days": 60, "review_days": 90, "again_days": 120})
    inv = types.SimpleNamespace(reported_on=None, detected_on=date(2026, 12, 1), suspicion_on=date(2026, 12, 21), subject_known=True)
    clock = txn_monitoring.clock(inv, "NZ", TODAY)
    check("suspicion on Monday 21 Dec is due Thursday 24 Dec", clock["due"], "2026-12-24")
    check("and the clock says holidays are not counted", "holiday" in (clock.get("assumes") or "").lower(), True)


async def stored() -> None:
    print("\n=== the monitoring page for a New Zealand firm ===")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        nz, us = firm("NZ", "FMA"), firm("US", "SEC")
        s.add_all([nz, us])
        await s.commit()
        out = await txn_monitoring.for_firm(s, nz.id)
        check("its regime names the Commissioner of Police", "Commissioner of Police" in out["regime"]["to"], True)
        check("its cash line is 10,000", out["threshold"], 10000)
        check("it carries the prescribed transaction lines", (out.get("prescribed") or {}).get("wire_threshold"), 1000)
        other = await txn_monitoring.for_firm(s, us.id)
        check("a US firm is given none", other.get("prescribed"), None)
    await engine.dispose()


async def main() -> int:
    ird()
    trust()
    reporting()
    await stored()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
