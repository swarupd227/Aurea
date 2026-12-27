"""Deepen the New Zealand demonstration firm: licences, tracks, a DIMS file, a custodian and the adviser register (B-803).

    python -m seed.nz_demo_depth_backfill

`seed/run.py` skips a firm that exists, so a deployed database needs this; a fresh one gets the same through
`add()`, which `seed/run.py` calls. It acts on the firm with slug "demo", only where its market is New Zealand and it
is marked a demonstration, and on nothing else.

Everything it writes is invented and says so, the way the Indian demonstration firm's records do: each is recorded by
"Demonstration data", and each document it names begins "Demonstration ... (invented)". No licence, agreement,
authority or custody paper was read. It goes through the same modules a person's record goes through, so each record
carries its own audit event or ledger entry, and one summary event (`seed.nz_demo_depth`) says what a run added.

What it adds, each only where nothing is on file already, so a person's record is never replaced:

  1. Both licences (advice and DIMS), with the financial advice provider class recorded as 3, because the register
     below holds a nominated representative. No FSP number is invented: it reads not on file.
  2. The firm's own custodian setting, an invented name that is no real company's.
  3. Every active mandate on a track, recorded in the capacity register from an invented agreement: the three named in
     DIMS_MANDATES on the DIMS track, every other on the advice track. A mandate's type is the administrator's and is
     not changed, so some advice-track mandates still read "discretionary" as a type.
  4. For each DIMS mandate, its five: the client agreement, the investment proposal and the service disclosure
     statement on the consent registry for its household, a written investment authority, and the custodian as a body
     corporate other than the licensee. The authority's limits are invented from the mandate's model: the model's own
     asset types, each allowed up to its target plus 15 points. Whether the book stands inside them is whatever the
     book is; nothing is adjusted to fit.
  5. The adviser register: each adviser as a financial adviser, and the first paraplanner as a nominated representative
     with a scope. No FSP number is invented for a person either.
  6. The custodian's account for a seeded onboarding case that already reads as opened with a reference and no record
     behind it (B-751), from an invented confirmation, keeping the reference and the day it carries.
  7. B-813: the Chen family's KiwiSaver rates (3% is only a temporary reduction, and none is recorded) and the title
     registration dates of their two properties, as invented figures, through the tax inputs' own recorder.

What it does not do: it answers no client's pending trades, approves nothing, places nothing, deletes nothing, edits
no earlier record, renames no account's custodian, and says nothing about whether the firm complies. An open rebalance
proposal on a mandate that is now on the DIMS track was sized before its authority existed, so approving it places
nothing and asks for a rerun (`investment_authority.moved_on`).

Idempotent: a second run finds everything on file and writes nothing, not even the summary event.
"""
from __future__ import annotations

import asyncio
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.aurea_core import (adviser_register, capacity_register, consents, dims_gate, firm_time, investment_authority, licences, markets,
                            nz_custody, nz_licence, nz_tax_inputs)
from app.core.db import SessionLocal
from app.core.logging import configure_logging, get_logger
from app.models.adviser_register import FINANCIAL_ADVISER, NOMINATED_REPRESENTATIVE
from app.models.capacity_register import CapacityRecord
from app.models.consent_registry import ConsentRecord
from app.models.enums import AssetClass, UserRole
from app.models.graph import Household, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.onboarding import OnboardingCase
from app.models.portfolio import TargetAllocation
from app.models.tenant import Firm

log = get_logger("aurea.seed.nz_demo_depth_backfill")

SLUG = "demo"
BY = "Demonstration data"
SIGNED = date(2026, 4, 1)
CUSTODIAN = "Demonstration Custody Limited (invented)"
PLATFORM = "Demonstration wrap platform (invented)"
FAP_CLASS = 3
# The few on the DIMS track, by the names the seed gives them. Every other active mandate goes on the advice track.
DIMS_MANDATES = ("Chen Family Trust — Balanced", "The Müller Family — Balanced", "Whetu Trust — Balanced")
DIMS_KINDS = tuple(kind for _key, _label, kind, _figure in dims_gate.ITEMS if kind)
HEADROOM = 0.15
NR_SCOPE_CLASSES = ["fixed_income", "multi_asset"]
NR_SCOPE = "Demonstration scope (invented): fixed interest and diversified funds only, within the firm's approved list"
# B-813: the seeded Chen family, as invented figures. A person not found, or a figure already changed, is left.
CHEN_RATES = {"Wei Chen": 0.04, "Mei Chen": 0.035}
CHEN_TITLES = {"12 Harbour View Tce, Auckland": "2025-02-28", "47 Lakeside Dr, Queenstown": "2017-02-10"}
TAX_DOCUMENT = "Demonstration data (invented): no KiwiSaver statement or record of title was read"


