"""The conversation's tools for AML supervision records (B-573).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare_*``: every check the write makes, nothing written. The independent
test and its findings are record_audit and record_audit_finding (audit_findings_executors).
"""
from __future__ import annotations

from typing import Any

PMLA_SUPERVISION_WRITES = ("record_compliance_training", "record_escalation_rehearsal", "record_aml_test_plan")
PMLA_SUPERVISION_TOOLS = ("read_pmla_supervision", *PMLA_SUPERVISION_WRITES)
_TERMS = {
    "record_compliance_training": ("people", "subject", "covered", "held_on", "delivered_by", "next_due_on", "document"),
    "record_escalation_rehearsal": ("held_on", "scenario", "result", "findings", "participants", "officer_took_part",
                                    "clock_rehearsed", "next_planned_on", "document"),
    "record_aml_test_plan": ("planned_on", "document"),
}


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


def supervision_message(v: dict) -> str:
    if not v["applies"]:
        return v["why"]
    c = v["counts"]
    if not v["full"]:
        mine = v["people"][0]["aml"] if v["people"] else None
        return (f"Your AML training on file was held on {mine['held_on']}." if mine else "No AML training is recorded for you.") + " " + v["not_none"]
    t, last = v["test"], v["rehearsals"][0] if v["rehearsals"] else None
    reg = v["registration"]
    out = (f"AML training recorded for {c['aml_recorded']} of {c['people']} staff, {c['aml_overdue']} past the firm's own day. "
           + (f"Last independent AML test {t['last']['reference']} by {t['last']['by_whom']}, {t['findings_open']} of {t['findings']} "
              "finding(s) open. " if t["last"] else "No independent AML test is on file. ")
           + (f"Next test to open by {t['plan']['planned_on']}. " if t["plan"] and not t["plan"]["met_by"] else "")
           + (f"Last escalation rehearsal {last['held_on']}: {last['result_label'].lower()}. " if last else "No escalation rehearsal is on file. ")
           + (f"FIU-IND registration {reg['fiu_ind_registration']}. " if reg["fiu_ind_registration"] else "No FIU-IND registration reference is recorded. "))
    return out + v["not_none"]


class PmlaSupervisionExecutors:
    """Needs the host's session, firm_id, user_id, role and _firm()."""

    def _pmla_supervision_map(self) -> dict:
        return {k: getattr(self, k) for k in PMLA_SUPERVISION_TOOLS}

    async def _supervision_actor(self):
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        if user is None or user.firm_id != self.firm_id or str(user.role) != str(self.role):
            raise _error("AML supervision records are read and written by the firm's staff.")
        return user

    async def read_pmla_supervision(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import pmla_supervision

        try:
            result = await pmla_supervision.overview(self.session, await self._firm(), await self._supervision_actor())
        except pmla_supervision.SupervisionError as exc:
            raise _error(exc)
        result["message"] = supervision_message(result)
        return result

    async def _supervision_write(self, tool_key: str, inputs: dict[str, Any], said) -> dict[str, Any]:
        from app.aurea_core import pmla_supervision as ps

        writer = {"record_compliance_training": ps.record_training, "record_escalation_rehearsal": ps.record_rehearsal,
                  "record_aml_test_plan": ps.record_test_plan}[tool_key]
        try:
            done = await writer(self.session, await self._firm(), await self._supervision_actor(),
                                **{k: inputs.get(k) for k in _TERMS[tool_key]})
        except ps.SupervisionError as exc:
            raise _error(exc)
        result = await self.read_pmla_supervision({})
        result["message"] = said(done)
        return result

    async def record_compliance_training(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._supervision_write("record_compliance_training", inputs,
                                             lambda rows: f"Recorded for {', '.join(r.person_name for r in rows)}.")

    async def record_escalation_rehearsal(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._supervision_write("record_escalation_rehearsal", inputs,
                                             lambda r: f"Rehearsal of {r.held_on.isoformat()} recorded.")

    async def record_aml_test_plan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._supervision_write("record_aml_test_plan", inputs,
                                             lambda r: f"Recorded: the next test is to open by {r.planned_on.isoformat()}.")

    async def _pmla_supervision_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time
        from app.aurea_core import pmla_supervision as ps

        prepare = {"record_compliance_training": ps.prepare_training, "record_escalation_rehearsal": ps.prepare_rehearsal,
                   "record_aml_test_plan": ps.prepare_test_plan}[tool_key]
        try:
            p = await prepare(self.session, await self._firm(), await self._supervision_actor(),
                              **{k: inputs.get(k) for k in _TERMS[tool_key]})
        except ps.SupervisionError as exc:
            raise _error(exc)
        day = firm_time.spoken
        if tool_key == "record_compliance_training":
            return [("Training", ps.SUBJECTS[p["subject"]]), ("Who", ", ".join(u.full_name for u in p["people"])),
                    ("Covered", p["covered"]), ("Held", day(p["held_on"])), ("Given by", p["delivered_by"]),
                    ("Falls due again", day(p["next_due_on"]) if p["next_due_on"] else "Not stated"), ("Document", p["document"]),
                    ("Changes", "Adds to the training register; it cannot be edited")]
        if tool_key == "record_escalation_rehearsal":
            return [("Rehearsed", p["scenario"]), ("Held", day(p["held_on"])), ("Result", ps.RESULTS[p["result"]]),
                    ("Found", p["findings"]), ("Took part", ", ".join(p["participants"])),
                    ("Principal Officer", p["principal_officer"]), ("Principal Officer took part", "Yes" if p["officer_took_part"] else "No"),
                    ("Report clock rehearsed", "Yes" if p["clock_rehearsed"] else "No"),
                    ("Next planned", day(p["next_planned_on"]) if p["next_planned_on"] else "Not stated"), ("Document", p["document"]),
                    ("Changes", "Adds the rehearsal; it opens no report and cannot be edited")]
        return [("Next independent AML test to open by", day(p["planned_on"])), ("Document", p["document"]),
                ("Changes", "Adds the day to the calendar; the latest recorded stands")]
