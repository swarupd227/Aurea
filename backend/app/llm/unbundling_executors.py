"""The conversation's tools for the unbundling comparison (B-539): a unit-linked or endowment policy against a term policy plus a
fund on the adviser's stated figures, and keeping one in the household's file.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in
``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError`` is imported
where it is raised, because executors.py imports this module. No client holds either tool.
"""
from __future__ import annotations

from typing import Any

UNBUNDLING_TOOLS = ("read_unbundling_comparison", "record_unbundling_comparison")


def _terms(inputs: dict) -> dict:
    from app.aurea_core import unbundling

    return {k: (None if inputs.get(k) == "" else inputs.get(k)) for k in unbundling.TERM_KEYS}


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class UnbundlingExecutors:
    """Needs the host's session, firm_id, role and _shelf_user()."""

    def _unbundling_map(self) -> dict:
        return {k: getattr(self, k) for k in UNBUNDLING_TOOLS}

    async def read_unbundling_comparison(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import unbundling

        if str(self.role) not in unbundling.READERS:    # the gateway checks the catalogue's roles; this re-checks
            raise _error(unbundling.REFUSED_READER)
        if not inputs.get("household_id"):
            raise _error("Name the household: the comparison is laid out for one household's policy at a time.")
        try:
            result = await unbundling.comparison(self.session, self.firm_id, **_terms(inputs))
        except unbundling.UnbundlingError as exc:
            raise _error(exc)
        result["can_record"] = str(self.role) in unbundling.RECORDERS
        return result

    async def record_unbundling_comparison(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import unbundling

        try:
            kept = await unbundling.record(self.session, self.firm_id, recorded_by=await self._shelf_user(), role=str(self.role),
                                           **_terms(inputs))
            result = await unbundling.comparison(self.session, self.firm_id, **_terms(inputs))
        except unbundling.UnbundlingError as exc:
            raise _error(exc)
        result["can_record"] = True
        result["kept"] = kept
        result["message"] = (f"Kept as version {kept['version']} of this policy's unbundling comparisons. The term premium and the fund return are "
                             f"{unbundling.STATED}. It surrenders nothing, moves no money, changes no SIP and is not shown to the client.")
        return result

    async def _unbundling_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import markets, unbundling

        try:
            r = await unbundling.prepare(self.session, self.firm_id, role=str(self.role), **_terms(inputs))
        except unbundling.UnbundlingError as exc:
            raise _error(exc)
        v, firm = r["view"], r["firm"]
        say = markets.money_for(firm)
        p, a = v["policy"], v["alternative"]
        s = a["stated"]
        lvl = f"{a['level_return'] * 100:.2f}% a year" if a["level_return"] is not None else "Not found between -99% and 100%"
        rows: list[tuple[str, Any]] = [
            ("Household", v["household"]), ("Policy", f"{p['person']}'s {p['product_label'].lower()} with {p['provider']}"),
            ("Statement", f"{p['statement_date']}, {p['source_document']}"),
            ("Term premium", f"{say(s['term_premium'])} a year, {unbundling.STATED}"),
            ("Term cover quoted", f"{say(s['term_cover'])} against {say(p['sum_assured'])} on the policy" if p["sum_assured"] is not None
             else f"{say(s['term_cover'])}; the policy's sum assured is not on file"),
            ("Fund return", f"{s['fund_return_percent']:g}% a year, {unbundling.STATED}"),
            ("Stated from", r["document"]),
            ("Policy at maturity", f"{say(a['policy_benefit']['amount'])} {a['policy_benefit']['basis']}, on {a['policy_benefit']['on']}"),
            ("Term plus fund at maturity", say(a["fund_value_at_maturity"])),
            ("Difference", f"{say(abs(a['gap']))}: {a['gap_reading']}"), ("Fund return at which they end level", lvl)]
        link = v["proceeds"]
        if link:
            rows.append(("Surrender proceeds for", f"{link['sip']['fund']}, {say(link['sip']['amount'])} a month"
                         + (f", towards {link['sip']['goal']}" if link["sip"]["goal"] else ", saving towards no goal")
                         + (f"; {say(link['proceeds'])} covers {link['instalments_covered']} instalments" if link["state"] == "linked" else "")))
        rows.append(("Version", f"This policy's comparison number {r['version']}; earlier ones stay on file"))
        rows.append(("Effect", "Adds a comparison to the adviser's file; surrenders nothing, moves no money, changes no SIP and sends nothing to the client"))
        return rows
