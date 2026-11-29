"""The conversation's tools for the break queue and the reconciliation certificate (B-472).

Mixed into ``ToolExecutors`` (app/llm/executors.py), which registers each tool in its executor map and each Confirm card in
``preview_change``. Every card is the module's ``prepare_*``: every check the write makes, nothing written. ``ExecutorError``
is imported where it is raised, because executors.py imports this module.
"""
from __future__ import annotations

from typing import Any

RECON_QUEUE_WRITES = ("record_break_follow_up", "record_recon_review", "issue_recon_certificate", "set_recon_age_bands")
RECON_QUEUE_TOOLS = ("read_break_queue", "read_recon_certificate", *RECON_QUEUE_WRITES)
FOLLOW_UP_TERMS = ("break_ids", "owner", "expected_by", "note")
REVIEW_TERMS = ("note",)
CERTIFICATE_TERMS = ("source", "period_start", "period_end", "note")
BAND_TERMS = ("upper_days", "aged_after_days", "reason")


def _error(exc: Exception):
    from app.llm.executors import ExecutorError

    return ExecutorError(str(exc))


def _terms(inputs: dict, keys) -> dict:
    return {k: inputs.get(k) for k in keys if inputs.get(k) not in (None, "", [])}


def _some(items: list[str], limit: int = 8) -> str | None:
    if not items:
        return None
    return "; ".join(items[:limit]) + (f"; and {len(items) - limit} more" if len(items) > limit else "")


def _matched(match: dict) -> str:
    if match["rate"] is None:
        return "not assessed: nothing was compared"
    return f"{match['matched']} of {match['compared']} holding(s), {match['rate']:.1%}"


