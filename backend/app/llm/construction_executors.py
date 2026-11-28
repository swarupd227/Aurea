"""The conversation's tools for India's construction scoreboard (B-448): read the catalogue, and record why a
regular-plan holding is kept.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card
in ``preview_change``. The card is the module's ``prepare_exception``: every check the write makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

CONSTRUCTION_TOOLS = ("read_construction_scoreboard", "record_plan_exception")
_TERMS = ("mandate_id", "symbol", "reason", "document")
# The most names the conversation is handed for one measure. The card and the page say how many more there are.
NAMED = 40
_LISTS = ("items", "holdings", "taxpayers")


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _bounded(metric: dict) -> dict:
    """A measure as the conversation carries it: the same figures, with long lists of names cut and counted."""
    data = {k: (v[:NAMED] if k in _LISTS and isinstance(v, list) else v) for k, v in metric["data"].items()}
    return {**metric, "rows": metric["rows"][:NAMED], "rows_more": max(len(metric["rows"]) - NAMED, 0), "data": data}


class ConstructionExecutors:
    """Needs the host's session, role, user_id, _firm() and _shelf_user()."""

    def _construction_map(self) -> dict:
        return {k: getattr(self, k) for k in CONSTRUCTION_TOOLS}

    async def read_construction_scoreboard(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import construction_scoreboard as cs

        # The gateway checks the catalogue's roles; the module checks again and leaves out what a role may not read.
        try:
            result = await cs.view(self.session, await self._firm(), role=str(self.role), user_id=self.user_id)
        except cs.ScoreboardError as exc:
            raise _error(exc)
        if result["applies"]:
            result["message"] = cs.said(result)
            result["metrics"] = [_bounded(m) for m in result["metrics"]]
        return result

    async def record_plan_exception(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import construction_scoreboard as cs

        if str(self.role) not in cs.RECORDERS:
            raise _error(cs.REFUSED_RECORD)
        try:
            done = await cs.record_exception(self.session, self.firm_id, by=await self._shelf_user(), role=str(self.role),
                                             user_id=self.user_id, **{k: inputs.get(k) for k in _TERMS})
        except cs.ScoreboardError as exc:
            raise _error(exc)
        result = await self.read_construction_scoreboard({})
        result["metrics"] = [m for m in result["metrics"] if m["key"] == "direct_plan_share"]
        result["recorded"] = done
        result["message"] = (f"{done['client']}: the reason for keeping {done['symbol']} on {done['mandate']} is on file. The holding "
                             "stays a regular plan in the direct-plan share, shown with its exception. Nothing was placed on any account "
                             "and nothing was sent to the client.")
        return result

    async def _plan_exception_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons recording it would be refused."""
        from app.aurea_core import construction_scoreboard as cs, firm_time

        if str(self.role) not in cs.RECORDERS:
            raise _error(cs.REFUSED_RECORD)
        try:
            p = await cs.prepare_exception(self.session, self.firm_id, role=str(self.role), user_id=self.user_id,
                                           **{k: inputs.get(k) for k in _TERMS})
        except cs.ScoreboardError as exc:
            raise _error(exc)
        prior = p["prior"]
        return [
            ("Client", p["household"].name), ("Mandate", p["mandate"].name),
            ("Holding", f"{p['instrument'].symbol}: {p['instrument'].name}"), ("Plan", "Regular"),
            ("Value on the book", cs.markets.money_for(p["firm"])(p["value"])), ("Reason", p["reason"]), ("Document", p["document"]),
            ("Recorded", firm_time.spoken(p["today"])),
            ("Replaces", f"{prior.reason} ({prior.document}), recorded {prior.recorded_on.isoformat()}" if prior else None),
            ("Changes", "Adds the exception beside the holding; the plan, the holding and any order stay as they are"),
        ]
