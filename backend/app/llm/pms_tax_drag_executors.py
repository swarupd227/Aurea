"""The conversation's tools for a PMS manager's tax drag (B-546): read each taxpayer's recorded realised gains, the turnover and the tax estimate, and
record a client's year from the manager's statement behind a Confirm card.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in ``preview_change``.
The card is the module's ``prepare_realised``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised.
"""
from __future__ import annotations

from typing import Any

DRAG_TOOLS = ("read_pms_tax_drag", "record_pms_realised")
DRAG_TERMS = ("mandate_id", "tax_year", "document", "source", "st_equity", "lt_equity", "st_slab", "lt_other", "turnover_ratio", "reported_return_pct",
              "opening_value")


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class PmsTaxDragExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _pms_tax_drag_map(self) -> dict:
        return {k: getattr(self, k) for k in DRAG_TOOLS}

    async def read_pms_tax_drag(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import pms_tax_drag
        from app.llm.executors import ExecutorError

        try:
            result = await pms_tax_drag.overview(self.session, await self._firm(), mandate_id=inputs.get("mandate_id") or None)
        except pms_tax_drag.DragError as exc:
            raise ExecutorError(str(exc))
        if not result["applies"]:
            result["message"] = "A PMS tax drag is read for a firm holding a Portfolio Manager licence."
            return result
        c = result["counts"]
        result["message"] = (f"{c['with_statement']} client(s) with a realised-gain statement on file and {c['not_assessed']} not assessed. The tax is an estimate worked per "
                             "taxpayer, never across a family, for a qualified person to check; what is not modelled is listed. Laid out, not advised on.")
        return result

    async def record_pms_realised(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import pms_tax_drag
        from app.llm.executors import ExecutorError

        try:
            result = await pms_tax_drag.record_realised_year(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, DRAG_TERMS))
        except (pms_tax_drag.DragError, pms_tax_drag.pms_ledger.LedgerError) as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded from the statement. The tax is an estimate for a qualified person to check; nothing was worked out from a guess."
        return result

    # -- Confirm card ------------------------------------------------------------------------------------

    async def _pms_tax_drag_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import markets, pms_tax_drag
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        money = lambda v: markets.money(v, firm.base_currency or "INR") if v is not None else "Not stated"  # noqa: E731
        try:
            if tool_key == "record_pms_realised":
                p = await pms_tax_drag.prepare_realised(self.session, firm, self.role, **_terms(inputs, DRAG_TERMS))
                rows = [("Client", p["mandate"].name), ("Tax year", p["tax_year"]),
                        ("From", "The manager's statement" if p["source"] == "statement" else "The demat's statement")]
                rows += [(pms_tax_drag.BUCKET_LABELS[k], money(p["gains"][k])) for k in pms_tax_drag.BUCKETS]
                rows += [("Turnover", f"{p['turnover_ratio']:g} times a year" if p["turnover_ratio"] is not None else "Not stated"),
                         ("Reported return", f"{p['reported_return'] * 100:.2f}%" if p["reported_return"] is not None else "Not stated"),
                         ("Opening value", money(p["opening_value"])),
                         ("Replaces", "The earlier statement for that year, kept on file" if p["replaces"] is not None else "Nothing on file for that year"),
                         ("Evidence", p["document"]),
                         ("Effect", "Added, never edited. The tax drag is an estimate worked per taxpayer from these figures; a bucket not stated is left out, not zero")]
                return rows
        except (pms_tax_drag.DragError, pms_tax_drag.pms_ledger.LedgerError) as exc:
            raise ExecutorError(str(exc))
        return []