def invented(what: str, of: str | None = None) -> str:
    return (f"Demonstration {what} (invented)" + (f": {of}" if of else ""))[:300]


def applies(firm: Firm | None) -> bool:
    return (firm is not None and markets.code(firm.jurisdiction) == "NZ" and bool((firm.settings or {}).get("demonstration")))


async def _licences(s: AsyncSession, firm: Firm, out: dict) -> None:
    if licences.in_market(firm, "NZ"):
        return
    await nz_licence.record(s, firm, UserRole.ADMIN, by=BY, held=[licences.NZ_ADVICE, licences.NZ_DIMS], fap_class=FAP_CLASS,
                            document=invented("licence record", "no licence was read"),
                            reason="Demonstration data: the firm is shown holding an advice and a DIMS licence")
    out["licences"] = [licences.NZ_ADVICE, licences.NZ_DIMS]


async def _custodian_setting(s: AsyncSession, firm: Firm, out: dict) -> None:
    if (firm.settings or {}).get("default_custodian"):
        return
    firm.settings = {**(firm.settings or {}), "default_custodian": CUSTODIAN}
    flag_modified(firm, "settings")
    s.add(AuditEvent(firm_id=firm.id, actor_id=None, actor_email=BY, event_type="seed.nz_demo_custodian_set", subject=(firm.name or "Firm")[:200],
                     detail={"default_custodian": CUSTODIAN, "invented": True}))
    await s.flush()
    out["custodian_setting"] = CUSTODIAN


async def _tracks(s: AsyncSession, firm: Firm, mandates: list[Mandate], out: dict) -> None:
    have = set((await s.execute(select(CapacityRecord.mandate_id).where(CapacityRecord.firm_id == firm.id))).scalars().all())
    held = {l.key for l in licences.held(firm)}
    for m in mandates:
        if m.id in have:
            continue
        track = licences.NZ_DIMS if m.name in DIMS_MANDATES else licences.NZ_ADVICE
        if track not in held:
            out["left"].append(f"{m.name}: the firm does not hold {track}")
            continue
        await capacity_register.record(s, firm, UserRole.COMPLIANCE, by=BY, mandate_id=m.id, capacity=track, agreement_signed_on=SIGNED,
                                       document=invented("agreement", m.name))
        out["tracks"][track] += 1


async def _authority_terms(s: AsyncSession, firm: Firm, mandate: Mandate) -> dict:
    """Invented limits from the mandate's model: its own asset types, each up to its target plus HEADROOM."""
    targets: dict[str, float] = {}
    if mandate.model_portfolio_id:
        for cls, weight in (await s.execute(select(TargetAllocation.asset_class, TargetAllocation.target_weight).where(
                TargetAllocation.firm_id == firm.id, TargetAllocation.model_id == mandate.model_portfolio_id))).all():
            key = str(getattr(cls, "value", cls))
            if key != AssetClass.CASH.value:
                targets[key] = targets.get(key, 0.0) + float(weight)
    if not targets:
        return {"investment_types": [c.value for c in AssetClass if c != AssetClass.CASH], "limits": {"equity": {"max": 0.9}}}
    return {"investment_types": sorted(targets),
            "limits": {c: {"max": min(1.0, round(w + HEADROOM, 2))} for c, w in sorted(targets.items())}}


