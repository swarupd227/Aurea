"""New Zealand: the licence decides what happens to a trade, and an adviser's approval is not a client's answer.

B-725  A New Zealand firm's licences (a financial advice provider licence, a DIMS licence) are recorded by its
       administrator behind a Confirm card; each mandate sits on the advice track or the DIMS track; the licence caps
       the tier every agent reads; the citations are law figures that say whether the page was read.
B-726  On the advice track an approval places nothing: the orders wait for the client's answer to those exact orders,
       a person records it from the evidence, `act()` asks again, and a direct order is refused. The stricter reading
       of s 432A(2), named as waiting on counsel.

And nothing changes elsewhere: an Indian firm reads no New Zealand licence, a New Zealand firm no Indian one, and a
firm with no licence on file is untouched.

Runs against a throwaway SQLite database; the model and the research store are stubbed.

    python -m tests.verify_nz_licences
"""
from __future__ import annotations

import asyncio
import sys
import uuid

from sqlalchemy import func, select

from app.agents import drift_rebalancing as drift
from app.atlas import runtime
from app.atlas.base import AgentContext, Subject
from app.aurea_core import consent, law_figures, licences, nz_licence
from app.core.tools import CLIENT_TOOLS, TOOLS, ToolChangeState
from app.models.consent import TradeConsent
from app.models.enums import AgentKey, AutonomyTier, UserRole
from app.models.graph import Mandate
from app.models.identity import AuditEvent
from app.models.tenant import AutonomyPolicy, Firm
from app.provenance import policy
from tests.nz_w1_fixture import approve, book, check, dims_papers, ex, finish, orders_of, propose, refused, run, world

NZ_TOOLS = ("read_nz_licence", "record_nz_licences", "read_dims_file", "record_dims_custodian", "record_investment_authority",
            "read_limit_breaks", "record_limit_report", "read_adviser_register", "record_adviser_registration")


def pure() -> None:
    print("\n=== B-725: the licences and their law ===")
    fap, dims = licences.LICENCES["nz_fap"], licences.LICENCES["nz_dims"]
    check("the advice track asks the client about every trade", (fap.may_execute, fap.per_trade_consent), (True, True))
    check("the DIMS track does not", (dims.may_execute, dims.per_trade_consent), (True, False))
    check("neither reaches tier 3", (fap.max_tier, dims.max_tier), (AutonomyTier.TIER_2, AutonomyTier.TIER_2))
    check("both are New Zealand's", (fap.market, dims.market), ("NZ", "NZ"))
    check("every Indian licence is still India's", sorted({l.market for k, l in licences.LICENCES.items() if not k.startswith("nz_")}), ["IN"])
    for key in ("nz_fmc_licensed_services", "nz_fmc_who_may_advise", "nz_fmc_dims_meaning"):
        f = law_figures.get(key, law_figures.VERSIONS[key][0].as_of)
        check(f"{key} is cited from the Act, read on the page", ("Financial Markets Conduct Act 2013" in f.source, "read on the page" in f.source), (True, True))
    cls = law_figures.get("nz_fap_licence_classes", law_figures.VERSIONS["nz_fap_licence_classes"][0].as_of)
    check("the licence classes say they are an FMA excerpt whose page was not opened",
          ("FMA excerpt" in cls.source, "page not opened" in cls.source, "read on the page" in cls.source), (True, True, False))
    check("the citations name ss 388, 431F and 432A",
          all(any(sec in law_figures.get(k, cls.as_of).source for k in licences.NZ_LAW["nz_fap"] + licences.NZ_LAW["nz_dims"])
              for sec in ("388", "431F", "432A")), True)

    print("\n=== A licence governs only in its own market ===")
    from types import SimpleNamespace as N

    held = lambda j, keys: [l.key for l in licences.held(N(jurisdiction=j, settings={"licences": keys}))]      # noqa: E731
    check("an Indian firm with both recorded reads India's only", held("IN", ["investment_adviser", "nz_fap"]), ["investment_adviser"])
    check("a New Zealand firm reads its own", held("NZ", ["nz_fap", "nz_dims"]), ["nz_fap", "nz_dims"])
    check("a US firm reads no New Zealand licence", held("US", ["nz_dims"]), [])
    check("a firm with none on file is not capped", licences.cap(N(jurisdiction="NZ", settings={}), AutonomyTier.TIER_3), AutonomyTier.TIER_3)

    print("\n=== The tools ===")
    for key in NZ_TOOLS:
        tool = TOOLS.get(key)
        gated = key.startswith("record_")
        check(f"{key} exists and {'pauses for Confirm' if gated else 'reads only'}",
              tool is not None and tool.change_state == (ToolChangeState.PAUSE_FOR_CONFIRMATION if gated else ToolChangeState.NO), True)
        check(f"{key} is not a client's", key in CLIENT_TOOLS or (tool is not None and UserRole.CLIENT in tool.roles_required), False)
    check("only the administrator records the firm's licences", TOOLS["record_nz_licences"].roles_required, {UserRole.ADMIN})
    text = " ".join(TOOLS[k].description + (TOOLS[k].confirmation or "") for k in NZ_TOOLS)
    check("no tool says Aurea or claims compliance", [w for w in ("Aurea", "is compliant", "fully compliant") if w.lower() in text.lower()], [])


