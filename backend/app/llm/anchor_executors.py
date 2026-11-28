"""The conversation's tool for India's construction anchor map (B-450): read it, whole or one anchor.

Mixed into ``ToolExecutors`` (app/llm/executors.py). It reads only; counsel's opinion is recorded with
``record_counsel_review``. ``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

ANCHOR_TOOLS = ("read_anchor_map",)


class AnchorExecutors:
    """Needs the host's session, role and _firm()."""

    def _anchor_map_tools(self) -> dict:
        return {k: getattr(self, k) for k in ANCHOR_TOOLS}

    async def read_anchor_map(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import anchor_map
        from app.llm.executors import ExecutorError

        # The gateway checks the catalogue's roles; the module checks again.
        try:
            result = await anchor_map.view(self.session, await self._firm(), role=str(self.role), anchor=inputs.get("anchor"))
        except anchor_map.AnchorError as exc:
            raise ExecutorError(str(exc))
        if result["applies"]:
            result["message"] = anchor_map.said(result)
        return result
