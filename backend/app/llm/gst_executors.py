"""The conversation's tool for the firm's GST registration (B-506). The write and its rules are aurea_core/gst.py.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers the tool in its executor map and its Confirm card in ``preview_change``.
The card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised,
because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

GST_TERMS = ("gstin", "place_of_supply", "document", "reason", "withdraw")


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class GstExecutors:
    """Needs the host's session, firm_id, user_id, role and _firm()."""

    async def _gst_prepared(self, inputs: dict[str, Any]):
        from app.aurea_core import gst

        firm = await self._firm()
        terms = {k: inputs.get(k) for k in GST_TERMS}
        try:
            return firm, terms, gst.prepare(firm, self.role, **terms)
        except gst.GstError as exc:
            raise _error(exc)

    async def _gst_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import gst

        firm, _, p = await self._gst_prepared(inputs)
        return gst.card_rows(firm, p)

    async def record_gst_registration(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import billing_views, gst
        from app.models.identity import User

        firm, terms, _ = await self._gst_prepared(inputs)
        try:
            await gst.record(self.session, firm, await self.session.get(User, self.user_id), **terms)
        except gst.GstError as exc:
            raise _error(exc)
        result = await billing_views.overview(self.session, firm.id)
        result.update({"scope": "firm", "invoices": result["open_run"]["invoices"] if result["open_run"] else [],
                       "message": "Recorded. Bills drafted or issued from now carry it; no bill already issued is changed."})
        return result