async def recording() -> None:
    print("\n=== B-725: the administrator records the licences, behind a Confirm card ===")
    w = await world(licences=None)
    s, firm = w.s, w.firm
    b = await book(w, "Tane")
    check("with nothing on file no licence applies", ([l.key for l in licences.held(firm)], licences.track_for(firm, b.mandate)), ([], None))
    s.add(AutonomyPolicy(firm_id=firm.id, agent_key=AgentKey.DRIFT_REBALANCING, mandate_type=None, tier=AutonomyTier.TIER_3))
    await s.flush()
    tier, _ = await policy.resolve_tier(s, firm.id, AgentKey.DRIFT_REBALANCING, None)
    check("and a policy of tier 3 reads tier 3", tier, AutonomyTier.TIER_3)
    read = await ex(w, w.adviser).execute("read_nz_licence", {})
    check("the read says none is on file", (read["applies"], read["held"], "No New Zealand licence is on file" in read["message"]), (True, [], True))

    terms = {"licences": ["nz_fap", "nz_dims"], "fap_class": 2, "fsp_number": "FSP123456",
             "document": "FMA licence letter, compliance drive", "reason": "Licence granted; recorded from the FMA's letter"}
    await refused("an adviser cannot record the firm's licences", ex(w, w.adviser).preview_change("record_nz_licences", terms), "administrator")
    await refused("compliance cannot either", ex(w, w.compliance).execute("record_nz_licences", terms), "administrator")
    admin = ex(w, w.admin)
    await refused("a licence that is not New Zealand's is refused", admin.preview_change("record_nz_licences", {**terms, "licences": ["investment_adviser"]}), "not a New Zealand licence")
    await refused("a class outside 1 to 3 is refused", admin.preview_change("record_nz_licences", {**terms, "fap_class": 4}), "class 1, 2 or 3")
    await refused("a class with no FAP licence is refused", admin.preview_change("record_nz_licences", {**terms, "licences": ["nz_dims"]}), "class is recorded with")
    await refused("no document is refused", admin.preview_change("record_nz_licences", {**terms, "document": ""}), "document")
    await refused("no reason is refused", admin.preview_change("record_nz_licences", {**terms, "reason": ""}), "reason")
    card = await admin.preview_change("record_nz_licences", terms)
    labels = {r["label"]: r["value"] for r in card["rows"]}
    check("the card shows what is on file now and what will be", (labels.get("On file now"), "Financial advice provider" in labels.get("Licences held", "")), ("None", True))
    check("and that the class is from an FMA excerpt", "FMA excerpt" in labels.get("FAP licence class", ""), True)
    check("the card wrote nothing", ((firm.settings or {}).get("licences"), (await s.execute(select(func.count()).select_from(AuditEvent))).scalar_one()), (None, 0))
    done = await admin.execute("record_nz_licences", terms)
    check("confirmed, the licences are on file", (done["held"], done["fap_class"], done["fsp_number"]), (["nz_fap", "nz_dims"], 2, "FSP123456"))
    audit = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "nz_licence.recorded"))).scalars().all()
    check("with its reason on the audit log", [(a.actor_email, a.detail["reason"]) for a in audit], [(w.admin.email, terms["reason"])])
    await refused("recording the same again changes nothing", admin.preview_change("record_nz_licences", terms), "Nothing changes")
    tier, _ = await policy.resolve_tier(s, firm.id, AgentKey.DRIFT_REBALANCING, None)
    check("the licence now caps the tier every agent reads", tier, AutonomyTier.TIER_2)
    check("a mandate with no track recorded is held to the strictest: the advice track", licences.track_for(firm, b.mandate).key, "nz_fap")

    view = await ex(w, w.compliance).execute("read_nz_licence", {})
    check("the view names both licences", [l["key"] for l in view["licences"]], ["nz_fap", "nz_dims"])
    check("and says the advice track's rule waits on counsel, and that the tier is a design choice",
          (any("counsel" in n and "432A(2)" in n for n in view["notes"]), any("platform's design" in n for n in view["notes"])), (True, True))
    check("and which sources were read on the page",
          sorted({(x["key"], x["read_on_page"]) for x in view["sources"] if x["key"] in ("nz_fap_licence_classes", "nz_fmc_licensed_services")}),
          [("nz_fap_licence_classes", False), ("nz_fmc_licensed_services", True)])
    check("it never says the firm complies", "does not say the firm complies" in view["message"], True)
    overview = await licences.overview(s, firm)
    check("the shared licence view carries New Zealand's section and none of India's",
          ("nz" in overview, "pre_advice" in overview, "fee_caps" in overview), (True, False, False))

    print("\n=== The track is recorded from the signed agreement (the capacity register) ===")
    await refused("an adviser does not record a mandate's track", ex(w, w.adviser).preview_change("record_capacity", {
        "mandate_id": str(b.mandate.id), "capacity": "nz_dims", "agreement_signed_on": w.today.isoformat(), "document": "Client agreement, file"}))
    out = await ex(w, w.compliance).execute("record_capacity", {
        "mandate_id": str(b.mandate.id), "capacity": "nz_dims", "agreement_signed_on": w.today.isoformat(), "document": "Client agreement, file"})
    await s.refresh(b.mandate)
    check("compliance records it, and the mandate is on the DIMS track", (out["capacity"], licences.track_for(firm, b.mandate).key), ("nz_dims", "nz_dims"))
    await refused("an Indian capacity is refused on a New Zealand firm", ex(w, w.compliance).preview_change("record_capacity", {
        "mandate_id": str(b.mandate.id), "capacity": "investment_adviser", "agreement_signed_on": w.today.isoformat(),
        "document": "Client agreement, file", "reason": "test"}))
    await s.close()
    await w.db.dispose()

    print("\n=== Not for another market ===")
    us = await world(licences=None, jurisdiction="US")
    await refused("a US firm's administrator cannot record a New Zealand licence", ex(us, us.admin).preview_change("record_nz_licences", terms), "firm in New Zealand")
    read = await ex(us, us.adviser).execute("read_nz_licence", {})
    check("and the read says it does not apply", read["applies"], False)
    await us.s.close()
    await us.db.dispose()


