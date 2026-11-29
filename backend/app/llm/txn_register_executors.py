"""The conversation's tools for the transaction register (B-466).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in
``preview_change``. The card is the module's ``prepare_step``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

TXN_TOOLS = ("read_transaction_register", "record_transaction_step")
READ_TERMS = ("months", "month", "household_id", "reference")
STEP_TERMS = ("step", "submission", "kind", "rail", "order_reference", "household_id", "folio_or_demat", "rail_reference", "resubmits",
              "day", "cause", "touch", "note", "document", "step_number")


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class TxnRegisterExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _txn_register_map(self) -> dict:
        return {k: getattr(self, k) for k in TXN_TOOLS}

    async def read_transaction_register(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import txn_register

        try:
            result = await txn_register.staff_view(self.session, await self._firm(), self.role, **_terms(inputs, READ_TERMS))
        except txn_register.TxnRegisterError as exc:
            raise _error(exc)
        result["message"] = txn_register.said(result)
        return result

    async def record_transaction_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import txn_register

        try:
            result = await txn_register.record_step(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                    **_terms(inputs, STEP_TERMS))
        except txn_register.TxnRegisterError as exc:
            raise _error(exc)
        result["message"] = f"Recorded {result['recorded']}. No order, holding or cash was written, and nothing was sent anywhere."
        return result

    # -- Confirm card ------------------------------------------------------------------------------------

    async def _txn_register_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import blotter, firm_time
        from app.aurea_core import txn_register as tr

        firm = await self._firm()
        try:
            p = await tr.prepare_step(self.session, firm, self.role, **_terms(inputs, STEP_TERMS))
        except tr.TxnRegisterError as exc:
            raise _error(exc)
        row, values, target = p["submission"], p["values"] or {}, p["target"]
        order = p["order"]
        order_line = None
        if order is not None:
            inst = p["instrument"] or await self.session.get(tr.Instrument, order.instrument_id)
            day = firm_time.today(firm, order.created_at)
            filled = float(order.filled_quantity or 0)
            order_line = (f"{str(order.side).title()} {filled or float(order.quantity):g} {inst.symbol if inst else '?'}, "
                          f"{blotter.confirmation(order, day) if filled else order.id}, {str(order.status).replace('_', ' ')}")
        spoken = firm_time.spoken
        later = p.get("fund_record_confirms")      # the register's rejection stands; the record's confirmation is then a later submission
        kind = values.get("kind")
        step = {"submitted": "Submitted", "confirmed": "Confirmed", "rejected": "Rejected", "touch": "Manual touch",
                "withdraw": "Withdraw"}[p["step"]]
        withdraws = None
        if kind == "withdraw":
            withdraws = "The whole submission" if target is None else f"Step {target.number}: {target.kind}, {spoken(target.on_day)}"
        return [("Reference", f"{row.reference} (new)" if p["new"] else row.reference), ("Step", step),
                ("Transaction", f"{tr.KINDS[row.kind]} by {tr.RAILS.get(row.rail, row.rail)}"),
                ("Client", p["household"].name if p["household"] else None),
                ("Folio or demat", row.folio_or_demat), ("Rail's reference", row.rail_reference), ("Order", order_line),
                ("Submitted", spoken(row.submitted_on)), ("Submission document", row.document if p["new"] else None),
                ("Sends again", p["resubmits"].reference if p["resubmits"] is not None else None),
                ("Day", spoken(values["on_day"]) if kind in ("confirmed", "rejected", "touch") else None),
                ("Cause", tr.CAUSES.get(values.get("cause") or "")), ("Touch", tr.TOUCHES.get(values.get("touch") or "")),
                ("Withdraws", withdraws), ("Note", values.get("note")), ("Document", values.get("document")),
                ("Fund order record", f"Shows a confirmation, NAV {spoken(later.nav_date_reported)}: counted as a later submission" if later else None),
                ("Writes", "The register only: no order, holding or cash, and nothing is sent")]
