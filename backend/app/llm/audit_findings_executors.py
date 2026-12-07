"""The conversation's tools for audits, inspections and findings (B-561).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

AUDIT_FINDING_WRITES = ("record_audit", "record_audit_step", "record_audit_finding", "record_finding_step",
                        "record_regulator_action")
AUDIT_FINDING_TOOLS = ("read_audit_findings", *AUDIT_FINDING_WRITES)
_TERMS = {
    "record_audit": ("kind", "by_whom", "period_from", "period_to", "opened_on", "sample_frame", "document", "auditor_membership"),
    "record_audit_step": ("audit", "kind", "note", "document", "happened_on", "due_on", "answers"),
    "record_audit_finding": ("owner", "due_on", "title", "words", "document", "found_on", "source_kind", "source_id", "audit", "adverse"),
    "record_finding_step": ("finding", "kind", "note", "document", "happened_on", "owner", "due_on"),
    "record_regulator_action": ("kind", "authority", "reference", "dated_on", "amount", "note", "document", "audit"),
}


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


def findings_message(v: dict) -> str:
    if not v["applies"]:
        return v["why"]
    c = v["counts"]
    whose = "" if v["full"] else " that you own"
    out = (f"{c['open']} open, {c['awaiting_closure']} awaiting a second person's closure and {c['closed']} closed finding(s){whose}; "
           f"{c['overdue']} past the due day.")
    open_ = [f"{f['reference']} {f['title']} ({f['owner']}, due {f['due_on']})" for f in v["findings"] if f["state"] != "closed"]
    if open_:
        out += " Open: " + "; ".join(open_[:6]) + "."
    if v["full"]:
        out += f" {len(v['audits'])} audit(s) or inspection(s) and {len(v['actions'])} regulator action(s) on file."
        if v["not_carried"]:
            out += f" {len(v['not_carried'])} finding(s) in the advice sample, fee recalculation, segregation check or regulator actions are not carried in."
    return out + " " + v["not_none"]


class AuditFindingExecutors:
    """Needs the host's session, firm_id, user_id, role and _firm()."""

    def _audit_findings_map(self) -> dict:
        return {k: getattr(self, k) for k in AUDIT_FINDING_TOOLS}

    async def _audit_actor(self):
        """The person, as signed in: the role is the session's, which is what their sign-in carries."""
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        if user is None or user.firm_id != self.firm_id or str(user.role) != str(self.role):
            raise _error("The audit and findings register is read and written by the firm's staff.")
        return user

    async def _audit_view(self, **scope) -> dict[str, Any]:
        from app.aurea_core import audit_findings

        try:
            result = await audit_findings.overview(self.session, await self._firm(), await self._audit_actor(), **scope)
        except audit_findings.FindingError as exc:
            raise _error(exc)
        result["message"] = findings_message(result)
        return result

    async def read_audit_findings(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._audit_view(reference=inputs.get("reference") or None)

    async def _audit_write(self, tool_key: str, inputs: dict[str, Any], said) -> dict[str, Any]:
        from app.aurea_core import audit_findings

        writer = {"record_audit": audit_findings.open_engagement, "record_audit_step": audit_findings.record_engagement_step,
                  "record_audit_finding": audit_findings.add_finding, "record_finding_step": audit_findings.record_finding_step,
                  "record_regulator_action": audit_findings.record_action}[tool_key]
        try:
            row = await writer(self.session, await self._firm(), await self._audit_actor(),
                               **{k: inputs.get(k) for k in _TERMS[tool_key]})
        except audit_findings.FindingError as exc:
            raise _error(exc)
        result = await self._audit_view()
        result["message"] = said(row)
        return result

    async def record_audit(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._audit_write("record_audit", inputs, lambda r: f"Recorded as {r.reference}.")

    async def record_audit_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._audit_write("record_audit_step", inputs, lambda r: f"Recorded as step {r.seq}.")

    async def record_audit_finding(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._audit_write(
            "record_audit_finding", inputs,
            lambda r: f"Recorded as {r.reference}, owned by {r.owner_name}, due {r.due_on.isoformat()}, with a task for them. It blocks nothing.")

    async def record_finding_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._audit_write("record_finding_step", inputs, lambda r: f"Recorded as step {r.seq}.")

    async def record_regulator_action(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._audit_write("record_regulator_action", inputs, lambda r: f"{r.reference} recorded.")

    async def _audit_findings_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import audit_findings as af
        from app.aurea_core import firm_time, markets

        firm, actor = await self._firm(), await self._audit_actor()
        prepare = {"record_audit": af.prepare_engagement, "record_audit_step": af.prepare_engagement_step,
                   "record_audit_finding": af.prepare_finding, "record_finding_step": af.prepare_finding_step,
                   "record_regulator_action": af.prepare_action}[tool_key]
        try:
            p = await prepare(self.session, firm, actor, **{k: inputs.get(k) for k in _TERMS[tool_key]})
        except af.FindingError as exc:
            raise _error(exc)
        day = firm_time.spoken
        if tool_key == "record_audit":
            return [("Kind", af.KINDS[p["kind"]]), ("By", p["by_whom"]), ("Membership as stated", p["auditor_membership"]),
                    ("Period", f"{day(p['period_from'])} to {day(p['period_to'])}"), ("Opened", day(p["opened_on"])),
                    ("Sample frame", ", ".join(af.AREAS[f["area"]] for f in p["sample_frame"]) or "Not recorded"),
                    ("Document", p["document"]), ("Changes", "Adds it to the register; blocks nothing")]
        if tool_key == "record_audit_step":
            return [("Audit", f"{p['engagement'].reference}, {af.KINDS[p['engagement'].kind]}"),
                    ("Step", f"{p['seq']}: {af.ENGAGEMENT_STEPS[p['kind']]}"), ("On", day(p["happened_on"])),
                    ("Answers", f"Request {p['request'].seq}: {p['request'].words}" if p["request"] else None),
                    ("Due", day(p["due_on"]) if p["due_on"] else None), ("What", p["words"]), ("Document", p["document"])]
        if tool_key == "record_audit_finding":
            return [("Finding", p["title"]), ("Found", p["words"]), ("From", af.SOURCES[p["source_kind"]]),
                    ("Audit", p["engagement"].reference if p["engagement"] else None),
                    ("Adverse", "Not stated" if p["adverse"] is None else "Yes" if p["adverse"] else "No"),
                    ("Owner", p["owner"].full_name), ("Found on", day(p["found_on"])), ("Due", day(p["due_on"])),
                    ("Document", p["document"]), ("Changes", "Adds the finding and a task for its owner; blocks nothing")]
        if tool_key == "record_finding_step":
            f, now = p["finding"], p["now"]
            return [("Finding", f"{f.reference}: {f.title}"), ("Owner", now["owner"]), ("Due", day(now["due_on"])),
                    ("Step", af.FINDING_STEPS[p["kind"]]), ("New owner", p["owner"].full_name if p["owner"] else None),
                    ("New due day", day(p["due_on"]) if p["due_on"] else None), ("On", day(p["happened_on"])),
                    ("Relying on", "; ".join(f"{r.words} ({r.document})" for r in now["remedies"]) if p["kind"] == "closed" else None),
                    ("Note", p["words"]), ("Evidence" if p["kind"] == "remediation" else "Document", p["document"]),
                    ("After", {"remediation": "Awaiting a second person's closure", "closed": "Closed; the owner's task is done",
                               "reopened": "Open again, with a task for its owner"}.get(p["kind"], "Still open"))]
        amount = markets.money(p["amount"], firm.base_currency or "INR", dp=2) if p["amount"] is not None else None
        return [("Kind", af.ACTIONS[p["kind"]]), ("Authority", p["authority"]), ("Number", p["reference"]),
                ("Dated", day(p["dated_on"])),
                ("Amount", amount or ("Not stated" if p["kind"] in af.AMOUNT_ACTIONS else None)),
                ("Audit", p["engagement"].reference if p["engagement"] else None), ("What it says", p["words"]),
                ("Document", p["document"]), ("Changes", "Adds it to the register; it cannot be edited")]
