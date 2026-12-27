"""New Zealand's adviser register: who is a financial adviser and who is a nominated representative, as a person
recorded it (B-730).

Under the FMC Act 2013 a person gives regulated financial advice to retail clients as a financial advice provider, as a
financial adviser engaged by one, or as a nominated representative (s 431F), and nobody holds out as one of those
where it is not the case (s 431G). A nominated representative is nominated by
the provider (s 431T), the provider keeps a record of the nomination (FMC Regulations 2014 reg 229M: the name, any
interposed persons, the day it takes effect, an expiry date and the day it expired), and gives advice only within the
nature and scope the provider set (s 431R). The citations are `law_figures`.

Compliance or a branch leader records each person from the document: the kind, the title clients are shown, a financial
adviser's FSP number if it is on the document, and for a nominated representative the nomination and its scope, as
asset classes they may advise on with the provider's own words. Added and never edited: a change is a new version and
the highest stands. Nothing here is worked out from what a person has done, and not on the register does not mean not
registered anywhere: it means nothing is recorded here.

What it enforces. A nominated representative whose nomination has expired, who has no scope on record, or whose scope
leaves out an asset class a proposal buys, cannot approve that book-moving proposal: `runtime.decide` refuses and names
the scope. A financial adviser is not held by a scope. A person not on the register is shown as not on the register and
is not blocked, because a register nobody has filled in yet would otherwise stop the whole firm.

What it shows. A client reads their adviser's recorded title (`client_view.adviser_for`), so a nominated representative
is not shown as a financial adviser. Nothing here says the firm complies.
"""
from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, law_figures, markets
from app.core import decision_rights
from app.core.db import utcnow
from app.models.adviser_register import FINANCIAL_ADVISER, KINDS, NOMINATED_REPRESENTATIVE, AdviserRegistration
from app.models.enums import AssetClass, UserRole
from app.models.identity import AuditEvent, User
from app.models.tenant import Firm

RECORDERS = frozenset({UserRole.COMPLIANCE, UserRole.BRANCH_LEADER})
REFUSED_ROLE = "Compliance or a branch leader records the adviser register, from the engagement or nomination document."
ADVISING_ROLES = frozenset({UserRole.ADVISER, UserRole.PARAPLANNER})
LABELS = {FINANCIAL_ADVISER: "Financial adviser", NOMINATED_REPRESENTATIVE: "Nominated representative"}
CLASSES = tuple(c.value for c in AssetClass if c != AssetClass.CASH)
CITATION = "FMC Act 2013 ss 431F, 431G, 431R, 431T; FMC Regulations 2014 reg 229M"
SOURCES = ("nz_fmc_who_may_advise", "nz_nominated_representative", "nz_nominated_representative_scope", "nz_holding_out")
# Titles that say "financial adviser" of a person recorded as a nominated representative are refused: the title is what
# a client reads, and it must not say more than the record does (s 431G, holding out).
ADVISER_WORDS = ("financial adviser", "financial advisor")


class RegisterError(ValueError):
    """Why this cannot be recorded."""


def applies(firm) -> bool:
    return markets.code(getattr(firm, "jurisdiction", None)) == "NZ"


async def standing(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, AdviserRegistration]:
    """Each person's record in force: the highest version."""
    out: dict[uuid.UUID, AdviserRegistration] = {}
    for r in (await session.execute(select(AdviserRegistration).where(AdviserRegistration.firm_id == firm_id)
                                    .order_by(AdviserRegistration.version))).scalars().all():
        out[r.user_id] = r
    return out


async def in_force(session: AsyncSession, user_id: uuid.UUID) -> AdviserRegistration | None:
    return (await session.execute(select(AdviserRegistration).where(AdviserRegistration.user_id == user_id)
                                  .order_by(AdviserRegistration.version.desc()).limit(1))).scalars().first()


def state_of(r: AdviserRegistration, today: date) -> str:
    """current, not_yet (a nomination whose day has not come), or expired."""
    if r.kind != NOMINATED_REPRESENTATIVE:
        return "current"
    if r.expired_on and r.expired_on <= today:
        return "expired"
    if r.expires_on and r.expires_on < today:
        return "expired"
    if r.effective_on and r.effective_on > today:
        return "not_yet"
    return "current"


def view(r: AdviserRegistration, user: User | None, today: date) -> dict:
    return {"user_id": str(r.user_id), "name": user.full_name if user else None, "email": user.email if user else None,
            "role": str(getattr(user.role, "value", user.role)) if user else None, "on_register": True,
            "version": r.version, "kind": r.kind, "kind_label": LABELS[r.kind], "title": r.title, "fsp_number": r.fsp_number,
            "effective_on": r.effective_on.isoformat() if r.effective_on else None,
            "expires_on": r.expires_on.isoformat() if r.expires_on else None,
            "expired_on": r.expired_on.isoformat() if r.expired_on else None, "interposed": r.interposed,
            "scope_classes": list(r.scope_classes or []), "scope": r.scope, "document": r.document, "reason": r.reason,
            "recorded_by": r.recorded_by, "state": state_of(r, today)}


