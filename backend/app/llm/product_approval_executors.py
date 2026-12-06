"""The conversation's tools for a product's approval memo (B-536): read it, and record one part of it from a document.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in ``preview_change``.
The card is the module's ``prepare_part``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised,
because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

PRODUCT_APPROVAL_TOOLS = ("read_product_approval", "record_product_approval_part")
PART_TERMS = ("symbol", "part", "summary", "document", "counterparty")


def _terms(inputs: dict) -> dict:
    return {k: inputs.get(k) for k in PART_TERMS}


class ProductApprovalExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _product_approval_map(self) -> dict:
        return {k: getattr(self, k) for k in PRODUCT_APPROVAL_TOOLS}

    async def read_product_approval(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_approval
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        try:
            inst = await product_approval._instrument(self.session, firm.id, inputs.get("symbol"))
            result = await product_approval.reading(self.session, firm, inst)
        except product_approval.ApprovalError as exc:
            raise ExecutorError(str(exc))
        result["message"] = (f"{inst.symbol}: {result['status']}, {result['recorded']} of {result['total']} parts recorded; the rest are not assessed. "
                             "The memo shows what was recorded and holds nothing back: the shelf, the target market and the sign-offs decide whether it is offered.")
        return result

    async def record_product_approval_part(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_approval
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        try:
            row = await product_approval.record_part(self.session, firm, by=await self._shelf_user(), role=str(self.role), **_terms(inputs))
            result = await product_approval.reading(self.session, firm, await product_approval._instrument(self.session, firm.id, inputs.get("symbol")))
        except product_approval.ApprovalError as exc:
            raise ExecutorError(str(exc))
        result["message"] = (f"Recorded {product_approval.LABELS[row.part].lower()}. The memo is {result['status']} "
                             f"({result['recorded']} of {result['total']}). It holds nothing back and signs nothing.")
        return result

    async def _product_approval_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, product_approval
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        try:
            r = await product_approval.prepare_part(self.session, firm, **_terms(inputs))
        except product_approval.ApprovalError as exc:
            raise ExecutorError(str(exc))
        inst, was = r["instrument"], r["was"]
        return [("Product", f"{inst.symbol} · {inst.name}"), ("Part", r["label"]), ("Counterparty", r["counterparty"]),
                ("What the document shows", r["summary"]), ("Document", r["document"]),
                ("Replaces", f"The part recorded {firm_time.spoken(was.recorded_on)}, which stays on file" if was else "Nothing on file: it reads not assessed now"),
                ("Effect", "Shown on the memo; it holds nothing back and signs nothing")]
