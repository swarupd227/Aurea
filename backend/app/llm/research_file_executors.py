"""The conversation's tools for the research file, its watch and the exit protocol (B-446). Mixed into ``ToolExecutors``
(app/llm/executors.py), which registers the tools and asks this for their Confirm cards. Every card is the module's
``prepare``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised, because
executors.py imports this.
"""
from __future__ import annotations

from datetime import date
from typing import Any

RESEARCH_TOOLS = ("read_research_file", "record_segment_choice", "record_research_thesis", "disposition_watch", "read_exit_protocol")
CHOICE_TERMS = ("segment", "reason", "evidence")
THESIS_TERMS = ("symbol", "segment", "why", "would_end", "risks", "evidence", "triggers", "clock_days", "review_due", "document")
DISPOSITION_TERMS = ("symbol", "decision", "reason", "document", "next_review_on")
SHELF = {"approved": "Approved", "watch": "Watch", "closed": "Closed", "not_reviewed": "No decision on file", None: "No decision on file"}


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


def _choice_terms(inputs: dict) -> dict:
    return {**_terms(inputs, CHOICE_TERMS), "choice": inputs.get("active_or_passive")}


def _thesis_terms(inputs: dict) -> dict:
    return {**_terms(inputs, THESIS_TERMS), "role_in_portfolios": inputs.get("role"), "choice": inputs.get("active_or_passive")}


def _day(value) -> str:
    from app.aurea_core import firm_time

    return firm_time.spoken(date.fromisoformat(value) if isinstance(value, str) else value)


def _evidence(items: list[dict]) -> str:
    return " | ".join(f"{e['finding']} ({e['source']}, {_day(e['as_of'])})" for e in items)


def file_summary(result: dict) -> str:
    """One scheme's research file in a few sentences for the model: what was recorded, by whom, and what waits."""
    thesis = result["thesis"]
    if thesis is None:
        said = [f"{result['symbol']}: no research file on file, which does not mean it was never researched."]
    else:
        said = [f"{result['symbol']}: version {thesis['version']}, written {_day(thesis['written_on'])} by {thesis['recorded_by']}. "
                f"{thesis['role_label']} holding, {thesis['segment_label'].lower()}, {thesis['choice_label'].lower()}. "
                f"Why held: {thesis['why']} What would end it: {thesis['would_end']}"]
        if thesis["risks"]:
            said.append(f"Risks: {thesis['risks']}")
        if thesis["evidence"]:
            said.append(f"Evidence as the research team recorded it: {_evidence(thesis['evidence'])}.")
        if thesis["rests_on_segment"]:
            said.append(f"Rests on the segment choice of {_day(thesis['rests_on_segment']['recorded_on'])}: "
                        f"{_evidence(thesis['rests_on_segment']['evidence'])}.")
        if result["differs_from_segment"]:
            said.append(f"The segment is now recorded as {result['segment_choice']['choice_label'].lower()}, which differs.")
        said.append("Triggers: " + "; ".join(f"{t['label']} ({t['state'].replace('_', ' ')}{': ' + t['said'] if t['said'] else ''})"
                                             for t in thesis["triggers"]) + ".")
        said.append(f"A trigger is decided within {thesis['clock_days']} day(s); review due {_day(thesis['review_due'])}"
                    + (", past" if thesis["review_past"] else "") + ".")
    waiting = [i for i in result["items"] if i["state"] == "open"]
    if waiting:
        said.append("Waiting to be decided: " + "; ".join(
            f"{i['kind_label']}, raised {_day(i['raised_on'])}, due {_day(i['due_on'])}"
            + (f", {i['days_past']} day(s) past the clock" if i["past_clock"] else "")
            + (f", not shown by the facts since {_day(i['cleared_on'])}" if i["cleared_on"] else "") + f": {i['finding']}" for i in waiting) + ".")
    done = [i for i in result["items"] if i["state"] != "open"]
    if done:
        last = max(done, key=lambda i: i["disposition"]["on"])
        said.append(f"{len(done)} decided; the latest was {last['disposition']['label'].lower()} on {_day(last['disposition']['on'])}: "
                    f"{last['disposition']['reason']}")
    said.append(f"Shelf: {SHELF.get(result['shelf']['status'], result['shelf']['status'])}."
                + (" Being exited." if result["under_exit"] else ""))
    return " ".join(said)


