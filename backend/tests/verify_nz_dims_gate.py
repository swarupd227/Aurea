"""New Zealand: the DIMS track opens only with five things on file, each recorded by a person from a document (B-727).

The client agreement, the written investment authority, the investment proposal, the service disclosure statement and
a custodian that is a body corporate other than the licensee. Until all five are on file a book-moving approval is
refused naming what is missing, a direct order is refused, and `act()` places nothing. Nothing is invented: not on file
reads "not on file", and the gate never says the firm complies.

Runs against a throwaway SQLite database; the model and the research store are stubbed.

    python -m tests.verify_nz_dims_gate
"""
from __future__ import annotations

import asyncio
import sys
from datetime import timedelta

from sqlalchemy import func, select

from app.agents import drift_rebalancing as drift
from app.atlas import runtime
from app.atlas.base import AgentContext, Subject
from app.aurea_core import consents, dims_gate, law_figures, pre_advice
from app.models.consent_registry import ConsentRecord
from app.models.enums import HumanAction
from app.models.identity import AuditEvent
from app.models.nz_dims import DimsCustodian, InvestmentAuthority
from tests.nz_w1_fixture import DIMS_KINDS, approve, book, check, dims_papers, ex, finish, orders_of, propose, refused, run, world

FIVE = ["Client agreement", "Investment authority", "Investment proposal", "Service disclosure statement", "Custodian"]


def pure() -> None:
    print("\n=== The five and their law ===")
    check("the gate asks for five things, in order", [label for _, label, _, _ in dims_gate.ITEMS], FIVE)
    for _, label, _, figure in dims_gate.ITEMS:
        f = law_figures.get(figure, law_figures.VERSIONS[figure][0].as_of)
        check(f"{label} is cited from the Act or regulations, read on the page",
              ("Financial Markets Conduct" in f.source, "read on the page" in f.source), (True, True))
    check("the citation names ss 430, 431, 437, 445 and regs 204 to 206, 226",
          all(t in dims_gate.CITATION for t in ("430", "431", "437", "445", "204 to 206", "226")), True)
    state = dims_gate.custodian_state
    check("a body corporate other than the licensee counts", state(True, False, False, None)[0], "on_file")
    check("the licensee itself does not", state(True, True, False, None)[0], "not_met")
    check("a custodian not recorded as a body corporate does not", state(False, False, False, None)[0], "not_met")
    check("an associated person does not without the licence condition", state(True, False, True, None)[0], "not_met")
    check("and does with it on file", state(True, False, True, "Licence condition 7, FMA letter")[0], "on_file")


