"""The conversation's tools for the error register and error account (B-476).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

ERROR_TOOLS = ("read_errors", "record_error", "record_error_step", "review_error")
OPEN_TERMS = ("error_class", "summary", "occurred_on", "found_on", "household_id", "break_reference", "break_kind", "order_reference")
STEP_TERMS = ("error", "kind", "root_cause", "note", "order_reference", "order_role", "cost_kind", "amount", "document", "step_number")
REVIEW_TERMS = ("error", "outcome", "note")


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class ErrorRegisterExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _error_register_map(self) -> dict:
        return {k: getattr(self, k) for k in ERROR_TOOLS}

    async def read_errors(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import error_register

        try:
            result = await error_register.staff_view(self.session, await self._firm(), self.role,
                                                     **_terms(inputs, ("reference", "days")))
        except error_register.ErrorRegisterError as exc:
            raise _error(exc)
        result["message"] = error_register.said(result)
        return result

    async def _error_write(self, call, inputs: dict, keys) -> dict[str, Any]:
        from app.aurea_core import error_register

        try:
            result = await call(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, keys))
        except error_register.ErrorRegisterError as exc:
            raise _error(exc)
        result["message"] = f"Recorded {result['recorded']}. No order, holding or cash was written."
        return result

    async def record_error(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import error_register

        result = await self._error_write(error_register.record_error, inputs, OPEN_TERMS)
        opened = next((e for e in result["errors"] if e["reference"] == result["recorded"]), None)
        if opened and opened["source"]:
            result["message"] += " The break it was opened from is not resolved by this."
        return result

    async def record_error_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import error_register

        return await self._error_write(error_register.record_step, inputs, STEP_TERMS)

    async def review_error(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import error_register

        return await self._error_write(error_register.review_error, inputs, REVIEW_TERMS)

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _error_register_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import error_register as er
        from app.aurea_core import firm_time, markets

        firm = await self._firm()
        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        paid = lambda amount, ccy: markets.money(amount, ccy, dp=2)  # noqa: E731

        async def order_line(order) -> str:
            v = await er.order_view(self.session, firm, order)
            return f"{v['side'].title()} {v['quantity']:g} {v['symbol']}, {v['account']}, {v['confirmation'] or v['order_id']}, {v['state']}"

        try:
            if tool_key == "record_error":
                p = await er.prepare_open(self.session, firm, self.role, **_terms(inputs, OPEN_TERMS))
                source = p["source"]
                lines = [await order_line(o) for o in p["orders"]]
                return [("Reference", p["reference"]), ("Error", er.CLASSES[p["error_class"]]), ("What happened", p["summary"]),
                        ("Happened", spoken(p["occurred_on"]) or "Not known: found the same day is not assessed"), ("Found", spoken(p["found_on"])),
                        ("Client", p["household"].name if p["household"] else None),
                        ("Opened from", f"{er.SOURCES[source['kind']]} {source['evidence']['reference']}" if source else None),
                        ("Order in error", "; ".join(lines) or None),
                        ("The break", "Stays where it is: this resolves nothing" if source else None),
                        ("Writes", "The register only: no order, holding or cash")]
            if tool_key == "record_error_step":
                p = await er.prepare_step(self.session, firm, self.role, by=await self._shelf_user(), **_terms(inputs, STEP_TERMS))
                v, row, target = p["values"], p["error"], p["target"]
                return [("Error", f"{row.reference}, {er.CLASSES[row.error_class]}"), ("What happened", row.summary),
                        ("Step", {"root_cause": "Root cause", "order": "Link an order", "cost": "Cost from a document", "note": "Note",
                                  "withdraw": "Withdraw a step"}[p["kind"]]),
                        ("Root cause", er.ROOT_CAUSES.get(v.get("root_cause") or "")),
                        ("Linked as", er.ORDER_ROLES.get(v.get("order_role") or "")),
                        ("Order", await order_line(p["order"]) if p["order"] is not None else None),
                        ("Entry", er.COST_KINDS.get(v.get("cost_kind") or "")),
                        ("Amount", paid(v["amount"], v["currency"]) if v.get("amount") is not None else None),
                        ("Document", v.get("document")),
                        ("Withdraws", f"Step {target.number}: {target.kind.replace('_', ' ')}" if target is not None else None),
                        ("Note", v.get("note")), ("Writes", "The register only: no order, holding or cash")]
            if tool_key == "review_error":
                p = await er.prepare_review(self.session, firm, self.role, by=await self._shelf_user(), **_terms(inputs, REVIEW_TERMS))
                row, cost, cause = p["error"], p["cost"], p["cause"]
                linked = []
                for s in p["orders"]:
                    order = await self.session.get(er.Order, s.order_id) if s.order_id else None
                    if order is not None:
                        linked.append(f"{er.ORDER_ROLES[s.order_role]}: {await order_line(order)}")
                return [("Error", f"{row.reference}, {er.CLASSES[row.error_class]}"), ("What happened", row.summary),
                        ("Recorded by", row.recorded_by), ("Outcome", er.OUTCOMES[p["outcome"]]),
                        ("Root cause", f"{er.ROOT_CAUSES[cause.root_cause]}: {cause.note}" if cause else "None on file"),
                        ("Linked orders", "; ".join(linked) or "None linked"),
                        ("Cost", f"Net {paid(cost['net'], firm.base_currency)} from {len(cost['lines'])} documented line(s)"
                                 if cost["state"] == "recorded" else "Not assessed: no document"),
                        ("Review says", p["note"]), ("The break", "Closing resolves no break" if row.source_kind else None)]
        except er.ErrorRegisterError as exc:
            raise _error(exc)
        return []
