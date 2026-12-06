"""The conversation's read tool for a product's file (B-551): the five lenses, tier, target market, shelf decision and alternatives rejected.

Mixed into ``ToolExecutors`` (app/llm/executors.py). It reads only; ``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

PRODUCT_FILE_TOOLS = ("read_product_file",)


class ProductFileExecutors:
    """Needs the host's session, user_id, role and _firm()."""

    def _product_file_map(self) -> dict:
        return {k: getattr(self, k) for k in PRODUCT_FILE_TOOLS}

    async def read_product_file(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_distribution as pd, product_file
        from app.llm.executors import ExecutorError
        from app.models.identity import User

        firm = await self._firm()
        try:
            inst = await pd.instrument(self.session, firm.id, inputs.get("symbol"))
        except pd.DistributionError as exc:
            raise ExecutorError(str(exc))
        result = await product_file.reading(self.session, firm, inst, role=self.role, user=await self.session.get(User, self.user_id))
        held = sum(1 for lens in result["lenses"] if lens["state"] == "recorded")
        result["message"] = (f"{inst.symbol}: {held} of 5 lenses recorded, the rest not assessed; {result['alternatives']['count']} alternative(s) recorded as not taken. "
                             "The file reads what the product's own records hold and holds nothing back.")
        return result
