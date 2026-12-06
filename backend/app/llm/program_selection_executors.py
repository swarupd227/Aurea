"""The conversation's tools for the program-selection file (B-440): read it, and record a household's next version of it.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card
in ``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

import uuid
from typing import Any

PROGRAM_SELECTION_TOOLS = ("read_program_selection", "record_program_selection")
_TERMS = ("household_id", "programs", "document", "decided_on", "cost_amount", "cost_model", "cost_lines")


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _yn(value) -> str:
    return "not recorded" if value is None else ("yes" if value else "no")


def _said(view: dict) -> str:
    """One household's file in a sentence: where each program stands, and what has been crossed since."""
    from app.aurea_core import markets, program_selection as ps
    from app.llm.program_cost_executors import kept_rows

    now = view["current"]
    if now is None:
        text = f"{view['household']}: no program selection on file. {ps.NOT_ON_FILE}"
    else:
        by = "; ".join(f"{ps.PROGRAMS[k]['label']} {v}" for k, v in now["standing"].items())
        text = f"{view['household']}: version {now['version']}, decided {now['decided_on']}. {by}."
        kept = now.get("cost_comparison")
        if kept and kept.get("applies"):
            # B-441: the comparison as it stood that day, not today's.
            on = f" on {markets.money(kept['amount'], kept['currency'])}" if kept.get("amount") is not None else ""
            text += f" Yearly costs kept with it, as read on {kept['as_of']}{on}: {'; '.join(kept_rows(kept))}."
        else:
            text += " No cost comparison is kept with this version."
    if view["refresh"]:
        text += " Refresh due: " + " ".join(f"{c['said']} (when recorded, {ps.GATE_WAS[c['was']]})." for c in view["refresh"])
    gate = view.get("pre_advice")
    if gate and not gate["met"]:
        text += f" No new selection may be recorded yet: {gate['reason']}"
    return f"{text} {ps.NOT_ADVICE}"


class ProgramSelectionExecutors:
    """Needs the host's session, firm_id, role and _shelf_user()."""

    def _program_selection_map(self) -> dict:
        return {k: getattr(self, k) for k in PROGRAM_SELECTION_TOOLS}

    async def read_program_selection(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import program_selection as ps

        # The gateway checks the catalogue's roles; this re-checks, and the module checks the writer again.
        if str(self.role) not in ps.READERS:
            raise _error("The program-selection file is read by advisers, paraplanners, the portfolio team, compliance and branch leaders.")
        if inputs.get("household_id"):
            try:
                household_id = uuid.UUID(str(inputs["household_id"]))
            except (TypeError, ValueError):
                raise _error("household_id must be an id from a read tool.")
            result = await ps.for_household(self.session, household_id, firm_id=self.firm_id)
            if result is None:
                raise _error(f"Household {household_id} not found or access denied")
            if result["applies"]:
                result["message"] = _said(result)
            return result
        result = await ps.for_firm(self.session, self.firm_id)
        if result["applies"]:
            c = result["counts"]
            due = [f"{r['household']} ({', '.join(x['label'] + ' ' + ps.GATE_NOW[x['now']] for x in r['refresh'])})"
                   for r in result["households"] if r["refresh"]]
            result["message"] = (f"{c['on_file']} of {c['households']} household(s) have a program selection on file; {c['refresh_due']} "
                                 f"need a refresh{': ' + '; '.join(due) if due else ''}. {ps.NOT_ON_FILE}")
        return result

    async def record_program_selection(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import program_selection as ps

        if str(self.role) not in ps.RECORDERS:
            raise _error(ps.REFUSED_ROLE)
        try:
            row = await ps.record(self.session, self.firm_id, recorded_by=await self._shelf_user(), role=str(self.role),
                                  **{k: inputs.get(k) for k in _TERMS})
        except ps.ProgramError as exc:
            raise _error(exc)
        view = await ps.for_household(self.session, uuid.UUID(row["household_id"]), firm_id=self.firm_id)
        view["message"] = (f"{view['household']}: version {row['version']} of the program-selection file recorded. Nothing was placed on any "
                           f"account and nothing was sent to the client. {_said(view)}")
        return view

    async def _program_selection_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons recording it would be refused."""
        from app.aurea_core import firm_time, markets, program_selection as ps

        if str(self.role) not in ps.RECORDERS:
            raise _error(ps.REFUSED_ROLE)
        try:
            r = await ps.prepare(self.session, self.firm_id, role=str(self.role), **{k: inputs.get(k) for k in _TERMS})
        except ps.ProgramError as exc:
            raise _error(exc)
        amount = r["assets"]["amount"]
        rows: list[tuple[str, Any]] = [
            ("Client", r["household"].name), ("Version", f"{r['version']}" + (f", after version {r['prior'].version}" if r["prior"] else "")),
            ("Decided", firm_time.spoken(r["decided_on"])), ("Document", r["document"]),
            ("Recorded assets today", markets.money(amount, r["firm"].base_currency or "INR") if amount is not None else "No asset figure on file")]
        for key, spec in ps.PROGRAMS.items():
            parts = []
            for line in (l for l in r["lines"] if l["program"] == key):
                parts.append(f"{ps.STATUS_TEXT[line['status']]}" + (f" ({line['product']})" if line["product"] else "") + f": {line['reason']}"
                             + (f". Derivative statement: {line['derivative_statement']}" if line["derivative_statement"] else "")
                             + (f". Client understood shorting: {_yn(line['shorting_understood'])}; interval liquidity: "
                                f"{_yn(line['interval_liquidity_understood'])}" if line["program"] == "sif" else "")
                             + (f". Quote: {line['quote_reference']}" if line["quote_reference"] else ""))
            gate = r["gates"].get(key)
            if gate:
                parts.append(f"Gate today: {gate['state_text']}")
            if any(l["program"] == key and l["status"] == "chosen" for l in r["lines"]):
                parts.append(ps.execution(r["firm"], key)["said"])
            rows.append((spec["label"], " · ".join(parts)))
        costs = r["costs"]
        if costs.get("applies"):
            from app.llm.program_cost_executors import kept_rows

            on = (f"On {markets.money(costs['amount'], costs['currency'])}. " if costs.get("amount") is not None else "No amount on file. ")
            rows.append(("Yearly costs kept with this version", on + " · ".join(kept_rows(costs))))
        rows.append(("Changes", "Adds a version to the program-selection file; edits nothing, places no order and sends nothing to the client"))
        return rows
