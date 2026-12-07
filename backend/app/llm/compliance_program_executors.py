"""The conversation's tools for the conflicts inventory and the obligations grid (B-559).

Mixed into ``ToolExecutors``. Every card is the module's ``prepare_*``: every check the write makes, nothing written.
"""
from __future__ import annotations

from typing import Any

# tool: the module's check, its write, and the inputs each takes.
STEPS = {"mark_conflict_reviewed": ("prepare_review", "record_review", ("conflict_key", "document", "reviewed_on", "notes")),
         "log_wsp_evidence": ("prepare_evidence", "record_evidence", ("rule_key", "document", "evidenced_on", "note")),
         "record_conflict": ("prepare_conflict", "record_conflict", ("conflict_key", "title", "mechanism_of_harm", "mitigation",
                             "disclosure", "owner", "status", "review_cadence_days", "reason")),
         "record_obligation": ("prepare_obligation", "record_obligation", ("rule_key", "obligation", "designated_role",
                               "supervisory_activity", "frequency", "evidence_description", "is_active", "reason"))}
PROGRAM_WRITES = tuple(STEPS)


class ComplianceProgramExecutors:
    """Needs the host's session, role, firm_id, _firm() and _shelf_user()."""

    def _program_map(self) -> dict:
        return {k: getattr(self, k) for k in ("read_compliance_program", *PROGRAM_WRITES)}

    async def read_compliance_program(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import compliance_program as engine

        result = await engine.overview(self.session, firm_id=self.firm_id, role=self.role)
        for row in (*result["conflicts"], *result["wsp_rules"]):
            row.pop("history", None)
            row.pop("change_log", None)
        result["message"] = engine.said(result)
        return result

    async def _program_step(self, tool: str, inputs: dict, *, write: bool):
        from app.aurea_core import compliance_program as engine
        from app.llm.executors import ExecutorError

        prepare, record, keys = STEPS[tool]
        terms = {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}
        try:
            if write:
                return await getattr(engine, record)(self.session, await self._firm(), self.role, by=await self._shelf_user(), **terms)
            return await getattr(engine, prepare)(self.session, await self._firm(), self.role, **terms)
        except engine.ProgramError as exc:
            raise ExecutorError(str(exc))

    async def _program_preview(self, tool: str, inputs: dict) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time

        p = await self._program_step(tool, inputs, write=False)
        firm = await self._firm()

        def last(stamp):
            return firm_time.spoken(firm_time.today(firm, stamp)) if stamp else "Never"

        row = p["row"]
        if tool == "mark_conflict_reviewed":
            return [("Conflict", row.title), ("Owner", row.owner), ("Last reviewed", last(row.last_reviewed_at)),
                    ("Reviewed", firm_time.spoken(p["on"])), ("Document", p["document"]), ("Notes", p["note"])]
        if tool == "log_wsp_evidence":
            return [("Obligation", row.obligation), ("Rule", row.rule_key), ("Frequency", row.frequency.replace("_", " ")),
                    ("Last evidence", last(row.last_evidence_at)), ("Logged for", firm_time.spoken(p["on"])),
                    ("Document", p["document"]), ("Note", p["note"])]
        what = "Conflict" if tool == "record_conflict" else "Obligation"
        if row is None:
            pairs = [(f"New {what.lower()}", p["key"])]
            pairs += [(k.replace("_", " ").capitalize(), str(v)) for k, v in p["values"].items()]
        else:
            pairs = [(what, row.title if tool == "record_conflict" else row.obligation)]
            pairs += [(k.replace("_", " ").capitalize(), f"{'Not set' if a is None else a} -> {b}") for k, (a, b) in p["changes"].items()]
        return pairs + [("Reason", p["reason"])]

    async def mark_conflict_reviewed(self, inputs: dict[str, Any]) -> dict[str, Any]:
        done = await self._program_step("mark_conflict_reviewed", inputs, write=True)
        return {**done, "message": f"Recorded a review of '{done['title']}' on {done['reviewed_on']}."}

    async def log_wsp_evidence(self, inputs: dict[str, Any]) -> dict[str, Any]:
        done = await self._program_step("log_wsp_evidence", inputs, write=True)
        return {**done, "message": f"Recorded evidence for '{done['obligation']}' on {done['evidenced_on']}."}

    async def record_conflict(self, inputs: dict[str, Any]) -> dict[str, Any]:
        done = await self._program_step("record_conflict", inputs, write=True)
        return {**done, "message": f"{done['recorded'].capitalize()} the conflict '{done['title']}'."}

    async def record_obligation(self, inputs: dict[str, Any]) -> dict[str, Any]:
        done = await self._program_step("record_obligation", inputs, write=True)
        return {**done, "message": f"{done['recorded'].capitalize()} the obligation '{done['obligation']}'."}
