"""New Zealand: the demonstration firm deepened by `seed.nz_demo_depth_backfill` (B-803, B-813).

  - Both licences, every active mandate on a track (three named on DIMS, the rest on advice), each DIMS mandate's five
    on file with an investment authority, an invented custodian, and the adviser register: all labelled as invented.
  - It replaces nothing a person recorded, deletes nothing, answers no client's pending trades and places nothing.
  - Run twice, the second run writes nothing at all.
  - A "demo" firm that is not New Zealand's, a New Zealand "demo" firm not marked a demonstration, and a New Zealand
    firm with another slug are untouched.
  - After it the firm still works: an advice-track rebalance waits for the client's answer, a DIMS one is placed on a
    named person's approval inside the authority, and a submitted onboarding account moves on when a person records
    the custodian's account.

Runs against a throwaway SQLite database. No key is read and nothing leaves the machine.

    python -m tests.verify_nz_demo_depth
"""
from __future__ import annotations

import os
import pathlib
import tempfile
import uuid

# The real seed writes through app.core.db's own engine, so that is pointed at a throwaway file before anything imports it.
_DB = os.path.join(tempfile.mkdtemp(prefix="aurea_nz_depth_"), "depth.db")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + _DB.replace("\\", "/")

import sqlalchemy.ext.asyncio as sa_async  # noqa: E402

_real_engine = sa_async.create_async_engine


def _engine(url, **kw):
    if str(url).startswith("sqlite"):
        for k in ("pool_size", "max_overflow", "pool_pre_ping"):
            kw.pop(k, None)
    return _real_engine(url, **kw)


sa_async.create_async_engine = _engine
from datetime import timedelta

from sqlalchemy import func, select

from app.agents import custodian_account_opener as opener
from app.aurea_core import account_states, adviser_register, dims_gate, investment_authority, licences, nz_licence
from app.core.db import Base, utcnow
from app.models.adviser_register import AdviserRegistration
from app.models.capacity_register import CapacityRecord
from app.models.consent import TradeConsent
from app.models.consent_registry import ConsentRecord
from app.models.graph import Household, Person
from app.models.identity import AuditEvent
from app.models.nz_custody import CustodianAccountRecord
from app.models.nz_dims import DimsCustodian, InvestmentAuthority
from app.models.onboarding import OnboardingCase
from seed import nz_demo_depth_backfill as depth
from tests.nz_w1_fixture import approve, book, check, ex, finish, orders_of, propose, run, world

ROOT = pathlib.Path(__file__).resolve().parents[1]
ADVICE = ("Wei & Mei — Growth", "The Nguyen Family — Growth", "Aroha Whānau Trust — Balanced")


async def counts(s) -> dict:
    """Every table's row count: what "changes nothing" and "deletes nothing" are measured on."""
    out = {}
    for name, table in sorted(Base.metadata.tables.items()):
        out[name] = (await s.execute(select(func.count()).select_from(table))).scalar_one()
    return out


async def named_book(w, name: str, **kw):
    b = await book(w, name, **kw)
    b.mandate.name = name
    await w.s.flush()
    return b


async def demo_world():
    """A small firm shaped like the seeded one: the three DIMS names, three others, the Chens, two onboarding cases."""
    w = await world(licences=None)
    w.firm.slug = depth.SLUG
    s = w.s
    books = {name: await named_book(w, name) for name in (*depth.DIMS_MANDATES, *ADVICE)}
    closed = await named_book(w, "Closed mandate")
    closed.mandate.is_active = False
    chen = Household(id=uuid.uuid4(), firm_id=w.firm.id, name="The Chen Family", values={})
    s.add(chen)
    await s.flush()
    wei = Person(id=uuid.uuid4(), firm_id=w.firm.id, household_id=chen.id, full_name="Wei Chen", profile={
        "tax": {"pir": 0.28, "kiwisaver_rate": 0.03}, "properties": [
            {"address": "12 Harbour View Tce, Auckland", "acquired_on": "2024-11-15", "value": 1850000},
            {"address": "47 Lakeside Dr, Queenstown", "acquired_on": "2017-01-20", "value": 1200000}]})
    mei = Person(id=uuid.uuid4(), firm_id=w.firm.id, household_id=chen.id, full_name="Mei Chen", profile={"tax": {"pir": 0.175, "kiwisaver_rate": 0.03}})
    s.add_all([wei, mei])
    now = utcnow()
    opened = OnboardingCase(id=uuid.uuid4(), firm_id=w.firm.id, prospect_name="The Brennan Family", registration_type="individual", intake={},
                            status="approved", agreement_signed_at=now - timedelta(days=9), activated_at=now - timedelta(days=3),
                            custodian_account_id="ACC-88213004", custodian_push_status="active", custodian_push_at=now - timedelta(days=2))
    b = books[ADVICE[1]]
    submitted = OnboardingCase(id=uuid.uuid4(), firm_id=w.firm.id, prospect_name="Just Submitted", registration_type="individual", intake={},
                               status="approved", agreement_signed_at=now - timedelta(days=4), activated_at=now - timedelta(days=1),
                               materialized={"household_id": str(b.household.id), "mandate_id": str(b.mandate.id), "account_id": str(b.account.id)})
    s.add_all([opened, submitted])
    await s.flush()
    return w, books, closed, wei, mei, opened, submitted


