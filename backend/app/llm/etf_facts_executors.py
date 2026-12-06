"""The conversation's tools for a passive product's recorded screen (B-542): read what is on file and record a screen or document's facts.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in ``preview_change``.
The card is the module's ``prepare_facts``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised,
because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

ETF_TOOLS = ("read_etf_facts", "record_etf_facts")
FACT_TERMS = ("symbol", "document", "as_of", "vehicle", "spread_pct", "premium_discount_pct", "avg_traded_value", "traded_value_days")


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class EtfFactsExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _etf_facts_map(self) -> dict:
        return {k: getattr(self, k) for k in ETF_TOOLS}

    async def read_etf_facts(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import etf_facts
        from app.llm.executors import ExecutorError

        try:
            result = await etf_facts.overview(self.session, await self._firm(), inputs.get("symbol") or None)
        except etf_facts.EtfError as exc:
            raise ExecutorError(str(exc))
        if not result["applies"]:
            result["message"] = "Passive product facts are recorded for an Indian firm."
            return result
        result["message"] = (f"{len(result['products'])} product(s), {result['checks']} ETF(s) whose recorded screen is absent, stale or thin. "
                             "A fact not recorded is not assessed: nothing is read from a name or fetched, and no iNAV is held.")
        return result

    async def record_etf_facts(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import etf_facts
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        try:
            ready = await etf_facts.record_facts(self.session, firm, self.role, by=await self._shelf_user(), **_terms(inputs, FACT_TERMS))
            result = await etf_facts.overview(self.session, firm, ready["instrument"].symbol)
        except etf_facts.EtfError as exc:
            raise ExecutorError(str(exc))
        said = ["Recorded from the screen or document."]
        if ready["outranked"]:
            said.append(f"A later record already states {', '.join(x.lower() for x in ready['outranked'])}, so that stands.")
        said.append("Nothing was fetched and no iNAV is held. It buys and sells nothing.")
        result["message"] = " ".join(said)
        return result

    async def _etf_facts_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import etf_facts, firm_time
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        try:
            p = await etf_facts.prepare_facts(self.session, firm, self.role, **_terms(inputs, FACT_TERMS))
        except etf_facts.EtfError as exc:
            raise ExecutorError(str(exc))
        inst, facts, before = p["instrument"], p["facts"], p["before"]
        rows: list[tuple[str, Any]] = [("Product", f"{inst.symbol} · {inst.name}"), ("Source", p["document"]), ("Dated", firm_time.spoken(p["as_of"]))]
        shown = {"vehicle": lambda v: etf_facts.VEHICLES[v]["label"], "spread_pct": lambda v: f"{v:g}%",
                 "premium_discount_pct": lambda v: f"{abs(v):g}% {'premium' if v > 0 else 'discount' if v < 0 else 'to iNAV'}",
                 "avg_traded_value": lambda v: f"{v:,.0f} a day"}
        for key, label in etf_facts.LABELS.items():
            if key not in facts:
                continue
            new, old = shown[key](facts[key]), (shown[key](getattr(before, key)) if getattr(before, key) is not None else None)
            if label in p["outranked"]:
                rows.append((label, f"{new}. Kept on record; {old} stands, from a later record"))
            else:
                rows.append((label, f"{old} becomes {new}" if old and old != new else new))
        if facts.get("traded_value_days"):
            rows.append(("Average spans", f"{facts['traded_value_days']} days"))
        rows.append(("Note", "As the screen or document states it: nothing is fetched or worked out, no iNAV is held, and it buys and sells nothing"))
        return rows
