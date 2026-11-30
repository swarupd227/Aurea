"""The conversation's tools for the firm's return policy (B-507): read it, and record when a return is too young or too
small to show. The returns themselves are read by `read_performance` (`aurea_core/return_measures.py`).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card
in ``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _given(inputs: dict) -> dict:
    return {k: inputs.get(k) for k in ("min_months", "min_value", "reason")}


class ReturnPolicyExecutors:
    """Needs the host's session, firm_id, role and _me()."""

    def _return_policy_map(self) -> dict:
        return {"read_return_policy": self.read_return_policy, "record_return_policy": self.record_return_policy}

    async def read_return_policy(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import return_measures

        if str(self.role) not in return_measures.READERS:
            raise _error("The return policy is read by the firm's staff.")
        result = await return_measures.policy_view(self.session, firm_id=self.firm_id)
        stands = result["policy"]
        result["message"] = (f"Return policy: {result['summary']}. Recorded by {stands['recorded_by']} on {stands['recorded_on']}: "
                             f"{stands['reason']}" if stands else "No return policy is recorded, so no return is suppressed.")
        return result

    async def record_return_policy(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import return_measures

        try:
            me = await self._me()
            out = await return_measures.record(self.session, firm_id=self.firm_id, role=str(self.role),
                                               by=me.full_name or me.email, **_given(inputs))
        except return_measures.ReturnPolicyError as exc:
            raise _error(exc)
        out["message"] = f"Recorded. Returns are now {out['summary']}."
        return out

    async def _return_policy_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons the record would be refused."""
        from app.aurea_core import return_measures

        try:
            p = await return_measures.prepare(self.session, firm_id=self.firm_id, role=str(self.role), **_given(inputs))
        except return_measures.ReturnPolicyError as exc:
            raise _error(exc)
        return [("Stands", p["before"]), ("Becomes", p["after"]), ("Reason", p["reason"]),
                ("Applies to", "Every household and goal return, from now"),
                ("Changes", "No holding, price or published report")]
