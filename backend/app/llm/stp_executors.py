"""The conversation's tools for a systematic transfer from a liquid fund (B-439): read the STPs on file, record one from
the client's signed instruction, end one.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card
in ``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

import uuid
from typing import Any

STP_TOOLS = ("read_stps", "record_stp", "end_stp")


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _id(value: Any, name: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value or ""))
    except ValueError:
        raise _error(f"{name} must be an id from a read tool.")


class StpExecutors:
    """Needs the host's session, _firm(), _shelf_user() and _exit_day()."""

    def _stp_map(self) -> dict:
        return {k: getattr(self, k) for k in STP_TOOLS}

    async def read_stps(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import markets, stp

        firm = await self._firm()
        household_id = _id(inputs["household_id"], "household_id") if inputs.get("household_id") else None
        result = await stp.for_firm(self.session, firm, household_id=household_id)
        say = markets.money_for(firm)
        lines = []
        for r in [x for x in result["stps"] if x["last"]][:8]:
            last = r["last"]
            what = (f"{say(last['redeem']['gross'])} redeemed and {say(last['purchase']['gross'])} bought, booked gain {say(last['gain'])}"
                    if last["status"] == "transferred" else f"missed: {last['reason']}")
            lines.append(f"{r['source']['symbol']} into {r['target']['symbol']}, {r['account']}, {last['month']}: {what}")
        result["message"] = (f"{result['active']} active STP(s), {say(result['monthly'])} a month. "
                             + ("Last transfer tried: " + "; ".join(lines) + ". " if lines else "") + f"{stp.TAX_SAID}.")
        return result

    def _stp_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"source": inputs.get("source"), "target": inputs.get("target"), "amount": inputs.get("amount"),
                "day_of_month": inputs.get("day_of_month"), "starts_on": self._exit_day(inputs.get("starts_on"), "starts_on"),
                "ends_on": self._exit_day(inputs.get("ends_on"), "ends_on") if inputs.get("ends_on") else None,
                "evidence_ref": inputs.get("evidence_ref"), "simulated": str(inputs.get("simulated")).lower() == "true"}

    async def _stp_write(self, write, message: str) -> dict[str, Any]:
        from app.aurea_core import stp

        firm = await self._firm()
        try:
            await write(stp, firm, await self._shelf_user())
        except stp.StpError as exc:
            raise _error(exc)
        result = await stp.for_firm(self.session, firm)
        result["message"] = message
        return result

    async def record_stp(self, inputs: dict[str, Any]) -> dict[str, Any]:
        account_id = _id(inputs.get("account_id"), "account_id")
        args = self._stp_args(inputs)
        return await self._stp_write(
            lambda e, firm, by: e.record(self.session, firm, account_id, by=by, **args),
            "Recorded. Nothing was transferred now. Each transfer redeems and buys at that day's real NAVs, both or neither, "
            "and a missed one is not retried. Each is a redemption and a purchase for tax.")

    async def end_stp(self, inputs: dict[str, Any]) -> dict[str, Any]:
        stp_id = _id(inputs.get("stp_id"), "stp_id")
        return await self._stp_write(lambda e, firm, by: e.end(self.session, firm, stp_id, by=by, reason=inputs.get("reason")),
                                     "Ended. Nothing more is transferred under it.")

    async def _stp_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, fund_switches, markets, stp as e

        firm = await self._firm()
        say = markets.money_for(firm)
        try:
            if tool_key == "record_stp":
                r = await e.prepare(self.session, firm, _id(inputs.get("account_id"), "account_id"), **self._stp_args(inputs))
                out_of, into, held = r["source"], r["target"], r["held"]
                holds = (f"{held['units']:,.3f} {out_of.symbol} units"
                         + (f", {say(held['value'])} at the NAV on file: about {held['covers']} transfer(s) at that NAV"
                            if held["value"] is not None else ", not valued: no real NAV"))
                pair = [{"side": "sell", "symbol": out_of.symbol}, {"side": "buy", "symbol": into.symbol}]
                return [("Account", r["account"].name), ("Out of", out_of.name), ("Liquid fund", r["liquid_basis"]),
                        ("Into", into.name), ("Plan", ((into.values_tags or {}).get("fund_plan") or "").capitalize() or None),
                        ("Each month", f"{say(r['amount'])} on day {r['day']}"), ("First transfer", firm_time.spoken(r["first"])),
                        ("First one runs", f"{firm_time.spoken(r['first_runs'])}; {r['calendar']}" if r["first_runs"] != r["first"] else None),
                        ("Ends", firm_time.spoken(r["ends_on"]) if r["ends_on"] else "Not set"),
                        ("Licence", r["licence"].name if r["licence"] else None),
                        ("Instruction", "Simulated, demonstration firm" if r["simulated"] else r["evidence"]),
                        ("Held now", holds),
                        *await e.card_today(self.session, firm, r),
                        ("Tax", e.TAX_SAID), *await fund_switches.card_rows(self.session, firm, pair),
                        ("Exit load", None if r["today"] else "Worked on each transfer from the lots it takes"),
                        ("Then", "Each transfer redeems and buys at that day's real NAVs, both orders or neither; a weekend or a recorded "
                                 "fund holiday waits for the next business day; a missed one is recorded and not retried"),
                        ("Venue", "Paper: real NAVs and book entries, no registrar or exchange reached. No exit load is booked")]
            r = await e.prepare_end(self.session, firm, _id(inputs.get("stp_id"), "stp_id"), reason=inputs.get("reason"))
            return [("Account", r["account"].name if r["account"] else None), ("Out of", r["source"].name if r["source"] else None),
                    ("Into", r["target"].name if r["target"] else None), ("Each month", say(float(r["stp"].amount))),
                    ("Reason", r["reason"]), ("Then", "Nothing more is transferred; what it bought stays")]
        except e.StpError as exc:
            raise _error(exc)
