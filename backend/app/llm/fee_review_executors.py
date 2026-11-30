"""The conversation's tools for the fee file and the yearly recalculation (B-511).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare*``: every check the write makes, nothing written. ``ExecutorError`` is
imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

FEE_REVIEW_WRITES = ("recalculate_fees", "decide_fee_variance", "record_fee_reimbursement", "record_fee_convention",
                     "link_second_opinion_fee")
FEE_REVIEW_TOOLS = ("read_fee_review", "read_fee_file", *FEE_REVIEW_WRITES)
DECISION_INPUTS = ("line_id", "decision", "reason", "document")
REIMBURSEMENT_INPUTS = ("line_id", "amount", "repaid_on", "method", "evidence", "account_id", "interest_paid")
CONVENTION_INPUTS = ("kind", "basis", "rate_percent", "day_count", "runs_from", "document", "reason")
ARRANGEMENT_INPUTS = ("fee_record_id", "distributor", "arn", "since", "assets", "document")


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


class FeeReviewExecutors:
    """Needs the host's session, firm_id, role and _shelf_user()."""

    def _fee_review_map(self) -> dict:
        return {k: getattr(self, k) for k in FEE_REVIEW_TOOLS}

    def _fee_reader(self, tool_key: str) -> None:
        from app.core.tools import TOOLS

        if self.role not in TOOLS[tool_key].roles_required:
            raise _error("The fee review is read by the firm's staff.")

    async def _review_view(self, message: str, **scope) -> dict[str, Any]:
        from app.aurea_core import fee_review

        result = await fee_review.view(self.session, self.firm_id, **scope)
        result["message"] = message
        return result

    async def read_fee_review(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import fee_review

        from app.aurea_core import markets

        self._fee_reader("read_fee_review")
        try:
            result = await fee_review.view(self.session, self.firm_id, financial_year=inputs.get("financial_year") or None,
                                           household_id=inputs.get("household_id") or None)
        except fee_review.FeeReviewError as exc:
            raise _error(exc)
        if not result["applies"]:
            result["message"] = "The yearly fee recalculation is built for a licensed Indian firm."
        elif result["review"] is None:
            result["message"] = f"No recalculation of {result['year']} is on file. That does not mean the fees agree."
        else:
            s = result["review"]["summary"]
            result["message"] = (
                f"{result['year']} recalculated on {result['review']['as_of']}: {s['families']} families, {s['recalculated']} of "
                f"{s['bills']} bills worked again, {s['not_assessed']} not assessed, overcharged {markets.money(s['overcharge'], s['currency'], dp=2)}, "
                f"{s['cap_exceptions']} family(ies) over the cap; {result['open']} line(s) open, {result['to_reimburse']} to reimburse. "
                "It says nothing about compliance.")
        return result

    async def read_fee_file(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import fee_review

        self._fee_reader("read_fee_file")
        try:
            if inputs.get("invoice_id"):
                result = await fee_review.bill_file(self.session, self.firm_id, inputs["invoice_id"])
                assets = result["assets"]
                result["message"] = (f"{result['number'] or 'Draft'} for {result['household_name'] or result['mandate_name']}: assets "
                                     f"{'evidenced' if assets['state'] == 'evidenced' else 'not assessed'}"
                                     f"{'' if assets['state'] == 'evidenced' else ': ' + ' '.join(assets['why'])}.")
            elif inputs.get("household_id"):
                result = await fee_review.household_file(self.session, self.firm_id, inputs["household_id"], inputs.get("financial_year") or None)
                unevidenced = sum(1 for b in result["bills"] if b["assets_state"] == "not_assessed")
                result["message"] = (f"{len(result['bills'])} bill(s) of {result['household_name']} in {result['year']}; "
                                     f"{unevidenced} without evidenced assets.")
            else:
                raise _error("Name a bill (invoice_id) or a client (household_id).")
        except fee_review.FeeReviewError as exc:
            raise _error(exc)
        return result

    async def recalculate_fees(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import fee_review

        try:
            review = await fee_review.run(self.session, self.firm_id, self.role, by=await self._shelf_user(),
                                          financial_year=inputs.get("financial_year") or None)
        except fee_review.FeeReviewError as exc:
            raise _error(exc)
        return await self._review_view(f"Recalculated {review.year_label}. No invoice, fee term or cash was changed.",
                                       financial_year=review.year_label)

    async def decide_fee_variance(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import fee_review
        from app.models.fee_review import FeeReview, FeeReviewLine

        try:
            row = await fee_review.disposition(self.session, self.firm_id, self.role, by=await self._shelf_user(),
                                               **{k: inputs.get(k) for k in DECISION_INPUTS})
        except fee_review.FeeReviewError as exc:
            raise _error(exc)
        line = await self.session.get(FeeReviewLine, row.line_id)
        review = await self.session.get(FeeReview, line.review_id)
        message = ("To be reimbursed: record the money from its evidence when it has gone." if row.decision == "reimburse"
                   else "Recorded. No invoice or cash was changed.")
        return await self._review_view(message, financial_year=review.year_label)

    async def record_fee_reimbursement(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import fee_review, markets

        try:
            p = await fee_review.record_reimbursement(self.session, self.firm_id, self.role, by=await self._shelf_user(),
                                                      **{k: inputs.get(k) for k in REIMBURSEMENT_INPUTS})
        except fee_review.FeeReviewError as exc:
            raise _error(exc)
        message = "Recorded as reimbursed. No invoice was changed."
        if p["left"] > 0:
            message = f"Recorded; {markets.money(float(p['left']), p['line'].currency, dp=2)} is still outstanding on the line."
        if p["interest_terms"].get("said"):
            message += " " + p["interest_terms"]["said"]
        return await self._review_view(message, financial_year=p["review"].year_label)

    async def record_fee_convention(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import fee_file

        try:
            row = await fee_file.record_convention(self.session, self.firm_id, self.role, by=await self._shelf_user(),
                                                   **{k: inputs.get(k) for k in CONVENTION_INPUTS})
        except fee_file.FeeFileError as exc:
            raise _error(exc)
        message = ("Recorded. New bills and the next recalculation read it; nothing already issued changes."
                   if row.kind == "aua_basis" else "Recorded. Reimbursements recorded from now are worked on it.")
        return await self._review_view(message)

    async def link_second_opinion_fee(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import fee_review

        try:
            row = await fee_review.record_arrangement(self.session, self.firm_id, self.role, by=await self._shelf_user(),
                                                      **{k: inputs.get(k) for k in ARRANGEMENT_INPUTS})
        except fee_review.FeeReviewError as exc:
            raise _error(exc)
        return await self._review_view("Recorded and linked to the fee. The next recalculation reads it.", household_id=row.household_id)

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _fee_review_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import fee_file, fee_review, fee_terms, firm_time, markets

        spoken = lambda d: firm_time.spoken(d) if d else None  # noqa: E731
        try:
            if tool_key == "recalculate_fees":
                r = await fee_review.prepare_run(self.session, self.firm_id, self.role, financial_year=inputs.get("financial_year") or None)
                s = r["summary"]
                money = lambda v: markets.money(v, s["currency"], dp=2)  # noqa: E731
                basis = s["aua_basis"]["basis_label"] if s["aua_basis"] else "Not recorded: bills read as billed, cash shown apart"
                return [("Financial year", f"{r['year']}, {spoken(r['start'])} to {spoken(r['end'])}"
                         + ("" if s["year_finished"] else " (not finished)")),
                        ("Families", str(s["families"])), ("Bills worked again", f"{s['recalculated']} of {s['bills']}"),
                        ("Not assessed", str(s["not_assessed"])), ("Overcharged", money(s["overcharge"])),
                        ("Undercharged", money(s["undercharge"])), ("Over the cap", f"{s['cap_exceptions']} family(ies), {money(s['cap_excess'])}"),
                        ("Assets under advice", basis), ("Lines to disposition", str(len(r["lines"]))),
                        ("Writes", "The recalculation and its lines. No invoice, fee term or cash")]
            if tool_key == "decide_fee_variance":
                p = await fee_review.prepare_disposition(self.session, self.firm_id, self.role, by=await self._shelf_user(),
                                                         **{k: inputs.get(k) for k in DECISION_INPUTS})
                line = p["line"]
                money = lambda v: markets.money(float(v), line.currency, dp=2) if v is not None else None  # noqa: E731
                return [("Client", line.family), ("Year", p["review"].year_label), ("Bill", line.invoice_number), ("Finding", p["label"]),
                        ("Charged", money(line.charged)), ("Recalculated", money(line.expected)), ("Variance", money(line.variance)),
                        ("Basis points", f"{float(line.bps):,.2f}" if line.bps is not None else None),
                        ("What was found", line.detail),
                        ("Earlier decision", fee_review.DECISIONS[p["before"].decision] if p["before"] else None),
                        ("Decision", fee_review.DECISIONS[p["decision"]]), ("Reason", p["reason"]), ("Document", p["document"]),
                        ("Effect", "No invoice or cash changes" + (": the money is recorded when it has gone" if p["decision"] == "reimburse" else ""))]
            if tool_key == "record_fee_reimbursement":
                p = await fee_review.prepare_reimbursement(self.session, self.firm_id, self.role,
                                                           **{k: inputs.get(k) for k in REIMBURSEMENT_INPUTS})
                line, terms = p["line"], p["interest_terms"]
                money = lambda v: markets.money(float(v), line.currency, dp=2)  # noqa: E731
                interest = (f"{money(p['interest_due'])}: {terms['rate_percent']:g}% a year, {terms['days']} days from "
                            f"{terms['since']}, actual/{terms['day_count']}" if p["interest_due"] is not None else terms["said"])
                return [("Client", line.family), ("Bill", line.invoice_number), ("Outstanding", money(p["outstanding"])),
                        ("Reimbursed", money(p["amount"])), ("Left after", money(p["left"])), ("Interest on the firm's convention", interest),
                        ("Interest paid", money(p["interest_paid"])), ("Reimbursed on", spoken(p["repaid_on"])),
                        ("How", fee_terms.METHODS[p["method"]]), ("Evidence", p["evidence"]),
                        ("Book", f"{p['account'].name}'s cash rises by {money(p['amount'] + p['interest_paid'])}" if p["account"]
                         else "No cash entry: paid outside the account"), ("Invoices", "Unchanged")]
            if tool_key == "record_fee_convention":
                p = await fee_file.prepare_convention(self.session, self.firm_id, self.role,
                                                      **{k: inputs.get(k) for k in CONVENTION_INPUTS})
                rows = [("Convention", fee_file.CONVENTION_KINDS[p["kind"]])]
                if p["kind"] == "aua_basis":
                    rows += [("Before", fee_file.BASES[p["before"].basis] if p["before"] else "Not recorded"),
                             ("Basis", fee_file.BASES[p["basis"]]),
                             ("Effect", "New AUA-mode bills inside the cap are worked on it. Issued bills are not changed")]
                else:
                    rows += [("Rate", f"{p['annual_rate'] * 100:g}% a year, simple"), ("Day count", f"actual/{p['day_count']}"),
                             ("Runs from", fee_file.RUNS_FROM[p["runs_from"]]), ("Effect", "Applies to reimbursements recorded from now")]
                return rows + [("Document", p["document"]), ("Reason", p["reason"]), ("Counsel", "Not checked here")]
            if tool_key == "link_second_opinion_fee":
                p = await fee_review.prepare_arrangement(self.session, self.firm_id, self.role,
                                                         **{k: inputs.get(k) for k in ARRANGEMENT_INPUTS})
                fee = p["fee"]
                money = lambda v: markets.money(float(v), "INR", dp=2)  # noqa: E731
                return [("Client", p["household"].name), ("Second-opinion fee", f"{money(fee.fee)}, charged {spoken(fee.effective_on)}"),
                        ("Fee is on", money(fee.assets)), ("Distributor", p["distributor"]), ("ARN as stated", p["arn"]),
                        ("Arrangement began", spoken(p["since"])), ("Assets under it", money(p["assets"])), ("Document", p["document"])]
        except (fee_review.FeeReviewError, fee_file.FeeFileError) as exc:
            raise _error(exc)
        return []