async def gate() -> None:
    w = await world()
    s, firm = w.s, w.firm
    b = await book(w, "Ngata", track="nz_dims")
    adviser, ops = ex(w, w.adviser), ex(w, w.ops)

    print("\n=== Nothing on file: the track is not open ===")
    st = await dims_gate.status(s, firm, b.mandate)
    check("all five read not on file", (st["open"], st["missing"], {i["state"] for i in st["items"]}), (False, FIVE, {"not_on_file"}))
    rec, _ = await propose(w, b.mandate)
    check("the rebalancer still proposes", rec is not None and rec.status == "proposed", True)
    await refused("approving is refused, naming every one", approve(w, rec, who=w.portfolio), "Not on file: " + "; ".join(FIVE),
                  kinds=(pre_advice.PreAdviceError,))
    await s.refresh(rec)
    check("the proposal is left for a person, with nothing placed", (rec.status, await orders_of(w, rec)), ("proposed", 0))
    await refused("a direct order is refused too", adviser.preview_change("execute_orders", {
        "mandate_id": str(b.mandate.id), "account_id": str(b.account.id), "reason": "Client asked",
        "orders": [{"symbol": b.fi.symbol, "side": "buy", "quantity": 1}]}), "DIMS track is not open")
    read = await adviser.execute("read_dims_file", {"mandate_id": str(b.mandate.id)})
    check("the read shows the five as not on file and says it does not mean none exists",
          ([i["state"] for i in read["mandates"][0]["items"]], "Not on file does not mean" in read["message"]), (["not_on_file"] * 5, True))

    print("\n=== Each is recorded by a person, from its document, behind a Confirm card ===")
    day = (w.today - timedelta(days=20)).isoformat()
    doc = {"household_id": str(b.household.id), "given_by": b.person.full_name, "method": "signed_form",
           "evidence": "Signed onboarding pack, client file", "given_on": day}
    await refused("a DIMS client agreement is not recorded as given by email", adviser.preview_change(
        "record_consent", {**doc, "kind": "nz_dims_client_agreement", "method": "email"}))
    for kind in DIMS_KINDS:
        card = await adviser.preview_change("record_consent", {**doc, "kind": kind})
        check(f"{kind}: the card writes nothing", (bool(card and card.get("rows")), (await s.execute(
            select(func.count()).select_from(ConsentRecord).where(ConsentRecord.kind == kind))).scalar_one()), (True, 0))
        await adviser.execute("record_consent", {**doc, "kind": kind})
    st = await dims_gate.status(s, firm, b.mandate)
    check("three on file; the authority and the custodian still missing", st["missing"], ["Investment authority", "Custodian"])

    authority = {"mandate_id": str(b.mandate.id), "granted_on": day, "document": "Signed investment authority, client file",
                 "investment_types": ["equity", "fixed_income"], "limits": {"equity": {"max": 0.7}}}
    await refused("operations does not record an investment authority", ops.preview_change("record_investment_authority", authority), "adviser or the portfolio team")
    card = await adviser.preview_change("record_investment_authority", authority)
    check("the authority's card writes nothing", (bool(card["rows"]), (await s.execute(select(func.count()).select_from(InvestmentAuthority))).scalar_one()), (True, 0))
    out = await adviser.execute("record_investment_authority", authority)
    check("recorded, and only the custodian is missing", out["mandates"][0]["missing"], ["Custodian"])

    custodian = {"mandate_id": str(b.mandate.id), "name": "Southern Custody Limited", "appointed_on": day,
                 "document": "Custody agreement, client file", "body_corporate": True, "is_licensee": False}
    await refused("a paraplanner does not record a custodian", ex(w, w.para).preview_change("record_dims_custodian", custodian), "adviser, the portfolio team or operations")
    await refused("the firm's own name as someone other than the licensee is refused", ops.preview_change(
        "record_dims_custodian", {**custodian, "name": firm.name}), "own name")
    await refused("whether it is a body corporate must be said", ops.preview_change(
        "record_dims_custodian", {**custodian, "body_corporate": None}), "body corporate")
    await refused("a future appointment is refused", ops.preview_change(
        "record_dims_custodian", {**custodian, "appointed_on": (w.today + timedelta(days=3)).isoformat()}), "future")

    print("\n=== A custodian that is the licensee does not open the track ===")
    own = await ops.execute("record_dims_custodian", {**custodian, "name": firm.name, "is_licensee": True})
    check("it is recorded, and does not count", (own["custodian"]["is_licensee"], own["mandates"][0]["open"],
                                                 [i["state"] for i in own["mandates"][0]["items"] if i["key"] == "custodian"]), (True, False, ["not_met"]))
    await refused("approving is still refused, and says why", approve(w, rec, who=w.portfolio), "recorded as the licensee itself",
                  kinds=(pre_advice.PreAdviceError,))
    await refused("a custodian is recorded again only with a reason", ops.preview_change("record_dims_custodian", custodian), "say why")
    card = await ops.preview_change("record_dims_custodian", {**custodian, "reason": "Custody moved to an independent custodian"})
    labels = {r["label"]: r["value"] for r in card["rows"]}
    check("the card shows what is on record and whether the new one counts",
          (labels.get("On record"), labels.get("Counts toward the DIMS file")), (firm.name, "Yes"))
    done = await ops.execute("record_dims_custodian", {**custodian, "reason": "Custody moved to an independent custodian"})
    check("the earlier record is kept, not edited", [(c.version, c.name) for c in (await s.execute(
        select(DimsCustodian).where(DimsCustodian.mandate_id == b.mandate.id).order_by(DimsCustodian.version))).scalars().all()],
        [(1, firm.name), (2, "Southern Custody Limited")])
    check("with all five on file the track is open", (done["mandates"][0]["open"], done["mandates"][0]["missing"]), (True, []))
    check("each record is on the audit log", (await s.execute(select(func.count()).select_from(AuditEvent).where(
        AuditEvent.event_type.in_(("dims_custodian.recorded", "investment_authority.recorded"))))).scalar_one(), 3)

    print("\n=== Open: a named person's approval places the orders ===")
    rec = await approve(w, rec, who=w.portfolio)
    note = str((rec.payload or {}).get("execution_result") or "")
    check("the set proposed before the authority was recorded is not placed on it",
          (await orders_of(w, rec), "investment authority version 1 has been recorded since" in note), (0, True))
    fresh, _ = await propose(w, b.mandate)
    check("a fresh set is stamped with the authority in force", (fresh.payload.get("authority") or {}).get("version"), 1)
    fresh = await approve(w, fresh, who=w.portfolio)
    check("approved and placed", (fresh.status, await orders_of(w, fresh) > 0), ("executed", True))

    print("\n=== A document withdrawn, or dated after the authority ===")
    c = await book(w, "Parata", track="nz_dims")
    await dims_papers(w, c)
    rec2, _ = await propose(w, c.mandate)
    await adviser.execute("record_consent", {"household_id": str(c.household.id), "kind": "nz_dims_service_disclosure", "status": "withdrawn",
                                             "given_by": c.person.full_name, "method": "signed_form", "evidence": "Superseded statement, client file"})
    st = await dims_gate.status(s, firm, c.mandate)
    check("a withdrawn statement is not on file", st["missing"], ["Service disclosure statement"])
    ctx = AgentContext(session=s, firm=firm, run=None, tier=None, guardrails={}, config={}, subject=Subject("mandate", c.mandate.id, c.mandate.name))
    out = await drift.DriftRebalancingAgent().act(ctx, rec2)
    check("act() asks again and places nothing", (out["executed"], "DIMS track is not open" in out["note"], await orders_of(w, rec2)), (False, True, 0))
    out = await runtime.decide(s, firm=firm, recommendation=rec2, action=HumanAction.DISMISS, actor_id=w.portfolio.id, actor_label=w.portfolio.email)
    check("dismissing stays open to a person", out.status, "dismissed")
    await adviser.execute("record_consent", {"household_id": str(c.household.id), "kind": "nz_dims_service_disclosure",
                                             "given_by": c.person.full_name, "method": "email", "evidence": "Email of today, client file",
                                             "given_on": w.today.isoformat()})
    st = await dims_gate.status(s, firm, c.mandate)
    check("given again after the authority, it is on file and named as late, not refused", (st["open"], st["late"]), (True, ["Service disclosure statement"]))

    print("\n=== Only the DIMS track is held ===")
    d = await book(w, "Advice only", track="nz_fap")
    check("a mandate on the advice track is not held by the gate", await dims_gate.mandate_refusal(s, firm, d.mandate), None)
    st = await dims_gate.status(s, firm, d.mandate)
    check("and its status says the gate does not apply", (st["applies"], st["open"]), (False, None))
    view = await ex(w, w.compliance).execute("read_nz_licence", {})
    check("the firm's view lists the DIMS mandates and which are open",
          sorted((m["mandate"], m["open"]) for m in view["dims"]), [("Ngata mandate", True), ("Parata mandate", True)])
    await s.close()
    await w.db.dispose()