async def deepened() -> None:
    w, books, closed, wei, mei, opened, submitted = await demo_world()
    s, firm = w.s, w.firm
    # What a person recorded before the backfill ran: one DIMS custodian, and one adviser on the register.
    whetu = books["Whetu Trust — Balanced"]
    s.add(DimsCustodian(firm_id=firm.id, mandate_id=whetu.mandate.id, version=1, name="Southern Custody Limited", appointed_on=depth.SIGNED - timedelta(days=30),
                        document="Custody agreement, client file", body_corporate=True, is_licensee=False, associated=False, recorded_by="a person"))
    s.add(AdviserRegistration(firm_id=firm.id, user_id=w.second.id, version=1, kind="financial_adviser", title="Wealth Adviser",
                              fsp_number="FSP1", document="Engagement letter, HR file", recorded_by="a person"))
    await s.flush()
    before = await counts(s)

    print("\n=== B-803: what the backfill adds ===")
    out = await depth.apply(s)
    await s.flush()
    check("both licences are recorded", (out["licences"], [l.key for l in licences.in_market(firm, "NZ")]), (["nz_fap", "nz_dims"],) * 2)
    filed = nz_licence.on_file(firm)
    check("as a demonstration record that says so, with class 3 and no FSP number invented",
          ("(invented)" in filed["document"], filed["recorded_by"], filed["fap_class"], filed["fsp_number"]), (True, depth.BY, 3, None))
    check("every active mandate is on a track: three on DIMS, three on advice", out["tracks"], {"nz_fap": 3, "nz_dims": 3})
    state = await depth.state(s, firm)
    check("none is left without one, and the closed mandate is not counted", (state["mandates"], state["by_track"]), (6, {"nz_fap": 3, "nz_dims": 3, "none": 0}))
    check("the DIMS mandates are the named ones", sorted(n for n, b in books.items() if dims_gate.on_dims_track(firm, b.mandate)), sorted(depth.DIMS_MANDATES))
    check("the closed mandate has no record", (await s.execute(select(func.count()).select_from(CapacityRecord).where(
        CapacityRecord.mandate_id == closed.mandate.id))).scalar_one(), 0)
    check("a mandate's type is not changed", {str(b.mandate.mandate_type) for b in books.values()}, {"advisory"})

    print("\n=== Each DIMS mandate's five are on file, and the track is open ===")
    gates = {g["mandate"]: g for g in await dims_gate.for_firm(s, firm)}
    check("three DIMS files, all open, none late", ([(g["open"], g["missing"], g["late"]) for g in gates.values()]), [(True, [], [])] * 3)
    check("nine documents, three authorities, and two custodians added beside the one a person recorded",
          (out["dims_documents"], out["authorities"], out["dims_custodians"]), (9, 3, 2))
    kept = await dims_gate.custodian_in_force(s, whetu.mandate.id)
    check("the custodian a person recorded is left as it was", (kept.name, kept.version, kept.recorded_by), ("Southern Custody Limited", 1, "a person"))
    chen = await dims_gate.custodian_in_force(s, books[depth.DIMS_MANDATES[0]].mandate.id)
    check("the invented custodian says it is invented, and is a body corporate other than the licensee",
          ("(invented)" in chen.name, chen.name != firm.name, chen.body_corporate, chen.is_licensee, chen.associated), (True, True, True, False, False))
    authority = investment_authority.view(await investment_authority.in_force(s, books[depth.DIMS_MANDATES[0]].mandate.id))
    check("the authority's types are the model's and each limit is its target plus 15 points",
          (authority["investment_types"], authority["limits"]), (["equity", "fixed_income"], {"equity": {"min": None, "max": 0.65},
                                                                                              "fixed_income": {"min": None, "max": 0.65}}))
    read = await investment_authority.for_mandate(s, firm, books[depth.DIMS_MANDATES[0]].mandate)
    check("the book is read against it as it stands, with nothing adjusted to fit: all in shares, it is outside",
          [f["term"] for f in read["findings"]], ["proportion:equity"])

    print("\n=== The adviser register ===")
    register = await adviser_register.overview(s, firm)
    kinds = {p["name"]: (p.get("kind"), p.get("recorded_by")) for p in register["people"] if p.get("kind")}
    check("the adviser is a financial adviser, the paraplanner a nominated representative, the person's record is left",
          kinds, {"Adviser": ("financial_adviser", depth.BY), "Para": ("nominated_representative", depth.BY), "Second": ("financial_adviser", "a person")})
    para = await adviser_register.in_force(s, w.para.id)
    check("the nominated representative has a scope, labelled as invented, and no adviser's title",
          (para.scope_classes, "(invented)" in para.scope, "adviser" in para.title.lower()), (["fixed_income", "multi_asset"], True, False))
    check("no FSP number is invented for a person", (await adviser_register.in_force(s, w.adviser.id)).fsp_number, None)
    check("the class recorded sits with the register", (await nz_licence.pack(s, firm))["flags"], [])

    print("\n=== The custodian ===")
    check("the firm's own custodian setting is the invented name", (firm.settings["default_custodian"], out["custodian_setting"]), (depth.CUSTODIAN,) * 2)
    record = (await s.execute(select(CustodianAccountRecord).where(CustodianAccountRecord.case_id == opened.id))).scalar_one()
    check("the seeded case that read as opened now has a record behind it, keeping its reference and its day",
          (record.custodian, record.account_reference, record.opened_on, "(invented)" in record.document, out["custodian_accounts"]),
          (depth.CUSTODIAN, "ACC-88213004", depth.firm_time.today(firm, opened.custodian_push_at), True, 1))
    check("the submitted case is left for a person to record", (await s.execute(select(func.count()).select_from(CustodianAccountRecord).where(
        CustodianAccountRecord.case_id == submitted.id))).scalar_one(), 0)

    print("\n=== B-813: the Chen family's KiwiSaver rates and title dates ===")
    await s.refresh(wei)
    await s.refresh(mei)
    check("3% with no temporary reduction recorded is replaced by a rate a member may choose",
          (wei.profile["tax"]["kiwisaver_rate"], mei.profile["tax"]["kiwisaver_rate"], out["tax_inputs"]), (0.04, 0.035, 2))
    check("both properties carry a title registration date", [p.get("title_registered_on") for p in wei.profile["properties"]], ["2025-02-28", "2017-02-10"])
    check("each says it is invented", ({h["by"] for h in wei.profile["nz_tax_inputs"]}, all("(invented)" in h["document"] for h in wei.profile["nz_tax_inputs"])),
          ({depth.BY}, True))
    check("what else was on the profile is kept", (wei.profile["tax"]["pir"], wei.profile["properties"][0]["acquired_on"]), (0.28, "2024-11-15"))

    print("\n=== Everything it wrote is labelled, on the audit log, and nothing was deleted ===")
    mine = [r for model in (CapacityRecord, InvestmentAuthority, DimsCustodian, AdviserRegistration, CustodianAccountRecord, ConsentRecord)
            for r in (await s.execute(select(model).where(model.firm_id == firm.id))).scalars().all() if r.recorded_by == depth.BY]
    doc = lambda r: getattr(r, "document", None) or getattr(r, "source_document", None) or getattr(r, "evidence", None)      # noqa: E731
    check("every record it wrote names an invented document", (len(mine), [type(r).__name__ for r in mine if "(invented)" not in doc(r)]), (6 + 3 + 2 + 2 + 1 + 9, []))
    events = {e: (await s.execute(select(func.count()).select_from(AuditEvent).where(AuditEvent.firm_id == firm.id, AuditEvent.event_type == e))).scalar_one()
              for e in ("nz_licence.recorded", "investment_authority.recorded", "dims_custodian.recorded", "adviser_register.recorded",
                        "custodian_account.recorded", "nz_tax_inputs.recorded", "seed.nz_demo_custodian_set", "seed.nz_demo_depth")}
    check("each is on the audit log", events, {"nz_licence.recorded": 1, "investment_authority.recorded": 3, "dims_custodian.recorded": 2,
                                               "adviser_register.recorded": 2, "custodian_account.recorded": 1, "nz_tax_inputs.recorded": 2,
                                               "seed.nz_demo_custodian_set": 1, "seed.nz_demo_depth": 1})
    after = await counts(s)
    check("no table has fewer rows than before", [t for t in before if after[t] < before[t]], [])
    check("no client's answer was invented and no order placed", (after["trade_consent"], after["order"]), (0, 0))
    check("nothing is left unexplained", out["left"], [])

    print("\n=== A second run changes nothing ===")
    settings = dict(firm.settings)
    again = await depth.apply(s)
    await s.flush()
    check("it reports nothing added", depth.changed(again), False)
    now = await counts(s)
    check("no table gained or lost a row, the audit log included", {t: (after[t], now[t]) for t in after if after[t] != now[t]}, {})
    check("and the firm's settings are as they were", dict(firm.settings), settings)

    print("\n=== The firm still works end to end ===")
    advice = books[ADVICE[0]]
    rec, _ = await propose(w, advice.mandate)
    check("the rebalancer proposes on an advice-track mandate, under the advice licence", (rec.status, rec.payload["licence"]["key"]), ("proposed", "nz_fap"))
    rec = await approve(w, rec)
    check("the adviser's approval places nothing: it waits for the client's answer",
          (rec.status, await orders_of(w, rec), rec.payload["client_consent"]["status"]), ("approved", 0, "awaiting"))
    check("and no answer has been recorded for the client", (await s.execute(select(TradeConsent.status).where(
        TradeConsent.recommendation_id == rec.id))).scalar_one(), "awaiting")
    dims = books[depth.DIMS_MANDATES[1]]
    drec, _ = await propose(w, dims.mandate)
    check("a DIMS mandate's proposal asks for no per-trade answer", (drec.payload["licence"]["key"], drec.payload["licence"]["per_trade_consent"]), ("nz_dims", False))
    drec = await approve(w, drec, who=w.portfolio)
    check("a named person's approval places it, inside the invented authority", (drec.status, await orders_of(w, drec) > 0), ("executed", True))
    check("the opener names the invented custodian for a case with none, and still opens nothing",
          opener.custodian_on_file(firm, submitted), depth.CUSTODIAN)
    ops = ex(w, w.ops)
    view = (await ops.execute("read_custodian_account", {"case_id": str(submitted.id)}))["accounts"][0]
    check("the submitted account stops at submitted, with no custodian's account on file", (view["state"]["state"], view["record"]), ("submitted", None))
    done = await ops.execute("record_custodian_account", {"case_id": str(submitted.id), "custodian": depth.CUSTODIAN, "account_reference": "DEMO-000123",
                                                          "opened_on": w.today.isoformat(), "document": "Demonstration account confirmation (invented)"})
    check("a person's record moves it to open", (done["accounts"][0]["state"]["state"],
                                                 account_states.state_of(submitted, data_complete=True, gates_blocking=False, transfers=[], first_fill=None)["state"]),
          ("open", "open"))
    await s.close()
    await w.db.dispose()


