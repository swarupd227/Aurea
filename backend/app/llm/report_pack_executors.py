"""The conversation's tools for the quarterly pack's setup (B-512, `aurea_core/quarterly_pack.py`): read the template
and disclosure blocks, and compliance records either behind a Confirm card. The pack itself is drafted by `run_agent`
(quarterly_pack) and published by `decide_recommendation`.

Mixed into ``ToolExecutors``; ``ExecutorError`` is imported where raised, because executors.py imports this module."""
from __future__ import annotations

from typing import Any


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


class ReportPackExecutors:
    """Needs the host's session, firm_id, role and _me()."""

    def _report_pack_map(self) -> dict:
        return {"read_pack_setup": self.read_pack_setup, "record_pack_template": self.record_pack_template,
                "record_pack_disclosure": self.record_pack_disclosure}

    async def read_pack_setup(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import quarterly_pack

        if str(self.role) not in quarterly_pack.READERS:
            raise _error("The pack's setup is read by the firm's staff.")
        out = await quarterly_pack.setup_view(self.session, firm_id=self.firm_id)
        out["message"] = (f"Quarterly pack template v{out['template']['version']}: {', '.join(out['template']['titles'])}. "
                          f"{len(out['blocks'])} disclosure block(s) recorded.")
        return out

    async def _pack_record(self, fn, inputs: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
        from app.aurea_core import quarterly_pack

        try:
            me = await self._me()
            out = await fn(self.session, firm_id=self.firm_id, role=str(self.role), by=me.full_name or me.email,
                           **{k: inputs.get(k) for k in keys})
        except quarterly_pack.PackError as exc:
            raise _error(exc)
        out["message"] = "Recorded. New drafts of the quarterly pack use it."
        return out

    async def record_pack_template(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import quarterly_pack

        return await self._pack_record(quarterly_pack.record_template, inputs, ("sections", "reason"))

    async def record_pack_disclosure(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import quarterly_pack

        return await self._pack_record(quarterly_pack.record_block, inputs, ("key", "title", "words", "withdraw", "reason"))

    async def _report_pack_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons the record would be refused."""
        from app.aurea_core import quarterly_pack

        try:
            if tool_key == "record_pack_template":
                p = await quarterly_pack.prepare_template(self.session, firm_id=self.firm_id, role=str(self.role),
                                                          sections=inputs.get("sections"), reason=inputs.get("reason"))
                return [("Template", f"v{p['version']}"), ("Stands", p["before"]), ("Becomes", p["after"]),
                        ("Reason", p["reason"]), ("Changes", "New drafts only")]
            p = await quarterly_pack.prepare_block(self.session, firm_id=self.firm_id, role=str(self.role), **{
                k: inputs.get(k) for k in ("key", "title", "words", "withdraw", "reason")})
        except quarterly_pack.PackError as exc:
            raise _error(exc)
        return [("Block", f"{p['key']} v{p['version']}"), ("Heading", p["title"]),
                ("Withdraws" if p["withdrawn"] else "Words, as recorded", p["words"]), ("Reason", p["reason"]),
                ("Changes", "Waiting drafts must be redrafted; published packs stay")]
