"""The conversation's tool for India's operations scoreboard (B-481). Reading only: nothing here writes.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers the tool in its executor map. ``ExecutorError`` is
imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

OPERATIONS_TOOLS = ("read_operations_scoreboard",)
# The most records the conversation is handed for one measure, misses first. The card and the page say how many more there are.
NAMED = 40


def _bounded(measure: dict) -> dict:
    """A measure as the conversation carries it: the same figures, with each record once, as its row, and a long list cut
    and counted."""
    return {**{k: v for k, v in measure.items() if k != "items"}, "rows": measure["rows"][:NAMED],
            "rows_more": max(len(measure["rows"]) - NAMED, 0)}


class OperationsExecutors:
    """Needs the host's session, role, user_id and _firm()."""

    def _operations_map(self) -> dict:
        return {k: getattr(self, k) for k in OPERATIONS_TOOLS}

    async def read_operations_scoreboard(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import operations_scoreboard as ops

        # The gateway checks the catalogue's roles; the module checks again and leaves out what a role may not read.
        try:
            result = await ops.view(self.session, await self._firm(), role=str(self.role), user_id=self.user_id)
        except ops.OperationsError as exc:
            from app.llm.executors import ExecutorError

            raise ExecutorError(str(exc))
        if result["applies"]:
            result["message"] = ops.said(result)
            result["metrics"] = [_bounded(m) for m in result["metrics"]]
        return result
