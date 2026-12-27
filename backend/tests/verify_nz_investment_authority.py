"""New Zealand: a DIMS mandate's investment authority, and the rebalancer and a direct order working inside it (B-728).

The authority's investment types and the proportion of each asset type (FMC Act s 437) are recorded by a person from the
signed document, added and never edited. A set of orders that would take the mandate outside it, or further outside, is
not proposed and not placed; a break the orders leave no worse is the monitor's. `act()` re-checks and places nothing
if the authority has changed since the proposal.

Runs against a throwaway SQLite database; the model and the research store are stubbed.

    python -m tests.verify_nz_investment_authority
"""
from __future__ import annotations

import inspect
from datetime import timedelta

from sqlalchemy import func, select

from app.agents import drift_rebalancing as drift
from app.atlas import streaming
from app.atlas.base import AgentContext, Subject
from app.aurea_core import investment_authority as ia, law_figures
from app.models.identity import AuditEvent
from app.models.nz_dims import InvestmentAuthority
from tests.nz_w1_fixture import approve, book, check, dims_papers, ex, finish, orders_of, propose, refused, run, world


def pure() -> None:
    print("\n=== Reading a book against an authority ===")
    terms = {"investment_types": ["equity", "fixed_income"], "limits": {"equity": {"min": 0.2, "max": 0.6}, "cash": {"max": 0.1}}}
    found = {f["term"]: f for f in ia.findings_of(terms, {"equity": 0.7, "fixed_income": 0.1, "property": 0.05, "cash": 0.15})}
    check("over a highest share, under none, a type not allowed, and cash over its limit",
          sorted(found), ["proportion:cash", "proportion:equity", "type:property"])
    check("each says how far", (round(found["proportion:equity"]["excess"], 4), round(found["type:property"]["excess"], 4)), (0.1, 0.05))
    check("a share under its lowest is a break too",
          [f["term"] for f in ia.findings_of(terms, {"equity": 0.1, "fixed_income": 0.85, "cash": 0.05})], ["proportion:equity"])
    check("inside every limit there is nothing", ia.findings_of(terms, {"equity": 0.5, "fixed_income": 0.45, "cash": 0.05}), [])
    check("cash is not an investment type", ia.findings_of({"investment_types": ["equity"], "limits": {}}, {"equity": 0.9, "cash": 0.1}), [])
    check("an authority that restricts no type restricts none", ia.findings_of({"investment_types": [], "limits": {}}, {"property": 1.0}), [])
    f = law_figures.get(ia.SOURCE_KEY, law_figures.VERSIONS[ia.SOURCE_KEY][0].as_of)
    check("the authority is cited from s 437, read on the page", ("437" in f.source, "read on the page" in f.source), (True, True))