async def untouched() -> None:
    print("\n=== Firms it must not touch ===")
    for label, kw, change in (
            ("a 'demo' firm that is not New Zealand's", {"jurisdiction": "US"}, lambda f: setattr(f, "slug", depth.SLUG)),
            ("a New Zealand 'demo' firm not marked a demonstration", {}, lambda f: (setattr(f, "slug", depth.SLUG), setattr(f, "settings", {}))),
            ("a New Zealand demonstration firm with another slug", {}, lambda f: None)):
        w = await world(licences=None, **kw)
        change(w.firm)
        b = await named_book(w, depth.DIMS_MANDATES[0])
        await w.s.flush()
        before, settings = await counts(w.s), dict(w.firm.settings or {})
        out = await depth.apply(w.s)
        await w.s.flush()
        check(f"{label}: nothing is added", (depth.changed(out), await counts(w.s) == before, dict(w.firm.settings or {}) == settings,
                                             (b.mandate.constraints or {}).get("service_track")), (False, True, True, None))
        await w.s.close()
        await w.db.dispose()


def seed_file() -> None:
    print("\n=== A fresh database gets the same from the seed ===")
    seed = (ROOT / "seed" / "run.py").read_text(encoding="utf-8")
    check("seed/run.py calls the same code", "await nz_demo_depth_backfill.add(s, firm)" in seed, True)
    check("after the onboarding cases it reads", seed.index("await _acquire_onboard(s, firm)") < seed.index("await nz_demo_depth_backfill.add(s, firm)"), True)
    check("the seed gives the Chens no 3% KiwiSaver rate", '"kiwisaver_rate": 0.03,' in seed, False)
    check("and both properties a title registration date", seed.count('"title_registered_on"'), 2)
    check("the invented custodian's name says what it is", ("Demonstration" in depth.CUSTODIAN, "(invented)" in depth.CUSTODIAN), (True, True))


