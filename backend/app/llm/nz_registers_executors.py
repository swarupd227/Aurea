"""The conversation's tools for New Zealand's registers (B-735 to B-737, B-795, B-796, B-800, B-802).

Mixed into ``ToolExecutors``. A capability stays one tool in every market: the complaints, calendar, incident and data
request tools are India's own keys, and for a firm in New Zealand ``_nz_register_executor`` hands back the handler that
reads New Zealand's clocks (``aurea_core/nz_*.py``) on the same tables. For any other firm it hands back nothing and the
tool runs exactly as it did. Each Confirm card is its module's ``prepare``: every check the write makes, nothing written.
"""
from __future__ import annotations

from typing import Any

# The tools a New Zealand firm runs on its own clocks, and the handler each goes to.
NZ_DISPATCH = {
    "read_complaints": "_nz_read_complaints", "record_complaint": "_nz_record_complaint",
    "record_complaint_step": "_nz_record_complaint_step",
    "read_compliance_calendar": "_nz_read_calendar", "record_compliance_filing": "_nz_record_filing",
    "read_incidents": "_nz_read_incidents", "record_incident": "_nz_record_incident", "record_incident_step": "_nz_record_incident_step",
    "read_data_requests": "_nz_read_data_requests", "record_data_request": "_nz_record_data_request",
    "read_ai_register": "_nz_read_ai_register",
}
NZ_REGISTER_GATED = ("record_nz_registration", "record_outsourcing")
COMPLAINT_TERMS = ("complainant", "source", "category", "summary", "received_on", "household_id", "scores_reference", "reference",
                   "document", "about_advice")
COMPLAINT_STEP_TERMS = ("complaint", "kind", "happened_on", "outcome", "reference", "note", "link_kind", "link", "deadline_notice")
INCIDENT_TERMS = ("category", "summary", "noticed_at", "started_at", "classification", "classification_note")
INCIDENT_STEP_TERMS = ("incident", "kind", "classification", "party", "happened_at", "reference", "approval_id", "message_text", "note",
                       "step_number")
REQUEST_TERMS = ("kind", "made_by", "capacity", "channel", "evidence", "summary", "nominee_name", "due_basis")
REQUEST_STEP_TERMS = ("reference", "step", "outcome", "note", "evidence", "owner_email", "ground")
OUTSOURCING_TERMS = ("provider", "platform", "services", "holds_client_information", "document", "agreed_on", "next_review_on",
                     "ended_on", "reason")
REGISTRATION_TERMS = ("dispute_scheme", "scheme_name", "scheme_member_number", "scheme_document", "scheme_period_days",
                      "confirmation_month", "registered_on", "registration_document", "reason")
NOTHING_SENT = "The register only: nothing is filed or sent"


def _error(exc):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "")}


