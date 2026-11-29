"""The conversation's tools for exchange, settlement and fund holidays (B-468).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card in
``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError`` is
imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from datetime import date
from typing import Any

MARKET_HOLIDAY_TOOLS = ("read_market_holidays", "record_market_holidays")
TERMS = ("calendar", "year", "days", "withdraw", "change", "document", "circular_on", "reason")
SHOWN = 8


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class MarketHolidayExecutors:
    """Needs the host's session, role, _firm() and _shelf_user()."""

    def _market_holiday_map(self) -> dict:
        return {k: getattr(self, k) for k in MARKET_HOLIDAY_TOOLS}

    async def read_market_holidays(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import market_holidays as mh

        try:
            result = await mh.overview(self.session, await self._firm(), role=self.role, **_terms(inputs, ("calendar", "year")))
        except mh.HolidayError as exc:
            raise _error(exc)
        result["message"] = mh.said(result)
        return result

    async def record_market_holidays(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import market_holidays as mh

        try:
            result = await mh.record(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, TERMS))
        except mh.HolidayError as exc:
            raise _error(exc)
        r, moved = result["recorded"], result["effects"]
        result["message"] = (f"Recorded the {r['label'].lower()} for {r['year']} from {r['document']}: {r['count']} day(s) now on the list. "
                             + (f"{len(moved)} date(s) on file now read differently." if moved else "No date on file reads differently.")
                             + " No order, filing or instalment record was rewritten.")
        return result

    # -- Confirm card ------------------------------------------------------------------------------------

    async def _market_holiday_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time
        from app.aurea_core import market_holidays as mh

        try:
            p = await mh.prepare(self.session, await self._firm(), self.role, **_terms(inputs, TERMS))
        except mh.HolidayError as exc:
            raise _error(exc)
        said = lambda d: firm_time.spoken(d)  # noqa: E731
        names = {date.fromisoformat(e["day"]): e["name"] for e in p["days"]}
        listed = lambda ds: "\n".join(f"{said(d)}{f' · {names[d]}' if names.get(d) else ''}" for d in ds) or None  # noqa: E731
        change = p["kind"] == "change"
        moves = [f"{m['what']}: {m['subject']}: {said(date.fromisoformat(m['from'])) if m['from'] else 'none'} → "
                 f"{said(date.fromisoformat(m['to'])) if m['to'] else 'none'}" for m in p["effects"]]
        if len(moves) > SHOWN:
            moves = [*moves[:SHOWN], f"and {len(moves) - SHOWN} more"]
        replaced = p["before"] is not None
        return [("Calendar", p["label"]), ("Year", p["year"]),
                ("Record", ("A change to the list on file" if change else "The year's list") + f", version {p['version']}"),
                ("Days on the list after", len(p["days"])),
                ("Days", None if change else listed(sorted(names))),
                ("Adds", listed(p["added"]) if replaced else None),
                ("Takes off", "\n".join(said(d) for d in p["withdrawn"]) or None),
                ("On a weekend", f"{len(p['on_weekend'])} of the days added: they move nothing" if p["on_weekend"] else None),
                ("Already passed", f"{len(p['passed'])} day(s): dates are read again; what is on record stays as recorded" if p["passed"] else None),
                ("Circular", p["document"]), ("Circular dated", said(p["circular_on"])), ("Reason", p["reason"]),
                ("Read for", mh.CALENDARS[p["calendar"]][2]),
                ("Moves", "\n".join(moves) or "No date on file moves")]
