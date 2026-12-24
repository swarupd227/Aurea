"""The conversation's tools for incidents, the reporting clock, playbooks, drills and change-freeze windows (B-477).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

INCIDENT_TOOLS = ("read_incidents", "record_incident", "record_incident_step", "record_playbook", "record_drill", "record_change_freeze",
                  "record_notification_tree")
OPEN_TERMS = ("category", "summary", "noticed_at", "started_at", "classification", "classification_note")
STEP_TERMS = ("incident", "kind", "classification", "party", "happened_at", "reference", "approval_id", "message_text", "note",
              "step_number")
PLAYBOOK_TERMS = ("kind", "version", "owner", "approved_on", "document", "approved_by", "next_review_on", "note")
DRILL_TERMS = ("playbook", "held_on", "scenario", "result", "findings", "clock_rehearsed", "next_drill_on", "document", "report_minutes")
TREE_TERMS = ("playbook", "version", "lines", "document")
FREEZE_TERMS = ("label", "starts_on", "ends_on", "reason", "document", "withdraws")
REQUIRED = {"record_playbook": ("kind", "version", "owner", "approved_on", "document")}
WRITES_NOTHING = "The register only: nothing is filed or sent"


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class IncidentExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _incident_map(self) -> dict:
        return {k: getattr(self, k) for k in INCIDENT_TOOLS}

    async def read_incidents(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import incidents

        try:
            result = await incidents.staff_view(self.session, await self._firm(), self.role, **_terms(inputs, ("reference",)))
        except incidents.IncidentError as exc:
            raise _error(exc)
        result["message"] = incidents.said(result)
        return result

    async def _incident_write(self, name: str, inputs: dict, keys) -> dict[str, Any]:
        from app.aurea_core import incidents

        terms = _terms(inputs, keys)
        for k in REQUIRED.get(name, ()):
            terms.setdefault(k, None)
        try:
            result = await getattr(incidents, name)(self.session, await self._firm(), self.role, by=await self._shelf_user(), **terms)
        except incidents.IncidentError as exc:
            raise _error(exc)
        result["message"] = f"Recorded {result['recorded']}. Nothing was filed or sent."
        for t in result.get("tasks_raised") or []:
            result["message"] += f" A task was raised for {t['to'] or 'nobody in particular'}: {t['title']}."
        return result

    async def record_incident(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._incident_write("record_incident", inputs, OPEN_TERMS)

    async def record_incident_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._incident_write("record_step", inputs, STEP_TERMS)

    async def record_playbook(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._incident_write("record_playbook", inputs, PLAYBOOK_TERMS)

    async def record_drill(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._incident_write("record_drill", inputs, DRILL_TERMS)

    async def record_notification_tree(self, inputs: dict[str, Any]) -> dict[str, Any]:
        result = await self._incident_write("record_notification_tree", inputs, TREE_TERMS)
        result["message"] += " The tree is the playbook's own order and times: it tells nobody and is not a legal clock."
        return result

    async def record_change_freeze(self, inputs: dict[str, Any]) -> dict[str, Any]:
        result = await self._incident_write("record_freeze", inputs, FREEZE_TERMS)
        result["message"] += " The window is shown and blocks nothing."
        return result

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _incident_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, incidents as inc

        firm = await self._firm()
        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        at = lambda m: inc.said_at(m, firm)  # noqa: E731
        hours = lambda: f"{inc.law_figures.value(inc.FIGURE, firm_time.today(firm)):g} hours, assumed and unreviewed"  # noqa: E731
        try:
            if tool_key == "record_incident":
                p = await inc.prepare_incident(self.session, firm, self.role, **_terms(inputs, OPEN_TERMS))
                code = p["classification"]
                clock = (f"CERT-In report by {at(p['due_at'])}: {hours()}" if p["due_at"] else
                         "No CERT-In clock" if code else "No clock: not classified")
                return [("Reference", p["reference"]), ("Incident", inc.CATEGORIES[p["category"]][0]), ("What happened", p["summary"]),
                        ("Noticed", at(p["noticed_at"])), ("Started", at(p["started_at"]) or "Not known"),
                        ("Classification", inc.CLASSIFICATIONS.get(code or "") or "Not classified"),
                        ("Why", p["classification_note"]), ("Clock", clock),
                        ("Task", "One for compliance to record the report" if p["due_at"] else None), ("Writes", WRITES_NOTHING)]
            if tool_key == "record_incident_step":
                p = await inc.prepare_step(self.session, firm, self.role, **_terms(inputs, STEP_TERMS))
                v, row, target, after, cited = p["values"], p["incident"], p["target"], p["after"], p["citation"]
                clock = after["label"]
                if after["applies"]:
                    clock += f": due {after['due_said']} ({hours()})"
                return [("Incident", f"{row.reference}, {inc.CATEGORIES[row.category][0]}"), ("What happened", row.summary),
                        ("Noticed", at(row.noticed_at)), ("Step", inc.STEP_KINDS[p["kind"]]),
                        ("Classification", inc.CLASSIFICATIONS.get(v.get("classification") or "")),
                        ("To", inc.PARTIES.get(v.get("party") or "")), ("When", at(v.get("happened_at"))),
                        ("Reference or filing", v.get("reference")), ("Words", v.get("message_text")),
                        ("Approval", inc.CITATIONS.get(v.get("citation_state") or "")),
                        ("Approved piece", cited.get("title") if cited else None), ("Approval id", v.get("approval_id")),
                        ("Withdraws", f"Step {target.number}: {inc.STEP_KINDS[target.kind].lower()}" if target is not None else None),
                        ("Note", v.get("note")), ("Clock after", clock), ("Writes", WRITES_NOTHING)]
            if tool_key == "record_playbook":
                p = await inc.prepare_playbook(self.session, firm, self.role,
                                               **{k: inputs.get(k) or None for k in PLAYBOOK_TERMS})
                before = p["before"]
                return [("Playbook", inc.governance.PLAYBOOKS[p["kind"]]), ("Version", p["version"]), ("Owner", p["owner"]),
                        ("Approved", spoken(p["approved_on"])), ("Approved by", p["approved_by"]),
                        ("Next review", f"{spoken(p['next_review_on'])}" + ("" if p["review_set"] else ": a year after approval, assumed")),
                        ("Document", p["document"]), ("Replaces", f"Version {before.version}, kept on file" if before else None),
                        ("Drills", "None recorded for this version yet"), ("Writes", WRITES_NOTHING)]
            if tool_key == "record_drill":
                p = await inc.prepare_drill(self.session, firm, self.role, **_terms(inputs, DRILL_TERMS))
                return [("Playbook", f"{p['label']}, version {p['version']}"), ("Held", spoken(p["held_on"])), ("Scenario", p["scenario"]),
                        ("Result", inc.RESULTS[p["result"]]), ("Findings", p["findings"]),
                        ("Reporting clock rehearsed", "Yes" if p["clock_rehearsed"] else "No"),
                        ("Rehearsed report took", (f"{p['timing']['said']}: {p['timing']['label'].lower()} ({p['timing']['hours']:g} hours, assumed and unreviewed)"
                                                   if p["report_minutes"] is not None else "Not timed" if p["clock_rehearsed"] else None)),
                        ("Next drill", spoken(p["next_drill_on"]) or "None stated"), ("Document", p["document"]), ("Writes", WRITES_NOTHING)]
            if tool_key == "record_notification_tree":
                p = await inc.prepare_tree(self.session, firm, self.role, **_terms(inputs, TREE_TERMS))
                return [("Playbook", f"{p['label']}, version {p['version']}" + ("" if p["standing"] else " (not the standing version)")),
                        *[(f"{l['position']}. {l['party_label']}", f"{l['within_said']} from noticing, told by {l['told_by']}" if l["within_minutes"] is not None
                           else f"No time stated, told by {l['told_by']}") for l in p["lines"]],
                        ("Document", p["document"]),
                        ("Replaces", f"The tree of {p['replaces']} line(s) recorded before, kept on file" if p["replaces"] else None),
                        ("Effect", inc.TREE_SAID), ("Writes", WRITES_NOTHING)]
            if tool_key == "record_change_freeze":
                p = await inc.prepare_freeze(self.session, firm, self.role, **_terms(inputs, FREEZE_TERMS))
                return [("Window", f"{p['withdraws'] or p['reference']}: {p['label']}"),
                        ("Step", "Withdraw this window" if p["withdraws"] else "Record this window"),
                        ("From", spoken(p["starts_on"])), ("To", spoken(p["ends_on"])), ("Reason", p["reason"]),
                        ("Document", p["document"]), ("Effect", inc.FREEZE_SAID)]
        except inc.IncidentError as exc:
            raise _error(exc)
        return []
