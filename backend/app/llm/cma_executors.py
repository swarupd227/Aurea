"""The conversation's side of the workings behind the planning returns (B-428, `aurea_core/cma_build_up.py`): the
valuation sensitivity, which only reads, and what `record_assumption_set` takes and shows beyond single figures.

Mixed into ``ToolExecutors`` (app/llm/executors.py). The write stays `assumptions.record`, behind the same Confirm card
as every version; ``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

import uuid
from typing import Any

from app.aurea_core import cma_build_up

CMA_TOOLS = ("read_valuation_sensitivity",)
_TERMS = ("components", "vintage", "vintage_on", "methodology", "cross_checks")


def cma_terms(inputs: dict[str, Any]) -> dict[str, Any]:
    return {k: inputs.get(k) for k in _TERMS}


def cma_rows(workings: dict) -> list[tuple[str, Any]]:
    """What a version would carry beside its figures, for the Confirm card: each component before and after with its
    source and date, what a build-up still lacks, the vintage, the note in full and each cross-check."""
    shown = cma_build_up.shown
    out: list[tuple[str, Any]] = []
    for c in workings["component_changes"]:
        after = "withdrawn" if c["withdrawn"] else f"{shown(c['unit'], c['after'])}, as of {c['as_of']}"
        out.append((c["label"], f"{shown(c['unit'], c['before'])} → {after}"))
        if c["source"]:
            out.append(("Component source", c["source"]))
    for i in workings["incomplete"]:
        missing = ", ".join(m.lower() for m in i["missing"])
        out.append((f"{i['label']} return", f"Stays as it is: no {missing} on file"))
    for c in workings["cross_check_changes"]:
        figure = f"Cross-check, {c['label'][0].lower()}{c['label'][1:]}"
        if c["withdrawn"]:
            out.append((figure, f"Withdrawn: {c['source']}"))
            continue
        in_use = shown(c["unit"], c["in_use"])
        out.append((figure, f"{shown(c['unit'], c['after'])} as of {c['as_of']} beside {in_use} in use; shown, never used"))
        out.append(("Cross-check source", c["source"]))
    if workings["methodology_changed"]:
        out.append(("Methodology note", workings["methodology"]))
    if workings["vintage"]:
        out.append(("Vintage", f"{workings['vintage']}, dated {workings['vintage_on']}"))
    return out


def _said(result: dict) -> str:
    start = result["starting_multiple"]
    rows = "; ".join(f"{r['exit_multiple']:g}x: {cma_build_up.shown('rate', round(r['return'], 4))}" for r in result["rows"])
    text = (f"Equity return over {result['years']} years from a starting multiple of {start['value']:g}x ({start['basis']}), "
            f"by exit multiple: {rows}. In use: {cma_build_up.shown('rate', result['in_use']['value'])}.")
    if result["household"] and not result["household"]["goals"]:
        text += f" {result['household']['name']} has no goals on file, so no likelihood is assessed."
    return f"{text} Estimates; nothing was saved or changed."


class CmaExecutors:
    """Needs the host's session, firm_id, role and _firm()."""

    def _cma_map(self) -> dict:
        return {k: getattr(self, k) for k in CMA_TOOLS}

    async def read_valuation_sensitivity(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import assumptions
        from app.llm.executors import ExecutorError

        household_id = None
        if inputs.get("household_id"):
            try:
                household_id = uuid.UUID(str(inputs["household_id"]))
            except (TypeError, ValueError):
                raise ExecutorError("household_id must be an id from a read tool.") from None
        multiples = inputs.get("exit_multiples")
        if isinstance(multiples, (int, float, str)):
            multiples = [multiples]
        try:
            result = await cma_build_up.sensitivity(
                self.session, await self._firm(), role=self.role, exit_multiples=multiples, years=inputs.get("years"),
                starting_multiple=inputs.get("starting_multiple"), household_id=household_id)
        except assumptions.AssumptionError as exc:
            raise ExecutorError(str(exc)) from None
        result["message"] = _said(result)
        return result
