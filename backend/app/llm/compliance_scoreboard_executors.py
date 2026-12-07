"""The conversation's tool for India's compliance scoreboard (B-574). Reading only: nothing here writes.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers the tool in its executor map. ``ExecutorError`` is
imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

from app.llm.operations_executors import _bounded
from app.models.identity import User


class ComplianceScoreboardExecutors:
    """Needs the host's session, user_id and _firm()."""

    def _compliance_scoreboard_map(self) -> dict:
        return {"read_compliance_scoreboard": self.read_compliance_scoreboard}

    async def read_compliance_scoreboard(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import compliance_scoreboard as board

        # The gateway checks the catalogue's roles; the module checks again and leaves out what a role may not read.
        actor = await self.session.get(User, self.user_id) if self.user_id else None
        try:
            result = await board.view(self.session, await self._firm(), actor=actor)
        except board.ScoreboardError as exc:
            from app.llm.executors import ExecutorError

            raise ExecutorError(str(exc))
        if result["applies"]:
            result["message"] = board.said(result)
            result["metrics"] = [_bounded(m) for m in result["metrics"]]
        return result
