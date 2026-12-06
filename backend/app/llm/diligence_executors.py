"""The conversation's tools for PMS and AIF manager diligence, the AIF illiquidity budget and fund tax statements
(B-447). Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers the tools and asks this for their Confirm
cards. Every card is the module's ``prepare``: every check the write makes, nothing written. ``ExecutorError`` is
imported where it is raised, because executors.py imports this.
"""
from __future__ import annotations

from datetime import date
from typing import Any

DILIGENCE_WRITES = ("record_manager_diligence", "record_manager_returns", "verify_manager_returns", "record_liquidity_budget",
                    "record_fund_tax_statement")
DILIGENCE_TOOLS = ("read_manager_diligence", "read_liquidity_budget", *DILIGENCE_WRITES)
IDENTITY = ("kind", "manager", "product")
RETURN_TERMS = (*IDENTITY, "document", "document_date", "basis", "fee_basis", "period_end", "returns", "benchmark", "dispersion",
                "dispersion_asked_on")
CHECK_TERMS = ("returns_id", "state", "checked_against", "checked_on", "document", "note")
BUDGET_TERMS = ("household_id", "amount", "share_pct", "document", "accepted_on", "note")
STATEMENT_TERMS = ("commitment_id", "tax_year", "statement", "issued_on", "document", "tax_paid_by_fund", "tax_deducted", "income", "note")
MOST = 12


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


def _diligence_terms(inputs: dict) -> dict:
    from app.aurea_core import manager_diligence as md

    return _terms(inputs, (*IDENTITY, "document", "as_of", "category", "symbol", *md.TERMS))


def _day(value) -> str:
    from app.aurea_core import firm_time

    return firm_time.spoken(date.fromisoformat(value) if isinstance(value, str) else value)


def _money(x) -> str:
    from app.aurea_core import markets

    return markets.money(float(x), "INR")


def _pct(x) -> str:
    return f"{float(x):.4f}".rstrip("0").rstrip(".") + "%"


def _figures(periods: list[dict], benchmark: str | None) -> str:
    from app.aurea_core import manager_diligence as md

    return "; ".join(f"{md.PERIODS[p['period']].lower()} {_pct(p['return_pct'])}"
                     + (f" ({benchmark} {_pct(p['benchmark_pct'])})" if p.get("benchmark_pct") is not None else "") for p in periods)


def _spread(rows: list[dict]) -> str:
    from app.aurea_core import manager_diligence as md

    return "; ".join(f"{md.PERIODS[d['period']].lower()} highest {_pct(d['highest_pct'])}, lowest {_pct(d['lowest_pct'])}"
                     + (f", median {_pct(d['median_pct'])}" if d.get("median_pct") is not None else "")
                     + (f", {d['accounts']} accounts" if d.get("accounts") else "") for d in rows)


def product_summary(v: dict) -> str:
    """One manager's product in a few sentences for the model. An unverified figure always says it is not for a client."""
    said = [f"{v['manager']}, {v['product']} ({v['kind_label']}{', ' + v['category_label'] if v['category_label'] else ''})"
            + (", demonstration record" if v["demonstration"] else "") + "."]
    if not v["terms_on_file"]:
        said.append("No terms on file: not assessed.")
    else:
        said.append("Checks: " + "; ".join(f"{c['label']}: {c['state_label'].lower()} ({c['detail']})" for c in v["checks"]) + ".")
        if v["kind"] in ("aif", "sif"):
            said.append("Memorandum terms: " + " ".join(
                f"{g['label']}: " + (", ".join(f"{t['label'].lower()} {t['said']}" for t in g["terms"]) if g["terms"] else "not on file")
                + "." for g in v["groups"] if g["group"] != "fees"))
    r = v["returns"]
    if r is None:
        said.append("Returns: not on file, not assessed.")
    else:
        figures = "; ".join(f"{p['label'].lower()} {_pct(p['return_pct'])}"
                            + (f" against {r['benchmark']} {_pct(p['benchmark_pct'])}" if p.get("benchmark_pct") is not None else "")
                            for p in r["periods"])
        said.append(f"Returns to {_day(r['period_end'])} ({r['basis_label']}, {r['fee_basis_label'].lower()}), {r['state_label'].upper()}: "
                    f"{figures}. Document: {r['document']}. Record id {r['id']}.")
        if r["verification"]:
            check = r["verification"]
            said.append(f"Verified by {check['by']} on {_day(check['checked_on'])} against {check['checked_against']}.")
        else:
            said.append("Do not state these figures to a client, and say they are not verified when you state them to staff.")
    d = v["dispersion"]
    if d["state"] == "provided":
        said.append(f"Dispersion across client accounts, as the manager states it: " + "; ".join(
            f"{row['label'].lower()} {_pct(row['lowest_pct'])} to {_pct(row['highest_pct'])}, spread {_pct(row['spread_pct'])}"
            for row in d["rows"]) + ".")
    else:
        said.append("Dispersion across client accounts: not provided" + (f" (asked on {_day(d['asked_on'])})" if d["asked_on"] else "") + ".")
    return " ".join(said)


