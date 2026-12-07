"""The conversation's tools for the advertisement library (B-565): an approval's withdrawal, day and outside reference, the firm's
period, where a piece is live, and the disclosure blocks. Reading is ``read_ad_approvals``.

Mixed into ``ToolExecutors`` (app/llm/executors.py). Every card is the module's ``prepare``: every check the write makes, nothing written.
"""
from __future__ import annotations

from typing import Any

from app.aurea_core import ad_library, firm_time

AD_LIBRARY_TOOLS = ("record_ad_approval_step", "set_ad_approval_period", "record_ad_placement", "record_ad_disclosure_block")
STEP_TERMS = ("approval_id", "kind", "reason", "expires_on", "reference", "issued_by", "referenced_on")
PERIOD_TERMS = ("days", "reason")
PLACE_TERMS = ("place", "channel", "seen_on", "evidence", "approval_id", "text", "removed")
BLOCK_TERMS = ("name", "text", "document", "reason", "retire")
BLOCK_WORDS = {"carried": "carried", "earlier": "earlier wording", "missing": "not in the text"}


def blocks_line(read: list[dict]) -> str:
    return "; ".join(f"{b['name']}: {BLOCK_WORDS[b['state']]}" for b in read) or "None on file"


def said(library: dict) -> str:
    live = ("No place is recorded as live, so live material is not assessed." if library["live"] is None
            else f"{library['live']} place(s) recorded as live, {library['live_needing_action']} needing action.")
    period = f"The firm's period is {library['period_days']} days." if library["period_days"] else "The firm has set no approval period."
    return f"{library['due']} due for re-review, {library['expired']} expired, {library['withdrawn']} withdrawn. {period} {live}"


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class AdLibraryExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _ad_library_map(self) -> dict:
        return {k: getattr(self, k) for k in AD_LIBRARY_TOOLS}

    async def _ad_write(self, fn, inputs, keys, done: str) -> dict[str, Any]:
        try:
            result = await fn(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, keys))
        except ad_library.ad_approval.AdApprovalError as exc:
            raise _error(exc)
        n = len(result.get("tasks_raised") or [])
        result["message"] = f"{done} {said(result['library'])}" + (f" {n} task(s) raised for compliance." if n else "")
        return result

    async def record_ad_approval_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._ad_write(ad_library.record_step, inputs, STEP_TERMS, "Recorded. Nothing is published or taken down.")

    async def set_ad_approval_period(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._ad_write(ad_library.set_period, inputs, PERIOD_TERMS, "Recorded.")

    async def record_ad_placement(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._ad_write(ad_library.record_placement, inputs, PLACE_TERMS, "Recorded as seen. Nothing is crawled, published or taken down.")

    async def record_ad_disclosure_block(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._ad_write(ad_library.record_block, inputs, BLOCK_TERMS, "Recorded in the document's words.")

    async def _ad_library_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        firm = await self._firm()
        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        try:
            if tool_key == "record_ad_approval_step":
                p = await ad_library.prepare_step(self.session, firm, self.role, **_terms(inputs, STEP_TERMS))
                sub, v = p["submission"], p["validity"]
                live = "; ".join(x["place"] for x in p["places"]) or "None recorded"
                return [("Piece", sub.title if sub else None), ("Approval", str(p["approval"].id)[:8]), ("Now", v["label"]),
                        ("Recording", ad_library.STEPS[p["kind"]]), ("Stands to", spoken(p["expires_on"])), ("Reference", p["reference"]),
                        ("Issued by", p["issued_by"]), ("Dated", spoken(p["on"])), ("Recorded as live at", live), ("Reason", p["reason"]),
                        ("Note", "A reference is kept as given and is required by nothing" if p["kind"] == "external_reference"
                         else "Nothing is published or taken down; live places raise a task" if p["kind"] == "withdraw" else None)]
            if tool_key == "set_ad_approval_period":
                p = await ad_library.prepare_period(self.session, firm, self.role, **_terms(inputs, PERIOD_TERMS))
                return [("Period", f"{p['days']} days from approval" if p["days"] else "No period"),
                        ("Was", f"{p['before']} days" if p["before"] else "No period"), ("Approvals this expires now", p["expired_by_this"]),
                        ("Approvals this makes due", p["due_by_this"]), ("Reason", p["reason"]),
                        ("Note", "The firm's own policy; none is read from the Code")]
            if tool_key == "record_ad_placement":
                p = await ad_library.prepare_placement(self.session, firm, self.role, **_terms(inputs, PLACE_TERMS))
                row, r = p["row"], p["reading"]
                return [("Place", r["place"]), ("Channel", r["channel_label"]), ("Seen", spoken(row.seen_on)), ("Piece", r["title"] or "No approval on file"),
                        ("Reads as", r["state_label"]), ("Was", p["before"]["state_label"] if p["before"] else None),
                        ("Earlier disclosure wording", ", ".join(r["earlier_blocks"]) or None), ("Blocks not in the text", ", ".join(r["missing_blocks"]) or None),
                        ("Words seen", (row.seen_text[:600] + ("..." if len(row.seen_text) > 600 else "")) if row.seen_text else None),
                        ("Evidence", row.evidence), ("Note", "As seen by a person; nothing is crawled or taken down")]
            if tool_key == "record_ad_disclosure_block":
                p = await ad_library.prepare_block(self.session, firm, self.role, **_terms(inputs, BLOCK_TERMS))
                row = p["row"]
                return [("Block", row.name), ("Version", row.version), ("Recording", "End its use" if row.retired else "These words"),
                        ("Words", row.body[:600] + ("..." if len(row.body) > 600 else "")),
                        ("Replaces", p["before"].body[:300] if p["before"] and not row.retired else None),
                        ("Approved pieces with earlier wording", "; ".join(p["carrying_earlier"]) or None), ("Reason", row.reason),
                        ("Evidence", row.source_document), ("Note", "The firm's wording as the document has it; counsel has not reviewed it here")]
        except ad_library.ad_approval.AdApprovalError as exc:
            raise _error(exc)
        return []
