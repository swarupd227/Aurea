"""The conversation's tools for mutual fund schemes and their facts (B-426): add one by its AMFI code, record what its
documents state, and read both. Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers the tools and asks
this for their Confirm cards. Every card is the module's ``prepare``: every check the write makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

SCHEME_TOOLS = ("read_scheme", "add_scheme", "record_scheme_facts")
ADD_TERMS = ("amfi_code", "asset_class", "tax_class", "document", "plan", "symbol", "scheme", "amc")
FACT_TERMS = ("symbol", "document", "as_of", "cap_segment", "debt_kind", "credit_profile", "exit_load", "inflow_status", "inflow_note",
              "aum_crore", "aum_on", "manager_name", "manager_since", "benchmark_name", "option", "tax_class", "amc", "plan")


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class SchemeExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _scheme_map(self) -> dict:
        return {k: getattr(self, k) for k in SCHEME_TOOLS}

    async def read_scheme(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scheme_facts as sf

        firm = await self._firm()
        if not sf.applies(firm):
            return {**await sf.overview(self.session, firm), "message": "Mutual fund schemes are read for an Indian firm."}
        if not inputs.get("symbol"):
            result = await sf.overview(self.session, firm)
            result["message"] = (f"{len(result['schemes'])} scheme(s) on file, {result['with_facts']} with at least one fact recorded, "
                                 f"{result['suspended']} with inflows suspended. A fact not recorded is not assessed.")
            return result
        try:
            inst = await sf.find(self.session, firm_id=self.firm_id, ref=inputs.get("symbol"))
        except sf.SchemeError as exc:
            raise _error(exc)
        result = await sf.view(self.session, firm, inst)
        missing = [f["label"] for f in result["facts"] if f["value"] is None]
        result["message"] = (f"{inst.symbol}: {result['recorded']} of {result['of']} facts recorded from documents. "
                             + (f"Not recorded: {', '.join(missing)}. " if missing else "")
                             + ("Inflows are suspended, so no new purchase of it is placed. " if result["suspended"] else "")
                             + ("" if result["nav"] else "No real NAV is on file."))
        return result

    async def add_scheme(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scheme_facts as sf

        firm = await self._firm()
        try:
            inst = await sf.add_scheme(self.session, firm, self.role, by=await self._shelf_user(), **_terms(inputs, ADD_TERMS))
        except sf.SchemeError as exc:
            raise _error(exc)
        result = await sf.view(self.session, firm, inst)
        result["message"] = (f"Added {inst.symbol}, {inst.name}. No price was written: its NAV comes from AMFI at the next price run. "
                             "It is offered to nobody until its shelf decision and target market are recorded. "
                             "Its facts read not recorded until someone records them from its documents.")
        return result

    async def record_scheme_facts(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scheme_facts as sf

        firm = await self._firm()
        try:
            ready = await sf.record_facts(self.session, firm, self.role, by=await self._shelf_user(), **_terms(inputs, FACT_TERMS))
        except sf.SchemeError as exc:
            raise _error(exc)
        result = await sf.view(self.session, firm, ready["instrument"])
        said = ["Recorded from the document."]
        if ready["outranked"]:
            said.append(f"A later document already states {', '.join(sf.LABELS[k].lower() for k in ready['outranked'])}, so that stands.")
        if result["suspended"]:
            said.append("Inflows are suspended: the rebalancer, a direct order and a SIP buy none of it. Sales go ahead.")
        if result["other_plans"]:
            said.append(f"Recorded for this plan only; {', '.join(p['symbol'] for p in result['other_plans'])} keeps its own record.")
        result["message"] = " ".join(said)
        return result

    async def _scheme_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, markets, scheme_facts as sf

        firm = await self._firm()
        try:
            if tool_key == "add_scheme":
                r = await sf.prepare_scheme(self.session, firm, self.role, **_terms(inputs, ADD_TERMS))
                return [("Scheme", r["name"]), ("AMFI code", r["amfi_code"]), ("Symbol", r["symbol"]), ("ISIN", r["isin"] or "Not on file"),
                        ("Fund house", r["amc"] or "Not on file"), ("AMFI category", r["category"] or "Not on file"),
                        ("Plan", f"{r['plan'].capitalize()}, from {r['plan_from']}"), ("Asset class", r["asset_class"].replace("_", " ").capitalize()),
                        ("Tax class", sf.TAX_CLASSES[r["tax_class"]]), ("Document", r["document"]),
                        ("Price", "None written. The NAV comes from AMFI at the next price run")]
            p = await sf.prepare_facts(self.session, firm, self.role, **_terms(inputs, FACT_TERMS))
            inst, say = p["instrument"], markets.money_for(firm)
            now = {c: getattr(p["before"], c) for columns in sf.GROUPS.values() for c in columns}
            rows: list[tuple[str, Any]] = [("Scheme", f"{inst.symbol} · {inst.name}"), ("Document", p["document"]),
                                           ("Dated", firm_time.spoken(p["as_of"]))]
            for key, label in sf.LABELS.items():
                if key not in p["facts"]:
                    continue
                new, old = sf.show(p["facts"], key, say), sf.show(now, key, say)
                if key in p["outranked"]:
                    rows.append((label, f"{new}. Kept on record; {old} stands, from a document of {firm_time.spoken(p['outranked'][key].as_of)}"))
                else:
                    rows.append((label, f"{old} becomes {new}" if old and old != new else new))
            marks, tags = p["marks"], inst.values_tags or {}
            if "tax_class" in marks:
                was = sf.TAX_CLASSES.get(tags.get("tax_class") or "") or "Not on file"
                rows.append(("Tax class", f"{was} becomes {sf.TAX_CLASSES[marks['tax_class']]}. Tax estimates read it"))
            if "amc" in marks:
                rows.append(("Fund house", f"{tags.get('amc') or 'Not on file'} becomes {marks['amc']}"))
            if "fund_plan" in marks:
                rows.append(("Plan", marks["fund_plan"].capitalize()))
            if p["facts"].get("inflow_status") == "suspended" and "inflow_status" not in p["outranked"]:
                rows.append(("Effect", "No new purchase: the rebalancer, a direct order and a SIP. Sales go ahead"))
            if p["other_plans"]:
                rows.append(("Not covered", ", ".join(i.symbol for i in p["other_plans"]) + " (record it separately)"))
            return rows
        except sf.SchemeError as exc:
            raise _error(exc)
