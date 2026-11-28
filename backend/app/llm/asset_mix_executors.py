"""The conversation's tools for the asset mix (B-427): read one household's, and record a class or split from a
document. Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers the tools and asks this for the Confirm
card. The card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError`` is imported
where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

ASSET_MIX_TOOLS = ("read_asset_mix", "record_asset_class")
RECORD_TERMS = ("symbol", "holding_id", "asset_class", "sub_class", "split", "credit_profile", "document", "as_of")


def _error(message: str):
    from app.llm.executors import ExecutorError

    return ExecutorError(message)


def _terms(inputs: dict) -> dict:
    return {k: inputs.get(k) for k in RECORD_TERMS if inputs.get(k) not in (None, "")}


class AssetMixExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _asset_mix_map(self) -> dict:
        return {k: getattr(self, k) for k in ASSET_MIX_TOOLS}

    async def read_asset_mix(self, inputs: dict[str, Any]) -> dict[str, Any]:
        import uuid

        from app.aurea_core import asset_mix, markets

        if self.role not in asset_mix.READERS:
            raise _error("Your role cannot read a client's asset mix.")
        try:
            household_id = uuid.UUID(str(inputs.get("household_id")))
        except ValueError:
            raise _error("Give the household_id from search_households.")
        result = await asset_mix.for_household(self.session, household_id, firm_id=self.firm_id)
        if result is None:
            raise _error(f"Household {household_id} not found or access denied")
        say = markets.money_for(await self._firm())
        totals = result["totals"]
        said = [f"{result['household']}: financial assets {say(totals['financial'])} of {say(totals['assets'])} in all assets, before any debts."]
        pct = lambda v: "no share" if v is None else f"{v * 100:.1f}%"
        shown = [f"{c['label']} {say(c['amount'])} ({pct(c['share_of_financial'])} of financial assets, {pct(c['share_of_assets'])} of all)"
                 for c in result["classes"] if c["amount"]]
        if shown:
            said.append("; ".join(shown) + ".")
        else:
            said.append("Nothing is on file to put into a class.")
        if totals["unclassified"]:
            said.append("What is unclassified has no class on file; it is not shared out among the others.")
        if result["not_converted"]:
            said.append(f"{len(result['not_converted'])} item(s) in another currency are left out of every figure.")
        if result["synthetic"]:
            said.append("Some of the managed book is valued at an invented price.")
        result["message"] = " ".join(said)
        return result

    async def record_asset_class(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import asset_mix

        firm = await self._firm()
        try:
            result = await asset_mix.record_class(self.session, firm, self.role, by=await self._shelf_user(), **_terms(inputs))
        except asset_mix.AssetMixError as exc:
            raise _error(str(exc))
        said = [f"Recorded for {result['recorded']}. It now reads: {result['reads_as']}."]
        if result["outranked"]:
            said.append("A later document already states this, so that one stands.")
        if result.get("scope") == "instrument":
            said.append("Every holding of it reads this, unless one holding has its own record.")
        result["message"] = " ".join(said)
        return result

    async def _asset_mix_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import asset_mix, firm_time

        firm = await self._firm()
        try:
            r = await asset_mix.prepare_record(self.session, firm, self.role, **_terms(inputs))
        except asset_mix.AssetMixError as exc:
            raise _error(str(exc))
        rows: list[tuple[str, Any]] = []
        if r["household"] is not None:
            rows.append(("Client", r["household"].name))
        rows += [("Holding" if r["line"] is not None else "Instrument", r["label"]), ("Document", r["document"]),
                 ("Dated", firm_time.spoken(r["as_of"]))]
        rows.append(("Reads", r["will_read"] if r["reads_now"] == r["will_read"] else f"{r['reads_now']} becomes {r['will_read']}"))
        if r["credit"]:
            rows.append(("Credit", f"{r['credit_now'] or 'Not recorded'} becomes {r['credit_will']}"))
        if r["outranked"]:
            rows.append(("Standing", "Kept on record; a later document stands"))
        rows.append(("Applies to", "This holding, and later statements of it" if r["line"] is not None
                     else "Every holding of it, here or elsewhere, without a record of its own"))
        return rows
