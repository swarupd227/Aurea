"""A New Zealand firm's licences as recorded, and what they add to the licence view (B-725).

The licences are `licences.NZ_ADVICE` (a financial advice provider licence) and `licences.NZ_DIMS` (a licence for a
discretionary investment management service). Which a firm holds is recorded by its administrator from the licence
itself, with a reason, on the audit log: nothing here looks the firm up on a register or works a licence out. The class
of a financial advice provider licence (1, 2 or 3) is recorded beside it; the classes come from an FMA guidance excerpt
whose page was not opened (`law_figures.nz_fap_licence_classes`), and say so wherever they are shown. A class that does
not sit with the adviser register (nominated representatives recorded under a class that the excerpt says has none) is
flagged for a person and refuses nothing.

Two things are named wherever the tracks are shown:
  - On the advice track every trade waits for the client's own answer to those exact orders. That is the stricter
    reading of s 432A(2) (when advice with execution becomes a DIMS), built until counsel answers lawyer question L1.
  - Tier 2 as the ceiling for both tracks is this platform's design, not the Act's: no agent acts alone on a New
    Zealand mandate.
Nothing here says the firm complies.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.aurea_core import firm_time, law_figures, licences, markets
from app.models.adviser_register import NOMINATED_REPRESENTATIVE
from app.models.enums import UserRole
from app.models.identity import AuditEvent
from app.models.tenant import Firm

KEYS = (licences.NZ_ADVICE, licences.NZ_DIMS)
FAP_CLASSES = (1, 2, 3)
CLASS_SOURCE = "nz_fap_licence_classes"
COUNSEL = ("Every trade on the advice track waits for the client's answer: the stricter reading of s 432A(2), "
           "until counsel answers question L1")
TIER_NOTE = "Tier 2 ceiling on both tracks is the platform's design, not a rule of the Act"
SETTING = "nz_licence"


class NzLicenceError(ValueError):
    """Why the firm's licences cannot be recorded."""


def is_nz(firm) -> bool:
    return markets.code(getattr(firm, "jurisdiction", None)) == "NZ"


def on_file(firm) -> dict:
    """What the administrator recorded about the licences. Empty where nothing is."""
    return dict((getattr(firm, "settings", None) or {}).get(SETTING) or {})


def _sources(today: date) -> list[dict]:
    out, seen = [], set()
    for key in KEYS:
        for name in licences.NZ_LAW.get(key, ()):
            if name not in seen:
                seen.add(name)
                f = law_figures.get(name, today)
                out.append({"key": name, "label": f.label, "source": f.source, "as_of": f.as_of.isoformat(),
                            "read_on_page": "read on the page" in f.source})
    f = law_figures.get(CLASS_SOURCE, today)
    out.append({"key": CLASS_SOURCE, "label": f.label, "source": f.source, "as_of": f.as_of.isoformat(), "read_on_page": False})
    return out


