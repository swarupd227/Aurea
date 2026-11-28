"""The conversation's tools for price history from a file (B-444): read it, load rows a person gave, withdraw a file.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and the Confirm card
in ``preview_change``. The card is the module's ``prepare``: every check the write makes, nothing written.
``ExecutorError`` is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

PRICE_HISTORY_TOOLS = ("read_price_history", "load_price_history", "withdraw_price_history")


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _load_args(inputs: dict) -> dict:
    return {"text": inputs.get("csv_text") or "", "source_note": inputs.get("source"), "file_name": inputs.get("file_name"),
            "symbol": inputs.get("symbol")}


class PriceHistoryExecutors:
    """Needs the host's session, firm_id, role and _me()."""

    def _price_history_map(self) -> dict:
        return {k: getattr(self, k) for k in PRICE_HISTORY_TOOLS}

    async def read_price_history(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import price_history as ph

        # The gateway checks the catalogue's roles; this re-checks, and the module checks the writer again.
        if str(self.role) not in ph.READERS:
            raise _error("Price history is read by the firm's staff.")
        try:
            result = (await ph.for_instrument(self.session, self.firm_id, str(inputs["symbol"])) if inputs.get("symbol")
                      else await ph.for_firm(self.session, self.firm_id))
        except ph.PriceHistoryError as exc:
            raise _error(exc)
        if result["scope"] == "instrument":
            if not result["points"]:
                result["message"] = (f"{result['symbol']}: no real price and no history from a file is held, so there is no series.")
            else:
                unused = len(result["differences"]) + len(result["not_stored"])
                result["message"] = (
                    f"{result['symbol']}: {result['points']} date(s) from {result['first']} to {result['last']}; "
                    f"{result['fetched']} fetched by the product, {result['from_file']} from a supplied file. Only dates somebody "
                    "has are held; nothing is filled in." + (f" {unused} file figure(s) disagreed with a figure already held, "
                                                             "which stands." if unused else ""))
        else:
            standing = [i for i in result["imports"] if i["withdrawn"] is None]
            result["message"] = (
                f"{len(result['instruments'])} instrument(s) have history from a supplied file; {len(standing)} file(s) standing "
                f"of {result['imports_total']} loaded." if result["imports"] else
                "No price history has been loaded from a file. Nothing is downloaded: a person loads a file they have, on the "
                "Prices page.")
        return result

    async def load_price_history(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import price_history as ph

        if str(self.role) not in ph.LOADERS:
            raise _error(ph.REFUSED_ROLE)
        try:
            out = await ph.load(self.session, self.firm_id, by=await self._me(), role=str(self.role), channel=ph.CONVERSATION,
                                **_load_args(inputs))
        except ph.PriceHistoryError as exc:
            raise _error(exc)
        c = out["counts"]
        differing = c["differs_from_fetched"] + c["differs_from_loaded"] + c["two_values_in_file"]
        out["message"] = (f"Loaded {c['added']} date(s) from the file. They are marked as supplied by a file, used only to "
                          "measure returns, and value no holding and fill no order."
                          + (f" {differing} row(s) disagreed and were not stored." if differing else ""))
        return out

    async def withdraw_price_history(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import price_history as ph

        if str(self.role) not in ph.LOADERS:
            raise _error(ph.REFUSED_ROLE)
        try:
            out = await ph.withdraw(self.session, inputs.get("import_id"), firm_id=self.firm_id, by=await self._me(),
                                    role=str(self.role), reason=inputs.get("reason"))
        except ph.PriceHistoryError as exc:
            raise _error(exc)
        n = sum(r["points"] for r in out["instruments"])
        out["message"] = f"The file is withdrawn: its {n} date(s) are no longer read. The record of the file stays."
        return out

    async def _price_history_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """What the Confirm card names, refused for the reasons the change would be refused."""
        from app.aurea_core import firm_time, price_history as ph

        if str(self.role) not in ph.LOADERS:
            raise _error(ph.REFUSED_ROLE)
        if tool_key == "withdraw_price_history":
            try:
                row, reason, reach = await ph.prepare_withdrawal(self.session, inputs.get("import_id"), firm_id=self.firm_id,
                                                                 role=str(self.role), reason=inputs.get("reason"))
            except ph.PriceHistoryError as exc:
                raise _error(exc)
            return [("File", row.file_name or "Rows given in the conversation"), ("From", row.source_note),
                    ("Loaded", f"{firm_time.spoken(row.loaded_on)} by {row.loaded_by_name}"),
                    *((r["symbol"], f"{r['points']} date(s), {r['first']} to {r['last']}") for r in reach),
                    ("Reason", reason), ("Changes", "Stops these dates being read; the record of the file stays")]
        try:
            plan = await ph.prepare(self.session, self.firm_id, role=str(self.role), channel=ph.CONVERSATION, **_load_args(inputs))
            if not plan.adds:
                raise ph.PriceHistoryError(ph._nothing_to_add(plan))
        except ph.PriceHistoryError as exc:
            raise _error(exc)
        c = plan.counts
        out: list[tuple[str, Any]] = [("From", plan.source_note), ("File", plan.file_name or "Rows given in the conversation"),
                                      ("Rows", str(c["rows"])), ("Dates to add", str(c["added"]))]
        for r in plan.instruments:
            title = f"{r['symbol']} · {r['name']}" + (f" (the file says {r['name_in_file']})" if r["name_in_file"] else "")
            points = " · ".join(f"{p['on']} {r['currency']} {p['value']}" for p in r["points"])
            out.append((title, points or "Nothing to add"))
        for d in plan.differences:
            held = f", held {d['held_value']} ({d['held_source']})" if d["held_value"] else ""
            out.append(("Not stored", f"{d['symbol']} {d['on']}: file {d['file_value']}{held}"))
        out += [("Agree with a fetched price", str(c["agrees_with_fetched"]) if c["agrees_with_fetched"] else None),
                ("Already loaded", str(c["already_on_file"]) if c["already_on_file"] else None),
                ("Skipped", " · ".join(f"{v} {ph.SKIPPED_TEXT[k]}" for k, v in c["skipped"].items())),
                ("Changes", ph.NO_EFFECT)]
        return out
