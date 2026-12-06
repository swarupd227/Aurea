"""The conversation's tool for category checks and the expense ratio slab (B-544): read a scheme's recorded expense ratio against the cap
for its assets (none is on file), a "large and mid cap" scheme's disclosure against its category minimum, and what holders pay.

Mixed into ``ToolExecutors`` (app/llm/executors.py). It reads only and writes nothing, so it has no Confirm card; the pane draws its result.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

CATEGORY_TOOLS = ("read_category_checks",)


class CategoryCheckExecutors:
    """Needs the host's session, role and _firm()."""

    def _category_check_map(self) -> dict:
        return {k: getattr(self, k) for k in CATEGORY_TOOLS}

    async def read_category_checks(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import category_checks
        from app.llm.executors import ExecutorError

        try:
            result = await category_checks.view(self.session, await self._firm(), role=str(self.role), symbol=inputs.get("symbol") or None)
        except category_checks.CategoryError as exc:
            raise ExecutorError(str(exc))
        result["message"] = category_checks.said(result)
        return result