class NzRegistersExecutors:
    """Needs the host's session, role, user_id, _firm(), _shelf_user(), _exit_day() and _filing_args()."""

    def _nz_registers_map(self) -> dict:
        return {"record_nz_registration": self.record_nz_registration, "read_outsourcing": self.read_outsourcing,
                "record_outsourcing": self.record_outsourcing}

    async def _nz_register_executor(self, tool_key: str):
        """The New Zealand handler for a register tool, for a firm in New Zealand; None for every other tool and firm."""
        name = NZ_DISPATCH.get(tool_key)
        if name is None:
            return None
        from app.aurea_core import nz_registration

        return getattr(self, name) if nz_registration.is_nz(await self._firm()) else None

    async def _nz_register_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]] | None:
        """A New Zealand firm's Confirm card for a register tool; None where the tool's own card applies."""
        if tool_key not in NZ_DISPATCH or await self._nz_register_executor(tool_key) is None:
            return None
        card = {"record_complaint": self._nz_complaint_preview, "record_complaint_step": self._nz_complaint_step_preview,
                "record_compliance_filing": self._nz_filing_preview, "record_incident": self._nz_incident_preview,
                "record_incident_step": self._nz_incident_step_preview, "record_data_request": self._nz_data_request_preview}.get(tool_key)
        return await card(inputs) if card else None

    async def _nz_registers_gated_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        """The Confirm card for New Zealand's own two record tools."""
        return await {"record_nz_registration": self._nz_registration_preview, "record_outsourcing": self._outsourcing_preview}[tool_key](inputs)

    async def _nz_user(self):
        from app.models.identity import User

        return await self.session.get(User, self.user_id)

    # -- Registration details: the dispute resolution scheme and the FSPR filing month ---------------------------
    async def _nz_registration_step(self, inputs: dict, *, write: bool):
        from app.aurea_core import nz_registration

        firm = await self._firm()
        try:
            if write:
                return await nz_registration.record(self.session, firm, self.role, by=await self._shelf_user(),
                                                    actor=await self._nz_user(), **_terms(inputs, REGISTRATION_TERMS))
            return nz_registration.prepare(firm, self.role, **_terms(inputs, REGISTRATION_TERMS))
        except nz_registration.NzRegistrationError as exc:
            raise _error(exc)

    async def record_nz_registration(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_registration

        await self._nz_registration_step(inputs, write=True)
        result = {"applies": True, "market": "NZ", **nz_registration.summary(await self._firm())}
        result["message"] = ("Recorded. The complaints register names the scheme and the compliance calendar works the annual "
                             "confirmation from the month on file.")
        return result

    async def _nz_registration_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, nz_registration

        p = await self._nz_registration_step(inputs, write=False)
        from datetime import date

        a, b = p["after"], p["was"]
        month = lambda m: nz_registration.MONTHS[m - 1] if m else None  # noqa: E731
        day = lambda d: firm_time.spoken(date.fromisoformat(d)) if d else None  # noqa: E731
        return [("Dispute resolution scheme", a.get("scheme_name")), ("Member number", a.get("scheme_member_number")),
                ("Scheme document", a.get("scheme_document")),
                ("Scheme's own period", f"{a['scheme_period_days']} days, from its rules" if a.get("scheme_period_days") else None),
                ("FSPR filing month", month(a.get("confirmation_month"))), ("Registered on", day(a.get("registered_on"))),
                ("Registration document", a.get("registration_document")),
                ("Was", (b.get("scheme_name") or "No scheme on file") + ", " + (month(b.get("confirmation_month")) or "no filing month on file")),
                ("Reason", p["reason"]), ("Changes", "Recorded on the audit log; nothing is filed or sent")]

    # -- Complaints (B-735) ----------------------------------------------------------------------------------
    async def _nz_read_complaints(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_complaints

        if self.role not in nz_complaints.READERS:
            raise _error("The complaints register is read by compliance, a branch leader, operations and an administrator.")
        result = await nz_complaints.staff_view(self.session, await self._firm(), self.role)
        result["message"] = nz_complaints.said(result)
        return result

    async def _nz_complaint_write(self, name: str, inputs: dict, keys) -> dict[str, Any]:
        from app.aurea_core import nz_complaints

        try:
            result = await getattr(nz_complaints, name)(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                        **_terms(inputs, keys))
        except nz_complaints.ComplaintError as exc:
            raise _error(exc)
        said = f"Recorded: {result['recorded']}. Nothing was sent to the client or the scheme."
        if self.role not in nz_complaints.READERS:      # who records need not read the register
            return {"applies": True, "market": "NZ", "recorded": result["recorded"], "complaints": [], "counts": {},
                    "readers_only": True, "message": said + " Compliance reads the register."}
        result.update(can_record=True, can_decide=self.role in nz_complaints.DECIDERS, message=said)
        return result

    async def _nz_record_complaint(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._nz_complaint_write("record_complaint", inputs, COMPLAINT_TERMS)

    async def _nz_record_complaint_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._nz_complaint_write("record_event", inputs, COMPLAINT_STEP_TERMS)

    async def _nz_complaint_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, nz_complaints

        try:
            p = await nz_complaints.prepare_complaint(self.session, await self._firm(), self.role, **_terms(inputs, COMPLAINT_TERMS))
        except nz_complaints.ComplaintError as exc:
            raise _error(exc)
        scheme = p["scheme"]
        basis = "the scheme's own rules" if p["scheme_basis"] == "scheme_rules" else f"{p['clock']['scheme_months']} months"
        return [("Complainant", p["complainant"]), ("Client", p["household"].name if p["household"] else None),
                ("Came in by", nz_complaints.SOURCES[p["source"]]), ("About", nz_complaints.CATEGORIES[p["category"]]),
                ("Received", firm_time.spoken(p["received_on"])),
                ("Notice due", f"{firm_time.spoken(p['notice_due'])}: {p['clock']['notice_days']} working days, counted as weekdays"),
                ("May go to the scheme from", f"{firm_time.spoken(p['scheme_from'])} ({basis})"),
                ("Scheme on file", scheme["name"] if scheme["state"] == "on_file" else "Not on file"), ("Reference", p["reference"]),
                ("Told to compliance", "Yes: a task, with the day the notice is due"), ("They said", p["summary"][:300]),
                ("Writes", "The register only: nothing is sent to the client or the scheme")]

    async def _nz_complaint_step_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, nz_complaints

        try:
            p = await nz_complaints.prepare_event(self.session, await self._firm(), self.role, **_terms(inputs, COMPLAINT_STEP_TERMS))
        except nz_complaints.ComplaintError as exc:
            raise _error(exc)
        c = p["complaint"]
        late_notice = p["kind"] == "notice_given" and p["happened_on"] > p["notice_due"]
        return [("Complaint", f"{c.reference}, {c.complainant}"), ("Step", nz_complaints.EVENTS[p["kind"]]),
                ("On", firm_time.spoken(p["happened_on"])), ("Outcome", nz_complaints.OUTCOMES.get(p["outcome"] or "")),
                ("Reference", p["reference"]), ("Links", nz_complaints.LINKS.get(p["link_kind"] or "")),
                ("Deadline notice", "Given with this decision" if p["with_deadline_notice"] else
                 "Not recorded: the three-month limit does not run" if p["kind"] == "resolved" else None),
                ("Client may go to the scheme until", firm_time.spoken(p["scheme_deadline"]) if p["scheme_deadline"] else None),
                ("After the notice's day", f"Yes: it was due {firm_time.spoken(p['notice_due'])}" if late_notice else None),
                ("After the scheme date", "Yes" if p["after_period"] else None), ("Note", p["note"]),
                ("Writes", "The register only: nothing is sent to the client or the scheme")]

    # -- The compliance calendar (B-736) ---------------------------------------------------------------------
    async def _nz_read_calendar(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_calendar

        result = await nz_calendar.overview(self.session, await self._firm())
        result["message"] = nz_calendar.said(result)
        return result

    async def _nz_filing_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, nz_calendar
        from app.core.security import UserRole

        if self.role != UserRole.COMPLIANCE:
            raise _error("A filing is recorded by compliance.")
        try:
            p = await nz_calendar.prepare_filing(self.session, await self._firm(), **await self._filing_args(inputs))
        except nz_calendar.CalendarError as exc:
            raise _error(exc)
        late = (p["filed_on"] - p["due_on"]).days
        return [("Obligation", p["obligation"].label), ("Period", p["period"]), ("Due", firm_time.spoken(p["due_on"])),
                ("Due day rests on", p["due_basis"]),
                ("Filed", firm_time.spoken(p["filed_on"]) + (f", {late} day(s) after that day" if late > 0 else "")),
                ("Reference", p["reference"]), ("Rests on", p["citation"]), ("Writes", "The calendar only: nothing is filed from here")]

    async def _nz_record_filing(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_calendar
        from app.core.security import UserRole

        if self.role != UserRole.COMPLIANCE:
            raise _error("A filing is recorded by compliance.")
        try:
            result = await nz_calendar.record_filing(self.session, await self._firm(), by=await self._shelf_user(),
                                                     note=inputs.get("note"), **await self._filing_args(inputs))
        except nz_calendar.CalendarError as exc:
            raise _error(exc)
        result["message"] = "Recorded. Nothing was filed from here."
        return result

    # -- Incidents (B-737, B-796, B-802) ---------------------------------------------------------------------
    async def _nz_read_incidents(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_incidents

        try:
            result = await nz_incidents.staff_view(self.session, await self._firm(), self.role, **_terms(inputs, ("reference",)))
        except nz_incidents.IncidentError as exc:
            raise _error(exc)
        result["message"] = nz_incidents.said(result)
        return result

    async def _nz_incident_write(self, name: str, inputs: dict, keys) -> dict[str, Any]:
        from app.aurea_core import nz_incidents

        try:
            result = await getattr(nz_incidents, name)(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                       **_terms(inputs, keys))
        except nz_incidents.IncidentError as exc:
            raise _error(exc)
        result["message"] = f"Recorded {result['recorded']}. Nothing was filed or sent."
        for t in result.get("tasks_raised") or []:
            result["message"] += f" A task was raised for {t['to'] or 'nobody in particular'}: {t['title']}."
        return result

    async def _nz_record_incident(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._nz_incident_write("record_incident", inputs, INCIDENT_TERMS)

    async def _nz_record_incident_step(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return await self._nz_incident_write("record_step", inputs, INCIDENT_STEP_TERMS)

    @staticmethod
    def _nz_clock_rows(clocks: list[dict]) -> list[tuple[str, Any]]:
        out = []
        for c in clocks:
            words = c["label"]
            if c.get("due_on"):
                words += f": due {c['due_on']}, {c['days']} working days counted as weekdays, an FMA excerpt"
            elif c.get("applies") and c["kind"] == "asap":
                words += ": the Act gives no number of days"
            out.append((f"{c['party_label']} clock", words))
            if c.get("guidance"):
                out.append(("Commissioner's guidance", f"{c['guidance']['hours']:g} hours, by {c['guidance']['due_said']}: guidance, not law"))
        return out

    async def _nz_incident_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import incidents as inc, nz_incidents

        firm = await self._firm()
        try:
            p = await nz_incidents.prepare_incident(self.session, firm, self.role, **_terms(inputs, INCIDENT_TERMS))
        except nz_incidents.IncidentError as exc:
            raise _error(exc)
        label, _spec, meaning = nz_incidents.CATEGORIES[p["category"]]
        owed = nz_incidents._owed(p["clocks"])
        return [("Reference", p["reference"]), ("Incident", label), ("What happened", p["summary"]),
                (meaning.capitalize(), inc.said_at(p["noticed_at"], firm)), ("Started", inc.said_at(p["started_at"], firm) or "Not known"),
                *self._nz_clock_rows(p["clocks"]),
                ("Task", "One for compliance to record the report" if owed else None), ("Writes", NOTHING_SENT)]

    async def _nz_incident_step_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import incidents as inc, nz_incidents

        firm = await self._firm()
        try:
            p = await nz_incidents.prepare_step(self.session, firm, self.role, **_terms(inputs, INCIDENT_STEP_TERMS))
        except nz_incidents.IncidentError as exc:
            raise _error(exc)
        v, row, target = p["values"], p["incident"], p["target"]
        return [("Incident", f"{row.reference}, {nz_incidents.CATEGORIES[row.category][0]}"), ("What happened", row.summary),
                ("Noticed", inc.said_at(row.noticed_at, firm)), ("Step", nz_incidents.STEP_KINDS[p["kind"]]),
                ("Assessment", nz_incidents.CLASSIFICATIONS.get(v.get("classification") or "")),
                ("To", nz_incidents.PARTIES.get(v.get("party") or "")), ("When", inc.said_at(v.get("happened_at"), firm)),
                ("Reference or filing", v.get("reference")),
                ("Withdraws", f"Step {target.number}: {nz_incidents.STEP_KINDS[target.kind].lower()}" if target is not None else None),
                ("Note", v.get("note")), *[(f"After: {k}", w) for k, w in self._nz_clock_rows(p["after"])], ("Writes", NOTHING_SENT)]

    # -- Outsourcing (B-737) ---------------------------------------------------------------------------------
    async def read_outsourcing(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_outsourcing

        try:
            result = await nz_outsourcing.staff_view(self.session, await self._firm(), self.role)
        except nz_outsourcing.OutsourcingError as exc:
            raise _error(exc)
        result["market"] = "NZ"
        result["message"] = nz_outsourcing.said(result)
        return result

    async def record_outsourcing(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_outsourcing

        try:
            result = await nz_outsourcing.record(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                 **_terms(inputs, OUTSOURCING_TERMS))
        except nz_outsourcing.OutsourcingError as exc:
            raise _error(exc)
        result["market"] = "NZ"
        result["message"] = f"Recorded {result['recorded']}. No provider is assessed here."
        return result

    async def _outsourcing_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, nz_outsourcing

        try:
            p = await nz_outsourcing.prepare(self.session, await self._firm(), self.role, **_terms(inputs, OUTSOURCING_TERMS))
        except nz_outsourcing.OutsourcingError as exc:
            raise _error(exc)
        before = p["before"]
        return [("Provider", p["provider"] + (" (this platform)" if p["is_platform"] else "")), ("Does", p["services"]),
                ("Holds client information", "Yes, as the agreement states" if p["holds_client_information"] else "No, as the agreement states"),
                ("Agreement", p["document"]), ("Agreed", firm_time.spoken(p["agreed_on"])),
                ("Next review", firm_time.spoken(p["next_review_on"]) if p["next_review_on"] else "No day in the firm's document"),
                ("Ended", firm_time.spoken(p["ended_on"]) if p["ended_on"] else None),
                ("Replaces", f"Version {before.version}, kept on file" if before is not None else None), ("Reason", p["reason"]),
                ("Changes", "Adds this version; it is not edited after, and no provider is assessed")]

    # -- Access and correction requests (B-795) --------------------------------------------------------------
    def _nz_request_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.llm.executors import _parse_uuid

        return {**{k: inputs.get(k) for k in REQUEST_TERMS},
                "household_id": _parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None,
                "received_on": self._exit_day(inputs.get("received_on"), "received_on"), "due_on": self._exit_day(inputs.get("due_on"), "due_on")}

    def _nz_request_step_args(self, inputs: dict[str, Any]) -> dict[str, Any]:
        return {**{k: inputs.get(k) for k in REQUEST_STEP_TERMS}, "on": self._exit_day(inputs.get("on"), "on"),
                "until": self._exit_day(inputs.get("until"), "until")}

    async def _nz_request_user(self):
        from app.aurea_core import data_requests

        user = await self._nz_user()
        if user is None or user.firm_id != self.firm_id or str(user.role) != str(self.role):
            raise _error(data_requests.REFUSED_RECORD)
        return user

    async def _nz_read_data_requests(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_privacy_requests as npr
        from app.llm.executors import _parse_uuid

        try:
            result = await npr.for_firm(self.session, await self._firm(), role=self.role, reference=inputs.get("reference"),
                                        household_id=_parse_uuid(inputs["household_id"], "household_id") if inputs.get("household_id") else None)
        except npr.DataRequestError as exc:
            raise _error(exc)
        result["message"] = npr.said(result)
        return result

    async def _nz_record_data_request(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import nz_privacy_requests as npr

        try:
            if inputs.get("reference") or inputs.get("step"):
                result = await npr.record_step(self.session, await self._firm(), await self._nz_request_user(), **self._nz_request_step_args(inputs))
            else:
                result = await npr.record(self.session, await self._firm(), await self._nz_request_user(), **self._nz_request_args(inputs))
        except npr.DataRequestError as exc:
            raise _error(exc)
        one = result["requests"][0]
        result["message"] = (f"Recorded. {one['reference']} is {one['state_label'].lower()}; a decision is due by {one['clock']['due_on']}, "
                             "counted in Privacy Act working days with public holidays not modelled. Nothing was given or corrected.")
        return result

    async def _nz_data_request_preview(self, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time, nz_privacy_requests as npr

        firm = await self._firm()
        try:
            if inputs.get("reference") or inputs.get("step"):
                r = await npr.prepare_step(self.session, firm, role=self.role, **self._nz_request_step_args(inputs))
                row = r["request"]
                ground = (npr.EXTENSION_GROUNDS | npr.REFUSAL_GROUNDS).get(r["ground"] or "") or \
                    ("The person was told a statement of correction may be attached" if r["ground"] == npr.STATEMENT_OFFERED else None)
                return [("Request", f"{row.reference} · {npr.KINDS[row.kind]}"), ("Made by", row.made_by),
                        ("Step", npr.STEPS[r["step"]]), ("On", firm_time.spoken(r["on"])),
                        ("Decision", npr.OUTCOMES.get(r["outcome"] or "")), ("Ground", ground),
                        ("Extended to", firm_time.spoken(r["until"]) if r["until"] else None),
                        ("Told inside the 20 working days", None if r["told_in_time"] is None else "Yes" if r["told_in_time"] else "No"),
                        ("Rests on", r["note"]), ("Owner", (r["owner"].full_name or r["owner"].email) if r["owner"] else None),
                        ("Evidence", r["evidence"]),
                        ("After its day", f"Yes: a decision was due {firm_time.spoken(r['due_on'])}" if r["decided_late"] else None),
                        ("Changes", r["effect"] + "; the step is not edited after")]
            r = await npr.prepare(self.session, firm, role=self.role, **self._nz_request_args(inputs))
        except npr.DataRequestError as exc:
            raise _error(exc)
        return [("Request", npr.KINDS[r["kind"]]), ("Client", r["whose"] or "Not a client on file"), ("Made by", r["made_by"]),
                ("As", npr.CAPACITIES[r["capacity"]]), ("Arrived", firm_time.spoken(r["received_on"])),
                ("How", r["channel"].replace("_", " ")), ("Asked", r["summary"]), ("Evidence", r["evidence"]),
                ("Decision due", f"{firm_time.spoken(r['decide_by'])}: {r['days']} Privacy Act working days, public holidays not modelled"),
                ("Changes", "Adds the request and a task for compliance; it is not edited after, and nothing is given or corrected")]

    # -- The AI register's New Zealand anchors (B-800) -------------------------------------------------------
    async def _nz_read_ai_register(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import firm_time, nz_ai_anchors

        result = await self.read_ai_register(inputs)
        if isinstance(result, dict) and "measures" in result:
            result["nz_anchors"] = nz_ai_anchors.view(result, firm_time.today(await self._firm()))
            result["message"] = (result.get("message") or "").rstrip() + " " + nz_ai_anchors.said(result["nz_anchors"])
        return result
