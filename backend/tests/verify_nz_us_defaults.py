"""New Zealand: three places where a US default reached a New Zealand firm.

B-810  The account opener gives a New Zealand case no Schwab stand-in: with no custodian connected nothing is opened,
       and the custodian is what a person recorded, else not on file. The seeded cases name no US custodian, and a
       backfill clears the name on a database seeded before.
B-811  A New Zealand firm is offered the wire alone, and told ACAT, ACH, rollover and 1035 exchange are not available
       for its market. No New Zealand transfer type is made up.
B-815  The IPS draft prints no stored CGT budget for a New Zealand taxpayer. The default gain budget control stays a
       New Zealand firm's, because it is read there for a household taxed elsewhere, and says whom it reaches.

India and the US read as they did. Runs against a throwaway SQLite database.

    python -m tests.verify_nz_us_defaults
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace as N

from sqlalchemy import func, select

from app.agents import custodian_account_opener as opener, ips_drafting, onboarding as onboarding_agent
from app.atlas.base import AgentContext, Subject
from app.aurea_core import india_onboarding as io, rulebook
from app.models.identity import AuditEvent
from app.models.onboarding import OnboardingCase, TransferRequest
from app.models.tenant import Firm
from tests.nz_w1_fixture import check, finish, run, world

US_TYPES = ["acat", "ach", "rollover", "exchange_1035"]


def firm_of(j: str, **settings) -> N:
    return N(id=uuid.uuid4(), jurisdiction=j, settings=settings, base_currency="NZD" if j == "NZ" else "USD", name="F", regulator=None,
             branding={})


def pure() -> None:
    print("\n=== B-811: the transfer types a firm is offered ===")
    nz, us, india = firm_of("NZ"), firm_of("US"), firm_of("IN")
    check("a New Zealand firm is offered the wire alone", [t["value"] for t in io.transfer_types(nz)], ["wire"])
    check("and no US transfer type", [t for t in US_TYPES if t in {x["value"] for x in io.transfer_types(nz)}], [])
    for t in US_TYPES:
        said = io.transfer_refusal(nz, t) or ""
        check(f"{t} is refused for a New Zealand firm, and it says the type is not available for its market",
              ("not available for a New Zealand firm" in said, "wire" in said), (True, True))
    check("a wire is not refused", io.transfer_refusal(nz, "wire"), None)
    check("no New Zealand transfer type is made up, and it says none is set up",
          ("No New Zealand transfer type other than a wire is set up here" in io.transfer_types_not_offered(nz),
           len(io.TRANSFER_TYPES["NZ"])), (True, 1))
    check("a US firm is offered what it was", [t["value"] for t in io.transfer_types(us)], ["acat", "wire", "ach", "rollover", "exchange_1035"])
    check("an Indian firm is offered what it was", [t["value"] for t in io.transfer_types(india)], ["demat", "rtgs_neft", "upi", "cheque"])
    check("and neither is told anything is left out", (io.transfer_types_not_offered(us), io.transfer_types_not_offered(india)), (None, None))
    check("a US firm's refusal reads as it did", io.transfer_refusal(us, "demat"),
          "For this firm a transfer is one of: ACAT (securities) (acat), Wire transfer (wire), ACH (ach), Rollover (rollover), 1035 exchange (exchange_1035).")

    print("\n=== B-810: the custodian on file for a case ===")
    case = lambda name: N(custodian_name=name)      # noqa: E731
    check("a US stand-in's name on a case is not a record", [opener.custodian_on_file(nz, case(n)) for n in ("schwab", "mock_schwab", "Schwab", None)], [None] * 4)
    check("a custodian a person recorded is", opener.custodian_on_file(nz, case("Adminis Custodial Nominees")), "Adminis Custodial Nominees")
    check("else the firm's own setting", opener.custodian_on_file(firm_of("NZ", default_custodian="FNZ Custodians"), case(None)), "FNZ Custodians")
    check("an account opened for a New Zealand case is given no US custodian", onboarding_agent._custodian_for(nz, case(None)), None)
    check("a US firm's default is what it was", onboarding_agent._custodian_for(us, case(None)), "BNY Pershing")
    check("an Indian firm's is still unnamed", onboarding_agent._custodian_for(india, case(None)), None)

    print("\n=== B-815: the default gain budget says whom it reaches at a New Zealand firm ===")
    check("at a New Zealand firm it reaches households taxed elsewhere", list(rulebook.applies_to(nz)), ["default_cgt_budget"])
    check("and says no budget is read for a New Zealand taxpayer",
          rulebook.applies_to(nz)["default_cgt_budget"], "Households taxed outside New Zealand. No gain budget is read for a New Zealand taxpayer.")
    check("elsewhere it reaches everyone, and says nothing", (rulebook.applies_to(us), rulebook.applies_to(india)), ({}, {}))


async def opener_cases() -> None:
    print("\n=== B-810: the opener opens nothing for a New Zealand case ===")
    w = await world(licences=None)
    s, firm = w.s, w.firm
    agent = opener.CustodianAccountOpenerAgent()

    async def drafts(f, case, config=None):
        ctx = AgentContext(session=s, firm=f, run=None, tier=None, guardrails={}, config=config or {},
                           subject=Subject("onboarding_case", case.id, case.prospect_name))
        return ctx, await agent.think(ctx, await agent.sense(ctx))

    bare = OnboardingCase(firm_id=firm.id, prospect_name="Hana Parata", registration_type="individual", status="approved", cip_status="verified", intake={})
    named = OnboardingCase(firm_id=firm.id, prospect_name="Tama Ngata", registration_type="individual", status="approved", cip_status="verified",
                           custodian_name="Adminis Custodial", intake={})
    s.add_all([bare, named])
    await s.flush()
    ctx, out = await drafts(firm, bare)
    d = out[0]
    text = f"{d.title} {d.summary} {d.rationale} {d.payload}"
    check("no account is opened and none is made up", (len(out), d.payload.get("blocked"), d.payload.get("custodian_account_id")), (1, True, None))
    check("it names no US custodian", [w_ for w_ in ("schwab", "Schwab", "SCH-", "Fidelity", "Pershing") if w_ in text], [])
    check("it says no custodian is on file", ("No custodian is on file for this case" in d.rationale, "not on file" in d.summary), (True, True))
    acted = await agent.act(ctx, N(subject_id=bare.id, payload=d.payload, modified_payload=None))
    await s.refresh(bare)
    check("approving it records nothing on the case", (acted["executed"], bare.custodian_name, bare.custodian_account_id, bare.custodian_push_status), (False, None, None, None))
    _, out = await drafts(firm, named)
    check("a custodian a person recorded is named, and still nothing is opened",
          ("Adminis Custodial" in out[0].rationale, out[0].payload.get("blocked"), out[0].payload.get("custodian_on_file")), (True, True, "Adminis Custodial"))
    _, out = await drafts(firm, bare, config={"custodian_provider": "mock_schwab"})
    check("even where the US mock is configured, a New Zealand case gets none", out[0].payload.get("blocked"), True)
    await s.close()
    await w.db.dispose()

    for j, custodian in (("US", "schwab"), ("IN", "simulated_depository")):
        o = await world(licences=None, jurisdiction=j)
        c = OnboardingCase(firm_id=o.firm.id, prospect_name="As before", registration_type="individual", status="approved", cip_status="verified", intake={})
        o.s.add(c)
        await o.s.flush()
        ctx = AgentContext(session=o.s, firm=o.firm, run=None, tier=None, guardrails={}, config={},
                           subject=Subject("onboarding_case", c.id, c.prospect_name))
        opener.narrate = _fallback
        out = await agent.think(ctx, await agent.sense(ctx))
        check(f"{j}: the stand-in it had is the one it has", (out[0].payload.get("custodian_name"), bool(out[0].payload.get("custodian_account_id"))), (custodian, True))
        await o.s.close()
        await o.db.dispose()


async def _fallback(ctx, *, fallback, **k):
    return fallback


async def seeded_and_backfilled() -> None:
    print("\n=== B-810: the seed names no US custodian on a New Zealand case ===")
    from seed import nz_custodian_backfill as backfill
    from seed.run import _acquire_onboard

    w = await world(licences=None)
    s, nz = w.s, w.firm
    nz.slug = "demo"
    await s.flush()
    await _acquire_onboard(s, nz)
    await s.flush()
    cases = (await s.execute(select(OnboardingCase).where(OnboardingCase.firm_id == nz.id))).scalars().all()
    transfers = (await s.execute(select(TransferRequest).where(TransferRequest.firm_id == nz.id))).scalars().all()
    check("it seeds cases and transfers", (len(cases) >= 8, len(transfers) >= 1), (True, True))
    check("no seeded case names Schwab", [c.prospect_name for c in cases if "sch" in f"{c.custodian_name} {c.custodian_account_id}".lower()], [])
    check("no seeded transfer names Schwab", [t.provider_ref for t in transfers if "schwab" in str(t.custodian).lower()], [])
    brennan = next(c for c in cases if c.prospect_name == "The Brennan Family")
    check("the funding-in-flight case still has its account open, with no custodian on file",
          (brennan.custodian_push_status, brennan.custodian_name, bool(brennan.custodian_account_id)), ("active", None, True))
    check("a fresh seed leaves the backfill nothing to do", await backfill.apply(s), {"cases": [], "transfers": 0})
    await s.close()
    await w.db.dispose()

    print("\n=== B-810: the backfill on a database seeded before ===")
    w = await world(licences=None)
    s, nz = w.s, w.firm
    nz.slug = "demo"
    us = Firm(id=uuid.uuid4(), name="US firm", slug="us-other", jurisdiction="US", base_currency="USD", settings={})
    s.add(us)
    await s.flush()
    old = OnboardingCase(firm_id=nz.id, prospect_name="The Brennan Family", registration_type="individual", status="approved",
                         custodian_name="schwab", custodian_account_id="SCH-88213004", custodian_push_status="active", intake={"note": "as seeded"})
    mock = OnboardingCase(firm_id=nz.id, prospect_name="Opened by the mock", registration_type="individual", status="approved",
                          custodian_name="mock_schwab", custodian_account_id="MOCK-SCH-IND-000123", custodian_push_status="active", intake={})
    recorded = OnboardingCase(firm_id=nz.id, prospect_name="Recorded by a person", registration_type="individual", status="approved",
                              custodian_name="Adminis Custodial", custodian_account_id="ADM-1", custodian_push_status="active", intake={})
    theirs = OnboardingCase(firm_id=us.id, prospect_name="A US case", registration_type="individual", status="approved",
                            custodian_name="schwab", custodian_account_id="SCH-1", custodian_push_status="active", intake={})
    s.add_all([old, mock, recorded, theirs])
    await s.flush()
    wire = TransferRequest(firm_id=nz.id, case_id=old.id, transfer_type="wire", direction="in", amount=1_240_000, status="in_transit",
                           provider="mock", provider_ref="WIRE-770123", custodian="schwab")
    kept = TransferRequest(firm_id=nz.id, case_id=recorded.id, transfer_type="wire", direction="in", amount=5_000, status="settled",
                           provider="mock", provider_ref="WIRE-OTHER", custodian="Adminis Custodial")
    us_wire = TransferRequest(firm_id=us.id, case_id=theirs.id, transfer_type="acat", direction="in", amount=1, status="settled",
                              provider="mock", provider_ref="ACAT-1", custodian="schwab")
    s.add_all([wire, kept, us_wire])
    await s.flush()
    out = await backfill.apply(s)
    check("it clears the stand-in on the two cases that carry it, and one transfer", (sorted(out["cases"]), out["transfers"]),
          (["Opened by the mock", "The Brennan Family"], 1))
    check("the name is gone and no custodian is put in its place", (old.custodian_name, mock.custodian_name, wire.custodian), (None, None, None))
    check("the account reference no longer names one", (old.custodian_account_id, mock.custodian_account_id), ("ACC-88213004", "ACC-IND-000123"))
    check("whether the account is open, and what was on the case, are left", (old.custodian_push_status, old.intake, wire.status, wire.provider_ref),
          ("active", {"note": "as seeded"}, "in_transit", "WIRE-770123"))
    check("a custodian a person recorded is left", (recorded.custodian_name, recorded.custodian_account_id, kept.custodian), ("Adminis Custodial", "ADM-1", "Adminis Custodial"))
    check("another firm is not touched", (theirs.custodian_name, theirs.custodian_account_id, us_wire.custodian), ("schwab", "SCH-1", "schwab"))
    check("each change is on the audit log", (await s.execute(select(func.count()).select_from(AuditEvent).where(
        AuditEvent.event_type == "seed.nz_custodian_cleared"))).scalar_one(), 3)
    check("nothing was deleted", ((await s.execute(select(func.count()).select_from(OnboardingCase))).scalar_one(),
                                  (await s.execute(select(func.count()).select_from(TransferRequest))).scalar_one()), (4, 3))
    check("a second run changes nothing", await backfill.apply(s), {"cases": [], "transfers": 0})
    nz.jurisdiction = "US"
    old.custodian_name = "schwab"
    await s.flush()
    check("and it does nothing to a 'demo' firm that is not New Zealand's", (await backfill.apply(s), old.custodian_name), ({"cases": [], "transfers": 0}, "schwab"))
    await s.close()
    await w.db.dispose()


async def gain_budget() -> None:
    print("\n=== B-815: the IPS draft prints no CGT budget for a New Zealand taxpayer ===")
    seen: list[str] = []

    async def capture(ctx, *, prompt, fallback, **k):
        seen.append(prompt)
        return fallback

    ips_drafting.narrate = capture

    def brain(jurisdiction: str | None):
        return {"household": {"id": str(uuid.uuid4()), "name": "Test household", "values": {"jurisdiction": jurisdiction} if jurisdiction else {}},
                "persons": [{"id": "p", "full_name": "A Person", "profile": {"tax": {"pir": 0.28}}}], "entities": [], "goals": [],
                "mandates": [{"id": str(uuid.uuid4()), "name": "M", "suitability": {"risk_profile": "balanced"},
                              "constraints": {"cgt_budget": 15000, "liquidity_reserve": "6 months"}}],
                "accounts": [], "totals": {"total_value": 500000, "by_asset_class": {"equity": 500000}}}

    async def draft(firm, b):
        seen.clear()
        ctx = N(firm=firm, session=None, run=None, config={}, subject=None)
        hid = b["household"]["id"]
        out = await ips_drafting.IPSDraftingAgent().think(ctx, {"brains": [b], "assessed": {hid: "No scored questionnaire on file"},
                                                                "policies": {hid: "No targets on file"}})
        return out[0], seen[0]

    nz, us = firm_of("NZ"), firm_of("US")
    d, prompt = await draft(nz, brain(None))
    check("a New Zealand household's draft is given no CGT budget line", ("CGT budget" in prompt, "15000" in prompt, "15,000" in prompt), (False, False, False))
    check("and the proposal carries none", d.payload["rrttllu"]["cgt_budget"], None)
    check("its tax situation is still there", "PIR 28%" in prompt, True)
    d, prompt = await draft(us, brain(None))
    check("a US household's draft prints the budget as it did", ("CGT budget: 15000" in prompt, d.payload["rrttllu"]["cgt_budget"]), (True, 15000))
    d, prompt = await draft(nz, brain("US"))
    check("a household taxed in the US at a New Zealand firm keeps its budget", ("CGT budget: 15000" in prompt, d.payload["rrttllu"]["cgt_budget"]), (True, 15000))
    d, prompt = await draft(us, brain("NZ"))
    check("a household taxed in New Zealand at a US firm is given none", ("CGT budget" in prompt, d.payload["rrttllu"]["cgt_budget"]), (False, None))

    print("\n=== B-815: the control stays a New Zealand firm's, and says whom it reaches ===")
    from app.core import foundation

    w = await world(licences=None)
    shown = {x["key"]: x for x in (await rulebook.for_firm(w.s, w.firm))["settings"]}
    check("the control is still listed for a New Zealand firm, because it is read there", "default_cgt_budget" in shown, True)
    check("with whom it reaches", shown["default_cgt_budget"].get("applies_to"),
          "Households taxed outside New Zealand. No gain budget is read for a New Zealand taxpayer.")
    check("no other control carries a reach", [k for k, x in shown.items() if "applies_to" in x], ["default_cgt_budget"])
    p = rulebook.prepare_setting(w.firm, role=w.compliance.role, key="default_cgt_budget", value=20000, reason="Firm policy")
    check("its Confirm card is told whom it reaches", p.get("applies_to"), shown["default_cgt_budget"]["applies_to"])
    out = await _set(w, "default_cgt_budget", 20000)
    check("compliance still sets it", [x["value"] for x in out["settings"] if x["key"] == "default_cgt_budget"], [20000.0])
    check("a household taxed elsewhere at that firm reads it",
          await foundation.default_gain_budget(w.s, w.firm, "drift_rebalancing", foundation.policy(w.firm), indian_household=False), 20000.0)
    await w.s.close()
    await w.db.dispose()
    for j in ("US", "IN"):
        o = await world(licences=None, jurisdiction=j)
        listed = {x["key"]: x for x in (await rulebook.for_firm(o.s, o.firm))["settings"]}
        check(f"{j}: the control is listed as it was, with no reach named", ("default_cgt_budget" in listed, "applies_to" in listed["default_cgt_budget"]), (True, False))
        out = await _set(o, "default_cgt_budget", 20000)
        check(f"{j}: and still set by compliance", [x["value"] for x in out["settings"] if x["key"] == "default_cgt_budget"], [20000.0])
        await o.s.close()
        await o.db.dispose()


async def _set(w, key, value):
    return await rulebook.set_setting(w.s, w.firm, actor=w.compliance, key=key, value=value, reason="Firm policy")


async def main() -> int:
    pure()
    await opener_cases()
    await seeded_and_backfilled()
    await gain_budget()
    return finish()


if __name__ == "__main__":
    run(main)
