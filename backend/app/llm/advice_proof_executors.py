"""The conversation's tool for the proof of one piece of advice.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers it in its executor map. Read only: it states what the
record holds about one proposal and writes nothing. ``ExecutorError`` is imported where it is raised, because executors.py
imports this module.
"""
from __future__ import annotations

import uuid
from typing import Any

from app.models.enums import UserRole

# Those who advise or supervise, the portfolio team and operations. Never a client.
ADVICE_PROOF_READERS = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER, UserRole.PORTFOLIO_TEAM, UserRole.COMPLIANCE,
                                  UserRole.BRANCH_LEADER, UserRole.OPERATIONS})
ADVICE_PROOF_TOOLS = ("read_advice_proof",)


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


class AdviceProofExecutors:
    """Needs the host's session, firm_id, role and _firm()."""

    def _advice_proof_map(self) -> dict:
        return {k: getattr(self, k) for k in ADVICE_PROOF_TOOLS}

    async def read_advice_proof(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import advice_proof

        if self.role not in ADVICE_PROOF_READERS:
            raise _error("The proof of a piece of advice is read by advisers, paraplanners, the portfolio team, operations, "
                         "compliance and branch leaders.")
        try:
            rid = uuid.UUID(str(inputs.get("recommendation_id")))
        except (TypeError, ValueError):
            raise _error("recommendation_id must be a proposal's id from read_recommendations or read_licences this turn.")
        result = await advice_proof.for_recommendation(self.session, await self._firm(), rid)
        if result is None:
            raise _error(f"Proposal {rid} not found or access denied")
        result["message"] = advice_proof.message(result)
        return result
