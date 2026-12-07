"""The conversation's tools for surveillance cases and the scenario book (B-568).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

SURVEILLANCE_CASE_TOOLS = ("read_surveillance_cases", "record_case_outcome", "record_case_check",
                           "read_surveillance_scenarios", "propose_scenario_values", "decide_scenario_values")


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


def _values(values: dict) -> str:
    return ", ".join(f"{k}={v:g}" for k, v in values.items())


def _changed(changed: dict) -> str:
    return "; ".join(f"{k.replace('_', ' ')} {a:g} to {b:g}" for k, (a, b) in changed.items())


def cases_message(v: dict) -> str:
    out = []
    for kind, word in (("alerts", "alert"), ("flags", "flag")):
        f = v.get(kind)
        if f is None:
            continue
        rate = "not assessed" if f["substantiation_pct"] is None else f"{f['substantiation_pct']:g}% of {f['with_outcome']} recorded"
        out.append(f"{f['cases']} {word} case(s): {f['open']} open, {f['not_recorded']} decided with no outcome recorded; "
                   f"substantiation {rate}.")
    q = v["quality"]
    out.append(f"{q['waiting']} outcome(s) waiting for a quality check.")
    return " ".join(out)


def scenarios_message(v: dict) -> str:
    set_ = [s["label"] for s in v["scenarios"] if s["version"]]
    out = f"{len(v['scenarios'])} sets of values; {len(set_)} approved by the firm, the rest the product's own and not calibrated."
    if v["waiting"]:
        out += f" {v['waiting']} change(s) waiting for a second person."
    p = v.get("preview")
    if p and p["raises_now"] is not None:
        out += (f" Test of {p['label']}: raises {p['raises_now']} now and would raise {p['would_raise']} on movements since {p['since']}; "
                f"{p['new_count']} new, {p['dropped_open_count']} open one(s) it would no longer raise. Nothing was saved.")
    return out


class SurveillanceCaseExecutors:
    """Needs the host's session, firm_id, user_id, role, _firm() and _supervisor()."""

    def _surveillance_case_map(self) -> dict:
        return {k: getattr(self, k) for k in SURVEILLANCE_CASE_TOOLS}

    async def read_surveillance_cases(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import surveillance_cases

        try:
            result = await surveillance_cases.for_firm(self.session, await self._firm(), role=self.role)
        except surveillance_cases.CaseError as exc:
            raise _error(exc)
        result["message"] = cases_message(result)
        return result

    async def read_surveillance_scenarios(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scenario_book

        try:
            result = await scenario_book.for_firm(self.session, await self._firm(), role=self.role,
                                                  scenario=inputs.get("scenario"), values=inputs.get("values"))
        except scenario_book.ScenarioError as exc:
            raise _error(exc)
        result["message"] = scenarios_message(result)
        return result

    async def record_case_outcome(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import surveillance_cases

        try:
            row = await surveillance_cases.record_outcome(
                self.session, await self._firm(), by=await self._supervisor(), role=self.role, subject=inputs.get("case"),
                outcome=inputs.get("outcome"), reason=inputs.get("reason"))
        except surveillance_cases.CaseError as exc:
            raise _error(exc)
        result = await self.read_surveillance_cases({})
        result["message"] = (f"Recorded as {surveillance_cases.words(row.result)}."
                             + (" It is drawn for a quality check by someone else." if row.sampled else ""))
        return result

    async def record_case_check(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import surveillance_cases

        try:
            p = await surveillance_cases.record_check(
                self.session, await self._firm(), by=await self._supervisor(), role=self.role, subject=inputs.get("case"),
                result=inputs.get("result"), reason=inputs.get("reason"))
        except surveillance_cases.CaseError as exc:
            raise _error(exc)
        result = await self.read_surveillance_cases({})
        result["message"] = ("Upheld." if p["result"] == "upheld" else
                             "Overturned. The alert is open again to be decided." if p["reopens"] else
                             "Overturned. The outcome is to be recorded again.")
        return result

    async def propose_scenario_values(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scenario_book

        try:
            p = await scenario_book.propose(self.session, await self._firm(), by=await self._supervisor(), role=self.role,
                                            scenario=inputs.get("scenario"), values=inputs.get("values"), reason=inputs.get("reason"))
        except scenario_book.ScenarioError as exc:
            raise _error(exc)
        result = await self.read_surveillance_scenarios({})
        result["message"] = f"Proposed as version {p['number']}. It applies once a second person approves it."
        return result

    async def decide_scenario_values(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import scenario_book

        try:
            p = await scenario_book.decide(self.session, await self._firm(), by=await self._supervisor(), role=self.role,
                                           scenario=inputs.get("scenario"), decision=inputs.get("decision"), reason=inputs.get("reason"))
        except scenario_book.ScenarioError as exc:
            raise _error(exc)
        result = await self.read_surveillance_scenarios({})
        result["message"] = f"Version {p['change'].number} {p['decision']}."
        return result

    async def _surveillance_case_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import scenario_book, surveillance_cases

        firm, by = await self._firm(), await self._supervisor()
        try:
            if tool_key == "record_case_outcome":
                p = await surveillance_cases.prepare_outcome(self.session, firm, role=self.role, subject=inputs.get("case"),
                                                             outcome=inputs.get("outcome"), reason=inputs.get("reason"))
                return [("Case", p["subject"]["label"]), ("Closed by", p["subject"]["closed_by"]),
                        ("Outcome", surveillance_cases.words(p["result"]).capitalize()), ("Reason", p["reason"])]
            if tool_key == "record_case_check":
                p = await surveillance_cases.prepare_check(self.session, firm, role=self.role, by=by, subject=inputs.get("case"),
                                                           result=inputs.get("result"), reason=inputs.get("reason"))
                effect = ("The outcome stands" if p["result"] == "upheld" else
                          "Voids the outcome and reopens the alert; raises a task" if p["reopens"] else
                          "Voids the outcome; raises a task")
                return [("Case", p["subject"]["label"]),
                        ("Outcome", f"{surveillance_cases.words(p['outcome'].result)}, by {p['outcome'].recorded_by}"),
                        ("Check", p["result"].capitalize()), ("Reason", p["reason"]), ("Effect", effect)]
            if tool_key == "propose_scenario_values":
                p = await scenario_book.prepare_change(self.session, firm, role=self.role, scenario=inputs.get("scenario"),
                                                       values=inputs.get("values"), reason=inputs.get("reason"))
                head = [("Version", str(p["number"])), ("Reason", p["reason"]), ("Applies", "Once a second person approves it")]
            else:
                p = await scenario_book.prepare_decision(self.session, firm, role=self.role, by=by, scenario=inputs.get("scenario"),
                                                         decision=inputs.get("decision"), reason=inputs.get("reason"))
                c = p["change"]
                head = [("Version", str(c.number)), ("Proposed by", c.proposed_by), ("Their reason", c.reason),
                        ("Decision", p["decision"].capitalize()), ("Reason", p["reason"])]
        except (scenario_book.ScenarioError, surveillance_cases.CaseError) as exc:
            raise _error(exc)
        shown = p["preview"]
        rows = [("Scenario", shown["label"]), ("Change", _changed(shown["changed"])), ("Values", _values(shown["after"])), *head]
        if shown["raises_now"] is None:
            return [*rows, ("Effect", "Applies to outcomes recorded after approval")]
        return [*rows, ("Raises now", f"{shown['raises_now']} on movements since {shown['since']}"),
                ("Would raise", str(shown["would_raise"])), ("New alerts", str(len(shown["new"]))),
                ("Open alerts no longer raised", f"{len(shown['dropped_open'])}, kept open until decided" if shown["dropped_open"] else "0")]