class ReconQueueExecutors:
    """Needs the host's session, role, user_id, _firm() and _shelf_user()."""

    def _recon_queue_map(self) -> dict:
        return {k: getattr(self, k) for k in RECON_QUEUE_TOOLS}

    async def read_break_queue(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import recon_queue as rq

        result = await rq.queue(self.session, await self._firm())
        c, m = result["counts"], result["match"]
        line = (result["bands"] or {}).get("aged_after_days")
        reviews = result["reviews"]
        result["message"] = (
            f"{c['standing']} standing break(s): " + (f"{c['aged']} older than {line} day(s)" if line is not None else
                                                       "no age past which one is aged is recorded, so none is called young")
            + f", {c['needs_status']} needing a documented status, {c['unowned']} with no owner. Match rate on statements of the "
            f"last {m['fresh_within_days']} days: {_matched(m)}. "
            + ("No review is on record. " if reviews["days_since"] is None else f"Last review {reviews['days_since']} day(s) ago. ")
            + f"{len(result['certificates'])} certificate(s) listed. A certificate blocks no bill and no report.")
        return result

    async def read_recon_certificate(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import recon_queue as rq

        try:
            result = await rq.certificate(self.session, await self._firm(), reference=inputs.get("reference"))
        except rq.QueueError as exc:
            raise _error(exc)
        result["message"] = ("No reconciliation certificate has been issued. That blocks no bill and no report."
                             if result["certificate"] is None else self._certificate_said(result))
        return result

    @staticmethod
    def _certificate_said(result: dict) -> str:
        c = result["certificate"]
        gaps = [f"{g['household'] or g['account']} {g['reference'] or g['account']}: {g['detail']}" for g in c["content"]["gaps"]]
        since = result["since"] or {}
        return (f"{c['reference']}, {c['source_label']}, {c['period_start']} to {c['period_end']}: {c['coverage']}; matched "
                f"{_matched(c['content']['match'])}; {c['breaks'].get('standing', 0)} break(s) standing at issue, issued {c['issued_on']} "
                f"by {c['issued_by']}." + (f" Not covered: {_some(gaps, 5)}." if gaps else "")
                + (f" Replaced by {c['replaced_by']}." if c["replaced_by"] else "")
                + (f" {since['standing_not_on_it']} break(s) now standing on that source are not on it."
                   if since.get("standing_not_on_it") else ""))

    async def record_break_follow_up(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import recon_queue as rq

        try:
            result = await rq.record_follow_up(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                               **_terms(inputs, FOLLOW_UP_TERMS))
        except rq.QueueError as exc:
            raise _error(exc)
        result["message"] = (f"Recorded on {len(result['followed_up'])} break(s)"
                             + (f": owner {result['owner']}" if result["owner"] else "")
                             + (f"; expected to clear by {result['expected_by']}" if result["expected_by"] else "")
                             + ". The book and each break's figures and status are unchanged.")
        return result

    async def record_recon_review(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import recon_queue as rq

        try:
            result = await rq.record_review(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                            **_terms(inputs, REVIEW_TERMS))
        except rq.QueueError as exc:
            raise _error(exc)
        r = result["review"]
        result["message"] = (f"Review recorded for {r['held_on']}: {r['reviewed']} break(s) reviewed, {r['needs_status']} with no "
                             f"documented status, {r['unowned']} with no owner. No break changed.")
        return result

    async def issue_recon_certificate(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import recon_queue as rq

        try:
            result = await rq.issue_certificate(self.session, await self._firm(), self.role, by=await self._shelf_user(),
                                                **_terms(inputs, CERTIFICATE_TERMS))
        except rq.QueueError as exc:
            raise _error(exc)
        result["message"] = "Issued. " + self._certificate_said(result) + " It blocks no bill and no report."
        return result

    async def set_recon_age_bands(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from app.aurea_core import recon_queue as rq
        from app.models.identity import User

        user = await self.session.get(User, self.user_id)
        try:
            result = await rq.record_bands(self.session, await self._firm(), self.role, actor=user, **_terms(inputs, BAND_TERMS))
        except rq.QueueError as exc:
            raise _error(exc)
        b = result["bands_recorded"]
        result["message"] = ("Recorded: " + (f"bands up to {', '.join(str(d) for d in b['upper_days'])} days" if b["upper_days"] else
                                              "no band limits") + "; "
                             + (f"a break is aged after {b['aged_after_days']} day(s)." if b["aged_after_days"] is not None else
                                "no age past which one is aged, so every standing break needs a documented status for a certificate."))
        return result

    # -- Confirm cards -----------------------------------------------------------------------------------

    async def _recon_queue_preview(self, tool_key: str, inputs: dict[str, Any]) -> list[tuple[str, Any]]:
        from app.aurea_core import firm_time
        from app.aurea_core import recon_queue as rq

        firm = await self._firm()
        try:
            if tool_key == "record_break_follow_up":
                p = await rq.prepare_follow_up(self.session, firm, self.role, **_terms(inputs, FOLLOW_UP_TERMS))
                named = await rq.views_of(self.session, firm, p["breaks"])
                return [("Breaks", f"{len(named)}: " + _some([
                            f"{b['symbol'] or 'Cash'} · {b['household'] or b['account']} · difference {b['difference']:g} · "
                            f"{b['age_days']} day(s)" for b in named], 6)),
                        ("Owner", p["owner"].full_name if p["owner"] else None), ("Where it stands", p["note"]),
                        ("Expected to clear by", firm_time.spoken(p["expected_by"]) if p["expected_by"] else None),
                        ("Book and break status", "Unchanged")]
            if tool_key == "record_recon_review":
                p = await rq.prepare_review(self.session, firm, self.role, **_terms(inputs, REVIEW_TERMS))
                c = p["content"]
                return [("Review held", firm_time.spoken(p["held_on"])), ("Standing breaks", c["standing"]),
                        ("Reviewed", f"{len(c['reviewed'])} " + (f"older than {c['aged_after_days']} day(s)"
                                                                 if c["aged_after_days"] is not None else "(no aged line recorded: all)")),
                        ("No documented status", c["needs_status"]), ("No owner", c["unowned"]), ("What was decided", p["note"]),
                        ("Breaks", "Unchanged")]
            if tool_key == "issue_recon_certificate":
                p = await rq.prepare_certificate(self.session, firm, self.role, **_terms(inputs, CERTIFICATE_TERMS))
                c = p["content"]
                counts = c["break_counts"]
                return [("Certificate", p["reference"]), ("Source", p["source"]["label"]),
                        ("Period", f"{firm_time.spoken(p['period_start'])} to {firm_time.spoken(p['period_end'])}"),
                        ("Coverage", p["coverage"].title()),
                        ("Statements counted", f"{sum(1 for u in c['statements'] if u['state'] == 'covered')} of {len(c['statements'])}"),
                        ("Not covered", _some([f"{g['household'] or g['account']} {g['reference'] or g['account']}: {g['detail']}"
                                               for g in c["gaps"]], 6)),
                        ("Matched", _matched(p["match"])),
                        ("Breaks standing", f"{counts['standing']}, {counts['documented']} with a documented status"
                         + (f", {counts['not_yet_aged_undocumented']} not yet aged without one" if counts["not_yet_aged_undocumented"] else "")),
                        ("Aged after", f"{c['aged_after_days']} day(s)" if c["aged_after_days"] is not None else "No line recorded"),
                        ("Replaces", p["replaces"]), ("Note", p["note"]), ("Bills and reports", "Not blocked either way")]
            p = rq.prepare_bands(firm, self.role, **_terms(inputs, BAND_TERMS))
            before = p["before"]
            say = lambda v: ", ".join(str(d) for d in v) if v else "none"  # noqa: E731
            return [("Band limits, days", f"{say(before['upper_days'])} → {say(p['upper_days'])}"),
                    ("Aged after, days", f"{'none' if before['aged_after_days'] is None else before['aged_after_days']} → "
                                         f"{'none' if p['aged_after_days'] is None else p['aged_after_days']}"),
                    ("Reason", p["reason"])]
        except rq.QueueError as exc:
            raise _error(exc)