async def advice_track() -> None:
    print("\n=== B-726: on the advice track an approval places nothing ===")
    w = await world()
    s, firm = w.s, w.firm
    b = await book(w, "Aroha", track="nz_fap")
    rec, _ = await propose(w, b.mandate)
    check("the proposal says which licence it is under", (rec.payload["licence"]["key"], rec.payload["licence"]["per_trade_consent"]), ("nz_fap", True))
    rec = await approve(w, rec)
    check("approved by the adviser", rec.status, "approved")
    check("no order was placed", await orders_of(w, rec), 0)
    state = rec.payload["client_consent"]
    check("it waits for the client, for these exact orders", (state["status"], len(state["orders"])), ("awaiting", len(rec.payload["order_set"])))
    row = (await s.execute(select(TradeConsent).where(TradeConsent.recommendation_id == rec.id))).scalar_one()
    check("bound to the order set by its digest", (row.status, row.order_digest == consent.digest(rec.payload["order_set"])), ("awaiting", True))
    view = await ex(w, w.adviser).execute("read_nz_licence", {})
    check("it shows as waiting for a client", [c["recommendation_id"] for c in view["awaiting_consent"]], [str(rec.id)])

    again = await runtime.run_agent(s, firm=firm, agent_key=AgentKey.DRIFT_REBALANCING, subject=Subject("mandate", b.mandate.id, b.mandate.name), trigger="manual")
    from app.models.governance import Recommendation

    check("while it waits the agent raises no second set", (await s.execute(
        select(func.count()).select_from(Recommendation).where(Recommendation.run_id == again.id))).scalar_one(), 0)
    ctx = AgentContext(session=s, firm=firm, run=None, tier=None, guardrails={}, config={}, subject=Subject("mandate", b.mandate.id, b.mandate.name))
    out = await drift.DriftRebalancingAgent().act(ctx, rec)
    check("act() asks again and places nothing", (out["executed"], await orders_of(w, rec)), (False, 0))

    print("\n=== A person records the client's answer, from the evidence ===")
    answer = {"recommendation_id": str(rec.id), "given": True, "channel": "email", "evidence_ref": "Email of 27 Dec, client file"}
    await refused("operations does not record a client's answer", ex(w, w.ops).execute("record_client_consent", answer))
    check("no client holds the tool", UserRole.CLIENT in TOOLS["record_client_consent"].roles_required, False)
    await refused("an answer with no evidence is refused", ex(w, w.adviser).execute("record_client_consent", {**answer, "evidence_ref": ""}))
    check("still nothing placed", await orders_of(w, rec), 0)
    done = await ex(w, w.adviser).execute("record_client_consent", answer)
    await s.refresh(rec)
    check("a yes places the orders, once", (rec.status, await orders_of(w, rec) > 0, done["client_consent"]["status"]), ("executed", True, "given"))
    placed = await orders_of(w, rec)
    await refused("a second answer is refused", ex(w, w.adviser).execute("record_client_consent", answer))
    check("and places nothing more", await orders_of(w, rec), placed)

    print("\n=== A no closes it; changed orders are not the orders consented to ===")
    c = await book(w, "Mere", track="nz_fap")
    r2, _ = await propose(w, c.mandate)
    r2 = await approve(w, r2)
    await ex(w, w.adviser).execute("record_client_consent", {"recommendation_id": str(r2.id), "given": False, "channel": "recorded_call",
                                                              "evidence_ref": "Call recording 27 Dec"})
    await s.refresh(r2)
    check("a no places nothing", (await orders_of(w, r2), r2.payload["client_consent"]["status"]), (0, "declined"))
    d = await book(w, "Hemi", track="nz_fap")
    r3, _ = await propose(w, d.mandate)
    r3 = await approve(w, r3)
    r3.payload = {**r3.payload, "order_set": [{**o, "quantity": o["quantity"] + 1} for o in r3.payload["order_set"]]}
    await s.flush()
    why = await consent.blocked(s, firm=firm, rec=r3)
    check("orders changed after the ask are not placed on the old answer", bool(why), True)

    print("\n=== A direct order on the advice track is refused; the DIMS track is not held by consent ===")
    order = {"mandate_id": str(b.mandate.id), "account_id": str(b.account.id), "orders": [{"symbol": b.fi.symbol, "side": "buy", "quantity": 1}],
             "reason": "Client asked"}
    await refused("a direct order on the advice track is refused", ex(w, w.adviser).preview_change("execute_orders", order), "consent")
    e = await book(w, "Wiremu", track="nz_dims")
    await dims_papers(w, e)
    r4, _ = await propose(w, e.mandate)
    check("the DIMS proposal says no per-trade consent", (r4.payload["licence"]["key"], r4.payload["licence"]["per_trade_consent"]), ("nz_dims", False))
    r4 = await approve(w, r4, who=w.portfolio)
    check("a named person's approval places the orders", (r4.status, await orders_of(w, r4) > 0), ("executed", True))
    check("and no consent is asked", (await s.execute(select(TradeConsent).where(TradeConsent.recommendation_id == r4.id))).scalar_one_or_none(), None)

    print("\n=== The stricter reading is named where it is built ===")
    src = " ".join(((licences.__doc__ or "") + (nz_licence.__doc__ or "")).split())
    check("the code says it is the stricter reading and waits on counsel (L1, s 432A(2))",
          all(t in src for t in ("stricter reading", "432A(2)", "L1", "counsel")), True)
    await s.close()
    await w.db.dispose()


