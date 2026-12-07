"""The conversation's tools for the audit binder (B-562).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in
``preview_change``. ``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

AUDIT_BINDER_TOOLS = ("read_audit_binder", "freeze_audit_binder")
_SCOPE = ("period_from", "period_to", "audit")
SHOWN_GAPS = 10          # per section in the conversation; the page lists them all and the frozen download holds the records


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


def binder_message(v: dict) -> str:
    if not v["applies"]:
        return v["why"]
    t = v["totals"]
    head = f"Frozen binder {v['frozen']['reference']}" if v.get("frozen") else "Audit binder"
    out = (f"{head}, {v['period_from']} to {v['period_to']}: {t['gaps']} gap(s) listed in {t['with_gaps']} of {t['sections']} "
           f"section(s); {t['not_assessed']} not assessed.")
    most = sorted((s for s in v["sections"] if s["gap_count"]), key=lambda s: -s["gap_count"])
    if most:
        out += " " + "; ".join(f"{s['label']} {s['gap_count']}" for s in most) + "."
    if v["not_assembled"]:
        out += " Named in the letter and not assembled here: " + ", ".join(n["area"] for n in v["not_assembled"]) + "."
    return out + " " + v["not_compliant"]


class AuditBinderExecutors:
    """Needs the host's session, firm_id, user_id, role and _firm()."""

    def _audit_binder_map(self) -> dict:
        return {k: getattr(self, k) for k in AUDIT_BINDER_TOOLS}

    async def _binder_actor(self):
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        if user is None or user.firm_id != self.firm_id or str(user.role) != str(self.role):
            raise _error("The audit binder is read by compliance and a branch leader.")
        return user

    async def _binder_view(self, **terms) -> dict[str, Any]:
        from app.aurea_core import audit_binder

        try:
            result = await audit_binder.view(self.session, await self._firm(), await self._binder_actor(), gaps=SHOWN_GAPS, **terms)
        except audit_binder.BinderError as exc:
            raise _error(exc)
        result["message"] = binder_message(result)
        return result

    async def read_audit_binder(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._binder_view(reference=inputs.get("reference"), **{k: inputs.get(k) for k in _SCOPE})

    async def freeze_audit_binder(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import audit_binder

        try:
            row = await audit_binder.freeze(self.session, await self._firm(), await self._binder_actor(),
                                            **{k: inputs.get(k) for k in _SCOPE})
        except audit_binder.BinderError as exc:
            raise _error(exc)
        result = await self._binder_view(reference=row.reference)
        result["message"] = f"Frozen as {row.reference}; it downloads as it stands today. " + result["message"]
        return result

    async def _audit_binder_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from datetime import date

        from app.aurea_core import audit_binder, firm_time

        try:
            p = await audit_binder.prepare_freeze(self.session, await self._firm(), await self._binder_actor(),
                                                  **{k: inputs.get(k) for k in _SCOPE})
        except audit_binder.BinderError as exc:
            raise _error(exc)
        full, t, own = p["full"], p["totals"], p["restricted_totals"]
        day = lambda x: firm_time.spoken(date.fromisoformat(x))  # noqa: E731
        return [("Period", f"{day(full['period_from'])} to {day(full['period_to'])}"), ("Audit", full["audit"]),
                ("Sections", f"{t['sections']}, {t['with_gaps']} with gaps, {t['not_assessed']} not assessed"),
                ("Gaps listed", str(t["gaps"])), ("Compliance only", f"{own['gaps']} gap(s), left out for anyone else"),
                ("Changes", "Keeps the binder as it reads now; it cannot be edited and changes no record")]
