"""The conversation's tools for insurance product facts (B-538, `aurea_core/insurance_facts.py`): reading what is on file, and
recording an insurer's claim-settlement ratio and a commercial annuity quote. A unit-linked policy's charge lines ride on
`record_policy_values`, and a health policy's restoration, no-claim bonus and port on `record_health_policy`.

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

INSURANCE_FACTS_TOOLS = ("read_insurance_facts", "record_claim_ratio", "record_commercial_annuity")
RATIO_TERMS = ("insurer", "line", "ratio_percent", "fiscal_year", "source_document")
ANNUITY_TERMS = ("person_id", "insurer", "variant", "rate", "return_of_purchase_price", "joint_life", "purchase_price", "joint_with",
                 "quote_date", "document")


def _terms(inputs: dict, keys) -> dict:
    """Every named term, the missing ones as None, so the module says what is missing in its own words."""
    return {k: (None if inputs.get(k) == "" else inputs.get(k)) for k in keys}


def _yes(value) -> str:
    return "Yes" if value else "No"


class InsuranceFactsExecutors:
    """Needs the host's session, firm_id, role, _firm() and _shelf_user()."""

    def _insurance_facts_map(self) -> dict:
        return {k: getattr(self, k) for k in INSURANCE_FACTS_TOOLS}

    async def read_insurance_facts(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import counsel_review, insurance_facts, markets
        from app.llm.executors import ExecutorError, _parse_uuid

        firm = await self._firm()
        say = markets.money_for(firm)
        if inputs.get("household_id"):
            result = await insurance_facts.for_household(self.session, _parse_uuid(inputs["household_id"], "household_id"), firm_id=self.firm_id)
            if result is None:
                raise ExecutorError("Household not found or access denied")
            result["message"] = household_message(result, say)
            return await counsel_review.annotate(self.session, firm, result)
        result = await insurance_facts.for_firm(self.session, self.firm_id)
        result["message"] = firm_message(result)
        return result

    async def record_claim_ratio(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import insurance_facts
        from app.llm.executors import ExecutorError

        try:
            result = await insurance_facts.record_claim_ratio(self.session, self.firm_id, recorded_by=await self._shelf_user(),
                                                              role=self.role, **_terms(inputs, RATIO_TERMS))
        except insurance_facts.InsuranceFactsError as exc:
            raise ExecutorError(str(exc))
        result["message"] = (f"Recorded {result['insurer']}'s {result['line']} claim-settlement ratio of {result['ratio_percent']:g}% for "
                             f"{result['fiscal_year']}, from {result['source_document']}."
                             + ("" if result["stands"] else " A later year is already on file and still stands.")
                             + " It is a published figure, not a promise that any claim is paid.")
        return result

    async def record_commercial_annuity(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import retirement_stack
        from app.llm.executors import ExecutorError

        try:
            row = await retirement_stack.record_commercial_annuity(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                                   **_terms(inputs, ANNUITY_TERMS))
        except retirement_stack.StackError as exc:
            raise ExecutorError(str(exc))
        a = row.attributes or {}
        return {"record_id": str(row.id), "household_id": str(row.household_id), "insurer": a["insurer"], "variant": a["variant"],
                "return_of_purchase_price": a["return_of_purchase_price"], "joint_life": a["joint_life"],
                "quoted_rate": float(row.annuity_rate), "quoted_on": row.stated_on.isoformat(),
                "message": (f"Recorded {a['insurer']}'s {a['variant']} annuity quote at {float(row.annuity_rate):g}% a year"
                            f"{', price returned' if a['return_of_purchase_price'] else ''}{', joint life' if a['joint_life'] else ''}. "
                            "It buys nothing and no projection reads it.")}

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _insurance_facts_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, insurance_facts, retirement_stack
        from app.llm.executors import ExecutorError

        try:
            if tool_key == "record_claim_ratio":
                p = await insurance_facts.prepare_claim_ratio(self.session, self.firm_id, role=self.role, **_terms(inputs, RATIO_TERMS))
                was = p["previous"]
                return [("Insurer", p["insurer"]), ("Line", p["line"].capitalize()), ("Claim-settlement ratio", f"{p['ratio_percent']:g}%"),
                        ("Fiscal year", p["fiscal_year"]),
                        ("Replaces", f"{was['ratio_percent']:g}% for {was['fiscal_year']}" if was and p["stands"] else
                         ("Nothing on file" if not was else f"Nothing: {was['fiscal_year']} is later and still stands")),
                        ("Source", p["document"]),
                        ("Note", "A published figure shown beside this insurer's policies. It says nothing of any one claim")]
            firm = await self._firm()
            p = await retirement_stack.prepare_commercial_annuity(self.session, firm, self.role, **_terms(inputs, ANNUITY_TERMS))
            a, old = p["attributes"], p["replaces"]
            return [("Client", p["household"].name), ("Person", p["person"].full_name), ("Insurer", a["insurer"]),
                    ("Variant", a["variant"].capitalize()), ("Price returned", _yes(a["return_of_purchase_price"])),
                    ("Joint life", _yes(a["joint_life"]) + (f", with {a['joint_with']}" if a["joint_with"] else "")),
                    ("Quoted rate", f"{p['annuity_rate']:g}% a year of the price"),
                    ("Purchase price", self._say(firm)(a["purchase_price"]) if a["purchase_price"] is not None else "Not on the quote"),
                    ("Quoted on", firm_time.spoken(p["stated_on"])),
                    ("Replaces", f"{float(old.annuity_rate):g}%, quoted {firm_time.spoken(old.stated_on)}" if old else "Nothing on file"),
                    ("Document", p["document"]),
                    ("Effect", "Recorded as a quote only: it buys nothing and no projection reads it")]
        except (insurance_facts.InsuranceFactsError, retirement_stack.StackError) as exc:
            raise ExecutorError(str(exc))

    @staticmethod
    def _say(firm):
        from app.aurea_core import markets

        return markets.money_for(firm)


def household_message(v: dict, say) -> str:
    """One household's insurance facts in a few sentences, for the answer: figures from the result only."""
    if not v.get("applies"):
        return v.get("why") or "Insurance product facts are recorded for an Indian household."
    parts = []
    for p in [x for x in v["unit_linked"] if x["status"] == "in_force"]:
        text = f"{p['person']}'s unit-linked policy with {p['provider']}"
        c = p["charges"]
        if c["status"] == "not_recorded":
            text += ": charge lines not recorded"
        else:
            text += ": " + ", ".join(f"{l['label'].lower()} {l['value']:g}% of {'premium' if l['basis'] == 'percent_of_premium' else 'fund'}"
                                      if l["basis"] != "amount_a_year" else f"{l['label'].lower()} {say(l['value'])} a year" for l in c["lines"])
            if c["missing"]:
                text += f" ({', '.join(m.replace('_', ' ') for m in c['missing'])} not recorded)"
        for a in c["above_cap"]:
            text += f"; the fund management charge of {a['stated']:g}% is above the assumed cap of {a['cap']:g}%"
        t = p["ulip_tax"]
        if t["status"] == "above":
            text += (f"; premiums on policies issued from {t['from']} total {say(t['aggregate'])} a year, above the {say(t['threshold'])} "
                     "line (assumed, not reviewed), so the maturity exemption may not apply, and no tax is worked out")
        elif t["status"] == "within":
            text += f"; premiums on policies issued from {t['from']} total {say(t['aggregate'])} a year, within the {say(t['threshold'])} line (assumed, not reviewed)"
        elif t["status"] == "issued_before":
            text += f"; issued before {t['from']}, outside the 2021 line"
        else:
            text += f"; the 2021 premium line is not assessed ({', '.join(m.replace('_', ' ') for m in t['missing'])} not on file)"
        ratio = p["insurer_ratio"]
        if ratio.get("ratio_percent") is not None:
            text += f"; the insurer's life claim-settlement ratio is {ratio['ratio_percent']:g}% for {ratio['fiscal_year']}"
        parts.append(text)
    for a in v["annuities"]:
        parts.append(f"{a['person']}'s {a['insurer']} {a['variant']} annuity quote at {a['quoted_rate']:g}% a year"
                     f"{', price returned' if a['return_of_purchase_price'] else ', price not returned'}"
                     f"{', joint life' if a['joint_life'] else ', single life'}, quoted {a['quoted_on']}")
    for h in v["health"]:
        facts = []
        if h["restoration"]:
            facts.append(f"restoration: {h['restoration']}")
        if h["no_claim_bonus_percent"] is not None:
            facts.append(f"no-claim bonus {h['no_claim_bonus_percent']:g}% a claim-free year"
                         + (f" up to {h['no_claim_bonus_max_percent']:g}%" if h["no_claim_bonus_max_percent"] is not None else ""))
        if h["ported_from"]:
            facts.append(f"ported from {h['ported_from']}" + (f", {h['ported_credit_months']} months credited" if h["ported_credit_months"] is not None else ""))
        ratio = h["insurer_ratio"]
        if ratio.get("ratio_percent") is not None:
            facts.append(f"insurer's health claim-settlement ratio {ratio['ratio_percent']:g}% for {ratio['fiscal_year']}")
        parts.append(f"{h['provider']} {h['kind_label'].lower()}: " + ("; ".join(facts) if facts else "restoration, no-claim bonus and portability not recorded"))
    if not parts:
        return (f"{v['household']}: no unit-linked policy, annuity quote or health cover terms are on file, which does not mean there are none.")
    return f"{v['household']}. " + ". ".join(parts) + ". Nothing is recommended, and tax is not worked out."


def firm_message(v: dict) -> str:
    if not v.get("applies"):
        return "Insurance product facts are recorded for an Indian firm."
    s = v["summary"]
    out = (f"{s['households']} household(s) have insurance facts on file: {s['unit_linked']} unit-linked policy(ies), {s['annuity_quotes']} annuity "
           f"quote(s), {s['health_with_facts']} health policy(ies) with restoration, bonus or port terms. ")
    if s["unit_linked"]:
        out += (f"{s['charges_not_recorded']} unit-linked policy(ies) have no charge lines recorded, {s['above_cap']} have a fund management charge "
                f"above the assumed cap, {s['above_tax_line']} sit above the 2021 premium line and {s['tax_line_not_assessed']} are not assessed for it. ")
    out += (f"{s['ratios']} insurer claim-settlement ratio(s) recorded." if s["ratios"] else
            "No insurer claim-settlement ratio is recorded, which does not mean none is published.")
    return out