async def recording() -> None:
    print("\n=== Recorded by a person, from the document; added and never edited ===")
    w = await world()
    s, firm = w.s, w.firm
    b = await book(w, "Rangi", track="nz_dims", equity=60000, bonds=30000, cash=10000)
    adviser = ex(w, w.adviser)
    day = (w.today - timedelta(days=10)).isoformat()
    base = {"mandate_id": str(b.mandate.id), "granted_on": day, "document": "Signed investment authority, client file",
            "investment_types": ["equity", "fixed_income"], "limits": {"equity": {"max": 0.65}}}
    for label, change, said in (
        ("a future day", {"granted_on": (w.today + timedelta(days=2)).isoformat()}, "future"),
        ("no document", {"document": ""}, "signed authority"),
        ("an asset class that does not exist", {"limits": {"crypto": {"max": 0.1}}}, "not an asset class"),
        ("a lowest share above the highest", {"limits": {"equity": {"min": 0.8, "max": 0.6}}}, "above its highest"),
        ("a share over 100%", {"limits": {"equity": {"max": 65}}}, "between 0 and 1"),
        ("lowest shares past the whole", {"limits": {"equity": {"min": 0.7}, "fixed_income": {"min": 0.5}}}, "more than the whole"),
        ("no terms at all", {"investment_types": [], "limits": {}}, "states_no_limits"),
        ("no limits claimed beside limits", {"states_no_limits": True}, "carries none"),
        ("cash as an investment type", {"investment_types": ["cash"]}, "not an investment type"),
        ("a lowest share of a type not allowed", {"investment_types": ["equity"], "limits": {"fixed_income": {"min": 0.2}}}, "not among the types"),
    ):
        await refused(f"{label} is refused", adviser.preview_change("record_investment_authority", {**base, **change}), said)
    await refused("compliance does not record one", ex(w, w.compliance).preview_change("record_investment_authority", base), "adviser or the portfolio team")
    card = await adviser.preview_change("record_investment_authority", base)
    labels = {r["label"]: r["value"] for r in card["rows"]}
    check("the card shows the terms as they will stand",
          (labels.get("On record"), labels.get("Investment types"), labels.get("Limits")), ("Not on file", "equity, fixed income", "equity at most 65.0%"))
    check("and wrote nothing", (await s.execute(select(func.count()).select_from(InvestmentAuthority))).scalar_one(), 0)
    out = await adviser.execute("record_investment_authority", base)
    m = out["mandates"][0]
    check("recorded as version 1, with the book read against it", (m["authority"]["version"], m["assessed"], m["findings"]), (1, True, []))
    await refused("a second needs a reason", adviser.preview_change("record_investment_authority", {**base, "limits": {"equity": {"max": 0.5}}}), "say why")
    await refused("the same again changes nothing", adviser.preview_change("record_investment_authority", {**base, "reason": "again"}), "Nothing changes")
    out = await ex(w, w.portfolio).execute("record_investment_authority", {
        **base, "limits": {"equity": {"max": 0.5}}, "reason": "Client signed a new authority on review"})
    rows = (await s.execute(select(InvestmentAuthority).where(InvestmentAuthority.mandate_id == b.mandate.id).order_by(InvestmentAuthority.version))).scalars().all()
    check("the first version is kept as it was", [(r.version, r.limits["equity"]["max"], r.recorded_by_role) for r in rows], [(1, 0.65, "adviser"), (2, 0.5, "portfolio_team")])
    check("the newest is in force, and the book now reads outside it",
          (out["mandates"][0]["authority"]["version"], [f["term"] for f in out["mandates"][0]["findings"]]), (2, ["proportion:equity"]))
    logged = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "investment_authority.recorded"))).scalars().all()
    check("each is on the audit log with its reason", sorted((a.detail["version"], a.detail.get("reason")) for a in logged),
          [(1, None), (2, "Client signed a new authority on review")])
    none = await book(w, "Open terms", track="nz_dims")
    out = await adviser.execute("record_investment_authority", {"mandate_id": str(none.mandate.id), "granted_on": day,
                                                                "document": "Signed investment authority, client file", "states_no_limits": True})
    check("an authority whose document states no limits is recorded as saying so",
          (out["mandates"][0]["authority"]["states_no_limits"], out["mandates"][0]["authority"]["limits"]), (True, {}))
    await s.close()
    await w.db.dispose()


