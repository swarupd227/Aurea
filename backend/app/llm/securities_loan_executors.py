"""The conversation's tools for a loan against securities (B-547): read the loans with their headroom and the fall to a call, lay out borrowing
against selling, record a loan from its sanction letter and close one, and the client's own read of theirs.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in ``preview_change``.
Each card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised.
"""
from __future__ import annotations

from typing import Any

LOAN_TOOLS = ("read_securities_loans", "compare_borrow_or_sell", "record_securities_loan", "close_securities_loan", "read_my_securities_loans")
LOAN_TERMS = ("household_id", "lender", "sanctioned_amount", "advance_rate", "interest_rate", "sanctioned_on", "document", "drawn_amount", "drawn_on",
              "margin_call_ltv", "rate_type", "person_id", "platform_earns", "earning_note", "earning_document", "replaces_id")
CLOSE_TERMS = ("loan_id", "reason", "document")


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class SecuritiesLoanExecutors:
    """Needs the host's session, role, _firm(), _shelf_user() and _my_household()."""

    def _securities_loan_map(self) -> dict:
        return {k: getattr(self, k) for k in LOAN_TOOLS}

    async def read_securities_loans(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import securities_loans
        from app.llm.executors import ExecutorError, _parse_uuid

        firm = await self._firm()
        result = await securities_loans.overview(self.session, firm, household_id=_parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None)
        if not result["applies"]:
            result["message"] = "A loan against securities is recorded for an Indian firm."
            return result
        short = sum(1 for v in result["loans"] if v["not_assessed"])
        result["message"] = (f"{len(result['loans'])} loan(s) against securities on file, {short} with a figure not assessed. The advance rate and the call level are the "
                             f"lender's, from its letter. {result['earning']} loan(s) the platform earns on; {result['earning_not_recorded']} with that not recorded. "
                             "No loan on file does not mean there is none.")
        return result

    async def compare_borrow_or_sell(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import securities_loans
        from app.llm.executors import ExecutorError

        try:
            result = await securities_loans.compare(self.session, await self._firm(), self.role, loan_id=inputs.get("loan_id"), account_id=inputs.get("account_id"),
                                                    instrument=inputs.get("instrument"), amount=inputs.get("amount"))
        except securities_loans.LoanError as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Borrowing and selling for the same amount, side by side. Laid out, not advised on; nothing was recorded, borrowed or sold."
        return result

    async def record_securities_loan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import securities_loans
        from app.llm.executors import ExecutorError

        try:
            result = await securities_loans.record_loan(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, LOAN_TERMS))
        except (securities_loans.LoanError, ValueError) as exc:     # and the balance sheet's own refusals
            raise ExecutorError(str(exc))
        result["message"] = ("Recorded, with what is drawn counted once in net worth as a debt. The advance rate and the call level are the lender's; the "
                             "loan is shown to the client. Nothing is borrowed, called or pledged from here.")
        return result

    async def close_securities_loan(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import securities_loans
        from app.llm.executors import ExecutorError

        try:
            result = await securities_loans.close_loan(self.session, await self._firm(), self.role, by=await self._shelf_user(), **_terms(inputs, CLOSE_TERMS))
        except (securities_loans.LoanError, ValueError) as exc:
            raise ExecutorError(str(exc))
        result["message"] = "Closed, with the reason on file and the debt line ended. The pledge is released separately, from the lender's release letter."
        return result

    async def read_my_securities_loans(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import securities_loans

        hid = await self._my_household()
        view = await securities_loans.for_household_client(self.session, await self._firm(), hid)
        n = len(view["loans"])
        return {**view, "household_id": str(hid),
                "message": (f"{n} loan(s) against your securities on file. The advance rate and margin level are your lender's, from its letter; a fall to a call is "
                            "arithmetic at today's prices and not a forecast. Whether the platform earns on each loan is shown. None on file does not mean you have none."
                            if view["applies"] else "Loans against securities are recorded for an Indian firm.")}

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _securities_loan_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, markets, securities_loans
        from app.llm.executors import ExecutorError

        firm = await self._firm()
        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        money = lambda v: markets.money(v, firm.base_currency or "INR") if v is not None else "Not recorded"  # noqa: E731
        pct = lambda v: f"{v:g}%" if v is not None else "Not recorded"  # noqa: E731
        try:
            if tool_key == "record_securities_loan":
                p = await securities_loans.prepare_loan(self.session, firm, self.role, **_terms(inputs, LOAN_TERMS))
                earns = {"yes": f"Yes: {p['earning_note']}", "no": "No", None: "Not recorded"}[p["platform_earns"]]
                return [("Household", p["household"].name), ("Borrower", p["person"].full_name if p["person"] else "Joint"), ("Lender", p["lender"]),
                        ("Sanctioned", money(p["sanctioned_amount"])), ("Advance rate (the lender's)", pct(p["advance_rate"])),
                        ("Interest", f"{p['interest_rate']:g}% a year" + (f", {p['rate_type']}" if p["rate_type"] else "")),
                        ("Margin call level (the lender's)", pct(p["margin_call_ltv"])), ("Sanctioned on", spoken(p["sanctioned_on"])),
                        ("Drawn", money(p["drawn_amount"]) + (f" as at {spoken(p['drawn_on'])}" if p["drawn_on"] else "")),
                        ("Platform earns on it", earns), ("Replaces", f"The {p['replacing'].lender} letter of {spoken(p['replacing'].sanctioned_on)}" if p["replacing"] else "Nothing on file"),
                        ("Carried over", ", ".join(p["carried"]) if p["carried"] else "Nothing"),
                        ("Evidence", p["document"]),
                        ("Effect", "What is drawn is counted once in net worth as a debt; the loan is shown to the client; nothing is borrowed, called or pledged")]
            if tool_key == "close_securities_loan":
                p = await securities_loans.prepare_close(self.session, firm, self.role, **_terms(inputs, CLOSE_TERMS))
                loan = p["loan"]
                return [("Household", p["household"].name if p["household"] else None), ("Lender", loan.lender), ("Sanctioned", money(float(loan.sanctioned_amount))),
                        ("Closed because", p["reason"]), ("Evidence", p["document"]),
                        ("Effect", "The loan stops standing and its debt line ends; the pledge is released separately, from the lender's release letter")]
        except (securities_loans.LoanError, ValueError) as exc:
            raise ExecutorError(str(exc))
        return []