def diligence_message(result: dict) -> str:
    if not result["applies"]:
        return result["message"]
    if not result["products"]:
        named = f" matching '{result['query']}'" if result.get("query") else ""
        return f"No manager's document is on file{named}: not assessed. That does not mean none was reviewed."
    if len(result["products"]) <= 3:
        return " ".join(product_summary(v) for v in result["products"]) + f" {result['note']}"
    c = result["counts"]
    listed = "; ".join(f"{v['manager']} {v['product']}: " + (", ".join(v["flags"]) + " flagged" if v["flags"] else "no fee flag")
                       + ", returns " + (v["returns"]["state_label"].lower() if v["returns"] else "not on file")
                       for v in result["products"][:MOST])
    return (f"{c['products']} product(s) on file: {c['flagged']} with a term flagged, {c['unverified']} with unverified returns, "
            f"{c['without_returns']} with no returns, {c['dispersion_not_provided']} with dispersion not provided. {listed}. "
            f"{result['note']}")


def budget_message(result: dict) -> str:
    if not result["applies"]:
        return result["message"]
    if result["household_id"] is None:
        c = result["counts"]
        listed = "; ".join(f"{h['household']}: {_money(h['totals']['commitment'])} committed, {h['budget']['state_label'].lower()}"
                           for h in result["households"][:MOST])
        return (f"{c['households']} household(s) with an AIF commitment or a budget: {c['over']} over, {c['within']} within, "
                f"{c['no_budget']} with no budget on file. {listed}".strip())
    b, t = result["budget"], result["totals"]
    said = [f"{result['household']}: {t['count']} AIF commitment(s) of {_money(t['commitment'])}, {_money(t['called'])} called, "
            f"{_money(t['uncalled'])} uncalled" + (f", {_money(t['unpaid'])} called and unpaid" if t["unpaid"] else "") + "."]
    if not b["on_file"]:
        said.append(b["reason"] + ".")
    else:
        said.append(f"Budget version {b['version']}: {b['stated']}, accepted {_day(b['accepted_on'])} ({b['document']}).")
        if b["state"] == "not_assessed":
            said.append(b["reason"] + ".")
        else:
            said.append(f"{b['state_label']}: " + (f"over by {_money(b['over_by'])} of a limit of {_money(b['limit'])}; nothing is blocked"
                                                   if b["state"] == "over" else
                                                   f"{_money(b['headroom'])} left of {_money(b['limit'])}") + "."
                        + (" The share is read on assets that include a demonstration price." if b["synthetic"] else ""))
    for c in result["commitments"]:
        m = c["memorandum"]
        terms = "; ".join(f"{t_['label'].lower()} {t_['said']}" for g in m["groups"] for t_ in g["terms"])
        missing = [g["label"].lower() for g in m["groups"] if not g["terms"]]
        line = (f"{c['investor']}, {c['fund']} ({c['category_label']}, commitment id {c['commitment_id']}): "
                f"{_money(c['commitment'])}, {_money(c['uncalled'])} uncalled. Memorandum: {terms or 'not on file'}"
                + (f"; not on file: {', '.join(missing)}" if terms and missing else "") + ".")
        for s in c["tax_statements"]:
            figures = [f"tax paid by the fund {_money(s['tax_paid_by_fund'])}" if s["tax_paid_by_fund"] is not None else None,
                       f"tax deducted {_money(s['tax_deducted'])}" if s["tax_deducted"] is not None else None,
                       *[f"{i['label'].lower()} {_money(i['amount'])}" for i in s["income"]]]
            line += (f" Tax statement for {s['tax_year']} ({s['statement']}, {_day(s['issued_on'])}), as stated: "
                     f"{', '.join(f for f in figures if f)}.")
        if not c["tax_statements"]:
            line += " No fund tax statement on file."
        said.append(line)
    if result["law"] and any(c["tax_statements"] for c in result["commitments"]):
        said.append("Rules assumed, unreviewed until counsel records an opinion: "
                    + "; ".join(f["label"] for f in result["law"]) + ".")
    return " ".join(said)


