"""The conversation's tools for a listed bond's facts and a REIT or InvIT distribution's parts (B-541): read them, record a bond from its contract
note or term sheet, and record a distribution from its statement.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in ``preview_change``.
Every card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised,
because executors.py imports this module.
"""
from __future__ import annotations

from datetime import date
from typing import Any

BOND_TOOLS = ("read_bonds_reits", "record_bond_facts", "record_reit_distribution")
BOND_TERMS = ("household_id", "institution", "value", "value_on", "document", "isin", "account_label", "person_id", "issuer", "face_value", "units",
              "coupon_rate", "stated_yield", "maturity_on", "rating", "rating_agency", "rated_on", "platform", "bought_on")
DISTRIBUTION_TERMS = ("household_id", "trust_kind", "unit_name", "paid_on", "document", "person_id", "interest", "dividend", "repayment_of_capital", "other",
                      "stated_total", "corrects_id", "reason")


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class BondsExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _bonds_map(self) -> dict:
        return {k: getattr(self, k) for k in BOND_TOOLS}

    async def read_bonds_reits(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import bonds
        from app.llm.executors import ExecutorError, _parse_uuid

        firm = await self._firm()
        try:
            result = await bonds.overview(self.session, firm, _parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None)
        except bonds.BondError as exc:
            raise ExecutorError(str(exc))
        if not result["applies"]:
            result["message"] = "Bond facts and distributions are recorded for an Indian firm."
            return result
        short = sum(1 for b in result["bonds"] if b["not_assessed"])
        result["message"] = (f"{len(result['bonds'])} bond(s) on file, {short} with a fact not recorded (not assessed); {len(result['distributions'])} distribution(s). "
                             "A rating and a yield are what a person recorded, with their dates, and nothing is fetched. Nothing is recommended and nothing is sold.")
        return result

    async def record_bond_facts(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import bonds
        from app.llm.executors import ExecutorError

        try:
            result = await bonds.record_bond(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, BOND_TERMS))
        except ValueError as exc:     # BondError, and held_away's own refusals
            raise ExecutorError(str(exc))
        result["message"] = "Recorded as a held-away line, counted once in net worth. The rating and the yield are the document's; it buys and sells nothing."
        return result

    async def record_reit_distribution(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import bonds
        from app.llm.executors import ExecutorError

        try:
            result = await bonds.record_distribution(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, DISTRIBUTION_TERMS))
        except bonds.BondError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Recorded, split as the statement splits it. How each part is taxed is not worked out here, and it moves no money."
        return result

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _bonds_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import bonds, firm_time, markets
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        money = lambda v: markets.money(v, firm.base_currency or "INR") if v is not None else None  # noqa: E731
        pct = lambda v: f"{v:g}% a year" if v is not None else "Not recorded"  # noqa: E731
        try:
            if tool_key == "record_bond_facts":
                p = await bonds.prepare_bond(self.session, firm, self.role, **_terms(inputs, BOND_TERMS))
                d = p["details"]
                return [("Household", p["household"].name), ("Bond", p["account_label"]), ("Issuer", d.get("issuer")), ("Held at", p["institution"]),
                        ("Owner", p["person"].full_name if p["person"] else "Joint"), ("Value", money(p["value"])), ("As at", spoken(p["value_on"])),
                        ("Face value", money(d["face_value"]) if "face_value" in d else "Not recorded"), ("Bonds", f"{d['units']:g}" if "units" in d else "Not recorded"),
                        ("Coupon", pct(d.get("coupon_rate"))), ("Stated yield", pct(d.get("stated_yield"))),
                        ("Matures", spoken(p["maturity_on"]) if p["maturity_on"] else "Not recorded"),
                        ("Rating", f"{d['rating']} by {d['rating_agency']}, on {spoken(date.fromisoformat(d['rated_on']))}" if d.get("rating") else "Not recorded"),
                        ("Platform", d.get("platform") or "Not recorded"), ("Bought", spoken(date.fromisoformat(d["bought_on"])) if d.get("bought_on") else None),
                        ("Replaces", "An earlier statement for the same bond" if p["replacing"] else "Nothing on file"),
                        ("Evidence", p["source"]), ("Note", "The rating and the yield are the document's, never fetched; it buys and sells nothing")]
            if tool_key == "record_reit_distribution":
                p = await bonds.prepare_distribution(self.session, firm, self.role, **_terms(inputs, DISTRIBUTION_TERMS))
                return [("Household", p["household"].name), ("Trust", bonds.TRUSTS[p["trust_kind"]]), ("Units", p["unit_name"]),
                        ("Unitholder", p["person"].full_name if p["person"] else "Joint"), ("Paid on", spoken(p["paid_on"])), ("Tax year", p["tax_year"]),
                        *[(bonds.COMPONENTS[k], money(v)) for k, v in p["parts"].items()], ("Total", money(p["total"])),
                        ("Statement's total", money(p["stated_total"]) if p["stated_total"] is not None else "Not stated"),
                        ("Replaces", f"The distribution of {spoken(p['corrects'].paid_on)}" if p["corrects"] else "Nothing on file"), ("Reason", p["reason"]),
                        ("Evidence", p["document"]), ("Note", "How each part is taxed is not worked out; it moves no money")]
        except bonds.BondError as exc:
            raise ExecutorError(str(exc))
        except ValueError as exc:      # held_away's refusals
            raise ExecutorError(str(exc))
        return []