async def overview(session: AsyncSession, firm: Firm) -> dict:
    """Everyone who advises for the firm, with what is recorded, and those with nothing recorded."""
    today = firm_time.today(firm)
    if not applies(firm):
        return {"applies": False, "as_of": today.isoformat(), "people": [], "counts": {}, "citation": CITATION}
    stands = await standing(session, firm.id)
    users = (await session.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True))
                                   .order_by(User.full_name, User.id))).scalars().all()
    people = []
    for u in users:
        r = stands.get(u.id)
        if r is not None:
            people.append(view(r, u, today))
        elif u.role in ADVISING_ROLES:
            people.append({"user_id": str(u.id), "name": u.full_name, "email": u.email, "role": str(getattr(u.role, "value", u.role)),
                           "on_register": False, "kind": None, "kind_label": None, "title": None, "state": "not_on_register",
                           "scope_classes": []})
    counts = {"financial_advisers": sum(1 for p in people if p["kind"] == FINANCIAL_ADVISER),
              "nominated_representatives": sum(1 for p in people if p["kind"] == NOMINATED_REPRESENTATIVE),
              "not_on_register": sum(1 for p in people if not p["on_register"]),
              "expired": sum(1 for p in people if p["state"] == "expired")}
    return {"applies": True, "as_of": today.isoformat(), "people": people, "counts": counts, "citation": CITATION,
            "classes": list(CLASSES), "sources": [law_figures.get(k, today).source for k in SOURCES]}


async def shown_title(session: AsyncSession, firm: Firm, user: User) -> str | None:
    """The title a client is shown: the register's where one is recorded for a New Zealand firm, else the person's own."""
    if applies(firm):
        r = await in_force(session, user.id)
        if r is not None:
            return r.title
    return user.title


# ── What a nominated representative may approve ──────────────────────────────────────────────────────────────────────

def _bought_classes(rec, changed: dict | None) -> set[str]:
    payload = changed if changed is not None and "order_set" in changed else {**(rec.payload or {}), **(rec.modified_payload or {})}
    return {str(o.get("asset_class")) for o in (payload.get("order_set") or [])
            if str(o.get("side", "")).lower() == "buy" and o.get("asset_class") and o.get("asset_class") != AssetClass.CASH.value}


async def refusal(session: AsyncSession, firm: Firm, rec, *, user_id, changed: dict | None = None) -> str | None:
    """Why this person may not approve this book-moving proposal (`runtime.decide`), or None. Only a person recorded as
    a nominated representative is ever held."""
    if not applies(firm) or user_id is None or not decision_rights.moves_the_book(rec.agent_key):
        return None
    r = await in_force(session, user_id)
    if r is None or r.kind != NOMINATED_REPRESENTATIVE:
        return None
    today = firm_time.today(firm)
    state = state_of(r, today)
    if state == "expired":
        return (f"Your nomination as a nominated representative is recorded as expired on "
                f"{(r.expired_on or r.expires_on).isoformat()}, so this is not yours to approve. Compliance records a new "
                f"nomination from its document ({CITATION}).")
    if state == "not_yet":
        return (f"Your nomination as a nominated representative takes effect on {r.effective_on.isoformat()}, so this is not "
                f"yours to approve yet ({CITATION}).")
    allowed = set(r.scope_classes or [])
    if not allowed:
        return ("No scope is on record for your nomination, and a nominated representative advises only within the scope "
                f"the provider set. Compliance records it from the nomination ({CITATION}).")
    outside = sorted(_bought_classes(rec, changed) - allowed)
    if outside:
        return (f"This buys {', '.join(c.replace('_', ' ') for c in outside)}, which is outside the scope recorded for your "
                f"nomination ({', '.join(c.replace('_', ' ') for c in sorted(allowed))}). A financial adviser, or someone "
                f"whose scope covers it, decides it ({CITATION}).")
    return None


# ── Recording, from the document ─────────────────────────────────────────────────────────────────────────────────────

def _day(value, what: str, *, required: bool = False) -> date | None:
    if value in (None, ""):
        if required:
            raise RegisterError(f"Give {what}, as YYYY-MM-DD.")
        return None
    try:
        return value if isinstance(value, date) else date.fromisoformat(str(value).strip())
    except ValueError:
        raise RegisterError(f"Give {what}, as YYYY-MM-DD.")