async def india_untouched() -> None:
    print("\n=== India reads as it did ===")
    w = await world(licences=None, jurisdiction="IN")
    firm = w.firm
    firm.settings = {**firm.settings, "licences": ["investment_adviser", "pms_discretionary"]}
    await w.s.flush()
    check("an Indian firm's licences", [l.key for l in licences.held(firm)], ["investment_adviser", "pms_discretionary"])
    check("its ceiling", licences.ceiling(firm), AutonomyTier.TIER_2)
    m = Mandate(id=uuid.uuid4(), firm_id=firm.id, name="x", mandate_type="advisory", constraints={})
    check("its strictest default", licences.track_for(firm, m).key, "investment_adviser")
    described = licences.describe(licences.LICENCES["investment_adviser"])
    check("a described licence carries the keys it always did",
          sorted(described), ["citation", "fund_plans", "key", "max_tier", "may_execute", "name", "per_trade_consent"])
    overview = await licences.overview(w.s, firm)
    check("its licence view has India's sections and not New Zealand's", ("pre_advice" in overview, "nz" in overview), (True, False))
    from app.aurea_core import consents

    check("it is offered no New Zealand consent kind", [k for k in consents.kinds_for(firm) if k.startswith("nz_")], [])
    await w.s.close()
    await w.db.dispose()


async def main() -> int:
    pure()
    await recording()
    await advice_track()
    await india_untouched()
    return finish()


if __name__ == "__main__":
    run(main)
