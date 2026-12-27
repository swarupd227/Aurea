"""What a New Zealand firm recorded about its registration: its dispute resolution scheme and its FSPR filing month
(B-735, B-736).

Every provider belongs to an approved dispute resolution scheme for its services to retail clients (FSP Act s 48(1)), and
confirms its registration every year in the month it chose at registration (s 28). Which scheme, and which month, are the
firm's own facts: the administrator records them from the scheme's membership letter and the register, with a reason, on
the audit log. Nothing here looks the firm up on the register, and one not recorded reads "not on file", which does not
mean the firm has no scheme. The list of approved schemes is a `law_figures` row whose currency was not verified, so a
scheme outside it may be recorded by name.

A scheme's own period for a final decision, where its rules give one shorter than two months, is recorded from the rules
with the document; none is assumed. Nothing here says the firm is registered, a member or compliant.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.aurea_core import firm_time, markets
from app.models.enums import UserRole
from app.models.identity import AuditEvent
from app.models.tenant import Firm

SETTING = "nz_registration"
SCHEMES = {"banking_ombudsman": "Banking Ombudsman Scheme", "ifso": "Insurance & Financial Services Ombudsman Scheme",
           "fsc": "Financial Services Complaints", "fdrs": "Financial Dispute Resolution Service", "other": "Another scheme"}
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
FIELDS = ("dispute_scheme", "scheme_name", "scheme_member_number", "scheme_document", "scheme_period_days",
          "confirmation_month", "registered_on", "registration_document")
LAW = ("nz_dispute_scheme_membership", "nz_dispute_schemes", "nz_fspr_scheme_update_days", "nz_fspr_annual_confirmation",
       "nz_fspr_filing_month")


class NzRegistrationError(ValueError):
    """Why the registration details cannot be recorded."""


def is_nz(firm) -> bool:
    return markets.code(getattr(firm, "jurisdiction", None)) == "NZ"


def on_file(firm) -> dict:
    return dict((getattr(firm, "settings", None) or {}).get(SETTING) or {})


def _words(value, limit: int, what: str) -> str | None:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        raise NzRegistrationError(f"Give the {what} in {limit} characters or fewer.")
    return text or None


def _day(value, what: str, today: date) -> date | None:
    if value in (None, ""):
        return None
    if not isinstance(value, date):
        try:
            value = date.fromisoformat(str(value).strip())
        except ValueError:
            raise NzRegistrationError(f"Give the {what} as YYYY-MM-DD.")
    if value > today:
        raise NzRegistrationError(f"The {what} cannot be in the future.")
    return value


def scheme_view(firm) -> dict:
    """The firm's dispute resolution scheme as recorded, or that none is on file."""
    filed = on_file(firm)
    key = filed.get("dispute_scheme")
    if not key:
        return {"state": "not_on_file", "name": None, "member_number": None, "document": None, "period_days": None,
                "recorded_by": None, "recorded_on": None}
    return {"state": "on_file", "key": key, "name": filed.get("scheme_name") or SCHEMES.get(key, key),
            "listed": key != "other", "member_number": filed.get("scheme_member_number"), "document": filed.get("scheme_document"),
            "period_days": filed.get("scheme_period_days"), "recorded_by": filed.get("recorded_by"),
            "recorded_on": filed.get("recorded_on")}


def confirmation_view(firm) -> dict:
    filed = on_file(firm)
    month = filed.get("confirmation_month")
    return {"state": "on_file" if month else "not_on_file", "month": month, "month_name": MONTHS[month - 1] if month else None,
            "registered_on": filed.get("registered_on"), "document": filed.get("registration_document")}


