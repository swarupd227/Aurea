"""The conversation's tool for the security and access log (B-604): failed sign-ins, who opened which household, refusals.

Mixed into ``ToolExecutors`` (app/llm/executors.py). It reads only. ``ExecutorError`` is imported where it is raised,
because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

ACCESS_LOG_TOOLS = ("read_access_log",)


class AccessLogExecutors:
    """Needs the host's session, role and _firm()."""

    def _access_log_map(self) -> dict:
        return {k: getattr(self, k) for k in ACCESS_LOG_TOOLS}

    async def read_access_log(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import access_log
        from app.llm.executors import ExecutorError

        # The gateway checks the catalogue's roles; the module checks again.
        try:
            result = await access_log.view(self.session, await self._firm(), role=self.role, days=inputs.get("days"),
                                           household_id=inputs.get("household_id"))
        except access_log.AccessLogError as exc:
            raise ExecutorError(str(exc))
        result["message"] = access_log.said(result)
        return result