def exit_summary(result: dict) -> str:
    totals = result["totals"]
    said = [f"{result['symbol']}: {result['basis_label'].lower()}. Held by {totals['households']} household(s) in {totals['accounts']} "
            f"account(s){' of yours' if result['scope'] == 'yours' else ''}, {totals['value_said']}"
            + (f", {totals['unvalued']} not valued" if totals["unvalued"] else "") + "."]
    if result["exit"]:
        said.append(f"Exit recorded {_day(result['exit']['decided_on'])} by {result['exit']['by']}: {result['exit']['reason']}")
    if result["holders"]:
        said.append("Holders: " + "; ".join(f"{h['client']} ({h['adviser']}), {h['units']:,.3f} units, {h['value_said']}"
                                            for h in result["holders"][:20]) + ".")
    if result["sips"]:
        said.append(f"{len(result['sips'])} SIP(s) are registered into it; only the client's instruction ends one.")
    if result["held_away"]:
        said.append(f"{len(result['held_away'])} statement line(s) held elsewhere name it.")
    said.append(f"Route: {result['route_label']}. {result['note']}.")
    return " ".join(said)


class ResearchFileExecutors:
    """Needs the host's session, firm_id, user_id, role, _firm() and _shelf_user()."""

    def _research_file_map(self) -> dict:
        return {k: getattr(self, k) for k in RESEARCH_TOOLS}

    def _research_reader(self) -> None:
        from app.aurea_core import research_file

        if self.role not in research_file.READERS:
            raise _error(research_file.ResearchError("The research file is read by the firm's staff."))

    async def read_research_file(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import research_file

        self._research_reader()
        firm = await self._firm()
        if not research_file.applies(firm):
            return {**await research_file.overview(self.session, firm, role=self.role),
                    "message": "The research file is kept for an Indian firm."}
        if not inputs.get("symbol"):
            result = await research_file.overview(self.session, firm, role=self.role)
            message = (f"{result['held']} held scheme(s), {result['held_without_thesis']} with no research file; "
                       f"{result['reviews_past']} thesis review(s) past due; {result['open']} watch trigger(s) waiting, "
                       f"{result['past_clock']} past their clock; {result['exiting']} being exited.")
            if result["segments"]:
                message += " Segment choices as recorded: " + " ".join(
                    f"{c['segment_label']} {c['choice_label'].lower()}: {_evidence(c['evidence'])}." for c in result["segments"])
            if result["watch"]:
                message += " Waiting: " + "; ".join(f"{w['symbol']} {w['kind_label'].lower()}, due {_day(w['due_on'])}"
                                                    for w in result["watch"][:20]) + "."
            result["message"] = message
            return result
        try:
            inst = await research_file.find_scheme(self.session, firm_id=self.firm_id, ref=inputs.get("symbol"))
        except research_file.ResearchError as exc:
            raise _error(exc)
        result = await research_file.view(self.session, firm, inst, role=self.role)
        result["message"] = file_summary(result)
        return result

    async def record_segment_choice(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import research_file

        firm = await self._firm()
        try:
            row = await research_file.record_choice(self.session, firm, self.role, by=await self._shelf_user(), **_choice_terms(inputs))
        except research_file.ResearchError as exc:
            raise _error(exc)
        result = await research_file.overview(self.session, firm, role=self.role)
        result["message"] = (f"Recorded: {research_file.SEGMENTS[row.segment]} is {row.choice}, on this evidence: {_evidence(row.evidence)}. "
                             "No thesis, shelf decision, holding or order is changed.")
        return result

    async def record_research_thesis(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import research_file

        firm = await self._firm()
        try:
            ready = await research_file.record_thesis(self.session, firm, self.role, by=await self._shelf_user(), **_thesis_terms(inputs))
        except research_file.ResearchError as exc:
            raise _error(exc)
        result = await research_file.view(self.session, firm, ready["instrument"], role=self.role)
        result["message"] = ("Recorded. A trigger is raised by the scheme watch; nothing on the shelf or in any holding changed. "
                             + file_summary(result))
        return result

    async def disposition_watch(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_exit, research_file

        firm = await self._firm()
        try:
            done = await research_file.disposition(self.session, firm, self.role, by=await self._shelf_user(), user_id=self.user_id,
                                                   **_terms(inputs, DISPOSITION_TERMS))
        except research_file.ResearchError as exc:
            raise _error(exc)
        inst = done["instrument"]
        said = (f"Recorded {done['decision']} on {len(done['items'])} watch trigger(s) for {inst.symbol}. Shelf: "
                f"{SHELF.get(done['becomes'], done['becomes'])}{'' if done['shelf_decision_id'] else ', unchanged'}.")
        if done["task_ids"]:
            said += f" {len(done['task_ids'])} task(s) added for the advisers of the households it reaches."
        said += " Nothing was sold or traded."
        if done["decision"] == "exit":
            result = await product_exit.view(self.session, firm, inst, role=self.role, user_id=self.user_id)
            result["message"] = f"{said} {exit_summary(result)}"
        else:
            result = await research_file.view(self.session, firm, inst, role=self.role)
            result["message"] = f"{said} {file_summary(result)}"
        return result

    async def read_exit_protocol(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import product_exit

        firm = await self._firm()
        try:
            if not inputs.get("symbol"):
                result = await product_exit.overview(self.session, firm, role=self.role, user_id=self.user_id)
                if not result["applies"]:
                    return {**result, "message": product_exit.NOT_INDIA}
                listed = "; ".join(f"{p['symbol']}: {p['basis_label'].lower()}, {p['households']} household(s), {p['value_said']}"
                                   for p in result["products"][:20])
                result["message"] = (f"{result['exiting']} product(s) being exited and {result['closed_held']} closed and still held with "
                                     f"no exit recorded. {listed}".strip())
                return result
            inst = await product_exit.find(self.session, firm_id=self.firm_id, ref=inputs.get("symbol"))
            result = await product_exit.view(self.session, firm, inst, role=self.role, user_id=self.user_id)
        except product_exit.ExitError as exc:
            raise _error(exc)
        result["message"] = exit_summary(result)
        return result

    async def _research_file_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import research_file

        firm = await self._firm()
        try:
            if tool_key == "record_segment_choice":
                p = await research_file.prepare_choice(self.session, firm, self.role, **_choice_terms(inputs))
                rows: list[tuple[str, Any]] = [("Segment", research_file.SEGMENTS[p["segment"]]),
                                               ("Active or passive", research_file.CHOICES[p["choice"]]), ("Reason", p["reason"])]
                rows += [(f"Evidence {n}", _evidence([e])) for n, e in enumerate(p["evidence"], 1)]
                if p["before"] is not None:
                    rows.append(("Replaces", f"{research_file.CHOICES[p['before'].choice]}, recorded {_day(p['before'].recorded_on)}. "
                                             "It stays on file"))
                rows.append(("Changes", "The research file; no thesis, shelf decision, holding or order"))
                return rows
            if tool_key == "record_research_thesis":
                p = await research_file.prepare_thesis(self.session, firm, self.role, **_thesis_terms(inputs))
                inst = p["instrument"]
                rows = [("Scheme", f"{inst.symbol} · {inst.name}"), ("Version", p["version"]),
                        ("Role", research_file.ROLES[p["role"]]),
                        ("Segment", research_file.SEGMENTS[p["segment"]] + (", from the recorded scheme fact" if p["segment_from_facts"] else "")),
                        ("Active or passive", research_file.CHOICES[p["choice"]]), ("Why held", p["why"]),
                        ("What would end it", p["would_end"]), ("Risks", p["risks"])]
                rows += [(f"Evidence {n}", _evidence([e])) for n, e in enumerate(p["evidence"], 1)]
                if p["rests_on"] is not None:
                    rows.append(("Segment's evidence", _evidence(p["rests_on"].evidence)))
                if p["on_segment"] is not None and p["on_segment"].choice != p["choice"]:
                    rows.append(("Differs", f"The segment is recorded as {p['on_segment'].choice}"))
                if p["recorded_segment"] and p["recorded_segment"] != p["segment"]:
                    rows.append(("Scheme fact", f"The documents record {research_file.SEGMENTS[p['recorded_segment']].lower()}"))
                for n, r in enumerate(p["readings"], 1):
                    rows.append((f"Trigger {n}", f"{r['label']} · today: {r['state'].replace('_', ' ')}"
                                                 + (f", {r['said']}" if r["said"] else "")))
                rows += [("Decide within", f"{p['clock_days']} day(s) of a trigger being raised"), ("Review due", _day(p["review_due"])),
                         ("Document", p["document"])]
                if p["before"] is not None:
                    rows.append(("Replaces", f"Version {p['before'].version}, written {_day(p['before'].written_on)}. It stays on file"))
                if p["open_items"]:
                    rows.append(("Still open", f"{p['open_items']} watch trigger(s) already raised stay open until decided"))
                rows.append(("Changes", "The research file; no shelf decision, holding or order"))
                return rows
            p = await research_file.prepare_disposition(self.session, firm, self.role, **_terms(inputs, DISPOSITION_TERMS))
            return [*self._disposition_rows(p), ("Reason", p["reason"]), ("Document", p["document"])]
        except research_file.ResearchError as exc:
            raise _error(exc)

    @staticmethod
    def _disposition_rows(p: dict) -> list[tuple[str, Any]]:
        from app.aurea_core import research_file

        inst = p["instrument"]
        rows: list[tuple[str, Any]] = [("Scheme", f"{inst.symbol} · {inst.name}"), ("Decision", research_file.DECISIONS[p["decision"]])]
        for n, (item, _) in enumerate(p["items"], 1):
            rows.append((f"Trigger {n}", f"{item.finding} · raised {_day(item.raised_on)}, due {_day(item.due_on)}"
                                         + (" (past the clock)" if p["today"] > item.due_on else "")))
        was, becomes = SHELF.get(p["status"], p["status"]), SHELF.get(p["becomes"], p["becomes"])
        rows.append(("Shelf", f"{was} becomes {becomes}" if was != becomes else f"Stays {was}"))
        if p["decision"] == "exit":
            if p["status"] != "closed":
                rows.append(("Purchases", "Stopped at once; no sale is stopped or placed"))
            rows.append(("Households reached", "; ".join(
                f"{h['household']} ({h['units']:,.3f} units{', SIP' if h['sip'] else ''}{'' if h['adviser_id'] else ', no adviser on record'})"
                for h in p["households"]) or "None holds it in the managed book"))
            if p["households"]:
                rows.append(("Tasks", "One for each household's recorded adviser, to plan the exit"))
        if p["moves_shelf"] and p["next_review_on"]:
            rows.append(("Next review", _day(p["next_review_on"])))
        rows.append(("Trades", "None: nothing is sold or bought"))
        return rows

    async def _watch_decision_preview(self, rec, inputs: dict[str, Any]) -> dict[str, Any]:
        """The card for deciding a scheme watch proposal: what approving records, refused here with no reason."""
        from app.aurea_core import research_file
        from app.core import decision_rights

        action, note = str(inputs.get("action") or ""), str(inputs.get("note") or "").strip()
        if str(rec.status) != "proposed":
            raise _error(ValueError(f"Already {rec.status}"))
        try:
            decision_rights.check(self.role, rec.agent_key, action)
        except decision_rights.DecisionForbidden as exc:
            raise _error(exc)
        if action not in ("approve", "dismiss"):
            raise _error(ValueError("Approve records the proposed disposition and dismiss decides nothing. To keep the scheme as it "
                                    "stands, or to choose otherwise, record the disposition (disposition_watch)."))
        payload = rec.payload or {}
        if action == "dismiss":
            rows = [("Scheme", rec.subject_label), ("Triggers", rec.summary),
                    ("Decision", "Dismiss: nothing is decided; the triggers stay open and keep ageing"), ("Note", note)]
        else:
            firm = await self._firm()
            try:
                p = await research_file.prepare_disposition(
                    self.session, firm, self.role, symbol=payload.get("symbol"), decision=payload.get("disposition"), reason=note,
                    item_ids=[i["id"] for i in payload.get("items") or []])
            except research_file.ResearchError as exc:
                raise _error(exc)
            rows = [*self._disposition_rows(p), ("Reason", note)]
        return {"rows": [{"label": k, "value": str(v)} for k, v in rows if v]}
