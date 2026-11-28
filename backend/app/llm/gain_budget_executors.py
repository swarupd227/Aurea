"""The conversation's tools for the annual gain budget (B-433): read where each taxpayer stands, and record a budget.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in
``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

import uuid
from typing import Any

GAIN_BUDGET_TOOLS = ("read_gain_budget", "record_gain_budget")
_TERMS = ("person_id", "entity_id", "tax_year", "amount", "document", "reason")


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict) -> dict:
    """Every named term, the missing ones as None, so the module says what is missing in its own words."""
    return {k: (None if inputs.get(k) == "" else inputs.get(k)) for k in _TERMS}


def _line(row: dict, say) -> str:
    """One taxpayer's year in a sentence."""
    budget = row["budget"]
    missing = sum(row["not_assessed"].values())
    tail = f", {missing} sale(s) not assessed" if missing else ""
    if budget is None:
        return f"{row['taxpayer']}: no gain budget on file; {say(row['used'])} used, {say(row['pending'])} pending{tail}"
    left = f"{say(row['left'])} left" if row["left"] >= 0 else f"over by {say(row['over'])}"
    exemption = row.get("exemption")
    used = (f", exemption {say(exemption['used'])} of {say(exemption['limit'])} used" if exemption else "")
    return (f"{row['taxpayer']}: budget {say(budget['amount'])} ({budget['source']}); {say(row['used'])} used, "
            f"{say(row['pending'])} pending, {left}{used}{tail}")


class GainBudgetExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _gain_budget_map(self) -> dict:
        return {k: getattr(self, k) for k in GAIN_BUDGET_TOOLS}

    async def read_gain_budget(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import gain_budget, markets

        # The gateway checks the catalogue's roles; this re-checks, and the module checks the writer again.
        if str(self.role) not in gain_budget.READERS:
            raise _error("Gain budgets are read by the firm's staff who advise, trade or supervise.")
        year = inputs.get("tax_year") or None
        try:
            if inputs.get("household_id"):
                try:
                    household_id = uuid.UUID(str(inputs["household_id"]))
                except (TypeError, ValueError):
                    raise _error("household_id must be an id from a read tool.")
                result = await gain_budget.for_household(self.session, household_id, firm_id=self.firm_id, tax_year=year)
                if result is None:
                    raise _error(f"Household {household_id} not found or access denied")
            else:
                result = await gain_budget.for_firm(self.session, self.firm_id, tax_year=year)
        except gain_budget.GainBudgetError as exc:
            raise _error(exc)
        if not result["applies"]:
            return result
        say = markets.money_for(await self._firm())
        rows = result["taxpayers"]
        if inputs.get("household_id"):
            head = f"{result['household']}, tax year {result['tax_year']}, each taxpayer alone. "
            body = "; ".join(_line(r, say) for r in rows) or "No taxpayer here has a mandate or a budget on file"
        else:
            c = result["counts"]
            head = (f"Tax year {result['tax_year']}: {c['with_budget']} of {c['taxpayers']} taxpayer(s) have a gain budget, "
                    f"{c['over']} over it. ")
            body = "; ".join(_line(r, say) for r in rows if r["budget"])
        result["message"] = (f"{head}{body}. Estimates; a loss never crosses between taxpayers, and no budget on file means no "
                             "sale is held to one.")
        return result

    async def record_gain_budget(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import gain_budget, markets

        try:
            done = await gain_budget.record(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs))
        except gain_budget.GainBudgetError as exc:
            raise _error(exc)
        result = await gain_budget.for_household(self.session, uuid.UUID(done["household_id"]), firm_id=self.firm_id,
                                                 tax_year=done["tax_year"])
        say = markets.money_for(await self._firm())
        mine = next((r for r in result["taxpayers"] if r["taxpayer"] == done["taxpayer"]), None)
        result["recorded"] = done
        result["message"] = (f"Recorded a gain budget of {say(done['amount'])} for {done['taxpayer']}, tax year {done['tax_year']}. "
                             f"Nothing was sold or placed." + (f" {_line(mine, say)}." if mine else ""))
        return result

    async def _gain_budget_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons recording it would be refused."""
        from app.aurea_core import gain_budget, markets

        firm = await self._firm()
        say = markets.money_for(firm)
        try:
            p = await gain_budget.prepare(self.session, firm, self.role, **_terms(inputs))
        except gain_budget.GainBudgetError as exc:
            raise _error(exc)
        before, was = p["before"], p["before"]["budget"]
        after = p["left_after"]
        missing = sum(before["not_assessed"].values())
        return [("Taxpayer", p["name"]), ("Household", p["household"].name), ("Tax year", p["tax_year"]),
                ("Gain budget", say(p["amount"])),
                ("Replaces", f"{say(was['amount'])} ({was['source']})" if was else "No budget on file"),
                ("Used", say(before["used"])), ("Pending", say(before["pending"])),
                ("Left under it", say(after) if after >= 0 else f"Over by {say(-after)}"),
                ("Not assessed", f"{missing} sale(s)" if missing else None),
                ("Reason", p["reason"]), ("Document", p["document"]),
                ("Effect", "Adds a record and edits none. Proposals are sized to it, and approvals and direct orders past it are "
                           "refused. Nothing is sold or placed")]