class DiligenceExecutors:
    """Needs the host's session, firm_id, user_id, role, _firm() and _shelf_user()."""

    def _diligence_map(self) -> dict:
        return {k: getattr(self, k) for k in DILIGENCE_TOOLS}

    async def _annotated(self, firm, result: dict) -> dict:
        from app.aurea_core import counsel_review

        return await counsel_review.annotate(self.session, firm, result)

    async def read_manager_diligence(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import manager_diligence as md

        firm = await self._firm()
        try:
            result = await md.view(self.session, firm, role=self.role, product=inputs.get("product"), kind=inputs.get("kind"))
        except md.DiligenceError as exc:
            raise _error(exc)
        result["message"] = diligence_message(result)
        return await self._annotated(firm, result)

    async def _product_after(self, firm, ready: dict, said: str) -> dict:
        from app.aurea_core import manager_diligence as md

        result = await md.view(self.session, firm, role=self.role, only=(ready["kind"], ready["manager"], ready["product"]))
        result["message"] = f"{said} {diligence_message(result)}"
        return await self._annotated(firm, result)

    async def record_manager_diligence(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import manager_diligence as md

        firm = await self._firm()
        try:
            ready = await md.record_terms(self.session, firm, self.role, by=await self._shelf_user(), **_diligence_terms(inputs))
        except md.DiligenceError as exc:
            raise _error(exc)
        return await self._product_after(firm, ready, "Recorded the terms. No shelf decision, holding or order is changed.")

    async def record_manager_returns(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import manager_diligence as md

        firm = await self._firm()
        try:
            ready = await md.record_returns(self.session, firm, self.role, by=await self._shelf_user(), user_id=self.user_id,
                                            **_terms(inputs, RETURN_TERMS))
        except md.DiligenceError as exc:
            raise _error(exc)
        said = {"unverified": f"Recorded, unverified until a second person checks them (record id {ready['id']}).",
                "not_regulator_format": "Recorded. These figures are not SEBI-format TWRR and are not stated to a client."}.get(
            ready["state"], "Recorded.")
        return await self._product_after(firm, ready, said)

    async def verify_manager_returns(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import manager_diligence as md

        firm = await self._firm()
        try:
            ready = await md.record_verification(self.session, firm, self.role, by=await self._shelf_user(), user_id=self.user_id,
                                                 **_terms(inputs, CHECK_TERMS))
        except md.DiligenceError as exc:
            raise _error(exc)
        row = ready["returns"]
        said = ("Recorded: the figures are verified against the source named." if ready["state"] == "verified"
                else "Recorded: the verification is withdrawn.")
        return await self._product_after(firm, {"kind": row.kind, "manager": row.manager, "product": row.product}, said)

    async def read_liquidity_budget(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import illiquidity

        firm = await self._firm()
        try:
            if inputs.get("household_id"):
                result = await illiquidity.for_household(self.session, inputs["household_id"], firm_id=self.firm_id, role=self.role)
            else:
                result = await illiquidity.for_firm(self.session, self.firm_id, role=self.role)
        except illiquidity.IlliquidityError as exc:
            raise _error(exc)
        result["message"] = budget_message(result)
        return await self._annotated(firm, result)

    async def _budget_after(self, firm, household_id, said: str) -> dict:
        from app.aurea_core import illiquidity

        result = await illiquidity.for_household(self.session, household_id, firm_id=self.firm_id, role=self.role)
        result["message"] = f"{said} {budget_message(result)}"
        return await self._annotated(firm, result)

    async def record_liquidity_budget(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import illiquidity

        firm = await self._firm()
        try:
            row = await illiquidity.record_budget(self.session, firm, self.role, by=await self._shelf_user(),
                                                  **_terms(inputs, BUDGET_TERMS))
        except illiquidity.IlliquidityError as exc:
            raise _error(exc)
        return await self._budget_after(firm, row.household_id, "Recorded the budget. It moves no money and blocks nothing.")

    async def record_fund_tax_statement(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import illiquidity

        firm = await self._firm()
        try:
            row = await illiquidity.record_statement(self.session, firm, self.role, by=await self._shelf_user(),
                                                     **_terms(inputs, STATEMENT_TERMS))
        except illiquidity.IlliquidityError as exc:
            raise _error(exc)
        return await self._budget_after(firm, row.household_id,
                                        "Recorded the statement as it states it. No tax figure anywhere else changes.")

    async def _diligence_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import illiquidity, manager_diligence as md

        firm = await self._firm()
        try:
            if tool_key == "record_manager_diligence":
                p = await md.prepare_terms(self.session, firm, self.role, **_diligence_terms(inputs))
                rows: list[tuple[str, Any]] = [
                    ("Manager", p["manager"]), ("Product", p["product"]), ("Kind", md.KINDS[p["kind"]]),
                    ("Category", md.CATEGORIES.get(p["category"] or "")),
                    ("On the shelf as", p["instrument"].symbol if p["instrument"] else None),
                    ("Document", p["document"]), ("Dated", _day(p["as_of"]))]
                rows += [(md.term_label(k, p["kind"]), md.term_said(k, v)) for k, v in p["terms"].items()]
                for r in p["replaced"]:
                    rows.append((f"{r['label']} on file", f"{r['standing']}, dated {_day(r['from'])}: "
                                 + ("later than this document, so it stays" if r["stays"] else "replaced, and kept on record")))
                rows += [(f"Reads: {c['label']}", f"{c['state_label']}: {c['detail']}") for c in p["checks"]]
                rows.append(("Changes", "The diligence file; no shelf decision, holding or order"))
                return rows
            if tool_key == "record_manager_returns":
                p = await md.prepare_returns(self.session, firm, self.role, **_terms(inputs, RETURN_TERMS))
                return [
                    ("Manager", p["manager"]), ("Product", p["product"]), ("Kind", md.KINDS[p["kind"]]),
                    ("Document", p["document"]), ("Dated", _day(p["document_date"])),
                    ("Basis", md.BASES.get(p["basis"] or "")), ("Fees", md.FEE_BASES.get(p["fee_basis"] or "", "Not stated")
                                                                if p["periods"] else None),
                    ("Figures to", _day(p["period_end"]) if p["period_end"] else None), ("Benchmark", p["benchmark"]),
                    ("Returns as stated", _figures(p["periods"], p["benchmark"]) if p["periods"] else None),
                    ("Dispersion across accounts", _spread(p["dispersion"]) if p["dispersion"] else
                     (f"Asked for on {_day(p['asked_on'])}, not provided" if p["asked_on"] else "Not provided")),
                    ("Reads as", None if p["state"] is None else
                     ("Unverified: not for a client until a second person verifies them" if p["state"] == "unverified"
                      else "Not SEBI-format TWRR: not verifiable, not for a client")),
                    ("Note", "As the document states: nothing is worked out or fetched")]
            if tool_key == "verify_manager_returns":
                p = await md.prepare_verification(self.session, firm, self.role, by=await self._shelf_user(), user_id=self.user_id,
                                                  **_terms(inputs, CHECK_TERMS))
                row = p["returns"]
                return [("Manager", row.manager), ("Product", row.product),
                        ("Returns", f"To {_day(row.period_end)}: {_figures(row.periods, row.benchmark)}"),
                        ("From", f"{row.document}, recorded by {row.recorded_by}"),
                        ("Decision", md.VERIFICATION_STATES[p["state"]]), ("Checked against", p["checked_against"]),
                        ("On", _day(p["checked_on"])), ("Evidence", p["document"]), ("Note", p["note"]),
                        ("Reads as", "Verified: may be stated to a client" if p["state"] == "verified"
                         else "Unverified: not for a client")]
            if tool_key == "record_liquidity_budget":
                p = await illiquidity.prepare_budget(self.session, firm, self.role, **_terms(inputs, BUDGET_TERMS))
                limit, against = p["limit"], p["against"]
                reads = (limit["reason"] if against["state"] == "not_assessed" else
                         f"Over by {_money(against['over_by'])}: nothing is blocked" if against["state"] == "over" else
                         f"Within, {_money(against['headroom'])} left")
                return [("Household", p["household"].name), ("Version", p["version"]), ("Budget", p["stated"]),
                        ("In rupees today", f"{_money(limit['limit'])} of {_money(limit['financial_assets'])} financial assets"
                         if p["share"] is not None and limit["limit"] is not None else None),
                        ("Accepted", _day(p["accepted_on"])), ("Document", p["document"]), ("Note", p["note"]),
                        ("AIF committed", f"{_money(p['committed'])} in {p['commitments']} commitment(s)"), ("Reads", reads),
                        ("Replaces", f"Version {p['before'].version}, which stays on file" if p["before"] else None),
                        ("Changes", "The budget on file; no commitment, mandate or order")]
            p = await illiquidity.prepare_statement(self.session, firm, self.role, **_terms(inputs, STATEMENT_TERMS))
            c = p["commitment"]
            rows = [("Household", p["household"].name), ("Investor", c.investor_name), ("Fund", c.fund_name),
                    ("Category", illiquidity.CATEGORIES[c.category]), ("Tax year", p["tax_year"]), ("Statement", p["statement"]),
                    ("Dated", _day(p["issued_on"])),
                    ("Tax paid by the fund", _money(p["tax_paid_by_fund"]) if p["tax_paid_by_fund"] is not None else "Not stated"),
                    ("Tax deducted", _money(p["tax_deducted"]) if p["tax_deducted"] is not None else "Not stated")]
            rows += [(illiquidity.INCOME_HEADS[i["head"]], _money(i["amount"])) for i in p["income"]]
            rows += [("Document", p["document"]), ("Note", p["note"]),
                     ("Stands over", f"The statement of {_day(p['before'].issued_on)}, which stays on file" if p["before"] else None),
                     ("Rule, unreviewed", p["rule"].label),
                     ("Changes", "A record only: nothing is worked out from it and no tax figure changes")]
            return rows
        except (md.DiligenceError, illiquidity.IlliquidityError) as exc:
            raise _error(exc)