async def elsewhere() -> None:
    print("\n=== Not for a firm without the licence, or in another market ===")
    w = await world(licences=["nz_fap"])
    b = await book(w, "No DIMS", track="nz_dims")
    check("a mandate marked DIMS at a firm with no DIMS licence falls to the firm's own track, and is not held by this gate",
          await dims_gate.mandate_refusal(w.s, w.firm, b.mandate), None)
    await refused("no custodian is recorded there", ex(w, w.ops).preview_change("record_dims_custodian", {
        "mandate_id": str(b.mandate.id), "name": "X Custody Ltd", "appointed_on": w.today.isoformat(), "document": "Custody agreement",
        "body_corporate": True, "is_licensee": False}), "holds a DIMS licence")
    await w.s.close()
    await w.db.dispose()
    for j in ("US", "IN", "UK"):
        o = await world(licences=None, jurisdiction=j)
        b = await book(o, "Other")
        check(f"{j}: the consent registry offers no DIMS kind", [k for k in consents.kinds_for(o.firm) if k.startswith("nz_")], [])
        await refused(f"{j}: a DIMS document is not recorded", ex(o, o.adviser).preview_change("record_consent", {
            "household_id": str(b.household.id), "kind": "nz_dims_client_agreement", "given_by": "x", "method": "signed_form",
            "evidence": "Signed pack, client file"}), "New Zealand")
        rec, _ = await propose(o, b.mandate)
        check(f"{j}: the gate holds no approval", await dims_gate.refusal(o.s, o.firm, rec), None)
        await o.s.close()
        await o.db.dispose()


async def main() -> int:
    pure()
    await gate()
    await elsewhere()
    return finish()


if __name__ == "__main__":
    run(main)
