"""The conversation's tools for the SIP failure queue (B-465): the queue itself, a later month's debit result, what a person did
about a failure, and a client's pause.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError`` is imported
where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

import uuid
from typing import Any

FAILURE_TOOLS = ("read_sip_failures", "record_sip_debit", "record_sip_follow_up", "record_sip_pause")
DEBIT_TERMS = ("account_id", "reference", "instalment_month", "outcome", "debited_on", "amount", "document", "reason", "sip_id")
FOLLOW_UP_TERMS = ("failure", "done", "document", "close")
# The finished failures a result carries; the counts always cover every one.
SHOWN_CLOSED = 30


def _yes(value) -> bool:
    return str(value).strip().lower() in ("true", "yes", "1", "y")


def _terms(inputs: dict, keys) -> dict:
    terms = {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}
    if "close" in terms:
        terms["close"] = _yes(terms["close"])
    return terms


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _trimmed(view: dict) -> dict:
    items = view.get("failures") or []
    open_ones = [i for i in items if i["state"] == "open"]
    return {**view, "failures": open_ones + [i for i in items if i["state"] != "open"][:SHOWN_CLOSED]}


def _said(view: dict) -> str:
    if not view.get("applies"):
        return "The failure queue is kept for an Indian firm."
    s = view["summary"]
    took = (f"; {s['recovered']} recovered, median {s['median_days_to_recover']:g} day(s) to recovery" if s["median_days_to_recover"] is not None
            else "; none recovered, so time to recovery is not assessed")
    oldest = max((i["age_days"] for i in view["failures"] if i["state"] == "open"), default=None)
    return f"{s['open']} failed instalment(s) or debit(s) open" + (f", the oldest {oldest} day(s)" if oldest is not None else "") + took + "."


class SipFailureExecutors:
    """Needs the host's session, firm_id, role, _firm(), _shelf_user() and _exit_day()."""

    def _sip_failure_map(self) -> dict:
        return {k: getattr(self, k) for k in FAILURE_TOOLS}

    def _household_arg(self, inputs: dict) -> uuid.UUID | None:
        from app.llm.executors import _parse_uuid

        return _parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None

    async def read_sip_failures(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import sip_failures

        view = await sip_failures.view(self.session, await self._firm(), household_id=self._household_arg(inputs))
        return {"sip_failures": _trimmed(view), "message": _said(view)}

    async def record_sip_debit(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import india_money, sip_failures

        try:
            view = await sip_failures.record_debit(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                   **_terms(inputs, DEBIT_TERMS))
        except india_money.IndiaMoneyError as exc:
            raise _error(exc)
        raised = view.get("tasks_raised") or []
        return {"sip_failures": _trimmed(view), "message": "Recorded from the notice. Nothing is retried or sent to the client." +
                (f" A task is open for {raised[0]['to'] or 'nobody: the household has no adviser'}." if raised else "")}

    async def record_sip_follow_up(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import india_money, sip_failures

        try:
            view = await sip_failures.record_follow_up(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                       **_terms(inputs, FOLLOW_UP_TERMS))
        except india_money.IndiaMoneyError as exc:
            raise _error(exc)
        closed = _yes(inputs.get("close"))
        return {"sip_failures": _trimmed(view), "message": ("Recorded, and the failure is closed as needing nothing more: it is not counted as "
                                                            "recovered." if closed else "Recorded. The failure stays open until the books show it recovered.")}

    def _pause_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"from_on": self._exit_day(inputs.get("from_on"), "from_on"), "to_on": self._exit_day(inputs.get("to_on"), "to_on"),
                "document": inputs.get("document"), "resume": _yes(inputs.get("resume"))}

    async def record_sip_pause(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import sip
        from app.llm.executors import _parse_uuid

        sip_id = _parse_uuid(inputs.get("sip_id") or "", "sip_id")
        args = self._pause_args(inputs)
        resume = args["resume"]
        return await self._sip_write(lambda e, firm, by: sip.pause(self.session, firm, sip_id, by=by, **args),
                                     "Recorded. The SIP resumes: the instalments still to come are bought again." if resume else
                                     "Recorded. Nothing is bought on the paused instalments, and they are not counted as missed.")

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _sip_failure_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, india_money, markets, sip, sip_failures, sip_mandates
        from app.llm.executors import _parse_uuid

        firm = await self._firm()
        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        say = markets.money_for(firm)
        try:
            if tool_key == "record_sip_debit":
                p = await sip_failures.prepare_debit(self.session, firm, self.role, **_terms(inputs, DEBIT_TERMS))
                failed = p["outcome"] == "failed"
                then = await india_money.task_owner_said(self.session, firm, p["account"]) if failed else None
                return [("Account", p["account"].name), ("SIP", f"{p['fund']}, day {p['sip'].day_of_month}"),
                        ("Mandate", f"{sip_mandates.TYPES[p['mandate'].mandate_type]} {p['reference']}"),
                        ("Instalment", sip_failures.month_said(p["month"])), ("Debit", "Failed" if failed else "Confirmed"),
                        ("Amount", say(p["amount"])), ("On", spoken(p["on"])), ("Reason", p["reason"]),
                        ("On the book", "Units were bought for this month: nothing is reversed" if failed and p["booked"] else None),
                        ("Then", then), ("Evidence", p["document"]),
                        ("Note", "Nothing is presented or retried, and nothing is sent to the client")]
            if tool_key == "record_sip_follow_up":
                p = await sip_failures.prepare_follow_up(self.session, firm, self.role, **_terms(inputs, FOLLOW_UP_TERMS))
                i = p["item"]
                account_name = i["account"]
                return [("Account", account_name), ("Fund", i["fund"]), ("Failure", i["label"]),
                        ("Instalment", sip_failures.month_said(i["month"]) if i["month"] else "First debit"),
                        ("Since", spoken(_day(i["failed_on"]))), ("Cause", i["reason"]), ("Done", p["done"]), ("Evidence", p["document"]),
                        ("Then", "Closed as needing nothing more, not counted as recovered" if p["close"] else
                         "Stays open until the books show it recovered" if i["state"] == "open" else f"Reads {i['state_label'].lower()}"),
                        ("Note", "Nothing is retried, no money moves and the client is not told")]
            p = await sip.prepare_pause(self.session, firm, _parse_uuid(inputs.get("sip_id") or "", "sip_id"), **self._pause_args(inputs))
            days = lambda items: ", ".join(spoken(d) for d in items[:6]) + (f" and {len(items) - 6} more" if len(items) > 6 else "")  # noqa: E731
            return [("Account", p["account"].name if p["account"] else None), ("Fund", p["instrument"].name if p["instrument"] else None),
                    ("Each month", say(float(p["sip"].amount))), ("Recording", "Resume" if p["resume"] else "A pause" if p["before"] is None
                                                                  else "A changed pause"),
                    ("From", spoken(p["from_on"])), ("Last paused day", None if p["resume"] else spoken(p["to_on"])),
                    ("Not bought", days(p["stops"]) if p["stops"] else None), ("Bought again", days(p["resumes"]) if p["resumes"] else None),
                    ("Next instalment", spoken(p["next"]) or "None before the SIP ends"), ("Evidence", p["document"]),
                    ("Note", "It changes nothing on the debit mandate and tells no bank or fund")]
        except (india_money.IndiaMoneyError, sip.SipError) as exc:
            raise _error(exc)


def _day(value: str):
    from datetime import date

    return date.fromisoformat(value)
