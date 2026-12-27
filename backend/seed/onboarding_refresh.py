"""Top up an existing demo database with the richer onboarding cases.

`seed.run` short-circuits when the demo firm already exists, so a database seeded before
these cases were added will never receive them. This adds only what is missing.

    python -m seed.onboarding_refresh

Safe to run repeatedly — `_acquire_onboard` skips any case whose prospect name is already
present, and the acquired-book batch is guarded too.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.logging import configure_logging, get_logger
from app.models.onboarding import BeneficialOwner, OnboardingCase
from app.models.tenant import Firm

from seed.run import _acquire_onboard

log = get_logger("aurea.seed.onboarding_refresh")

# Cases seeded before registration_type / risk tiers existed. Backfilling only fills
# fields that are still empty, plus created_at and sla_days so SLA state is meaningful.
# Agent output — proposal, screening, screening_log, status — is never touched.
_BACKFILL: dict[str, dict] = {
    "Daniel Okonkwo": {
        "registration_type": "individual",
        "aml_risk_tier": "low", "aml_risk_score": 18.0, "edd_status": "cdd",
        "sla_days": 5, "age_days": 2,          # 2 of 5 days -> on_track
        "intake_extra": {"beneficiary_name": "Amara Okonkwo"},
    },
    "Sokolov Family Trust": {
        "registration_type": "trust",
        "aml_risk_tier": "high", "aml_risk_score": 78.0, "edd_status": "edd_pending",
        "sla_days": 10, "age_days": 8,         # 8 of 10 days -> at_risk
        "intake_extra": {
            "source_of_funds": "Proceeds of 2019 sale of Sokolov Manufacturing OAO",
        },
        "beneficial_owners": [
            ("Viktor Sokolov", 55.0, True, "1962-04-11"),
            ("Anna Sokolov", 45.0, False, "1968-09-02"),
        ],
    },
}


# Track A state and off-platform capture for the scenario cases. These were added after
# the cases existed, and `_acquire_onboard` skips by prospect name — so without this the
# new gates block the very cases seeded to demonstrate a cleared path.
_TRACK_A: dict[str, dict] = {
    "The Ashworth Family": {
        "engagement_type": "discretionary_advisory", "discretion_granted": True,
        "proxy_voting": "firm", "agreement_status": "signed",
        "agreement_envelope_id": "env-ashworth-88213",
        "agreement_sent_days_ago": 3, "agreement_signed_days_ago": 2,
        "ips_days_ago": 2, "held_away": "none_declared",
    },
    "The Brennan Family": {
        "engagement_type": "discretionary_advisory", "discretion_granted": True,
        "agreement_status": "signed", "agreement_envelope_id": "env-brennan-44190",
        "agreement_sent_days_ago": 10, "agreement_signed_days_ago": 9,
        "ips_days_ago": 8,
        "held_away": [("Kiwibank", "cash", 85_000, "Emergency fund — client intends to retain.")],
    },
    # Deliberately mid-flight: engagement set, agreement sent but unsigned.
    "Nakamura Holdings Trust": {
        "engagement_type": "trust_fiduciary", "agreement_status": "sent",
        "agreement_envelope_id": "env-nakamura-71204", "agreement_sent_days_ago": 2,
    },
}


async def _backfill_track_a(s, firm) -> list[str]:
    """Apply Track A state and held-away capture to the scenario cases."""
    from app.models.onboarding import HeldAwayAsset

    now = datetime.now(timezone.utc)
    touched: list[str] = []

    for name, spec in _TRACK_A.items():
        case = (await s.execute(
            select(OnboardingCase).where(
                OnboardingCase.firm_id == firm.id,
                OnboardingCase.prospect_name == name,
            )
        )).scalar_one_or_none()
        if not case:
            continue

        changed: list[str] = []
        for field in ("engagement_type", "discretion_granted", "proxy_voting",
                      "agreement_status", "agreement_envelope_id"):
            if field in spec and getattr(case, field, None) in (None, ""):
                setattr(case, field, spec[field])
                changed.append(field)

        for field, key in (("agreement_sent_at", "agreement_sent_days_ago"),
                           ("agreement_signed_at", "agreement_signed_days_ago"),
                           ("ips_accepted_at", "ips_days_ago")):
            if key in spec and getattr(case, field, None) is None:
                setattr(case, field, now - timedelta(days=spec[key]))
                changed.append(field)
        if "ips_days_ago" in spec and not case.ips_accepted_by:
            case.ips_accepted_by = "sophie.adviser@aurea.demo"

        ha = spec.get("held_away")
        if ha == "none_declared" and not case.held_away_none_declared:
            case.held_away_none_declared = True
            case.held_away_captured_at = now - timedelta(days=3)
            changed.append("held_away:none")
        elif isinstance(ha, list):
            have = {
                a.institution for a in (await s.execute(
                    select(HeldAwayAsset).where(HeldAwayAsset.case_id == case.id)
                    .execution_options(include_withdrawn=True)
                )).scalars().all()
            }
            for institution, acct_type, value, note in ha:
                if institution in have:
                    continue
                s.add(HeldAwayAsset(
                    firm_id=firm.id, case_id=case.id, institution=institution,
                    account_type=acct_type, approx_value=value, currency="NZD",
                    source="client_declared", will_transfer=False, notes=note,
                ))
                case.held_away_captured_at = now - timedelta(days=9)
                changed.append(f"held_away:{institution}")

        if changed:
            touched.append(name)
            log.info("backfill_track_a", name=name, fields=changed)

    return touched


async def _backfill_transfers(s, firm) -> list[str]:
    """Apply the L200 §5 transfer controls to the scenario cases.

    Brennan's ACAT was created before the title fields existed, and Petrenko's third-party
    wire lives in `_gate_scenarios`, which skips a case that already exists — so on any
    database seeded earlier the two newest controls have nothing to demonstrate.
    """
    from app.aurea_core import transfer_controls
    from app.models.onboarding import OnboardingParty, TransferRequest

    now = datetime.now(timezone.utc)
    touched: list[str] = []

    async def case_by_name(name):
        return (await s.execute(
            select(OnboardingCase).where(
                OnboardingCase.firm_id == firm.id,
                OnboardingCase.prospect_name == name,
            )
        )).scalar_one_or_none()

    # Brennan — an incoming ACAT whose title verifies against the parties of record.
    bre = await case_by_name("The Brennan Family")
    if bre:
        acat = (await s.execute(
            select(TransferRequest).where(
                TransferRequest.case_id == bre.id,
                TransferRequest.transfer_type == "acat",
            )
        )).scalars().first()
        if acat and not acat.delivering_account_title:
            acat.delivering_firm = "Jarden Securities"
            acat.delivering_account_title = "BRENNAN ORLA M"
            party_names = [
                p.legal_name for p in (await s.execute(
                    select(OnboardingParty).where(OnboardingParty.case_id == bre.id)
                )).scalars().all()
            ]
            check = transfer_controls.check_title(acat.delivering_account_title, party_names)
            acat.title_match_status = check["status"]
            acat.title_match_note = check["note"]
            touched.append(f"Brennan ACAT title -> {check['status']}")
            log.info("backfill_transfer", case=bre.prospect_name, result=check["status"])

    # Petrenko — a third-party wire with no callback: the imposter-fraud control, unmet.
    pet = await case_by_name("Petrenko Private Office")
    if pet:
        existing = (await s.execute(
            select(TransferRequest.id).where(TransferRequest.case_id == pet.id)
        )).scalars().all()
        if not existing:
            s.add(TransferRequest(
                firm_id=firm.id, case_id=pet.id, transfer_type="wire", direction="in",
                amount=2_400_000, asset_description="Initial funding wire",
                status="pending_review", provider="mock", provider_ref="WIRE-559001",
                custodian=None, initiated_at=now - timedelta(days=1),      # none named: no US custodian on a New Zealand case (B-810)
                is_third_party=True,
            ))
            touched.append("Petrenko third-party wire (no callback)")
            log.info("backfill_transfer", case=pet.prospect_name, added="third_party_wire")

    return touched


async def _backfill_activation(s, firm) -> int:
    """Give approved cases an activation timestamp if they lack one.

    Cycle time is anchored on activated_at. Cases approved before that column existed — or
    seeded with status set directly rather than through act() — have none, so they are
    silently excluded from every cycle-time metric. Falls back to the custodian push date
    where available, since that is when the account actually opened.
    """
    rows = (await s.execute(
        select(OnboardingCase).where(
            OnboardingCase.firm_id == firm.id,
            OnboardingCase.status == "approved",
            OnboardingCase.activated_at.is_(None),
        )
    )).scalars().all()
    for case in rows:
        case.activated_at = case.custodian_push_at or case.created_at
        log.info("backfill_activated_at", name=case.prospect_name,
                 source="custodian_push_at" if case.custodian_push_at else "created_at")
    return len(rows)


async def _backfill(s, firm) -> list[str]:
    """Fill the gaps on cases that predate the richer seed. Returns names touched."""
    now = datetime.now(timezone.utc)
    touched: list[str] = []

    for name, spec in _BACKFILL.items():
        case = (await s.execute(
            select(OnboardingCase).where(
                OnboardingCase.firm_id == firm.id,
                OnboardingCase.prospect_name == name,
            )
        )).scalar_one_or_none()
        if not case:
            continue

        changed = []
        # Only fill what is genuinely empty — never overwrite a real value.
        for field in ("registration_type", "aml_risk_tier", "aml_risk_score", "edd_status"):
            if field in spec and getattr(case, field, None) in (None, ""):
                setattr(case, field, spec[field])
                changed.append(field)

        # Set deliberately so SLA state is demonstrable rather than all-breached.
        if spec.get("sla_days") and case.sla_days != spec["sla_days"]:
            case.sla_days = spec["sla_days"]
            changed.append("sla_days")
        if spec.get("age_days") is not None:
            case.created_at = now - timedelta(days=spec["age_days"])
            changed.append("created_at")

        # Merge intake keys without clobbering anything already captured.
        extra = spec.get("intake_extra") or {}
        if extra:
            intake = dict(case.intake or {})
            added = {k: v for k, v in extra.items() if not intake.get(k)}
            if added:
                intake.update(added)
                case.intake = intake          # reassign so SQLAlchemy sees the JSON change
                changed.append(f"intake({','.join(added)})")

        # Beneficial owners. Existing names are checked once, up front — querying inside
        # the loop lets autoflush surface the row just added and stop the remaining ones.
        wanted_bos = spec.get("beneficial_owners", [])
        if wanted_bos:
            have = set((await s.execute(
                select(BeneficialOwner.legal_name).where(BeneficialOwner.case_id == case.id)
            )).scalars().all())
            for bo_name, pct, control, dob in wanted_bos:
                if bo_name in have:
                    continue
                s.add(BeneficialOwner(firm_id=firm.id, case_id=case.id, legal_name=bo_name,
                                      ownership_pct=pct, is_control_person=control, dob=dob,
                                      address="Geneva, Switzerland"))
                changed.append(f"BO:{bo_name}")

        if changed:
            touched.append(name)
            log.info("backfill_case", name=name, fields=changed)
        else:
            log.info("backfill_skip", name=name, msg="already complete")

    return touched


async def refresh() -> None:
    async with SessionLocal() as s:
        firm = (await s.execute(select(Firm).where(Firm.slug == "demo"))).scalar_one_or_none()
        if not firm:
            log.error("refresh_no_firm", msg="Demo firm not found — run seed.run first")
            return

        before = len((await s.execute(
            select(OnboardingCase.id).where(OnboardingCase.firm_id == firm.id)
        )).scalars().all())

        await _acquire_onboard(s, firm)
        touched = await _backfill(s, firm)
        track_a = await _backfill_track_a(s, firm)
        xfers = await _backfill_transfers(s, firm)
        activated = await _backfill_activation(s, firm)
        await s.commit()
        if touched:
            print(f"\nBackfilled {len(touched)} pre-existing case(s): {', '.join(touched)}")
        if track_a:
            print(f"Applied Track A state to {len(track_a)} case(s): {', '.join(track_a)}")
        if xfers:
            print(f"Applied transfer controls: {'; '.join(xfers)}")
        if activated:
            print(f"Stamped activated_at on {activated} approved case(s) that lacked it.")

        cases = (await s.execute(
            select(OnboardingCase).where(OnboardingCase.firm_id == firm.id)
        )).scalars().all()
        bo_count = len((await s.execute(
            select(BeneficialOwner.id).where(BeneficialOwner.firm_id == firm.id)
        )).scalars().all())

        log.info("refresh_done", added=len(cases) - before, total=len(cases),
                 beneficial_owners=bo_count)

        print(f"\nOnboarding cases: {before} -> {len(cases)}  (+{len(cases) - before})")
        print(f"Beneficial owners: {bo_count}\n")
        print(f"{'prospect':34}{'registration':20}{'tier':8}{'status':10}")
        print("-" * 72)
        for c in sorted(cases, key=lambda x: x.prospect_name):
            print(f"{c.prospect_name:34}{str(c.registration_type or '—'):20}"
                  f"{str(c.aml_risk_tier or '—'):8}{str(c.status):10}")


if __name__ == "__main__":
    configure_logging()
    asyncio.run(refresh())
