"""The conversation's tools for a mandate's fee terms: change or end them from the signed document, a second person's
decision, the full credit and pro rata rebill of an unexpired fee, and the repayment recorded from its evidence (B-510).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare*``: every check the write makes, nothing written. ``ExecutorError`` is
imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

FEE_TERMS_TOOLS = ("read_fee_terms", "change_fee_terms", "end_fee_terms", "decide_fee_terms", "rebill_ended_fee", "record_fee_repayment")
CHANGE_INPUTS = ("mandate_id", "effective_on", "document", "reason", "fee_schedule", "billing_method", "billing_frequency", "householding")
END_INPUTS = ("mandate_id", "last_day", "document", "reason")
REPAYMENT_INPUTS = ("refund_id", "amount", "repaid_on", "method", "evidence", "account_id")


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class FeeTermsExecutors:
    """Needs the host's session, firm_id, role and _shelf_user()."""

    def _fee_terms_map(self) -> dict:
        return {k: getattr(self, k) for k in FEE_TERMS_TOOLS}

    async def _fee_view(self, household_id=None) -> dict[str, Any]:
        from app.aurea_core import fee_terms

        return await fee_terms.view(self.session, self.firm_id, household_id=household_id)

    async def _fee_view_of(self, mandate_id, message: str) -> dict[str, Any]:
        """The household's terms as they now stand, for the card a write returns."""
        from app.aurea_core import billing
        from app.models.graph import Mandate

        mandate = await self.session.get(Mandate, mandate_id) if mandate_id else None
        home = (await billing._mandate_households(self.session, self.firm_id, [mandate])).get(mandate.id) if mandate else None
        result = await self._fee_view(home)
        result["message"] = message
        return result

    async def read_fee_terms(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import fee_terms
        from app.core.tools import TOOLS

        if self.role not in TOOLS["read_fee_terms"].roles_required:
            raise _error(Exception("Fee terms are read by the firm's staff."))
        try:
            result = await self._fee_view(inputs.get("household_id") or None)
        except fee_terms.FeeTermsError as exc:
            raise _error(exc)
        owed = [r for r in result["refunds"] if r["state"] == "outstanding"]
        result["message"] = (f"{len(result['waiting'])} change(s) waiting for a second person, {len(result['unexpired'])} bill(s) to credit and "
                             f"bill again pro rata, {len(result['final_parts'])} last part(s) not yet billed, {len(owed)} refund(s) outstanding.")
        return result

    async def change_fee_terms(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._record_fee_terms("change", {k: inputs.get(k) for k in CHANGE_INPUTS})

    async def end_fee_terms(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._record_fee_terms("end", {k: inputs.get(k) for k in END_INPUTS})

    async def _record_fee_terms(self, kind: str, terms: dict) -> dict[str, Any]:
        from app.aurea_core import fee_terms

        try:
            row = await fee_terms.record(self.session, self.firm_id, self.role, kind=kind, by=await self._shelf_user(), **terms)
        except fee_terms.FeeTermsError as exc:
            raise _error(exc)
        return await self._fee_view_of(row.mandate_id, "Recorded, and waiting for a second person. The running terms are unchanged and "
                                                       "nothing is billed or returned.")

    async def decide_fee_terms(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import fee_terms

        try:
            p = await fee_terms.decide(self.session, self.firm_id, self.role, by=await self._shelf_user(), change_id=inputs.get("change_id"),
                                       decision=inputs.get("decision"), note=inputs.get("note"))
        except fee_terms.FeeTermsError as exc:
            raise _error(exc)
        if p["decision"] == "decline":
            return await self._fee_view_of(p["mandate"].id, "Declined. The running terms are unchanged.")
        message = (f"Confirmed: the old terms ran to {p['last_day'].isoformat()}. The next billing run drafts what is not yet billed.")
        if p["past"]:
            message += f" {len(p['past'])} bill(s) run past that day: credit each and bill it again pro rata."
        return await self._fee_view_of(p["mandate"].id, message)

    async def rebill_ended_fee(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import billing_views, fee_terms

        try:
            r = await fee_terms.rebill(self.session, self.firm_id, self.role, by=await self._shelf_user(), invoice_id=inputs.get("invoice_id"))
        except fee_terms.FeeTermsError as exc:
            raise _error(exc)
        inv, note, again, refund = r["invoice"], r["credit_note"], r["rebill"], r["refund"]
        message = f"Credited {inv.invoice_number} in full with {note.invoice_number}"
        message += f" and billed {r['days_run']} of its {r['days']} days again on {again.invoice_number}." if again else "; no day of it had run."
        message += (f" {inv.currency} {float(refund.due):,.2f} is to be repaid; record it from the evidence when it has gone." if refund else
                    " Nothing had been taken, so nothing is to be repaid.")
        result = await self._fee_view_of(inv.mandate_id, message)
        result["rebilled"] = [billing_views.invoice_view(i) for i in (note, again) if i is not None]
        return result

    async def record_fee_repayment(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import fee_terms

        try:
            p = await fee_terms.record_repayment(self.session, self.firm_id, self.role, by=await self._shelf_user(),
                                                 **{k: inputs.get(k) for k in REPAYMENT_INPUTS})
        except fee_terms.FeeTermsError as exc:
            raise _error(exc)
        return await self._fee_view_of(p["refund"].mandate_id, "Recorded as repaid." if p["left"] <= 0 else "Recorded; part of the refund is still outstanding.")

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _fee_terms_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import fee_terms, firm_time, markets

        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        by = await self._shelf_user()

        def terms(t: dict) -> str:
            return f"{t['schedule_name']}, {t['billing_frequency']} in {t['billing_method']}{', householded' if t['householding'] else ''}"

        def unexpired(past: list[dict]) -> list[tuple[str, Any]]:
            return [(f"Runs past the last day: {r['number']}",
                     f"Charged {markets.money(r['charged'], r['currency'], dp=2)} for {r['days']} days; {r['days_run']} ran, "
                     f"{markets.money(r['earned'], r['currency'], dp=2)}; unexpired {markets.money(r['unexpired'], r['currency'], dp=2)}"
                     + (", GST included" if r["includes_gst"] else "") + (", taken" if r["taken"] else ", not taken")) for r in past]

        try:
            if tool_key in ("change_fee_terms", "end_fee_terms"):
                change = tool_key == "change_fee_terms"
                keys = CHANGE_INPUTS if change else END_INPUTS
                prepare = fee_terms.prepare_change if change else fee_terms.prepare_end
                p = await prepare(self.session, self.firm_id, self.role, **{k: inputs.get(k) for k in keys})
                home = p["household"].name if p["household"] else None
                rows: list[tuple[str, Any]] = [("Client", home), ("Mandate", p["mandate"].name), ("Running terms", terms(p["before"]))]
                if change:
                    money = lambda v: markets.money(v, p["after"]["currency"], dp=2) if v is not None else "Not assessed: no value on file"  # noqa: E731
                    rows += [("New terms", terms(p["after"])), ("Old terms end", spoken(p["old_ends"])), ("New terms start", spoken(p["effective_on"])),
                             ("A year on today's value", f"{money(p['annual_before'])} to {money(p['annual_after'])}")]
                    firm = await self._firm()
                    if markets.for_firm(firm) is not None and markets.for_firm(firm).code == "IN" and (
                            p["before"]["fee_type"] == "flat_fee") != (p["after"]["fee_type"] == "flat_fee"):
                        rows.append(("Fee mode", "Differs: the family's elected mode is recorded separately"))
                else:
                    rows.append(("Last day of the terms", spoken(p["effective_on"])))
                rows += [("Billed through", spoken(p["billed_through"]) or "Nothing billed"), *unexpired(p["past"]),
                         ("Signed document", p["document"]), ("Reason", p["reason"]), ("Recorded by", by),
                         ("Effect", "Nothing changes until a second person confirms it")]
                return rows
            if tool_key == "decide_fee_terms":
                p = await fee_terms.prepare_decision(self.session, self.firm_id, self.role, by=by, change_id=inputs.get("change_id"),
                                                     decision=inputs.get("decision"), note=inputs.get("note"))
                c = p["change"]
                rows = [("Client", p["household"].name if p["household"] else None), ("Mandate", p["mandate"].name),
                        ("Decision", "Confirm" if p["decision"] == "confirm" else "Decline"),
                        ("What was recorded", "A change of terms" if c.kind == "change" else "An end of terms"),
                        ("Running terms", terms(p["before"]) if p["before"] else None), ("New terms", terms(p["after"]) if p["after"] else None),
                        ("New terms start" if c.kind == "change" else "Last day of the terms", spoken(c.effective_on)),
                        ("Signed document", c.document), ("Recorded by", c.recorded_by), ("Their reason", c.reason), ("Your note", p["note"])]
                if p["decision"] == "confirm":
                    rows += unexpired(p["past"])
                    rows.append(("Effect", "The terms change. No bill or cash moves: unbilled days go on a billing run for approval"))
                return rows
            if tool_key == "rebill_ended_fee":
                p = await fee_terms.prepare_rebill(self.session, self.firm_id, self.role, invoice_id=inputs.get("invoice_id"))
                inv = p["invoice"]
                money = lambda v: markets.money(v, inv.currency, dp=2)  # noqa: E731
                taxed = lambda fee, tax: f" (fee {money(fee)} and GST {money(tax)})" if tax is not None else ""  # noqa: E731
                return [("Client", inv.household_name or inv.mandate_name), ("Bill", inv.invoice_number),
                        ("Charges for", f"{spoken(p['window'][0])} to {spoken(p['window'][1])}, {p['days']} days"),
                        ("Terms ran to", spoken(p["arrangement"].ended_on)),
                        ("Credited in full", money(p["charged_total"]) + taxed(inv.amount, inv.tax_amount)),
                        ("Billed again", f"{money(p['earned_total'])}{taxed(p['earned'], p['earned_tax'])} for {p['days_run']} days"),
                        ("To be repaid", money(p["refund"]) if p["refund"] > 0 else "Nothing: the fee was not taken"),
                        ("Cash", "No cash moves now: what was taken stands against the new bill, and the repayment is recorded from evidence"
                         if p["taken"] else "The new bill is taken from cash only with the client's authority and the cash for it")]
            if tool_key == "record_fee_repayment":
                p = await fee_terms.prepare_repayment(self.session, self.firm_id, self.role, **{k: inputs.get(k) for k in REPAYMENT_INPUTS})
                r = p["refund"]
                money = lambda v: markets.money(v, r.currency, dp=2)  # noqa: E731
                return [("Client", r.household_name or r.mandate_name), ("Owed", money(r.due)), ("Outstanding", money(p["outstanding"])),
                        ("Repaid", money(p["amount"])), ("Left after", money(p["left"])), ("Repaid on", spoken(p["repaid_on"])),
                        ("Days since the terms ended", str((p["repaid_on"] - r.terms_ended_on).days)),
                        ("How", fee_terms.METHODS[p["method"]]), ("Evidence", p["evidence"]),
                        ("Book", f"{p['account'].name}'s cash rises by {money(p['amount'])}" if p["account"] else "No cash entry: paid outside the account")]
        except fee_terms.FeeTermsError as exc:
            raise _error(exc)
        return []