async def orders() -> None:
    w = await world()
    s, firm = w.s, w.firm
    adviser = ex(w, w.adviser)

    print("\n=== The rebalancer works inside the authority ===")
    inside = await book(w, "Inside", track="nz_dims")                    # 100% equity, model 50/50
    await dims_papers(w, inside, authority={"limits": {"equity": {"min": None, "max": 0.7}}})
    rec, _ = await propose(w, inside.mandate)
    check("a set inside the authority is proposed, stamped with the version it was sized to",
          (rec is not None, (rec.payload.get("authority") or {}).get("version")), (True, 1))

    outside = await book(w, "Outside", track="nz_dims")
    await dims_papers(w, outside, authority={"limits": {"fixed_income": {"min": None, "max": 0.3}}})
    rec2, run2 = await propose(w, outside.mandate)
    said = (run2.context or {}).get("authority_outcome") or []
    check("a set that would take bonds past their limit is not proposed", rec2, None)
    check("and the run says what stopped it", (len(said), "over the 30.0% limit" in " ".join(said), "version 1" in " ".join(said)), (1, True, True))
    check("the conversation is told the same, not 'within tolerance'", "authority_outcome" in inspect.getsource(streaming.stream_run), True)

    typed = await book(w, "Shares only", track="nz_dims")
    await dims_papers(w, typed, authority={"investment_types": ["equity"], "limits": {}})
    rec3, run3 = await propose(w, typed.mandate)
    check("a purchase of a type the authority does not allow is not proposed",
          (rec3, "not a type of investment" in " ".join((run3.context or {}).get("authority_outcome") or [])), (None, True))

    helped = await book(w, "Already over", track="nz_dims")              # 100% equity against a 40% limit
    await dims_papers(w, helped, authority={"limits": {"equity": {"min": None, "max": 0.4}}})
    rec4, _ = await propose(w, helped.mandate)
    check("a set that leaves a standing break smaller is proposed: the break itself is the monitor's", rec4 is not None, True)
    read = await ia.book_findings(s, firm, helped.mandate)
    check("and the book reads as outside the authority meanwhile", [f["term"] for f in read["findings"]], ["proportion:equity"])

    print("\n=== act() re-checks: a newer authority, and a set changed past it ===")
    rec = await approve(w, rec, who=w.portfolio)
    check("the set sized to the authority in force is placed", (rec.status, await orders_of(w, rec) > 0), ("executed", True))
    await ex(w, w.portfolio).execute("record_investment_authority", {
        "mandate_id": str(helped.mandate.id), "granted_on": w.today.isoformat(), "document": "New signed authority, client file",
        "investment_types": ["equity", "fixed_income"], "limits": {"equity": {"max": 0.6}}, "reason": "Client signed a new authority"})
    rec4 = await approve(w, rec4, who=w.portfolio)
    check("a set sized to an authority since replaced is not placed",
          (await orders_of(w, rec4), "investment authority version 2 has been recorded since" in str(rec4.payload.get("execution_result"))), (0, True))
    wide = await book(w, "Modified", track="nz_dims")
    await dims_papers(w, wide, authority={"limits": {"fixed_income": {"min": None, "max": 0.55}}})
    rec5, _ = await propose(w, wide.mandate)
    bigger = [{**o, "quantity": o["quantity"] * 1.5, "est_value": o["est_value"] * 1.5} if o["side"] == "buy" else o for o in rec5.payload["order_set"]]
    rec5.modified_payload = {"order_set": bigger}
    await s.flush()
    ctx = AgentContext(session=s, firm=firm, run=None, tier=None, guardrails={}, config={}, subject=Subject("mandate", wide.mandate.id, wide.mandate.name))
    out = await drift.DriftRebalancingAgent().act(ctx, rec5)
    check("a set modified past the limit is not placed", (out["executed"], "over the 55.0% limit" in out["note"], await orders_of(w, rec5)), (False, True, 0))

    print("\n=== A direct order answers to the authority too ===")
    d = await book(w, "Direct", track="nz_dims", equity=60000, bonds=30000, cash=10000)
    await dims_papers(w, d, authority={"limits": {"equity": {"min": None, "max": 0.65}}})
    order = {"mandate_id": str(d.mandate.id), "account_id": str(d.account.id), "reason": "Client asked to add to shares"}
    await refused("a purchase that takes shares past the limit is refused", adviser.preview_change(
        "execute_orders", {**order, "orders": [{"symbol": d.eq.symbol, "side": "buy", "quantity": 80}]}), "over the 65.0% limit")
    card = await adviser.preview_change("execute_orders", {**order, "orders": [{"symbol": d.eq.symbol, "side": "buy", "quantity": 20}]})
    check("one inside it reaches its Confirm card", bool(card and card.get("rows")), True)
    card = await adviser.preview_change("execute_orders", {**order, "orders": [{"symbol": d.eq.symbol, "side": "sell", "quantity": 100}]})
    check("a sale is not stopped", bool(card and card.get("rows")), True)
    over = await book(w, "Direct over", track="nz_dims", equity=90000, bonds=0, cash=10000)
    await dims_papers(w, over, authority={"limits": {"equity": {"min": None, "max": 0.65}}})
    card = await adviser.preview_change("execute_orders", {"mandate_id": str(over.mandate.id), "account_id": str(over.account.id),
                                                           "reason": "Bring shares back toward the limit",
                                                           "orders": [{"symbol": over.eq.symbol, "side": "sell", "quantity": 100}]})
    check("a sale that helps a standing break is not stopped by it", bool(card and card.get("rows")), True)

    print("\n=== Only a DIMS mandate is read against one ===")
    adv = await book(w, "Advice", track="nz_fap")
    await dims_papers(w, adv, skip=("custodian",), authority={"investment_types": ["equity"], "limits": {}})
    check("an authority on an advice-track mandate stops no order",
          await ia.order_refusals(s, firm, adv.mandate, [{"side": "buy", "symbol": adv.fi.symbol, "est_value": 5000, "instrument": adv.fi}]), [])
    await s.close()
    await w.db.dispose()

    us = await world(licences=None, jurisdiction="US")
    b = await book(us, "US")
    await refused("a US firm records no investment authority", ex(us, us.adviser).preview_change("record_investment_authority", {
        "mandate_id": str(b.mandate.id), "granted_on": us.today.isoformat(), "document": "Signed authority", "states_no_limits": True}), "DIMS licence")
    rec, _ = await propose(us, b.mandate)
    check("and its proposals carry none", "authority" in rec.payload, False)
    await us.s.close()
    await us.db.dispose()


async def main() -> int:
    pure()
    await recording()
    await orders()
    return finish()


if __name__ == "__main__":
    run(main)
