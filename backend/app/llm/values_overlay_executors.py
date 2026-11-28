"""The conversation's tools for values overlays (B-442): read an overlay, record a screen or a sector split from its
document, and record the screens and substitutes a client's IPS names. Mixed into ``ToolExecutors``
(app/llm/executors.py), which registers the tools and asks this for their Confirm cards. Every card is the module's
``prepare``: every check the write makes, nothing written. ``ExecutorError`` is imported where it is raised, because
executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

from app.models.enums import UserRole

OVERLAY_TOOLS = ("read_overlay", "record_instrument_screen", "record_overlay_terms")
SCREEN_TERMS = ("symbol", "symbols", "document", "as_of", "screen", "result", "provider", "sectors")


def _error(message):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(message))


def _uuid(value, name: str):
    from app.llm.executors import _parse_uuid

    return _parse_uuid(value, name)


def _mandate_said(view: dict) -> str:
    from app.aurea_core import tracking

    if not view["required_screens"] and not view["substitutions"] and not view["restricted"] and not view["exclusions"]:
        said = [f"{view['mandate']}: no screen, restriction, exclusion or substitute is on file here"]
    else:
        said = [f"{view['mandate']}"
                + (f", IPS version {view['ips_version']}" if view["ips_version"] else ", no IPS recorded here")
                + (": buys only what is recorded compliant with "
                   + ", ".join(r["label"] + (f" by {r['provider']}" if r.get("provider") else "") for r in view["required_screens"])
                   if view["required_screens"] else ": requires no screen")]
    c = view["counts"]
    if view["required_screens"]:
        said.append(f"of what it holds, {c['compliant']} recorded compliant, {c['restricted']} restricted, {c['not_screened']} not "
                    f"screened and {c['disputed']} with providers disagreeing")
    s = view["sectors"]
    if s["status"] == "assessed":
        largest = [r for r in s["rows"] if r["tilt"]][:3]
        said.append("sector tilt of the restricted mix against the unrestricted model, in points of equity: "
                    + (", ".join(f"{r['sector']} {r['tilt'] * 100:+.1f}" for r in largest) or "none")
                    + f"; unclassified {s['unclassified']['model']:.0%} of the model and {s['unclassified']['restricted']:.0%} of the "
                      f"restricted mix, not filled {s['not_filled']['restricted']:.0%}")
    else:
        said.append(f"sector tilt not assessed. {s['reason']}")
    if view.get("restriction_cost"):
        said = [p.rstrip(".") for p in said] + [tracking.said(view["restriction_cost"])]
    return "; ".join(said).rstrip(".") + "."


class ValuesOverlayExecutors:
    """Needs the host's session, firm_id, user_id, role, _firm(), _shelf_user() and _exit_day()."""

    def _overlay_map(self) -> dict:
        return {k: getattr(self, k) for k in OVERLAY_TOOLS}

    async def read_overlay(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import values_overlay as vo
        from app.models.graph import Mandate

        if self.role == UserRole.CLIENT:
            raise _error("A client reads the terms they accepted, with read_my_ips.")
        firm = await self._firm()
        reads_clients = self.role in vo.CLIENT_READERS
        if (inputs.get("mandate_id") or inputs.get("household_id")) and not reads_clients:
            raise _error("The research team reads screens by product, not a client's overlay.")
        if inputs.get("mandate_id"):
            mandate = await self.session.get(Mandate, _uuid(inputs["mandate_id"], "mandate_id"))
            if mandate is None or mandate.firm_id != self.firm_id:
                raise _error("Mandate not found or access denied")
            result = await vo.mandate_view(self.session, firm, mandate)
            result["message"] = _mandate_said(result)
            return result
        if inputs.get("household_id"):
            result = await vo.household_view(self.session, firm, _uuid(inputs["household_id"], "household_id"))
            if result is None:
                raise _error("Household not found or access denied")
            result["message"] = (" ".join(_mandate_said(m) for m in result["mandates"])
                                 or f"{result['household']} has no active mandate.")
            return result
        if inputs.get("symbol"):
            try:
                inst = await vo.find(self.session, firm_id=self.firm_id, ref=inputs.get("symbol"))
            except vo.OverlayError as exc:
                raise _error(exc)
            result = await vo.product_view(self.session, firm, inst)
            said = [f"{s['label']}: {s['status_label'].lower()} (" + ", ".join(
                f"{p['provider']} {p['result_label'].lower()}, {p['as_of']}" for p in s["providers"]) + ")" for s in result["screens"]]
            result["message"] = (f"{inst.symbol}: " + ("; ".join(said) if said else "no screen result is on file, so it is not screened")
                                 + (". A sector split is on file." if result["sector_split"] else ". No sector split is on file."))
            return result
        result = await vo.firm_view(self.session, firm, mandates=reads_clients)
        result["message"] = (f"{len(result['instruments'])} instrument(s) with a screen result or sector split on file, "
                             f"{result['disagreements']} screen(s) where providers disagree"
                             + (f", {len(result['mandates'])} mandate(s) whose IPS requires a screen." if reads_clients else ".")
                             + " What has none is not screened.")
        return result

    async def record_instrument_screen(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import values_overlay as vo

        firm = await self._firm()
        try:
            ready = await vo.record_screen(self.session, firm, self.role, by=await self._shelf_user(),
                                           **{k: inputs.get(k) for k in SCREEN_TERMS if inputs.get(k) not in (None, "")})
        except vo.OverlayError as exc:
            raise _error(exc)
        instruments = ready["instruments"]
        if len(instruments) == 1:
            result = await vo.product_view(self.session, firm, instruments[0])
        else:
            result = await vo.firm_view(self.session, firm, mandates=False)
        said = [f"Recorded from the document for {', '.join(i.symbol for i in instruments)}."]
        late = [c["instrument"].symbol for c in ready["changes"] if c.get("outranked")]
        if late:
            said.append(f"A later document from {ready['provider']} stands for {', '.join(late)}.")
        disputed = [c["instrument"].symbol for c in ready["changes"] if c.get("becomes") == "disputed"]
        if disputed:
            said.append(f"Providers disagree on {', '.join(disputed)}: a mandate requiring this screen from any provider does not buy it.")
        result["message"] = " ".join(said)
        return result

    async def record_overlay_terms(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import values_overlay as vo
        from app.models.graph import Mandate

        if self.role != UserRole.ADVISER:
            raise _error("Only an adviser records the terms of an IPS.")
        mandate_id = _uuid(inputs.get("mandate_id"), "mandate_id")
        try:
            version = await vo.record_overlay(
                self.session, mandate_id, firm_id=self.firm_id, accepted_on=self._exit_day(inputs.get("accepted_on"), "accepted_on"),
                document=inputs.get("document"), by=await self._shelf_user(), role=str(self.role), reason_=inputs.get("reason"),
                required_screens=inputs.get("required_screens"), substitutions=inputs.get("substitutions"))
        except vo.OverlayError as exc:
            raise _error(exc)
        result = await vo.mandate_view(self.session, await self._firm(), await self.session.get(Mandate, mandate_id))
        result["message"] = (f"Recorded version {version} of the IPS, with every other term carried over. It places no order. "
                             + _mandate_said(result))
        return result

    async def _overlay_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, values_overlay as vo

        firm = await self._firm()
        try:
            if tool_key == "record_instrument_screen":
                r = await vo.prepare_screen(self.session, firm, self.role,
                                            **{k: inputs.get(k) for k in SCREEN_TERMS if inputs.get(k) not in (None, "")})
                many = len(r["instruments"]) > 1
                rows: list[tuple[str, Any]] = [
                    ("Instruments" if many else "Instrument",
                     ", ".join(i.symbol for i in r["instruments"]) if many else f"{r['instruments'][0].symbol} · {r['instruments'][0].name}"),
                    ("Document", r["document"]), ("Dated", firm_time.spoken(r["as_of"]))]
                if r["screen"]:
                    rows += [("Screen", vo.SCREENS[r["screen"]]), ("Result", vo.RESULTS[r["result"]]), ("Provider", r["provider"])]
                    for c in r["changes"]:
                        symbol = c["instrument"].symbol
                        was, now = vo.STANDINGS[c["was"]], vo.STANDINGS[c["becomes"]]
                        held, state = c["requiring"]
                        parts = [f"{was} becomes {now}" if was != now else now]
                        if c["outranked"]:
                            parts.append(f"a later document of {firm_time.spoken(c['outranked'].as_of)} from this provider stands")
                        others = [f"{p.provider} {vo.RESULTS[p.result].lower()}" for p in c["providers"]
                                  if p.provider.lower() != r["provider"].lower()]
                        if others:
                            parts.append("also " + ", ".join(others))
                        if held:
                            parts.append(f"held in {held} mandate(s) that require it: "
                                         + ("restricted for them, so a rebalance proposes selling it" if state == "non_compliant"
                                            else "may be bought" if state == "compliant" else "kept, and not added to"))
                        if c["excluding"] and c["becomes"] == "non_compliant":
                            parts.append(f"held in {c['excluding']} mandate(s) that exclude it: a rebalance may sell it")
                        rows.append((f"{symbol} standing", ". ".join(parts)))
                    if r["screen"] in vo.EXCLUSION_SCREENS:
                        rows.append(("Flag", "Written on the instrument only where it stands non-compliant"))
                if r["sectors"]:
                    left = max(0.0, 1.0 - sum(r["sectors"].values()))
                    rows += [("Sectors", ", ".join(f"{k} {v:.1%}" for k, v in r["sectors"].items())), ("Unclassified", f"{left:.1%}")]
                return rows
            r = await vo.prepare_overlay(
                self.session, _uuid(inputs.get("mandate_id"), "mandate_id"), firm_id=self.firm_id,
                accepted_on=self._exit_day(inputs.get("accepted_on"), "accepted_on"), document=inputs.get("document"),
                reason_=inputs.get("reason"), required_screens=inputs.get("required_screens"), substitutions=inputs.get("substitutions"))
            effect = await vo.preview_effect(self.session, firm, r)
        except vo.OverlayError as exc:
            raise _error(exc)
        was = r["was"]
        said = lambda terms: ", ".join(vo.SCREENS[t["screen"]] + (f" by {t['provider']}" if t.get("provider") else " by any provider")  # noqa: E731
                                       for t in terms or [])
        swaps = lambda terms: ", ".join(f"{s['buy_symbol']} for {s['for_symbol']}" for s in terms or [])  # noqa: E731
        rows = [("Mandate", r["mandate"].name), ("Version", f"{was.version} to {r['version']}"),
                ("Accepted on", firm_time.spoken(r["accepted_on"])), ("Document", r["document"]),
                ("Buys only recorded compliant", said(r["required_screens"])
                 or ("Removed: this version requires none" if was.required_screens else "No screen required")),
                ("Substitutes", swaps(r["substitutions"])
                 or ("Removed: this version names none" if was.substitutions else "None named"))]
        states = effect["states"]
        if r["required_screens"]:
            for key, label, tail in (("non_compliant", "Held and non-compliant", "restricted: a rebalance proposes selling"),
                                     ("not_screened", "Held and not screened", "kept, not added to"),
                                     ("disputed", "Held, providers disagree", "kept, not added to"),
                                     ("compliant", "Held and compliant", "may be bought")):
                if states[key]:
                    rows.append((label, f"{', '.join(states[key])}: {tail}"))
            rows.append(("Instruments recorded compliant", str(effect["buyable"]) if effect["buyable"]
                         else "None yet: nothing can be bought until one is recorded"))
            if effect["other_mandates"]:
                rows.append(("Household mandates requiring no screen", ", ".join(effect["other_mandates"])))
        rows += [("Every other term", "Carried over unchanged"), ("Because", r["reason"]),
                 ("Then", "A new version of the IPS. Nothing is placed, and a sale is never stopped")]
        return rows