async def _dims_files(s: AsyncSession, firm: Firm, mandates: list[Mandate], out: dict) -> None:
    for m in mandates:
        if not dims_gate.on_dims_track(firm, m):
            continue
        household = await dims_gate.household_of(s, m)
        if household is None:
            out["left"].append(f"{m.name}: no household, so its DIMS documents have nowhere to be recorded")
            continue
        rows = list((await s.execute(select(ConsentRecord).where(ConsentRecord.firm_id == firm.id,
                                                                 ConsentRecord.household_id == household.id))).scalars().all())
        standing = consents.standing(rows)
        for kind in DIMS_KINDS:
            if kind in standing:      # granted or withdrawn: a person's record either way
                continue
            await consents.record(s, firm.id, by=BY, case_id=None, household_id=household.id, kind=kind, status="granted",
                                  given_by=household.name, method="signed_form", evidence=invented("document", consents.LABELS[kind]),
                                  given_on=SIGNED)
            out["dims_documents"] += 1
        if await investment_authority.in_force(s, m.id) is None:
            await investment_authority.record(s, firm, UserRole.PORTFOLIO_TEAM, by=BY, mandate_id=m.id, granted_on=SIGNED,
                                              document=invented("investment authority", m.name), **await _authority_terms(s, firm, m))
            out["authorities"] += 1
        if await dims_gate.custodian_in_force(s, m.id) is None:
            await dims_gate.record_custodian(s, firm, UserRole.OPERATIONS, by=BY, mandate_id=m.id, name=CUSTODIAN, appointed_on=SIGNED,
                                             document=invented("custody agreement", m.name), body_corporate=True, is_licensee=False,
                                             associated=False)
            out["dims_custodians"] += 1


async def _register(s: AsyncSession, firm: Firm, out: dict) -> None:
    people = (await s.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True),
                                                 User.role.in_((UserRole.ADVISER, UserRole.PARAPLANNER)))
                              .order_by(User.email, User.id))).scalars().all()
    nominated = any(r.kind == NOMINATED_REPRESENTATIVE for r in [await adviser_register.in_force(s, u.id) for u in people] if r is not None)
    for u in people:
        if await adviser_register.in_force(s, u.id) is not None:
            continue
        if u.role == UserRole.ADVISER:
            title = u.title or "Financial Adviser"
            await adviser_register.record(s, firm, UserRole.COMPLIANCE, by=BY, user_id=u.id, kind=FINANCIAL_ADVISER, title=title,
                                          document=invented("engagement record", u.full_name))
            out["financial_advisers"] += 1
        elif not nominated:
            title = u.title if u.title and not any(w in u.title.lower() for w in adviser_register.ADVISER_WORDS) else "Client Service Associate"
            await adviser_register.record(s, firm, UserRole.COMPLIANCE, by=BY, user_id=u.id, kind=NOMINATED_REPRESENTATIVE, title=title,
                                          effective_on=SIGNED, scope_classes=NR_SCOPE_CLASSES, scope=NR_SCOPE,
                                          document=invented("nomination record", u.full_name))
            nominated = True
            out["nominated_representatives"] += 1


async def _custodian_accounts(s: AsyncSession, firm: Firm, out: dict) -> None:
    cases = (await s.execute(select(OnboardingCase).where(
        OnboardingCase.firm_id == firm.id, OnboardingCase.status == "approved", OnboardingCase.custodian_push_status == "active")
        .order_by(OnboardingCase.created_at, OnboardingCase.id))).scalars().all()
    for case in cases:
        if not case.activated_at or not case.custodian_account_id or not case.custodian_push_at:
            continue
        if await nz_custody.in_force(s, case.id) is not None:
            continue
        named = (case.custodian_name or "").strip()
        if named and named.lower() not in nz_custody.STAND_INS:
            continue      # a custodian somebody named: theirs to record, not this script's
        on_dims = dims_gate.on_dims_track(firm, await nz_custody.mandate_of(s, firm, case))
        try:
            await nz_custody.record(s, firm, UserRole.OPERATIONS, by=BY, case_id=case.id, custodian=None if on_dims else CUSTODIAN,
                                    platform=PLATFORM, account_reference=case.custodian_account_id,
                                    opened_on=firm_time.today(firm, case.custodian_push_at),
                                    document=invented("account confirmation", case.prospect_name))
        except nz_custody.CustodyError as exc:
            out["left"].append(f"{case.prospect_name}: {exc}")
            continue
        out["custodian_accounts"] += 1