def prepare(firm: Firm, role, *, held=None, fap_class=None, fsp_number: str | None = None, document: str | None = None,
            reason: str | None = None) -> dict:
    """Every check `record` makes, with nothing written."""
    if not is_nz(firm):
        raise NzLicenceError("New Zealand licences are recorded for a firm in New Zealand.")
    if role != UserRole.ADMIN:
        raise NzLicenceError("The firm's administrator records which licences it holds, from the licence itself.")
    keys = list(dict.fromkeys(str(k).strip().lower() for k in (held or []) if str(k).strip()))
    if bad := [k for k in keys if k not in KEYS]:
        raise NzLicenceError(f"'{bad[0]}' is not a New Zealand licence here. Use {' or '.join(KEYS)}.")
    cls = None
    if fap_class not in (None, ""):
        try:
            cls = int(fap_class)
        except (TypeError, ValueError):
            cls = 0
        if cls not in FAP_CLASSES:
            raise NzLicenceError("A financial advice provider licence is class 1, 2 or 3, as the licence states it.")
        if licences.NZ_ADVICE not in keys:
            raise NzLicenceError("A class is recorded with a financial advice provider licence.")
    fsp = " ".join((fsp_number or "").split()) or None
    if fsp and len(fsp) > 24:
        raise NzLicenceError("Give the FSP number in 24 characters or fewer.")
    doc = " ".join((document or "").split())
    if keys and len(doc) < 5:
        raise NzLicenceError("Name the licence document this is recorded from and where it is filed.")
    if len(doc) > 300:
        raise NzLicenceError("Name the document in 300 characters or fewer.")
    why = " ".join((reason or "").split())
    if len(why) < 5:
        raise NzLicenceError("Give the reason for recording the firm's licences.")
    before = [l.key for l in licences.in_market(firm, "NZ")]
    was = on_file(firm)
    after = {"fap_class": cls, "fsp_number": fsp, "document": doc or None}
    if sorted(before) == sorted(keys) and all(was.get(k) == v for k, v in after.items()):
        raise NzLicenceError("Nothing changes: this is what is on file.")
    return {"held": keys, **after, "reason": why, "before": before, "was": was}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, actor=None, **terms) -> dict:
    p = prepare(firm, role, **terms)
    today = firm_time.today(firm)
    settings = dict(firm.settings or {})
    other = [k for k in (settings.get("licences") or []) if k not in KEYS]
    settings["licences"] = other + p["held"]
    settings[SETTING] = {"fap_class": p["fap_class"], "fsp_number": p["fsp_number"], "document": p["document"],
                         "recorded_by": by, "recorded_on": today.isoformat(), "reason": p["reason"]}
    firm.settings = settings
    flag_modified(firm, "settings")
    session.add(AuditEvent(firm_id=firm.id, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None) or by,
                           event_type="nz_licence.recorded", subject=(firm.name or "Firm")[:200],
                           detail={"held": p["held"], "before": p["before"], "fap_class": p["fap_class"], "document": p["document"],
                                   "reason": p["reason"]}))
    await session.flush()
    return summary(firm)


def summary(firm) -> dict:
    """The firm's New Zealand licences and what is recorded about them. Reads the firm only."""
    today = firm_time.today(firm)
    held = licences.in_market(firm, "NZ")
    filed = on_file(firm)
    return {"applies": is_nz(firm), "as_of": today.isoformat(),
            "licences": [licences.describe(l) for l in held], "held": [l.key for l in held],
            "available": [{"key": k, "name": licences.LICENCES[k].name} for k in KEYS],
            "fap_class": filed.get("fap_class"), "fsp_number": filed.get("fsp_number"), "document": filed.get("document"),
            "recorded_by": filed.get("recorded_by"), "recorded_on": filed.get("recorded_on"),
            "class_source": law_figures.get(CLASS_SOURCE, today).source,
            "ceiling": (c.value if (c := licences.ceiling(firm)) else None),
            "sources": _sources(today), "notes": [COUNSEL, TIER_NOTE]}


async def pack(session: AsyncSession, firm) -> dict:
    """What a New Zealand licence adds to the licence view: the record, each DIMS mandate's five documents and authority,
    the limit breaks with their clocks, and the adviser register."""
    from app.aurea_core import adviser_register, dims_gate, dims_limits

    base = summary(firm)
    register = await adviser_register.overview(session, firm)
    flags = []
    cls = base["fap_class"]
    nominated = sum(1 for p in register["people"] if p.get("kind") == NOMINATED_REPRESENTATIVE and p.get("state") != "expired")
    if cls in (1, 2) and nominated:
        flags.append({"key": "class_and_register", "class": cls, "nominated_representatives": nominated})
    if licences.NZ_ADVICE in base["held"] and cls is None:
        flags.append({"key": "class_not_on_file"})
    return {**base, "flags": flags, "dims": await dims_gate.for_firm(session, firm),
            "limits": await dims_limits.overview(session, firm), "register": register}