async def seeded() -> None:
    """The real seed, on a fresh database: what the demonstration firm is after it."""
    print("\n=== The seeded firm itself, from seed/run.py on a fresh database ===")
    from app.core.db import SessionLocal, engine
    from app.models.graph import Mandate
    from app.models.tenant import Firm
    from seed import run as seed_run

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await seed_run.seed()
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == depth.SLUG))).scalar_one()
        state = await depth.state(s, firm)
        print(f"  the firm now: {state}")
        check("both licences", state["licences"], ["nz_fap", "nz_dims"])
        check("every active mandate is on a track, three of them on DIMS", (state["by_track"]["none"], state["by_track"]["nz_dims"],
                                                                           state["by_track"]["nz_fap"]), (0, 3, state["mandates"] - 3))
        names = sorted(m.name for m in (await s.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()
                       if dims_gate.on_dims_track(firm, m))
        check("the DIMS mandates are the named three", names, sorted(depth.DIMS_MANDATES))
        gates = await dims_gate.for_firm(s, firm)
        check("each DIMS file is complete and none is late", [(g["mandate"], g["open"], g["missing"], g["late"]) for g in gates],
              [(n, True, [], []) for n in sorted(depth.DIMS_MANDATES)] if [g["mandate"] for g in gates] == sorted(depth.DIMS_MANDATES)
              else [(g["mandate"], True, [], []) for g in gates])
        register = await adviser_register.overview(s, firm)
        kinds = sorted((p["name"], p["kind"]) for p in register["people"] if p.get("kind"))
        check("the adviser register: one financial adviser, one nominated representative", kinds,
              [("Priya Naidu", "nominated_representative"), ("Sophie Tran", "financial_adviser")])
        check("the licence pack raises no flag about the class", (await nz_licence.pack(s, firm))["flags"], [])
        records = (await s.execute(select(CustodianAccountRecord).where(CustodianAccountRecord.firm_id == firm.id))).scalars().all()
        opened = (await s.execute(select(OnboardingCase).where(OnboardingCase.firm_id == firm.id,
                                                               OnboardingCase.custodian_push_status == "active"))).scalars().all()
        check("every seeded case that reads as opened has the custodian's account on record", (len(records), len(records) > 0), (len(opened), True))
        check("under the invented custodian", sorted({r.custodian for r in records}), [depth.CUSTODIAN])
        people = {p.full_name: p.profile for p in (await s.execute(select(Person).where(Person.firm_id == firm.id,
                                                                                         Person.full_name.in_(depth.CHEN_RATES)))).scalars().all()}
        check("B-813: the Chens carry a rate a member may choose and title dates on both properties",
              (people["Wei Chen"]["tax"]["kiwisaver_rate"], people["Mei Chen"]["tax"]["kiwisaver_rate"],
               [p.get("title_registered_on") for p in people["Wei Chen"]["properties"]]), (0.04, 0.035, ["2025-02-28", "2017-02-10"]))
        check("no client's answer is invented by the seed", (await s.execute(select(func.count()).select_from(TradeConsent).where(
            TradeConsent.firm_id == firm.id, TradeConsent.status != "awaiting"))).scalar_one(), 0)
        before = await counts(s)
        again = await depth.apply(s)
        await s.flush()
        check("the backfill on the seeded firm adds nothing", (depth.changed(again), await counts(s) == before), (False, True))
    await engine.dispose()


async def main() -> int:
    seed_file()
    await seeded()
    await deepened()
    await untouched()
    return finish()


if __name__ == "__main__":
    run(main)