async def prepare(session: AsyncSession, firm: Firm, role, *, user_id=None, kind: str | None = None, title: str | None = None,
                  fsp_number: str | None = None, effective_on=None, expires_on=None, expired_on=None, interposed: str | None = None,
                  scope_classes=None, scope: str | None = None, document: str | None = None, reason: str | None = None) -> dict:
    """Every check `record` makes, with nothing written."""
    if not applies(firm):
        raise RegisterError("The adviser register is kept for a firm in New Zealand.")
    if role not in RECORDERS:
        raise RegisterError(REFUSED_ROLE)
    try:
        uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    except ValueError:
        raise RegisterError("Give the person, from read_adviser_register.")
    user = await session.get(User, uid)
    if user is None or user.firm_id != firm.id or user.role in (UserRole.CLIENT, UserRole.SUPERADMIN):
        raise RegisterError("Person not found among this firm's people.")
    k = str(kind or "").strip().lower()
    if k not in KINDS:
        raise RegisterError("Say what the document records: financial_adviser or nominated_representative.")
    shown = " ".join((title or "").split())
    if len(shown) < 3:
        raise RegisterError("Give the title clients are shown, as the firm uses it.")
    if len(shown) > 120:
        raise RegisterError("Give the title in 120 characters or fewer.")
    if k == NOMINATED_REPRESENTATIVE and any(w in shown.lower() for w in ADVISER_WORDS):
        raise RegisterError("A nominated representative is not shown to clients as a financial adviser. Give the title the firm "
                            "uses for a nominated representative.")
    doc = " ".join((document or "").split())
    if len(doc) < 5:
        raise RegisterError("Name the document this is recorded from and where it is filed.")
    if len(doc) > 300:
        raise RegisterError("Name the document in 300 characters or fewer.")
    fsp = " ".join((fsp_number or "").split()) or None
    if fsp and len(fsp) > 24:
        raise RegisterError("Give the FSP number in 24 characters or fewer.")
    today = firm_time.today(firm)
    starts = _day(effective_on, "the day the nomination takes effect", required=k == NOMINATED_REPRESENTATIVE)
    ends, ended = _day(expires_on, "the nomination's expiry date"), _day(expired_on, "the day the nomination expired")
    classes = list(dict.fromkeys(str(c).strip().lower() for c in (scope_classes or []) if str(c).strip()))
    words = " ".join((scope or "").split()) or None
    between = " ".join((interposed or "").split()) or None
    if k == FINANCIAL_ADVISER:
        if ends or ended or classes or words or between:
            raise RegisterError("A nomination's dates, interposed persons and scope are recorded for a nominated representative only.")
    else:
        if fsp:
            raise RegisterError("An FSP number is recorded for a financial adviser. A nominated representative is not registered in their own name.")
        if bad := [c for c in classes if c not in CLASSES]:
            raise RegisterError(f"'{bad[0]}' is not an asset class here. Use one of {', '.join(CLASSES)}.")
        if ended is None and not classes:
            raise RegisterError("Give the asset classes the nomination lets this person advise on (scope_classes), as the provider set them.")
        if ended is None and (words is None or len(words) < 5):
            raise RegisterError("Give the scope in the provider's own words, as the nomination states it.")
        if ends and ends < starts:
            raise RegisterError("The expiry date is before the nomination takes effect.")
        if ended and ended < starts:
            raise RegisterError("The nomination cannot have expired before it took effect.")
        if ended and ended > today:
            raise RegisterError("The day a nomination expired cannot be in the future. Record an expiry date instead.")
    why = " ".join((reason or "").split()) or None
    before = await in_force(session, user.id)
    terms = {"kind": k, "title": shown, "fsp_number": fsp, "effective_on": starts, "expires_on": ends, "expired_on": ended,
             "interposed": between, "scope_classes": classes, "scope": words, "document": doc}
    if before is not None:
        if why is None:
            raise RegisterError(f"{user.full_name} is already on the register: say why this replaces what is recorded.")
        if all(getattr(before, f) == v or (f == "scope_classes" and list(before.scope_classes or []) == v) for f, v in terms.items()):
            raise RegisterError("Nothing changes: this is already on the register.")
    return {"user": user, **terms, "reason": why, "before": before}


async def record(session: AsyncSession, firm: Firm, role, *, by: str, actor=None, **terms) -> dict:
    p = await prepare(session, firm, role, **terms)
    user = p["user"]
    # Under a lock on the person, so two recordings cannot take the same version.
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    version = ((await session.execute(select(func.max(AdviserRegistration.version)).where(
        AdviserRegistration.user_id == user.id))).scalar() or 0) + 1
    row = AdviserRegistration(created_at=utcnow(), firm_id=firm.id, user_id=user.id, version=version, kind=p["kind"], title=p["title"],
                              fsp_number=p["fsp_number"], effective_on=p["effective_on"], expires_on=p["expires_on"],
                              expired_on=p["expired_on"], interposed=p["interposed"], scope_classes=p["scope_classes"], scope=p["scope"],
                              document=p["document"], reason=p["reason"], recorded_by=by)
    session.add(row)
    session.add(AuditEvent(firm_id=firm.id, actor_id=getattr(actor, "id", None), actor_email=getattr(actor, "email", None) or by,
                           event_type="adviser_register.recorded", subject=user.full_name[:200],
                           detail={"user_id": str(user.id), "version": version, "kind": row.kind, "title": row.title,
                                   "scope_classes": row.scope_classes, "document": row.document, "reason": row.reason,
                                   "effective_on": row.effective_on.isoformat() if row.effective_on else None,
                                   "expires_on": row.expires_on.isoformat() if row.expires_on else None,
                                   "expired_on": row.expired_on.isoformat() if row.expired_on else None}))
    await session.flush()
    return await overview(session, firm)
