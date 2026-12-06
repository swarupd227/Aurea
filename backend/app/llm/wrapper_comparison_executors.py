"""The conversation's tools for the wrapper comparison (B-534): lay SIF, Category III AIF and an advisory hedge on one stated return,
and keep that comparison with the program-selection version.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in
``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError`` is imported
where it is raised, because executors.py imports this module. No client holds either tool.
"""
from __future__ import annotations

from datetime import date
from typing import Any

WRAPPER_COMPARISON_TOOLS = ("read_wrapper_comparison", "record_wrapper_comparison")


def _terms(inputs: dict) -> dict:
    from app.aurea_core import wrapper_comparison as wc

    return {k: inputs.get(k) for k in wc.TERM_KEYS}


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class WrapperComparisonExecutors:
    """Needs the host's session, firm_id, role and _shelf_user()."""

    def _wrapper_comparison_map(self) -> dict:
        return {k: getattr(self, k) for k in WRAPPER_COMPARISON_TOOLS}

    async def read_wrapper_comparison(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import wrapper_comparison as wc

        if str(self.role) not in wc.READERS:    # the gateway checks the catalogue's roles; this re-checks
            raise _error(wc.REFUSED_READER)
        if not inputs.get("household_id"):
            raise _error("Name the household: the wrappers are compared for one household at a time.")
        try:
            result = await wc.comparison(self.session, self.firm_id, **_terms(inputs))
        except wc.WrapperError as exc:
            raise _error(exc)
        result["can_record"] = str(self.role) in wc.RECORDERS
        return result

    async def record_wrapper_comparison(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import wrapper_comparison as wc

        try:
            kept = await wc.record(self.session, self.firm_id, recorded_by=await self._shelf_user(), role=str(self.role), **_terms(inputs))
            result = await wc.comparison(self.session, self.firm_id, **_terms(inputs))
        except wc.WrapperError as exc:
            raise _error(exc)
        result["can_record"] = True
        result["kept"] = kept
        result["message"] = (f"Kept as version {kept['version']} of the household's wrapper comparisons"
                             + (f", with program selection version {kept['selection_version']}" if kept["selection_version"] else ", with no program selection on file")
                             + f". The return is {wc.STATED}. It places nothing, sends nothing and changes no selection.")
        return result

    async def _wrapper_comparison_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, markets, wrapper_comparison as wc

        try:
            r = await wc.prepare(self.session, self.firm_id, role=str(self.role), **_terms(inputs))
        except wc.WrapperError as exc:
            raise _error(exc)
        v = r["view"]
        money = lambda x: markets.money(x, "INR")    # noqa: E731
        assessed = [t for t in v["taxpayers"] if t["state"] == "assessed"]
        rows: list[tuple[str, Any]] = [
            ("Household", v["household"]), ("Stated return", f"{v['stated']['rate']:g}% a year before tax, {wc.STATED}"),
            ("Stated from", r["document"]), ("Worked on", f"{money(v['amount'])} for {v['months']} months"),
            ("Taxpayers assessed", f"{len(assessed)} of {len(v['taxpayers'])}")]
        for key, label in wc.WRAPPERS.items():
            states = [t["wrappers"][key] for t in assessed]
            ok = sum(1 for w in states if w["state"] == "assessed")
            rows.append((label, f"{ok} of {len(assessed)} worked; the rest not assessed" if ok else "Not assessed: " + (states[0].get("short") or "")))
        sel = v["selection"]
        rows.append(("Kept with", f"Program selection version {sel['version']} of {firm_time.spoken(date.fromisoformat(sel['decided_on']))}"
                     if sel else "No program selection on file: it is kept without one"))
        rows.append(("Version", f"The household's comparison number {r['version']}; earlier ones stay on file"))
        rows.append(("Effect", "Adds a comparison to the adviser's file; edits nothing, places no order and sends nothing to the client"))
        return rows
