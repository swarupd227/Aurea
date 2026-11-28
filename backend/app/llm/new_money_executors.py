"""The conversation's tools for new money first (B-435): read what free cash and the registered SIPs would close of a
mandate's drift, and record how many months the mandate may wait for them.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in
``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

NEW_MONEY_TOOLS = ("read_new_money", "set_new_money_months")
# The people who advise, trade or supervise: the roles the catalogue gives the read.
READERS = ("adviser", "paraplanner", "portfolio_team", "compliance", "operations", "branch_leader", "admin")


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class NewMoneyExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _new_money_map(self) -> dict:
        return {k: getattr(self, k) for k in NEW_MONEY_TOOLS}

    async def _new_money_of(self, mandate) -> dict:
        """What a rebalance would read of new money on this mandate today. Writes nothing."""
        from app.atlas.base import AgentContext, Subject
        from app.atlas.registry import get_agent
        from app.models.enums import AgentKey, AutonomyTier

        ctx = AgentContext(session=self.session, firm=await self._firm(), run=None, tier=AutonomyTier.TIER_2, guardrails={},
                           config={"overrides": {}}, subject=Subject("mandate", mandate.id, mandate.name))
        return await get_agent(AgentKey.DRIFT_REBALANCING).read_new_money(ctx)

    async def read_new_money(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import frictions, markets, new_money

        if str(self.role) not in READERS:
            raise _error("New money against drift is read by the firm's staff who advise, trade or supervise.")
        firm = await self._firm()
        try:
            mandate = await frictions.mandate_of(self.session, firm, inputs.get("mandate_id"))
        except frictions.FrictionError as exc:
            raise _error(exc)
        applies = await new_money.applies(self.session, firm, mandate)
        read = (await self._new_money_of(mandate) if applies
                else {"reason": "New money first is worked for an Indian firm's household taxed in India."})
        found = read.get("found")
        head = {"applies": found is not None, "mandate_id": str(mandate.id), "mandate_name": mandate.name,
                "record": new_money.record(mandate) if applies else None, "found": found}
        if found is None:
            return {**head, "message": f"{mandate.name}: nothing to work out. {read.get('reason') or ''}".strip()}
        recorded = head["record"]
        waits = ("No waiting months are recorded." if recorded is None
                 else f"The adviser recorded {recorded['months']} month(s) on {recorded['set_on']}.")
        left = found.get("window")
        if left:
            waits += f" {left['left']} left, counted from {left['since']}."
        missed = "; ".join(f"{s['symbol']} not counted: {s['why']}" for s in found["left_out"])
        unfilled = ", ".join(c.replace("_", " ") for c in found["no_fund_for"])
        head["message"] = " ".join(filter(None, (
            f"{mandate.name}, as of {found['as_of']}. {new_money.outcome(found)}.", new_money.figures(found, markets.money_for(firm)),
            waits, f"{missed}." if missed else "", f"No mutual fund a SIP could buy for: {unfilled}." if unfilled else "",
            found["basis_note"], "Nothing was sold, placed or changed.")))
        return head

    async def set_new_money_months(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import new_money

        try:
            done = await new_money.set_months(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                              mandate_id=inputs.get("mandate_id"), months=inputs.get("months"),
                                              reason=inputs.get("reason"))
        except new_money.NewMoneyError as exc:
            raise _error(exc)
        mandate = done.pop("mandate")
        result = await self.read_new_money({"mandate_id": str(mandate.id)})
        result["recorded"] = done
        result["message"] = (f"Recorded: {mandate.name} " + (f"may wait {done['months']} month(s) for new money."
                             if done["months"] else "does not wait for new money.")
                             + f" No SIP or order changed. {result['message']}")
        return result

    async def _new_money_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons recording it would be refused."""
        from app.aurea_core import markets, new_money

        firm = await self._firm()
        try:
            p = await new_money.prepare_months(self.session, firm, self.role, mandate_id=inputs.get("mandate_id"),
                                               months=inputs.get("months"), reason=inputs.get("reason"))
        except new_money.NewMoneyError as exc:
            raise _error(exc)
        found = (await self._new_money_of(p["mandate"])).get("found")
        say = lambda n: "Sales do not wait" if n == 0 else f"{n} month(s)"  # noqa: E731
        before = p["before"]
        return [("Mandate", p["mandate"].name),
                ("Months to wait", f"{say(before['months']) if before else 'Not recorded'} becomes {say(p['months'])}"),
                ("Today", new_money.figures(found, markets.money_for(firm)) if found else None),
                ("Reason", p["reason"]),
                ("Effect", ("The rebalancer holds back trim sales while the SIP flow brings every class inside its band within "
                            "these months, counted from the first day the mandate was seen outside one. A sale the IPS or an "
                            "exclusion requires is still proposed. " if p["months"]
                            else "The rebalancer proposes its sales without waiting for new money. ")
                           + "No SIP is changed and nothing is sold or placed")]