def prepare(firm: Firm, role, *, dispute_scheme=None, scheme_name=None, scheme_member_number=None, scheme_document=None,
            scheme_period_days=None, confirmation_month=None, registered_on=None, registration_document=None,
            reason: str | None = None) -> dict:
    """Every check `record` makes, with nothing written. What is left out stays as it is on file."""
    if not is_nz(firm):
        raise NzRegistrationError("These registration details are recorded for a firm in New Zealand.")
    if role != UserRole.ADMIN:
        raise NzRegistrationError("The firm's administrator records its dispute resolution scheme and its FSPR filing month, "
                                  "from the membership letter and the register.")
    today = firm_time.today(firm)
    was = on_file(firm)
    after = {k: was.get(k) for k in FIELDS}
    if dispute_scheme not in (None, ""):
        key = str(dispute_scheme).strip().lower()
        if key not in SCHEMES:
            raise NzRegistrationError(f"The scheme is one of {', '.join(SCHEMES)}.")
        name = _words(scheme_name, 200, "scheme's name")
        if key == "other" and not name:
            raise NzRegistrationError("Name the scheme (scheme_name): it is not one of the four on the list as read.")
        doc = _words(scheme_document, 300, "scheme document") or was.get("scheme_document")
        if not doc or len(doc) < 5:
            raise NzRegistrationError("Name the membership letter or certificate this is recorded from, and where it is filed "
                                      "(scheme_document).")
        after.update(dispute_scheme=key, scheme_name=name if key == "other" else SCHEMES[key], scheme_document=doc,
                     scheme_member_number=_words(scheme_member_number, 40, "member number") or
                     (was.get("scheme_member_number") if was.get("dispute_scheme") == key else None))
    elif scheme_member_number or scheme_name or scheme_document:
        if not was.get("dispute_scheme"):
            raise NzRegistrationError("Say which scheme (dispute_scheme) these details belong to.")
        after.update(scheme_member_number=_words(scheme_member_number, 40, "member number") or was.get("scheme_member_number"),
                     scheme_document=_words(scheme_document, 300, "scheme document") or was.get("scheme_document"))
    if scheme_period_days not in (None, ""):
        try:
            days = int(float(str(scheme_period_days)))
        except ValueError:
            days = -1
        if not 0 <= days <= 61:
            raise NzRegistrationError("The scheme's own period is a whole number of days up to 61, from its rules, or 0 to "
                                      "record that none is on file. Two months is the law's limit either way.")
        if days and not after.get("dispute_scheme"):
            raise NzRegistrationError("A scheme's own period is recorded with the scheme it belongs to.")
        after["scheme_period_days"] = days or None
    if confirmation_month not in (None, ""):
        text = str(confirmation_month).strip().lower()
        names = [m.lower() for m in MONTHS]
        try:
            month = names.index(text) + 1 if text in names else int(float(text))
        except ValueError:
            month = 0
        if not 1 <= month <= 12:
            raise NzRegistrationError("The FSPR filing month is a month, by name or number.")
        if month in (12, 1):
            raise NzRegistrationError("The FSPR filing month cannot be December or January, as the register's page states it.")
        after["confirmation_month"] = month
    if registered_on not in (None, ""):
        after["registered_on"] = _day(registered_on, "registration date", today).isoformat()
    if registration_document not in (None, ""):
        after["registration_document"] = _words(registration_document, 300, "registration document")
    if (after.get("confirmation_month") != was.get("confirmation_month") or after.get("registered_on") != was.get("registered_on")) \
            and len(after.get("registration_document") or "") < 5:
        raise NzRegistrationError("Name where the filing month and registration date are read from (registration_document): "
                                  "the register entry or the registration confirmation.")
    changes = [{"field": k, "before": was.get(k), "after": after[k]} for k in FIELDS if after[k] != was.get(k)]
    if not changes:
        raise NzRegistrationError("Nothing changes: this is what is on file.")
    why = " ".join((reason or "").split())
    if len(why) < 5:
        raise NzRegistrationError("Give the reason for recording this; it goes on the audit log.")
    return {"after": after, "changes": changes, "reason": why[:500], "was": was}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, actor=None, **terms) -> dict:
    p = prepare(firm, role, **terms)
    settings = dict(firm.settings or {})
    settings[SETTING] = {**p["after"], "recorded_by": by, "recorded_on": firm_time.today(firm).isoformat(), "reason": p["reason"]}
    firm.settings = settings
    flag_modified(firm, "settings")
    session.add(AuditEvent(firm_id=firm.id, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None) or by,
                           event_type="nz_registration.recorded", subject=(firm.name or "Firm")[:200],
                           detail={"changes": p["changes"], "reason": p["reason"]}))
    await session.flush()
    return summary(firm)


def summary(firm) -> dict:
    from app.aurea_core import nz_working_days

    today = firm_time.today(firm)
    return {"applies": is_nz(firm), "as_of": today.isoformat(), "scheme": scheme_view(firm), "confirmation": confirmation_view(firm),
            "schemes": [{"key": k, "name": v} for k, v in SCHEMES.items()], "law": nz_working_days.cite(LAW, today),
            "not_compliance": "What the administrator recorded, from the document. It does not say the firm is registered or a member."}