async def _chen(s: AsyncSession, firm: Firm, out: dict) -> None:
    """B-813. Only the seeded figures are replaced: 3% with no temporary reduction recorded, and a property the seed
    gave an acquisition date and no title registration date."""
    household = (await s.execute(select(Household).where(Household.firm_id == firm.id, Household.name == "The Chen Family"))).scalars().first()
    if household is None:
        return
    for person in (await s.execute(select(Person).where(Person.firm_id == firm.id, Person.household_id == household.id)
                                   .order_by(Person.full_name, Person.id))).scalars().all():
        profile = person.profile or {}
        tax = profile.get("tax") or {}
        terms: dict = {}
        if person.full_name in CHEN_RATES and tax.get("kiwisaver_rate") == 0.03 and not tax.get("kiwisaver_temporary_reduction"):
            terms["kiwisaver_rate"] = CHEN_RATES[person.full_name]
        titles = [{"address": p["address"], "title_registered_on": CHEN_TITLES[p["address"]]} for p in (profile.get("properties") or [])
                  if p.get("address") in CHEN_TITLES and not p.get("title_registered_on")]
        if titles:
            terms["properties"] = titles
        if not terms:
            continue
        try:
            await nz_tax_inputs.record(s, firm, UserRole.ADVISER, by=BY, person_id=person.id, source_document=TAX_DOCUMENT, **terms)
        except nz_tax_inputs.NzTaxInputError as exc:
            out["left"].append(f"{person.full_name}: {exc}")
            continue
        out["tax_inputs"] += 1


def _empty() -> dict:
    return {"licences": [], "custodian_setting": None, "tracks": {licences.NZ_ADVICE: 0, licences.NZ_DIMS: 0}, "dims_documents": 0,
            "authorities": 0, "dims_custodians": 0, "financial_advisers": 0, "nominated_representatives": 0, "custodian_accounts": 0,
            "tax_inputs": 0, "left": []}


def changed(out: dict) -> bool:
    return bool(out["licences"] or out["custodian_setting"] or sum(out["tracks"].values()) or out["dims_documents"] or out["authorities"]
                or out["dims_custodians"] or out["financial_advisers"] or out["nominated_representatives"] or out["custodian_accounts"]
                or out["tax_inputs"])


async def add(session: AsyncSession, firm: Firm) -> dict:
    """Deepen one firm. Returns what was added; all zero where everything was on file, or the firm is not the New Zealand
    demonstration firm."""
    out = _empty()
    if not applies(firm):
        return out
    await _licences(session, firm, out)
    await _custodian_setting(session, firm, out)
    mandates = list((await session.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.is_active.is_(True))
                                           .order_by(Mandate.name, Mandate.id))).scalars().all())
    await _tracks(session, firm, mandates, out)
    await _dims_files(session, firm, mandates, out)
    await _register(session, firm, out)
    await _custodian_accounts(session, firm, out)
    await _chen(session, firm, out)
    if changed(out):
        session.add(AuditEvent(firm_id=firm.id, actor_id=None, actor_email=BY, event_type="seed.nz_demo_depth",
                               subject=(firm.name or "Firm")[:200], detail={**out, "invented": True}))
    await session.flush()
    return out


async def apply(session: AsyncSession) -> dict:
    firm = (await session.execute(select(Firm).where(Firm.slug == SLUG))).scalar_one_or_none()
    return await add(session, firm) if firm is not None else _empty()


async def state(session: AsyncSession, firm: Firm) -> dict:
    """What the firm looks like now, as counts, for the run's last line and for the suite."""
    mandates = (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.is_active.is_(True)))).scalars().all()
    recorded = set((await session.execute(select(CapacityRecord.mandate_id).where(CapacityRecord.firm_id == firm.id))).scalars().all())
    by_track = {licences.NZ_ADVICE: 0, licences.NZ_DIMS: 0, "none": 0}
    for m in mandates:
        track = licences.track_for(firm, m)
        by_track[track.key if track and m.id in recorded else "none"] += 1
    gates = await dims_gate.for_firm(session, firm)
    register = await adviser_register.overview(session, firm)
    return {"licences": [l.key for l in licences.in_market(firm, "NZ")], "mandates": len(mandates), "by_track": by_track,
            "dims_open": sum(1 for g in gates if g["open"]), "dims_not_open": sum(1 for g in gates if not g["open"]),
            "default_custodian": (firm.settings or {}).get("default_custodian"), "register": register.get("counts")}


async def backfill() -> None:
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == SLUG))).scalar_one_or_none()
        if not applies(firm):
            print("\nNo New Zealand demonstration firm with slug 'demo' here. Nothing to do.\n")
            return
        out = await add(s, firm)
        await s.commit()
        print(f"\nAdded: {out}")
        print(f"The firm now: {await state(s, firm)}\n")


if __name__ == "__main__":
    configure_logging()
    asyncio.run(backfill())
