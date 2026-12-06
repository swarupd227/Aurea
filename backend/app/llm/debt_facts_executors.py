"""The conversation's tools for a debt scheme's maturity, duration and yield and the target-maturity ladder (B-545): read the facts, record
them from a factsheet, and lay a household's goal dates against the schemes that mature near them.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in ``preview_change``.
Every card is the module's ``prepare_facts``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised,
because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

DEBT_TOOLS = ("read_debt_facts", "record_debt_facts", "read_target_maturity_ladder")
FACT_TERMS = ("symbol", "document", "as_of", "maturity_on", "modified_duration", "stated_yield", "yield_basis")


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class DebtFactsExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _debt_facts_map(self) -> dict:
        return {k: getattr(self, k) for k in DEBT_TOOLS}

    async def read_debt_facts(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import debt_facts
        from app.llm.executors import ExecutorError

        try:
            result = await debt_facts.overview(self.session, await self._firm(), inputs.get("symbol") or None)
        except debt_facts.DebtError as exc:
            raise ExecutorError(str(exc))
        if not result["applies"]:
            result["message"] = "Debt scheme facts are recorded for an Indian firm."
            return result
        result["message"] = (f"{len(result['schemes'])} scheme(s), {result['no_maturity']} with no maturity recorded. A fact not recorded is not assessed: "
                             "nothing is read from a name or worked out, and the yield is the document's own figure.")
        return result

    async def record_debt_facts(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import debt_facts
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        try:
            ready = await debt_facts.record_facts(self.session, firm, self.role, by=await self._shelf_user(), **_terms(inputs, FACT_TERMS))
            result = await debt_facts.overview(self.session, firm, ready["instrument"].symbol)
        except debt_facts.DebtError as exc:
            raise ExecutorError(str(exc))
        said = ["Recorded from the document."]
        if ready["outranked"]:
            said.append(f"A later document already states {', '.join(x.lower() for x in ready['outranked'])}, so that stands.")
        said.append("The yield is the document's own figure, not a yield to maturity worked here. It buys and sells nothing.")
        result["message"] = " ".join(said)
        return result

    async def read_target_maturity_ladder(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import debt_facts
        from app.llm.executors import ExecutorError, _parse_uuid

        try:
            result = await debt_facts.ladder_of_household(self.session, await self._firm(), _parse_uuid(inputs.get("household_id") or "", "household_id"),
                                                    str(_parse_uuid(inputs["goal_id"], "goal_id")) if inputs.get("goal_id") else None)
        except debt_facts.DebtError as exc:
            raise ExecutorError(str(exc))
        if result is None:
            raise ExecutorError("Household not found or access denied")
        if not result["applies"]:
            result["message"] = "The target-maturity ladder is laid out for an Indian firm."
            return result
        undated = sum(1 for g in result["goals"] if g["status"] == "not_assessed")
        result["message"] = (f"{len(result['goals'])} goal(s); {undated} with no date on file (not assessed). Schemes are those with a maturity a person recorded, "
                             "nearest first. This is laid out and not advised on, and it gives no likelihood.")
        return result

    async def _debt_facts_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import debt_facts, firm_time
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        try:
            p = await debt_facts.prepare_facts(self.session, firm, self.role, **_terms(inputs, FACT_TERMS))
        except debt_facts.DebtError as exc:
            raise ExecutorError(str(exc))
        inst, facts, before = p["instrument"], p["facts"], p["before"]
        rows: list[tuple[str, Any]] = [("Scheme", f"{inst.symbol} · {inst.name}"), ("Document", p["document"]), ("Dated", firm_time.spoken(p["as_of"]))]
        shown = {"maturity_on": lambda v: firm_time.spoken(v), "modified_duration": lambda v: f"{v:g} years", "stated_yield": lambda v: f"{v:g}% a year"}
        for key, label in debt_facts.LABELS.items():
            if key not in facts:
                continue
            new, old = shown[key](facts[key]), (shown[key](getattr(before, key)) if getattr(before, key) is not None else None)
            if label in p["outranked"]:
                rows.append((label, f"{new}. Kept on record; {old} stands, from a later document"))
            else:
                rows.append((label, f"{old} becomes {new}" if old and old != new else new))
        if facts.get("yield_basis"):
            rows.append(("Yield is", f"{facts['yield_basis']}, as the document states it"))
        rows.append(("Note", "The figures are the document's: nothing is worked out or fetched, and it buys and sells nothing"))
        return rows
