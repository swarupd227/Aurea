"""The conversation's tools for New Zealand's licences, the DIMS file, the investment authority, limit breaks and the
adviser register (B-725 to B-730).

Mixed into ``ToolExecutors``. Each Confirm card is its module's ``prepare``: every check the write makes, nothing
written.
"""
from __future__ import annotations

import uuid
from typing import Any

from app.llm.nz_custody_executors import NZ_CUSTODY_GATED, NzCustodyExecutors

NZ_GATED = ("record_nz_licences", "record_dims_custodian", "record_investment_authority", "record_limit_report",
            "record_adviser_registration")


def _pct(x) -> str:
    return f"{float(x):.1%}"


def _limits_said(limits: dict) -> str | None:
    out = []
    for cls, lim in sorted((limits or {}).items()):
        low, high = lim.get("min"), lim.get("max")
        span = (f"{_pct(low)} to {_pct(high)}" if low is not None and high is not None
                else f"at most {_pct(high)}" if high is not None else f"at least {_pct(low)}")
        out.append(f"{cls.replace('_', ' ')} {span}")
    return "; ".join(out) or None


class NzLicenceExecutors(NzCustodyExecutors):
    """Needs the host's session, role, user_id, _firm() and _shelf_user()."""

    def _nz_licence_map(self) -> dict:
        return {"read_nz_licence": self.read_nz_licence, "record_nz_licences": self.record_nz_licences,
                "read_dims_file": self.read_dims_file, "record_dims_custodian": self.record_dims_custodian,
                "record_investment_authority": self.record_investment_authority,
                "read_limit_breaks": self.read_limit_breaks, "record_limit_report": self.record_limit_report,
                "read_adviser_register": self.read_adviser_register,
                "record_adviser_registration": self.record_adviser_registration,
                **self._nz_custody_map()}      # B-751: app/llm/nz_custody_executors.py

    async def _nz_actor(self):
        from app.models.identity import User

        return await self.session.get(User, self.user_id)

    # ── The firm's licences ──────────────────────────────────────────────────────────────────────────────────────────
    async def read_nz_licence(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import consent, nz_licence

        firm = await self._firm()
        if not nz_licence.is_nz(firm):
            return {"applies": False, "message": "This firm is not in New Zealand, so there are no New Zealand licences to read."}
        result = await nz_licence.pack(self.session, firm)
        result["awaiting_consent"] = await consent.awaiting(self.session, firm)
        if not result["held"]:
            result["message"] = ("No New Zealand licence is on file for this firm, so nothing here limits its agents by licence. "
                                 "The administrator records the licences from the licence itself.")
            return result
        names = " and ".join(l["name"] for l in result["licences"])
        closed = sum(1 for d in result["dims"] if not d["open"])
        result["message"] = (f"On file: {names}. {len(result['dims'])} mandate(s) on the DIMS track, {closed} not open; "
                             f"{len(result['awaiting_consent'])} proposal(s) waiting for a client's answer; "
                             f"{result['limits'].get('counts', {}).get('report_due', 0)} limit break(s) past their working days. "
                             "This is what is recorded; it does not say the firm complies.")
        return result

    async def _nz_licences_step(self, inputs: dict, *, write: bool):
        from app.aurea_core import nz_licence
        from app.llm.executors import ExecutorError

        terms = {"held": inputs.get("licences"), "fap_class": inputs.get("fap_class"), "fsp_number": inputs.get("fsp_number"),
                 "document": inputs.get("document"), "reason": inputs.get("reason")}
        firm = await self._firm()
        try:
            if write:
                return await nz_licence.record(self.session, firm, self.role, by=await self._shelf_user(),
                                               actor=await self._nz_actor(), **terms)
            return nz_licence.prepare(firm, self.role, **terms)
        except nz_licence.NzLicenceError as exc:
            raise ExecutorError(str(exc))

    async def _nz_licences_preview(self, inputs: dict) -> list[tuple[str, Any]]:
        from app.aurea_core.licences import LICENCES

        p = await self._nz_licences_step(inputs, write=False)
        named = lambda keys: ", ".join(LICENCES[k].name for k in keys) or "None"      # noqa: E731
        return [("On file now", named(p["before"])), ("Licences held", named(p["held"])),
                ("FAP licence class", f"Class {p['fap_class']} (classes from an FMA excerpt)" if p["fap_class"] else None),
                ("FSP number", p["fsp_number"]), ("Document", p["document"]), ("Reason", p["reason"]),
                ("Effect", "Mandates are held to these licences from now on")]

    async def record_nz_licences(self, inputs: dict[str, Any]) -> dict[str, Any]:
        done = await self._nz_licences_step(inputs, write=True)
        names = " and ".join(l["name"] for l in done["licences"]) or "no New Zealand licence"
        return {**done, "message": f"Recorded: the firm holds {names}."}

    # ── A DIMS mandate's file ────────────────────────────────────────────────────────────────────────────────────────
    async def _nz_mandates(self, inputs: dict):
        """The DIMS-track mandates asked about: one, a household's, or the firm's."""
        from sqlalchemy import select

        from app.aurea_core import dims_gate
        from app.llm.executors import ExecutorError
        from app.models.graph import Mandate

        firm = await self._firm()
        rows = (await self.session.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.is_active.is_(True))
                                           .order_by(Mandate.name, Mandate.id))).scalars().all()
        if inputs.get("mandate_id"):
            try:
                mid = uuid.UUID(str(inputs["mandate_id"]))
            except ValueError:
                raise ExecutorError("Give the mandate's id.")
            rows = [m for m in rows if m.id == mid]
            if not rows:
                raise ExecutorError("Mandate not found.")
        elif inputs.get("household_id"):
            try:
                hid = uuid.UUID(str(inputs["household_id"]))
            except ValueError:
                raise ExecutorError("Give the household's id.")
            rows = [m for m in rows if (h := await dims_gate.household_of(self.session, m)) is not None and h.id == hid]
        return firm, rows

    async def read_dims_file(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import dims_gate, investment_authority

        firm, mandates = await self._nz_mandates(inputs)
        if not dims_gate.holds_dims(firm):
            return {"applies": False, "mandates": [],
                    "message": "No DIMS licence is on file for this firm, so no mandate is on the DIMS track."}
        out = []
        for m in mandates:
            gate = await dims_gate.status(self.session, firm, m)
            if not gate["applies"] and not inputs.get("mandate_id"):
                continue
            out.append({**gate, "custodian": dims_gate.custodian_view(await dims_gate.custodian_in_force(self.session, m.id)),
                        **{k: v for k, v in (await investment_authority.for_mandate(self.session, firm, m)).items()
                           if k in ("authority", "versions", "assessed", "weights", "price_source", "findings")}})
        closed = sum(1 for d in out if d["applies"] and not d["open"])
        return {"applies": True, "mandates": out, "citation": dims_gate.CITATION,
                "message": (f"{len(out)} mandate(s) on the DIMS track; {closed} not open because something is not on file. "
                            "Not on file does not mean it does not exist: a person records each from its document."
                            if out else "No mandate here is recorded on the DIMS track. A mandate's track is recorded from the "
                                        "client's signed agreement with record_capacity.")}

    async def _dims_custodian_step(self, inputs: dict, *, write: bool):
        from app.aurea_core import dims_gate
        from app.llm.executors import ExecutorError

        terms = {k: inputs.get(k) for k in ("mandate_id", "name", "appointed_on", "document", "body_corporate", "is_licensee",
                                            "associated", "condition_document", "reason")}
        try:
            if write:
                return await dims_gate.record_custodian(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                        actor=await self._nz_actor(), **terms)
            return await dims_gate.prepare_custodian(self.session, await self._firm(), self.role, **terms)
        except dims_gate.DimsGateError as exc:
            raise ExecutorError(str(exc))

    async def _dims_custodian_preview(self, inputs: dict) -> list[tuple[str, Any]]:
        from app.aurea_core import dims_gate, firm_time

        p = await self._dims_custodian_step(inputs, write=False)
        state, why = p["counts"]
        return [("Client", p["household"].name if p["household"] else None), ("Mandate", p["mandate"].name),
                ("On record", p["before"].name if p["before"] else "Not on file"), ("Custodian", p["name"]),
                ("Appointed", firm_time.spoken(p["appointed_on"])), ("Document", p["document"]),
                ("Body corporate", "Yes" if p["body_corporate"] else "No"), ("The licensee itself", "Yes" if p["is_licensee"] else "No"),
                ("Associated with the licensee", "Yes" if p["associated"] else "No"), ("Licence condition", p["condition_document"]),
                ("Counts toward the DIMS file", "Yes" if state == dims_gate.ON_FILE else f"No: {why}"), ("Reason", p["reason"])]

    async def record_dims_custodian(self, inputs: dict[str, Any]) -> dict[str, Any]:
        done = await self._dims_custodian_step(inputs, write=True)
        gate = done["gate"]
        return {"applies": True, "custodian": done["custodian"], "mandates": [{**gate, "custodian": done["custodian"]}],
                "citation": gate["citation"],
                "message": (f"Recorded {done['custodian']['name']} as custodian for {gate['mandate']}. "
                            + ("The DIMS track is open for it." if gate["open"] else
                               f"Still not on file: {'; '.join(gate['missing'])}." if gate["applies"] else
                               "This mandate is not recorded on the DIMS track."))}

    async def _authority_step(self, inputs: dict, *, write: bool):
        from app.aurea_core import investment_authority as engine
        from app.llm.executors import ExecutorError

        terms = {k: inputs.get(k) for k in ("mandate_id", "granted_on", "document", "investment_types", "limits", "states_no_limits",
                                            "changeable_without_consent", "reason")}
        try:
            if write:
                return await engine.record(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                           actor=await self._nz_actor(), **terms)
            return await engine.prepare_record(self.session, await self._firm(), self.role, **terms)
        except engine.AuthorityError as exc:
            raise ExecutorError(str(exc))

    async def _authority_preview(self, inputs: dict) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time

        p = await self._authority_step(inputs, write=False)
        before = p["before"]
        return [("Mandate", p["mandate"].name),
                ("On record", f"Version {before.version}, granted {firm_time.spoken(before.granted_on)}" if before else "Not on file"),
                ("Granted", firm_time.spoken(p["granted_on"])), ("Document", p["document"]),
                ("Investment types", ", ".join(t.replace("_", " ") for t in p["investment_types"]) or None),
                ("Limits", _limits_said(p["limits"])),
                ("Document states no limits", "Yes" if p["states_no_limits"] else None),
                ("Changeable without the client's written consent", "Yes, as the document states" if p["changeable_without_consent"] else "No"),
                ("Track", None if p["on_dims_track"] else "This mandate is not recorded on the DIMS track, so orders are not read against it"),
                ("Reason", p["reason"]),
                ("Effect", "The rebalancer and direct orders work inside this from now on" if p["on_dims_track"] else None)]

    async def record_investment_authority(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import dims_gate
        from app.models.graph import Mandate

        done = await self._authority_step(inputs, write=True)
        firm = await self._firm()
        mandate = await self.session.get(Mandate, uuid.UUID(done["mandate_id"]))
        gate = await dims_gate.status(self.session, firm, mandate)
        row = {**gate, "custodian": dims_gate.custodian_view(await dims_gate.custodian_in_force(self.session, mandate.id)),
               **{k: done[k] for k in ("authority", "versions", "assessed", "weights", "price_source", "findings")}}
        outside = len(done["findings"])
        return {"applies": True, "mandates": [row], "citation": gate["citation"],
                "message": (f"Recorded investment authority version {done['authority']['version']} for {done['mandate']}. "
                            + (f"The book is outside {outside} of its limits as it stands; the limit monitor will raise it."
                               if outside else "The book is inside it as it stands." if done["assessed"] else
                               "The book could not be read against it: nothing is held."))}

    # ── Limit breaks ─────────────────────────────────────────────────────────────────────────────────────────────────
    async def read_limit_breaks(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import dims_limits
        from app.llm.executors import ExecutorError

        mid = None
        if inputs.get("mandate_id"):
            try:
                mid = uuid.UUID(str(inputs["mandate_id"]))
            except ValueError:
                raise ExecutorError("Give the mandate's id.")
        result = await dims_limits.overview(self.session, await self._firm(), mandate_id=mid)
        if not result["applies"]:
            result["message"] = "No DIMS licence is on file for this firm, so there are no limit breaks to read."
            return result
        c, q = result["counts"], result["quarter"]
        result["message"] = (
            f"{c['open']} limit break(s) inside their {result['break_days']} working days, {c['report_due']} past them and not on "
            f"record as reported, {c['reported']} reported, {c['cleared']} cleared in time."
            + (f" {len(result['unlogged'])} found now that the monitor has not logged yet." if result["unlogged"] else "")
            + (f" The report for the quarter to {q['quarter_end']} is {q['state'].replace('_', ' ')}"
               + (f", due {q['due_on']}." if q["state"] in ("due", "overdue") else "."))
            + " Working days are counted as weekdays and public holidays are not modelled, so a date here can fall earlier than "
              "the law's. Whether a break is material is a person's judgement. Nothing is filed with the FMA from here.")
        return result

    async def _limit_report_step(self, inputs: dict, *, write: bool):
        from app.aurea_core import dims_limits
        from app.llm.executors import ExecutorError

        terms = {k: inputs.get(k) for k in ("break_id", "quarter_end", "filed_on", "reference", "note")}
        try:
            if write:
                return await dims_limits.record_report(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                       actor=await self._nz_actor(), **terms)
            return await dims_limits.prepare_report(self.session, await self._firm(), self.role, **terms)
        except dims_limits.LimitError as exc:
            raise ExecutorError(str(exc))

    async def _limit_report_preview(self, inputs: dict) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time

        p = await self._limit_report_step(inputs, write=False)
        if p["kind"] == "break":
            v = p["view"]
            return [("Report", "A limit break not corrected in its working days"), ("Mandate", v["mandate"]),
                    ("Limit", (v["asset_class"] or v["term"]).replace("_", " ")), ("First seen", v["first_seen_on"]),
                    ("Working days ran to", v["correct_by"]), ("Filed with the FMA", firm_time.spoken(p["filed_on"])),
                    ("Reference", p["reference"]), ("Note", p["note"])]
        return [("Report", "Quarterly limit break report"), ("Quarter to", firm_time.spoken(p["quarter_end"])),
                ("Limit breaks on the log", str(p["breaks"])), ("Due by", firm_time.spoken(p["due_on"])),
                ("Filed with the FMA", firm_time.spoken(p["filed_on"])), ("Reference", p["reference"]), ("Note", p["note"])]

    async def record_limit_report(self, inputs: dict[str, Any]) -> dict[str, Any]:
        done = await self._limit_report_step(inputs, write=True)
        return {**done, "message": f"Recorded the filing of {done['filed_on']} ({done['reference']}). Nothing was filed from here."}

    # ── The adviser register ─────────────────────────────────────────────────────────────────────────────────────────
    async def read_adviser_register(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import adviser_register

        result = await adviser_register.overview(self.session, await self._firm())
        if not result["applies"]:
            result["message"] = "The adviser register is kept for a firm in New Zealand."
            return result
        c = result["counts"]
        result["message"] = (f"{c['financial_advisers']} financial adviser(s) and {c['nominated_representatives']} nominated "
                             f"representative(s) on the register; {c['not_on_register']} adviser(s) or paraplanner(s) with nothing "
                             f"recorded; {c['expired']} nomination(s) expired. Not on the register means nothing is recorded "
                             "here, not that the person is unregistered.")
        return result

    async def _register_step(self, inputs: dict, *, write: bool):
        from app.aurea_core import adviser_register as engine
        from app.llm.executors import ExecutorError

        terms = {k: inputs.get(k) for k in ("user_id", "kind", "title", "fsp_number", "effective_on", "expires_on", "expired_on",
                                            "interposed", "scope_classes", "scope", "document", "reason")}
        try:
            if write:
                return await engine.record(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                           actor=await self._nz_actor(), **terms)
            return await engine.prepare(self.session, await self._firm(), self.role, **terms)
        except engine.RegisterError as exc:
            raise ExecutorError(str(exc))

    async def _register_preview(self, inputs: dict) -> list[tuple[str, Any]]:
        from app.aurea_core import adviser_register as engine, firm_time

        p = await self._register_step(inputs, write=False)
        before = p["before"]
        day = lambda d: firm_time.spoken(d) if d else None      # noqa: E731
        return [("Person", p["user"].full_name),
                ("On the register", f"{engine.LABELS[before.kind]}, version {before.version}" if before else "Nothing recorded"),
                ("Recorded as", engine.LABELS[p["kind"]]), ("Title clients are shown", p["title"]), ("FSP number", p["fsp_number"]),
                ("Nomination takes effect", day(p["effective_on"])), ("Expiry date", day(p["expires_on"])),
                ("Expired on", day(p["expired_on"])), ("Interposed persons", p["interposed"]),
                ("May advise on", ", ".join(c.replace("_", " ") for c in p["scope_classes"]) or None), ("Scope", p["scope"]),
                ("Document", p["document"]), ("Reason", p["reason"])]

    async def record_adviser_registration(self, inputs: dict[str, Any]) -> dict[str, Any]:
        done = await self._register_step(inputs, write=True)
        return {**done, "message": "Recorded on the adviser register."}

    async def _nz_preview(self, tool_key: str, inputs: dict) -> list[tuple[str, Any]]:
        if tool_key in NZ_CUSTODY_GATED:
            return await self._custodian_account_preview(inputs)
        return await {"record_nz_licences": self._nz_licences_preview, "record_dims_custodian": self._dims_custodian_preview,
                      "record_investment_authority": self._authority_preview, "record_limit_report": self._limit_report_preview,
                      "record_adviser_registration": self._register_preview}[tool_key](inputs)
