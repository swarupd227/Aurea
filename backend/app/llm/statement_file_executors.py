"""The conversation's tools for Indian statement files (B-470): a registrar's, a depository's or a consolidated account statement.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

STATEMENT_FILE_WRITES = ("import_statement_file", "record_statement_reference", "record_feed_expected", "set_recon_tolerances")
STATEMENT_FILE_TOOLS = ("read_statement_files", *STATEMENT_FILE_WRITES)
FILE_TERMS = ("source_kind", "source", "as_of", "source_document", "lines")
LINK_TERMS = ("reference", "kind", "account_id", "document")
EXPECTED_TERMS = ("order_reference", "expected_on", "document")
TOLERANCE_TERMS = ("units", "paise", "reason")


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


def _some(items: list[str], limit: int = 8) -> str | None:
    if not items:
        return None
    return "; ".join(items[:limit]) + (f"; and {len(items) - limit} more" if len(items) > limit else "")


class StatementFileExecutors:
    """Needs the host's session, role, user_id, _firm() and _shelf_user()."""

    def _statement_file_map(self) -> dict:
        return {k: getattr(self, k) for k in STATEMENT_FILE_TOOLS}

    async def read_statement_files(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import statement_files as sf

        try:
            result = await sf.overview(self.session, await self._firm(), file_id=inputs.get("file_id"))
        except sf.StatementFileError as exc:
            raise _error(exc)
        if not result["applies"]:
            result["message"] = "Registrar, depository and consolidated statement files are reconciled for an Indian firm."
        elif result["file"] is None:
            result["message"] = "No statement file has been loaded. That does not mean the book agrees with the registrars or depositories."
        else:
            result["message"] = f"{len(result['files'])} file(s) on record. " + self._file_said(result)
        return result

    @staticmethod
    def _file_said(result: dict) -> str:
        f = result["file"]
        compared = sum(a["compared"] for a in f["accounts"])
        matched = sum(a["matched"] for a in f["accounts"])
        left = sum(len(a["not_comparable"]) for a in f["accounts"])
        breaks = [b for b in result["breaks_rows"] if b["status"] in ("open", "escalated")]
        return (f"{f['kind_label']} from {f['source_label']} as at {f['as_of']}: {f['lines_read']} line(s) read, {len(f['refused'])} refused, "
                f"{len(f['outside'])} on folios or demats outside the book's accounts. On {len(f['accounts'])} account(s) {matched} of "
                f"{compared} holding(s) match and {left} are not comparable; {len(breaks)} open break(s) from statement files.")

    async def import_statement_file(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import statement_files as sf

        try:
            result = await sf.import_file(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                          **_terms(inputs, FILE_TERMS))
        except sf.StatementFileError as exc:
            raise _error(exc)
        result["message"] = self._file_said(result) + " Nothing in the book changed."
        return result

    async def record_statement_reference(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import statement_files as sf

        try:
            result = await sf.record_reference(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                               **_terms(inputs, LINK_TERMS))
        except sf.StatementFileError as exc:
            raise _error(exc)
        k = result["linked"]
        compared = next((a for a in result["accounts"] if a["account"] == k["account"]), None)
        result["message"] = (f"Recorded: {k['kind']} {k['reference']} is {k['account']}."
                             + (f" It was taken off {k['moved_from']}." if k["moved_from"] else "")
                             + (f" {compared['matched']} of {compared['compared']} holding(s) match; {compared['breaks']['open']} open "
                                "break(s) on the account." if compared else "") + " Nothing in the book changed.")
        return result

    async def record_feed_expected(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import statement_files as sf

        try:
            result = await sf.record_expectation(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                 **_terms(inputs, EXPECTED_TERMS))
        except sf.StatementFileError as exc:
            raise _error(exc)
        e = result["expected"]
        result["message"] = (f"Recorded: {e['symbol']} {e['side']} of {e['units']:g} is expected in the files on {e['expected_on']}. "
                             "No break is resolved by this and nothing in the book changed.")
        return result

    async def set_recon_tolerances(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import statement_files as sf
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        try:
            result = await sf.record_tolerances(self.session, await self._firm(), self.role, actor=user,
                                                **_terms(inputs, TOLERANCE_TERMS))
        except sf.StatementFileError as exc:
            raise _error(exc)
        t = result["tolerances"]
        result["message"] = (f"Recorded: statements loaded from now are compared within {t['units']} of a unit and {t['paise']} paise "
                             "of cash. Statements already loaded keep the tolerances they were compared with.")
        return result

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _statement_file_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time
        from app.aurea_core import statement_files as sf

        firm = await self._firm()
        try:
            if tool_key == "import_statement_file":
                p = await sf.prepare_file(self.session, firm, self.role, **_terms(inputs, FILE_TERMS))
                refs = p["references"].values()
                of = lambda state: [r for r in refs if r["state"] == state]  # noqa: E731
                return [("File", f"{sf.KIND_LABEL[p['source_kind']]} · {sf.SOURCES[p['source_kind']][p['source']]}"),
                        ("As at", firm_time.spoken(p["as_of"])), ("Document", p["document"]), ("Lines read", len(p["lines"])),
                        ("Compared with the book", _some([f"{r['reference']} → {r['account']} ({r['matched_by']})" for r in of("compared")]) or "None"),
                        ("Outside the book's accounts", _some([f"{r['reference']} · {r['lines']} line(s)" for r in of("outside")])),
                        ("Older than what is on file", _some([f"{r['reference']}: {r['reason']}" for r in of("older")])),
                        ("Rows refused", _some([f"row {r['row']}: {r['reason']}" for r in p["refused"]])),
                        ("Book", "Unchanged: differences open breaks")]
            if tool_key == "record_statement_reference":
                p = await sf.prepare_reference(self.session, firm, self.role, **_terms(inputs, LINK_TERMS))
                f = p["file"]
                return [(p["kind"].title(), p["label"]), ("Account", p["account"].name), ("Client", p["household"]),
                        ("Taken off", p["moves_from"].name if p["moves_from"] else None), ("Document", p["document"]),
                        ("Newest file listing it", f"{firm_time.spoken(f['as_of'])} · {f['lines']} line(s)" if f else "None loaded yet"),
                        ("Book", "Unchanged")]
            if tool_key == "record_feed_expected":
                p = await sf.prepare_expectation(self.session, firm, self.role, **_terms(inputs, EXPECTED_TERMS))
                o = p["order"]
                return [("Order", p["confirmation"]), ("Trade", f"{str(o.side)} {float(o.filled_quantity):g} {p['instrument'].symbol if p['instrument'] else ''}"),
                        ("Account", p["account"].name), ("Traded", firm_time.spoken(p["trade_date"])),
                        ("Expected in the file", firm_time.spoken(p["expected_on"])),
                        ("Replaces", firm_time.spoken(p["before"].expected_on) if p["before"] else None), ("Document", p["document"]),
                        ("Book", "Unchanged")]
            p = sf.prepare_tolerances(firm, self.role, **_terms(inputs, TOLERANCE_TERMS))
            before = p["before"]
            return [("Units", f"{before['units']} → {p['units']}"), ("Cash, paise", f"{float(before['cash']) * 100:g} → {p['paise']}"),
                    ("Reason", p["reason"]), ("Applies to", "Statements loaded from now")]
        except sf.StatementFileError as exc:
            raise _error(exc)
