"""Billing - works out what is due, proposes the run, issues it on approval.

It never bills on its own: the run is a proposal at Tier 2, approved by operations or a
branch leader (`decision_rights`), and only then are invoices issued and fees taken from
cash. Everything it needs to explain a bill - the bands, the balance, the valuation date and
how old the oldest price was - is stored on the invoice it drafts (`aurea_core/billing.py`).
Approval works every gate again (`aurea_core/fee_gates.py`).
"""
from __future__ import annotations

import uuid
from collections import Counter

from sqlalchemy import select

from app.atlas.base import AgentContext, BaseAgent, RecommendationDraft, Subject
from app.aurea_core import billing_run, fee_gates, gst, markets
from app.models.billing import BillingRun, Invoice
from app.models.client_experience import Message
from app.models.enums import AgentKey, AutonomyTier, MessageAuthor
from app.models.identity import User


def _money(by_currency: dict) -> str:
    return " + ".join(markets.money(amt, cur, dp=2) for cur, amt in by_currency.items()) or "nothing"


class BillingAgent(BaseAgent):
    key = AgentKey.BILLING
    name = "Billing"
    lifecycle_stage = "manage_optimise"
    default_tier = AutonomyTier.TIER_2
    scheduled = True
    # Each proposal is a distinct run for a period, tied to its own BillingRun rows.
    refreshes_open_proposals = False

    async def sense(self, ctx: AgentContext) -> dict:
        waiting = await billing_run.open_run(ctx.session, ctx.firm.id)
        if waiting is not None:
            return {"waiting_run_id": str(waiting.id)}
        run = await billing_run.propose_run(
            ctx.session, ctx.firm.id, trigger=(ctx.run.trigger or "manual")[:32], agent_run_id=ctx.run.id)
        return {"run_id": str(run.id)} if run else {}

    async def think(self, ctx: AgentContext, sensed: dict) -> list[RecommendationDraft]:
        if not sensed.get("run_id"):
            return []
        s = ctx.session
        run = await s.get(BillingRun, uuid.UUID(sensed["run_id"]))
        invoices = (await s.execute(select(Invoice).where(Invoice.run_id == run.id))).scalars().all()
        summary = run.summary or {}
        blocks = Counter(c["code"] for i in invoices for c in (i.checks or []) if c["severity"] == "block")
        warns = Counter(c["code"] for i in invoices for c in (i.checks or []) if c["severity"] == "warn")
        unagreed = summary.get("no_agreement", [])
        total = _money(summary.get("amount_by_currency", {}))
        n, held = summary.get("invoices", len(invoices)), summary.get("blocked", 0)

        parts = [f"{n} bill(s) drafted, {total} billable"]
        if summary.get("tax_by_currency"):
            parts.append(f"GST {_money(summary['tax_by_currency'])} beside it ({gst.RATE_SAID})")
        if held:
            parts.append(f"{held} held by a block ({', '.join(f'{c} x{k}' for c, k in blocks.items())})")
        if warns:
            parts.append("warnings: " + ", ".join(f"{c} x{k}" for c, k in warns.items()))
        last = sum(1 for i in invoices if (i.calculation or {}).get("final_part"))
        if last:
            parts.append(f"{last} the last part of ended fee terms, valued on the last day billed")
        if unagreed:
            parts.append(f"{len(unagreed)} mandate(s) have no agreement on file and are not billed")
        if summary.get("already_billed"):
            parts.append(f"{summary['already_billed']} already billed for their period")

        return [RecommendationDraft(
            title=f"Billing run {run.as_of.isoformat()} - {n} bill(s), {total}",
            summary="; ".join(parts) + ".",
            rationale=(
                "Each bill is the confirmed fee schedule applied to the mandate's cash and holdings "
                "valued on the billing date, prorated for any part period, with household accounts "
                "billed on their combined balance. Approving works every check again, issues the bills "
                "that pass, and takes each fee from the mandate's own cash where the client's authority to "
                "debit fees is on file; a bill with no authority or no cash behind it stays issued and "
                "unpaid. Held bills are not issued; one held on a stale, synthetic or missing price can be "
                "accepted with a reason."
            ),
            confidence=0.95, priority=2,
            subject=Subject("firm", ctx.firm.id, ctx.firm.name),
            payload={"billing_run_id": str(run.id), "as_of": run.as_of.isoformat(), "invoices": n,
                     "held": held, "amount_by_currency": summary.get("amount_by_currency", {}),
                     **({"tax_by_currency": summary["tax_by_currency"]} if summary.get("tax_by_currency") else {}),
                     "no_agreement": [u["mandate_name"] for u in unagreed], "acknowledge": []},
            evidence={"blocks": dict(blocks), "warnings": dict(warns),
                      "already_billed": summary.get("already_billed", 0)},
        )]

    async def act(self, ctx: AgentContext, recommendation) -> dict:
        # Issuing a fee and taking it from client cash is never the agent's own decision. At
        # Tier 3 the runtime calls act() straight after think() with nobody having decided;
        # decision_rights only guards a human decision, so without this a tier setting alone
        # would bill every client. The proposal simply stays open for a person.
        if not recommendation.decided_by:
            return {"executed": False,
                    "note": "Fees are only issued when operations or a branch leader approves the run; "
                            "this run is waiting for that decision."}
        s = ctx.session
        payload = {**(recommendation.payload or {}), **(recommendation.modified_payload or {})}
        run = await s.get(BillingRun, uuid.UUID(payload["billing_run_id"]))
        if run is None:
            return {"executed": False, "note": "The billing run no longer exists."}
        approver = await s.get(User, recommendation.decided_by) if recommendation.decided_by else None
        try:
            result = await billing_run.approve_run(
                s, run, approved_by=approver.email if approver else "unknown",
                acknowledge=payload.get("acknowledge") or [],
                reason=fee_gates.reason_given(payload, recommendation.decision_note))
        except billing_run.BillingError as exc:
            return {"executed": False, "note": str(exc)}
        run.recommendation_id = recommendation.id
        await self._tell_clients(s, run, recommendation)
        return {"executed": result["issued"] > 0, **result,
                "note": (f"Issued {result['issued']} bill(s); {result['debited']} paid from cash, "
                         f"{result['insufficient_cash']} issued with not enough cash, "
                         f"{result['no_authority']} not taken with no authority to debit on file, "
                         f"{result['held']} held.")}

    async def _tell_clients(self, session, run: BillingRun, recommendation) -> None:
        """One message per household in its secure thread, so the client hears about a fee from
        us before they see it on a statement. Sent only for bills that were actually issued."""
        issued = (await session.execute(
            select(Invoice).where(Invoice.run_id == run.id, Invoice.kind == "invoice",
                                  Invoice.status.in_(("issued", "debited"))))).scalars().all()
        by_household: dict[uuid.UUID, list[Invoice]] = {}
        for inv in issued:
            if inv.household_id:
                by_household.setdefault(inv.household_id, []).append(inv)
        for household_id, invs in by_household.items():
            lines = []
            for inv in invs:
                paid = {"posted": "taken from your account's cash",
                        "no_authority": "not taken from your account: no authority to debit fees is on file",
                        "insufficient_cash": "not yet paid - there was not enough cash in the account to take it",
                        }.get(inv.debit_status, "not taken from your account")
                fee = markets.money(float(inv.amount), inv.currency, dp=2)
                if inv.tax_amount is not None:
                    fee += (f" plus GST {markets.money(float(inv.tax_amount), inv.currency, dp=2)} "
                            f"({markets.money(float(gst.total(inv)), inv.currency, dp=2)} in all)")
                lines.append(f"{inv.invoice_number}: {fee} for "
                             f"{(inv.calculation or {}).get('covered_from') or inv.period_start.isoformat()} to "
                             f"{(inv.calculation or {}).get('covered_to') or inv.period_end.isoformat()}, {paid}.")
            session.add(Message(
                firm_id=run.firm_id, household_id=household_id, author_role=MessageAuthor.AGENT,
                author_name="Billing", body="Your fee invoice has been issued.\n" + "\n".join(lines) +
                "\nYou can see how each fee was worked out under Fees.",
                source_recommendation_id=recommendation.id, read_by_client=False, read_by_adviser=False))
        await session.flush()

    async def rollback(self, ctx: AgentContext, recommendation) -> dict:
        payload = {**(recommendation.payload or {}), **(recommendation.modified_payload or {})}
        run = await ctx.session.get(BillingRun, uuid.UUID(payload["billing_run_id"]))
        if run is None or run.status != "issued":
            return {"reversed": False, "note": "There is nothing issued to offset."}
        result = await billing_run.credit_run(
            ctx.session, run, reason="Billing run rolled back", by="billing rollback")
        money = markets.money_for(ctx.firm)
        tax = f" plus GST {money(result['tax'])}" if "tax" in result else ""
        return {"reversed": result["credit_notes"] > 0,
                "note": (f"Offset {result['credit_notes']} bill(s) with credit notes totalling "
                         f"{money(result['credited'])}{tax}; fees already taken were returned to cash as separate "
                         "entries. The original bills are kept.")}
