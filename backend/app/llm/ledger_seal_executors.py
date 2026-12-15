"""The conversation's tool for the ledger seal. Read only; compliance and branch leaders, who are not the ones who run the database.

Mixed into ``ToolExecutors`` (app/llm/executors.py). ``ExecutorError`` is imported where it is raised.
"""
from __future__ import annotations

from typing import Any

from app.models.enums import UserRole

LEDGER_SEAL_READERS = frozenset({UserRole.COMPLIANCE, UserRole.BRANCH_LEADER})
LEDGER_SEAL_TOOLS = ("read_ledger_seal",)


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


class LedgerSealExecutors:
    """Needs the host's session, role and _firm()."""

    def _ledger_seal_map(self) -> dict:
        return {k: getattr(self, k) for k in LEDGER_SEAL_TOOLS}

    async def read_ledger_seal(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import ledger_seal

        if self.role not in LEDGER_SEAL_READERS:
            raise _error("The ledger seal is taken and checked by compliance and branch leaders.")
        firm = await self._firm()
        held = (inputs.get("held_seal") or "").strip() or None
        if held:
            result = await ledger_seal.check(self.session, firm, held)
            result["message"] = ledger_seal.message(result, held) if result["state"] != "not_a_seal" else result["reason"]
            return result
        result = await ledger_seal.seal(self.session, firm)
        result["message"] = ledger_seal.message(result)
        return result
