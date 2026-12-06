"""The conversation's tools for the international routes (B-548): read the overseas fund headroom and GIFT City funds on file, lay out the foreign-asset
checklist for a person's direct holdings, put the three routes side by side, and record a fund's headroom, a GIFT City fund and a holding's particulars.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in ``preview_change``.
Each card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised.
"""
from __future__ import annotations

from typing import Any

ROUTE_TOOLS = ("read_international_routes", "check_foreign_asset_items", "compare_international_routes", "record_overseas_fund_headroom",
               "record_gift_city_fund", "record_foreign_holding")
HEADROOM_TERMS = ("symbol", "limit_kind", "headroom_usd", "notice_on", "document", "subscriptions")
GIFT_TERMS = ("symbol", "structure", "fund_house", "notice_on", "document", "fund_currency", "minimum_usd", "expense_ratio_pct", "redemption_terms",
              "lock_in_months", "lrs_applies", "tax_note")
HOLDING_TERMS = ("person_id", "symbol", "broker", "country", "statement_on", "document", "first_acquired_on")
COMPARE_TERMS = ("feeder", "direct", "gift", "person_id", "amount")


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class InternationalRoutesExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _international_routes_map(self) -> dict:
        return {k: getattr(self, k) for k in ROUTE_TOOLS}

    async def read_international_routes(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import international_routes as ir
        from app.llm.executors import ExecutorError

        try:
            result = await ir.overview(self.session, await self._firm(), self.role)
        except ir.RouteError as exc:
            raise ExecutorError(str(exc))
        if not result["applies"]:
            result["message"] = "International routes are recorded for an Indian firm."
            return result
        result["message"] = (f"{len(result['headroom'])} overseas fund headroom(s) and {len(result['gift_city_funds'])} GIFT City fund(s) on file. A headroom is what the fund "
                             f"house's notice states, with its date; {len(result['schemes_without_notice'])} international scheme(s) have no notice recorded, which is not assessed. "
                             "The industry figures are assumed and not reviewed by counsel. Nothing is blocked.")
        return result

    async def check_foreign_asset_items(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import international_routes as ir
        from app.llm.executors import ExecutorError

        try:
            result = await ir.disclosure_checklist(self.session, await self._firm(), self.role, person_id=inputs.get("person_id"))
        except ir.RouteError as exc:
            raise ExecutorError(str(exc))
        result["message"] = (result.get("said") or f"{len(result['holdings'])} direct overseas holding(s), each with the items to have ready for the return's foreign-asset "
                             "disclosure and where each stands.") + " " + ir.DISCLAIMER if result["applies"] else "International routes are recorded for an Indian firm."
        return result

    async def compare_international_routes(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import international_routes as ir
        from app.llm.executors import ExecutorError

        try:
            result = await ir.compare_routes(self.session, await self._firm(), self.role, **_terms(inputs, COMPARE_TERMS))
        except ir.RouteError as exc:
            raise ExecutorError(str(exc))
        result["message"] = ("The routes side by side on cost, tax and liquidity, each cell a recorded fact, a named estimate or not assessed. Laid out and not advised on; "
                             "nothing was recorded, remitted or bought.") if result["applies"] else "International routes are recorded for an Indian firm."
        return result

    async def record_overseas_fund_headroom(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import international_routes as ir
        from app.llm.executors import ExecutorError

        try:
            result = await ir.record_headroom(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, HEADROOM_TERMS))
        except ir.RouteError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded, from the fund house's notice, with its date. It is shown and blocks nothing: the next notice is a new record."
        return result

    async def record_gift_city_fund(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import international_routes as ir
        from app.llm.executors import ExecutorError

        try:
            result = await ir.record_gift_fund(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, GIFT_TERMS))
        except ir.RouteError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded as a GIFT City fund, with the terms its document states. A term it does not state reads not recorded, and nothing is assumed."
        return result

    async def record_foreign_holding(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import international_routes as ir
        from app.llm.executors import ExecutorError

        try:
            result = await ir.record_foreign_holding(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, HOLDING_TERMS))
        except ir.RouteError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded from the overseas broker's statement. The checklist shows where each item stands; its wording is not reviewed by counsel."
        return result

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _international_routes_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time
        from app.aurea_core import international_routes as ir
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        usd = lambda v: f"USD {v:,.2f}" if v is not None else "Not recorded"  # noqa: E731
        try:
            if tool_key == "record_overseas_fund_headroom":
                p = await ir.prepare_headroom(self.session, firm, self.role, **_terms(inputs, HEADROOM_TERMS))
                was = p["previous"]
                return [("Scheme", f"{p['instrument'].symbol} · {p['instrument'].name}"), ("Limit", ir.LIMIT_KINDS[p["limit_kind"]]),
                        ("Headroom the notice states", usd(p["headroom_usd"])), ("Notice dated", spoken(p["notice_on"])),
                        ("Subscriptions", p["subscriptions"] or "Not stated"),
                        ("Industry figure held (assumed, not reviewed)", usd(p["industry_figure_usd"]) + (": the headroom is above it, check the notice" if p["above_industry_figure"] else "")),
                        ("Replaces", f"The notice of {spoken(was.notice_on)}: {usd(float(was.headroom_usd))}" if was else "Nothing on file"),
                        ("Evidence", p["document"]), ("Effect", "Shown beside the scheme; nothing is blocked and no order is read against it")]
            if tool_key == "record_gift_city_fund":
                p = await ir.prepare_gift_fund(self.session, firm, self.role, **_terms(inputs, GIFT_TERMS))
                none = "Not recorded"
                return [("Fund", f"{p['instrument'].symbol} · {p['instrument'].name}"), ("Structure (the document's words)", p["structure"]), ("Fund house", p["fund_house"]),
                        ("Currency", p["fund_currency"] or none), ("Minimum", usd(p["minimum_usd"])),
                        ("Expense ratio", f"{p['expense_ratio_pct']:g}% a year" if p["expense_ratio_pct"] is not None else none),
                        ("Redemption", p["redemption_terms"] or none), ("Lock-in", f"{p['lock_in_months']} months" if p["lock_in_months"] is not None else none),
                        ("A remittance counts (as the document says)", {"yes": "Yes", "no": "No", None: none}[p["lrs_applies"]]), ("Tax note (the document's words)", p["tax_note"] or none),
                        ("Document dated", spoken(p["notice_on"])), ("Replaces", "A record on file for this fund" if p["previous"] else "Nothing on file"), ("Evidence", p["document"]),
                        ("Effect", "The instrument reads as a GIFT City fund in the route comparison; no order, holding or remittance changes")]
            if tool_key == "record_foreign_holding":
                p = await ir.prepare_foreign_holding(self.session, firm, self.role, **_terms(inputs, HOLDING_TERMS))
                return [("Person", p["person"].full_name), ("Holding", f"{p['instrument'].symbol} · {p['instrument'].name}"), ("Overseas broker or custodian", p["broker"]),
                        ("Country", p["country"]), ("First acquired", spoken(p["first_acquired_on"]) or "Not recorded"), ("Statement dated", spoken(p["statement_on"])),
                        ("Replaces", "A record on file for this holding" if p["previous"] else "Nothing on file"), ("Evidence", p["document"]),
                        ("Effect", "Fills items on the foreign-asset checklist; no holding, cash or remittance changes, and no return is filed")]
        except ir.RouteError as exc:
            raise ExecutorError(str(exc))
        return []
