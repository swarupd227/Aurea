"""Prove evidence is withdrawn, never deleted (B-603): a removal keeps the row with who, when and why, needs a reason,
writes a ledger entry with no personal detail, and every reader sees exactly what it saw when the row was deleted.
An autonomy policy taken off (B-623), from the admin route or the conversation's tool, goes the same way, and is on the
audit log with what it was.

The readers are proved by parity: one world is built three times, with the row present, hard-deleted (as before) and
withdrawn, and each reader must answer the deleted and withdrawn worlds alike, and differently from the present one.

Runs against throwaway SQLite databases.

    python -m tests.verify_no_hard_deletes
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import sys
import uuid
from datetime import date, datetime
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.api import account_registration, admin as admin_api, canvas, onboarding, vault
from app.api.withdrawals import WithdrawalIn
from app.aurea_core import (
    aml_review, aml_risk, balance_sheet, client_file, compliance_artefacts, consents, document_matrix, estate_register,
    identity_checks, india_onboarding, india_scoreboard, kyc_india, kyc_registry, nomination_audit, nominations, pep,
    pre_advice, registration, screening_lists, survivor, transfer_file, trust_owners, withdrawal,
)
from app.core.db import Base, utcnow
from app.core.read_once import read_once
from app.models.aml_review import ScreeningDecision
from app.models.enums import AgentKey, AutonomyTier, MandateType, PartyRole, UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Account, AccountBeneficiary, Household, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.kyc import KycRecord
from app.models.onboarding import DisclosureDelivery, HeldAwayAsset, OnboardingCase, OnboardingParty
from app.models.tenant import AutonomyPolicy, Firm
from app.models.vault import ClientDocument
from app.provenance import ledger, policy as tier_policy

PASS, FAIL = [], []
ENGINES = []      # disposed at the end whatever happens: an open aiosqlite thread keeps a failed run alive


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f": got {got}, want {want}"))


def uid(name: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_DNS, name)


# The row taken off in each table, and the one beside it that stays.
GONE = {OnboardingParty: uid("party-gone"), DisclosureDelivery: uid("delivery-gone"), HeldAwayAsset: uid("asset-gone"),
        ClientDocument: uid("doc-gone"), AccountBeneficiary: uid("nominee-gone")}
FIRM, CASE, HOUSEHOLD, ACCOUNT, MANDATE, PERSON = (uid(n) for n in ("firm", "case", "household", "account", "mandate", "person"))


async def build(s) -> None:
    s.add(Firm(id=FIRM, name="T", slug="t", base_currency="INR", jurisdiction="IN", settings={}))
    await s.flush()
    for key, role, person in (("adviser", UserRole.ADVISER, None), ("compliance", UserRole.COMPLIANCE, None),
                              ("client", UserRole.CLIENT, PERSON)):
        s.add(User(id=uid(key), firm_id=FIRM, email=f"{key}@t", full_name=key, role=role, hashed_password="x", person_id=person))
    s.add(Household(id=HOUSEHOLD, firm_id=FIRM, name="Rao household"))
    s.add(Person(id=PERSON, firm_id=FIRM, household_id=HOUSEHOLD, full_name="Asha Rao", date_of_birth=date(1980, 1, 1)))
    s.add(Person(id=uid("spouse"), firm_id=FIRM, household_id=HOUSEHOLD, full_name="Ravi Rao", date_of_birth=date(1978, 3, 3)))
    s.add(Mandate(id=MANDATE, firm_id=FIRM, person_id=PERSON, name="Asha mandate", mandate_type="advisory"))
    s.add(Account(id=ACCOUNT, firm_id=FIRM, mandate_id=MANDATE, name="Asha demat", custodian="NSDL", registration_type="individual"))
    s.add(OnboardingCase(id=CASE, firm_id=FIRM, prospect_name="Asha Trust", registration_type="trust", is_entity=True,
                         engagement_type="advisory", intake={}, materialized={"household_id": str(HOUSEHOLD)}))
    await s.flush()
    s.add(OnboardingParty(id=uid("party-kept"), firm_id=FIRM, case_id=CASE, role=PartyRole.OWNER, legal_name="Asha Rao",
                          dob="1980-01-01", screening_status="clear", screened_at=utcnow()))
    s.add(OnboardingParty(id=GONE[OnboardingParty], firm_id=FIRM, case_id=CASE, role=PartyRole.TRUSTEE, legal_name="Vikram Sen",
                          dob="1970-02-02", screening_status="potential_match", screened_at=utcnow(),
                          screening_hits=[{"category": "pep", "matched_name": "Vikram Sen", "detail": "Invented listing"}]))
    await s.flush()
    for kind, decision, by in (("disposition", "true_match", "adviser@t"), ("confirmation", "confirmed", "compliance@t")):
        s.add(ScreeningDecision(id=uid(kind), firm_id=FIRM, case_id=CASE, party_id=GONE[OnboardingParty], hit_key="pep:Vikram Sen",
                                category="pep", kind=kind, decision=decision, rationale="Invented", decided_by=by,
                                decided_by_role="compliance"))
    # Identity on file for the holder who stays and none for the one taken off, and a deed that names them a trustee.
    s.add(KycRecord(id=uid("kyc"), firm_id=FIRM, case_id=CASE, party_name="Asha Rao", kra_status="validated", id_proof_kind="passport",
                    id_proof_valid_to=date(2035, 1, 1), document="Invented KYC", recorded_by="adviser@t"))
    s.add(KycRecord(id=uid("kyc-trust"), firm_id=FIRM, case_id=CASE, party_name="Asha Trust", structure="trust",
                    beneficial_owners=[{"name": "Vikram Sen", "role": "trustee"}], document="Invented deed", recorded_by="adviser@t"))
    for key, doc_type in (("delivery-kept", "privacy_notice"), ("delivery-gone", "in_investor_charter")):
        s.add(DisclosureDelivery(id=uid(key), firm_id=FIRM, case_id=CASE, doc_type=doc_type, delivered_at=utcnow(), method="email",
                                 delivered_by="adviser@t"))
    for key, name, value in (("asset-kept", "Old bank", 100), ("asset-gone", "Other broker", 900)):
        s.add(HeldAwayAsset(id=uid(key), firm_id=FIRM, case_id=CASE, institution=name, approx_value=value, currency="INR"))
    for key, name in (("doc-kept", "kept.pdf"), ("doc-gone", "gone.pdf")):
        s.add(ClientDocument(id=uid(key), firm_id=FIRM, household_id=HOUSEHOLD, uploaded_by="adviser@t", filename=name,
                             is_client_visible=True))
    for key, name, share in (("nominee-kept", "Meera Rao", 40), ("nominee-kept-2", "Dev Rao", 0), ("nominee-gone", "Anil Rao", 60)):
        s.add(AccountBeneficiary(id=uid(key), firm_id=FIRM, account_id=ACCOUNT, beneficiary_name=name, percentage=share,
                                 designation_class="primary", relationship_to_owner="sibling"))
    await s.commit()


async def world(how: str):
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    ENGINES.append(db)
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(db, expire_on_commit=False)
    async with Session() as s:
        await build(s)
    async with Session() as s:
        for model, row_id in GONE.items():
            if how == "deleted":
                if model is OnboardingParty:      # Postgres cascades the decisions; SQLite here does not enforce the key.
                    await s.execute(delete(ScreeningDecision).where(ScreeningDecision.party_id == row_id))
                await s.delete(await s.get(model, row_id))
            elif how == "withdrawn":
                await withdrawal.withdraw(s, await s.get(model, row_id), firm_id=FIRM, by="adviser@t", reason="Entered in error")
        await s.commit()
    return db, Session


def norm(v):
    """An answer as plain data, so two worlds can be compared: rows by id, clocks left out."""
    if isinstance(v, Base):
        return f"{type(v).__name__}:{v.id}"
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return norm(dataclasses.asdict(v))
    if isinstance(v, dict):
        return {str(norm(k)): norm(x) for k, x in v.items()}
    if isinstance(v, (set, frozenset)):
        return sorted(str(norm(x)) for x in v)
    if isinstance(v, (list, tuple)):
        return [norm(x) for x in v]
    if isinstance(v, datetime):
        return "time"
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, str):
        return re.sub(r"\d{4}-\d{2}-\d{2}T[\d:.+Z-]+", "time", v)
    return v if isinstance(v, (int, float, bool, type(None))) else str(v)


async def lazy(s, model, row_id, name):
    row = await s.get(model, row_id)
    return await s.run_sync(lambda _: sorted(str(x.id) for x in getattr(row, name)))


def readers() -> list[tuple[str, type, object]]:
    """(label, the table whose removed row it reads, the call). Each gets a fresh session, the firm, the case and the account."""
    P, D, H, V, B = OnboardingParty, DisclosureDelivery, HeldAwayAsset, ClientDocument, AccountBeneficiary

    async def one(s, stmt):
        return (await s.execute(stmt)).scalar()

    async def many(s, stmt):
        return (await s.execute(stmt)).scalars().all()

    async def user(s, key):
        return await s.get(User, uid(key))

    async def vault_list(s, c, key):
        return [d["id"] for d in await vault.list_documents(HOUSEHOLD, await user(s, key), c.firm, s)]

    async def canvas_docs(s, c, key):
        return await canvas.list_canvas_documents(household_id=HOUSEHOLD, user=await user(s, key), firm=c.firm, db=s)

    async def joined(s, stmt):
        return sorted(str(r[0]) for r in (await s.execute(stmt)).all())

    async def once(s, stmt):
        async with read_once(s):
            return [await many(s, stmt), await many(s, stmt)]

    async def pure_book(s, c):
        return [[norm(x) for x in row] for row in await screening_lists._book(s, FIRM)]

    async def carried(s, c):
        n = await balance_sheet.carry_from_onboarding(s, c.case, household_id=HOUSEHOLD, today=date(2026, 12, 14))
        await s.rollback()
        return n

    def as_read(reader, *, gone_role=None, kept_role=None, person=None, settings=None, jurisdiction=None, doc_type=None):
        """Put what a reader needs to see the row in place for this one reading; nothing is saved."""
        async def call(s, c):
            row = await s.get(P, GONE[P])
            if gone_role and row is not None:
                row.role = gone_role
            if kept_role:
                (await s.get(P, uid("party-kept"))).role = kept_role
            if person:
                c.case.is_entity, c.case.registration_type = False, "individual"
            if settings:
                c.firm.settings = settings
            if jurisdiction:
                c.firm.jurisdiction = jurisdiction
            if doc_type and (sent := await s.get(D, GONE[D])) is not None:
                sent.doc_type = doc_type
            await s.flush()
            out = norm(await reader(s, c))
            await s.rollback()
            return out
        return call

    return [
        # ── the shapes of query any reader uses
        ("get by id", P, lambda s, c: s.get(P, GONE[P])),
        ("rows", P, lambda s, c: many(s, select(P).where(P.case_id == CASE).order_by(P.legal_name))),
        ("one column", H, lambda s, c: many(s, select(H.id).where(H.case_id == CASE).order_by(H.institution))),
        ("count of a column", B, lambda s, c: one(s, select(func.count(B.id)).where(B.account_id == ACCOUNT))),
        ("count of rows", B, lambda s, c: one(s, select(func.count()).select_from(B))),
        ("sum", H, lambda s, c: one(s, select(func.sum(H.approx_value)))),
        ("join", P, lambda s, c: joined(s, select(P.id).join(OnboardingCase, OnboardingCase.id == P.case_id))),
        ("outer join", B, lambda s, c: joined(s, select(B.id, Account.id).select_from(Account).outerjoin(B, B.account_id == Account.id))),
        ("exists", V, lambda s, c: one(s, select(select(V.id).where(V.id == GONE[V]).exists()))),
        ("subquery", D, lambda s, c: many(s, select(OnboardingCase.id).where(OnboardingCase.id.in_(
            select(D.case_id).where(D.doc_type == "in_investor_charter"))))),
        ("asked twice in one read", P, lambda s, c: once(s, select(P).where(P.case_id == CASE).order_by(P.legal_name))),
        ("case.parties, loaded with it", P, lambda s, c: many_rel(s, OnboardingCase.parties, "parties")),
        ("case.parties, loaded later", P, lambda s, c: lazy(s, OnboardingCase, CASE, "parties")),
        ("case.disclosures", D, lambda s, c: lazy(s, OnboardingCase, CASE, "disclosures")),
        ("case.held_away", H, lambda s, c: lazy(s, OnboardingCase, CASE, "held_away")),
        ("account.beneficiaries", B, lambda s, c: lazy(s, Account, ACCOUNT, "beneficiaries")),
        # ── parties: completeness, screening, KYC, AML
        ("parties route", P, lambda s, c: onboarding.list_parties(CASE, c.firm, s)),
        ("beneficial owners route", P, lambda s, c: beneficial(s, c)),
        ("activation gates", P, lambda s, c: onboarding._gates_for(s, c.firm, c.case)),
        ("screening queue", P, lambda s, c: aml_review._rows(s, FIRM)),
        ("screening decisions", P, lambda s, c: aml_review.decisions_for(s, [GONE[P]])),
        ("AML screening facts", P, lambda s, c: aml_risk._screening_facts(s, CASE)),
        ("screening book", P, pure_book),
        ("PEP register", P, lambda s, c: pep.register(s, c.firm)),
        ("screening evidence", P, lambda s, c: compliance_artefacts._screening(s, c.firm)),
        ("screening scoreboard", P, lambda s, c: india_scoreboard.screening(s, c.firm, [c.case])),
        ("document matrix", P, lambda s, c: document_matrix.check_case(s, c.case, c.firm)),
        ("identity checks", P, lambda s, c: identity_checks.case_status(s, c.firm, c.case)),
        ("KYC parties with no record", P, lambda s, c: kyc_india._without_a_record(s, c.case, {})),
        ("KYC registry", P, lambda s, c: kyc_registry.case_registry(s, c.firm, c.case)),
        ("India identity proofs", P, as_read(lambda s, c: india_onboarding.required_identity(s, c.firm, c.case, set(india_onboarding.PHOTO_ID), set()),
                                          gone_role=PartyRole.JOINT_OWNER, person=True)),
        ("trust owners", P, lambda s, c: trust_owners.position(s, c.firm, c.case)),
        ("owner's date of birth", P, as_read(lambda s, c: transfer_file._owner_dob(s, c.case), gone_role=PartyRole.OWNER,
                                          kept_role=PartyRole.JOINT_OWNER)),
        # ── disclosures
        ("disclosures route", D, lambda s, c: onboarding.list_disclosures(CASE, c.firm, s)),
        ("gates on disclosures", D, lambda s, c: onboarding._gates_for(s, c.firm, c.case)),
        ("redelivery due", D, as_read(lambda s, c: consents._redeliveries(s, c.firm, [c.case], date(2028, 1, 1)), jurisdiction="US",
                                   doc_type="form_adv_2a")),
        ("before advice", D, as_read(lambda s, c: pre_advice.status(s, c.firm, HOUSEHOLD), settings={"licences": [pre_advice.ADVISER]})),
        # ── held away
        ("held-away route", H, lambda s, c: onboarding.list_held_away(CASE, c.firm, s)),
        ("carried to net worth", H, carried),
        # ── vault
        ("vault list, staff", V, lambda s, c: vault_list(s, c, "adviser")),
        ("vault list, client", V, lambda s, c: vault_list(s, c, "client")),
        ("canvas documents, client", V, lambda s, c: canvas_docs(s, c, "client")),
        # ── beneficiaries
        ("designation issues", B, lambda s, c: client_file._designation_issues(s, FIRM, HOUSEHOLD, [c.person], [])),
        ("client file", B, lambda s, c: client_file.for_household(s, HOUSEHOLD, firm_id=FIRM)),
        ("estate register", B, lambda s, c: estate_register.assets_of(s, c.firm, HOUSEHOLD)),
        ("nomination audit", B, lambda s, c: nomination_audit.audit(s, c.firm, [ACCOUNT])),
        ("nominee limit", B, lambda s, c: nominations.refusal(s, c.firm, c.account)),
        ("beneficiary audit", B, lambda s, c: registration.beneficiary_audit(s, FIRM, household_id=HOUSEHOLD)),
        ("survivor readiness", B, lambda s, c: survivor.for_household(s, HOUSEHOLD, firm_id=FIRM)),
    ]


async def many_rel(s, relationship, name):
    case = (await s.execute(select(OnboardingCase).where(OnboardingCase.id == CASE).options(selectinload(relationship)))).scalar_one()
    return sorted(str(x.id) for x in getattr(case, name))


async def beneficial(s, c):
    """The route lists the beneficial-owner role; the row taken off is made one for this reading."""
    row = await s.get(OnboardingParty, GONE[OnboardingParty])
    if row is not None:
        row.role = PartyRole.BENEFICIAL_OWNER
        await s.flush()
    out = await onboarding.list_beneficial_owners(CASE, c.firm, s)
    await s.rollback()
    return out


@dataclasses.dataclass
class Ctx:
    firm: Firm
    case: OnboardingCase
    account: Account
    person: Person


async def answers(Session) -> dict:
    out = {}
    for label, _, call in readers():
        async with Session() as s:
            c = Ctx(await s.get(Firm, FIRM), await s.get(OnboardingCase, CASE), await s.get(Account, ACCOUNT),
                    await s.get(Person, PERSON))
            try:
                out[label] = json.dumps(norm(await call(s, c)), sort_keys=True)
            except Exception as exc:  # noqa: BLE001 - a reader that cannot run is a failure, named below
                out[label] = f"ERROR {type(exc).__name__}: {str(exc)[:200]}"
    return out


async def parity() -> None:
    print("\n=== Every reader answers a withdrawn row as it answered a deleted one ===")
    got = {}
    for how in ("present", "deleted", "withdrawn"):
        db, Session = await world(how)
        got[how] = await answers(Session)
    for label, _, _call in readers():
        present, deleted, withdrawn = (got[how][label] for how in ("present", "deleted", "withdrawn"))
        errors = [a for a in (present, deleted, withdrawn) if a.startswith("ERROR")]
        if errors:
            check(f"{label}: ran", errors[0], None)
            continue
        check(f"{label}: as when deleted", withdrawn, deleted)
        check(f"{label}: the row is one it reads", present != deleted, True)


def outside_the_orm() -> None:
    print("\n=== No reader goes round the filter ===")
    app_dir = Path(__file__).resolve().parents[1] / "app"
    names = "OnboardingParty|DisclosureDelivery|HeldAwayAsset|ClientDocument|AccountBeneficiary"
    tables = "onboarding_party|disclosure_delivery|held_away_asset|client_document|account_beneficiary"
    # `exists().where(Model...)` is Core too: write `select(Model.id).where(...).exists()`, which the filter reaches.
    core = re.compile(rf"\b({names})\.__table__|\b(FROM|JOIN)\s+({tables})\b|exists\(\)\s*\.\s*(where|select_from)\(\s*({names})\b")
    found = sorted(p.relative_to(app_dir).as_posix() for p in app_dir.rglob("*.py") if core.search(p.read_text(encoding="utf-8")))
    check("only the decision filter reads one of these tables directly", found, ["models/aml_review.py"])
    hard = re.compile(r"(\.delete\((bo|doc|row)\))")
    routes = [p for p in ("api/onboarding.py", "api/vault.py", "api/account_registration.py")
              if hard.search((app_dir / p).read_text(encoding="utf-8"))]
    check("no route deletes one of these rows", routes, [])


async def routes() -> None:
    print("\n=== The routes keep the row, need a reason and write the ledger ===")
    db, Session = await world("present")
    async with Session() as s:
        firm = await s.get(Firm, FIRM)
        other = Firm(id=uid("other"), name="O", slug="o", base_currency="INR", jurisdiction="IN", settings={})
        adviser = await s.get(User, uid("adviser"))
        calls = [
            ("party", OnboardingParty, lambda f, b: onboarding.delete_party(CASE, GONE[OnboardingParty], b, adviser, f, s)),
            ("disclosure delivery", DisclosureDelivery,
             lambda f, b: onboarding.delete_disclosure(CASE, GONE[DisclosureDelivery], b, adviser, f, s)),
            ("held-away asset", HeldAwayAsset, lambda f, b: onboarding.delete_held_away(CASE, GONE[HeldAwayAsset], b, adviser, f, s)),
            ("vault document", ClientDocument, lambda f, b: vault.delete_document(GONE[ClientDocument], b, adviser, f, s)),
            ("beneficiary", AccountBeneficiary,
             lambda f, b: account_registration.delete_beneficiary(ACCOUNT, GONE[AccountBeneficiary], b, adviser, f, s)),
        ]
        for label, model, call in calls:
            async def status(f, body):
                try:
                    await call(f, body)
                except HTTPException as exc:
                    return exc.status_code
                return "done"

            check(f"{label}: no body is refused", await status(firm, None), 422)
            check(f"{label}: a blank reason is refused", await status(firm, WithdrawalIn(reason="   ")), 422)
            check(f"{label}: another firm finds nothing", await status(other, WithdrawalIn(reason="x")), 404)
            check(f"{label}: refusals leave it", await s.get(model, GONE[model]) is not None, True)
            check(f"{label}: removed with a reason", await status(firm, WithdrawalIn(reason="Entered for Vikram Sen by mistake")), "done")
            await s.commit()
            row = (await s.execute(select(model).where(model.id == GONE[model]).execution_options(include_withdrawn=True))).scalar_one()
            check(f"{label}: the row is kept, with who and why", (row.withdrawn_by, row.withdrawal_reason, row.withdrawn_at is not None),
                  ("adviser@t", "Entered for Vikram Sen by mistake", True))
            check(f"{label}: a second removal finds nothing", await status(firm, WithdrawalIn(reason="again")), 404)

        entries = (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == FIRM,
                                                             LedgerEntry.event_type == "record_withdrawn").order_by(LedgerEntry.seq))).scalars().all()
        check("one ledger entry for each removal", [e.content["record"] for e in entries], [m.__tablename__ for _, m, _c in calls])
        check("each names the row", [e.content["record_id"] for e in entries], [str(GONE[m]) for _, m, _c in calls])
        check("and holds ids only",
              sorted({k for e in entries for k in e.content}), ["account_id", "case_id", "household_id", "record", "record_id"])
        text = json.dumps([e.content for e in entries]).lower()
        check("no name, file name, institution or reason in it",
              [w for w in ("vikram", "anil", "gone.pdf", "other broker", "mistake") if w in text], [])
        check("the chain verifies", (await ledger.verify_chain(s, FIRM))["valid"], True)
        kept = (await s.execute(select(ScreeningDecision).execution_options(include_withdrawn=True))).scalars().all()
        check("a removed party's screening decision is kept, not destroyed", len(kept), 2)


async def policies() -> None:
    print("\n=== An autonomy policy taken off is kept, with a reason, on the ledger and the audit log (B-623) ===")
    from app.aurea_core import autonomy

    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    ENGINES.append(db)
    async with db.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(db, expire_on_commit=False)() as s:
        firm = Firm(id=uid("p-firm"), name="P", slug="p", base_currency="NZD", jurisdiction="NZ", settings={})
        other = Firm(id=uid("p-other"), name="Q", slug="q", base_currency="NZD", jurisdiction="NZ", settings={})
        s.add_all([firm, other])
        await s.flush()
        boss = User(id=uid("p-admin"), firm_id=firm.id, email="admin@p", full_name="Ada", role=UserRole.ADMIN, hashed_password="x")
        s.add(boss)
        key, scope = AgentKey.DRIFT_REBALANCING, MandateType.ADVISORY

        def policy(pid, tier, mandate_type=scope, f=firm):
            return AutonomyPolicy(id=uid(pid), firm_id=f.id, agent_key=key, mandate_type=mandate_type, tier=tier,
                                  guardrails={"max_trade_value": 1000.0}, rationale="Seeded")
        s.add_all([policy("p-specific", "tier_3"), policy("p-all", "tier_2", None), policy("p-theirs", "tier_3", f=other)])
        await s.commit()

        async def tier():
            return str((await tier_policy.resolve_tier(s, firm.id, key, scope))[0])

        async def status(f, body, pid="p-specific"):
            try:
                await admin_api.delete_policy(uid(pid), body, boss, f, s)
            except HTTPException as exc:
                return exc.status_code
            return "done"

        check("the policy decides the tier", await tier(), "tier_3")
        check("no body is refused", await status(firm, None), 422)
        check("a blank reason is refused", await status(firm, WithdrawalIn(reason="  ")), 422)
        check("another firm's policy is not found", await status(firm, WithdrawalIn(reason="x"), "p-theirs"), 404)
        check("refusals leave it deciding", await tier(), "tier_3")
        check("removed with a reason", await status(firm, WithdrawalIn(reason="Back to supervised after the review")), "done")
        await s.commit()
        row = (await s.execute(select(AutonomyPolicy).where(AutonomyPolicy.id == uid("p-specific"))
                               .execution_options(include_withdrawn=True))).scalar_one()
        check("the row is kept as it was, with who and why",
              (str(row.tier), row.guardrails, row.withdrawn_by, row.withdrawal_reason, row.withdrawn_at is not None),
              ("tier_3", {"max_trade_value": 1000.0}, "admin@p", "Back to supervised after the review", True))
        check("the agent falls back to its policy for all mandates", await tier(), "tier_2")
        check("the list no longer shows it", [p["mandate_type"] for p in (await autonomy.for_firm(s, firm))["policies"]], [None])
        check("nor does the admin route's", [p["id"] for p in await admin_api.list_policies(boss, firm, s)], [str(uid("p-all"))])
        check("a second removal finds nothing", await status(firm, WithdrawalIn(reason="again")), 404)

        async def put(**kw):
            try:
                await admin_api.upsert_policy(admin_api.PolicyUpsert(agent_key=key, mandate_type=scope, tier=AutonomyTier.TIER_2, **kw), boss, firm, s)
            except HTTPException as exc:
                return exc.status_code
            return "done"

        check("the route sets a policy only with its reason", await put(), 422)
        check("and refuses a guardrail nothing enforces", await put(rationale="x", guardrails={"max_daily_trades": 3}), 422)
        check("the same scope takes a new policy beside the withdrawn one", (await put(rationale="Supervised again"), await tier()),
              ("done", "tier_2"))
        await s.commit()
        check("and that change is on the audit log",
              [a.detail["reason"] for a in (await s.execute(select(AuditEvent).where(
                  AuditEvent.firm_id == firm.id, AuditEvent.event_type == "autonomy.policy_set"))).scalars().all()
               if a.detail["after"]], ["Supervised again"])
        s.add(policy("p-twice", "tier_1"))
        try:
            await s.flush()
            check("two standing policies for one scope are refused", "allowed", "refused")
        except IntegrityError:
            check("two standing policies for one scope are refused", "refused", "refused")
        await s.rollback()

        print("\n=== The conversation's tool removes it the same way ===")
        boss = await s.get(User, uid("p-admin"))
        firm = await s.get(Firm, uid("p-firm"))
        ask = {"agent_key": key.value, "mandate_type": scope.value, "tier": "default", "guardrails": None}
        try:
            await autonomy.set_policy(s, firm, actor=boss, **ask, reason=" ")
            check("the tool needs its reason", "allowed", "refused")
        except autonomy.AutonomyError:
            check("the tool needs its reason", "refused", "refused")
        out = await autonomy.set_policy(s, firm, actor=boss, **ask, reason="Supervised from here on")
        await s.commit()
        check("the tool's result no longer lists it", [p["mandate_type"] for p in out["policies"]], [None])
        gone = (await s.execute(select(AutonomyPolicy).where(AutonomyPolicy.firm_id == firm.id, AutonomyPolicy.withdrawn_at.is_not(None))
                                .order_by(AutonomyPolicy.withdrawn_at).execution_options(include_withdrawn=True))).scalars().all()
        check("both removals are kept, each with its reason", [(p.id == uid("p-specific"), p.withdrawal_reason) for p in gone],
              [(True, "Back to supervised after the review"), (False, "Supervised from here on")])

        entries = (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == firm.id, LedgerEntry.event_type == "record_withdrawn")
                                   .order_by(LedgerEntry.seq))).scalars().all()
        check("one ledger entry for each, naming the row and nothing else",
              [e.content for e in entries], [{"record": "autonomy_policy", "record_id": str(p.id)} for p in gone])
        check("the chain verifies", (await ledger.verify_chain(s, firm.id))["valid"], True)
        audit = (await s.execute(select(AuditEvent).where(AuditEvent.firm_id == firm.id, AuditEvent.event_type == "autonomy.policy_set")
                                 .order_by(AuditEvent.created_at))).scalars().all()
        check("the audit log says what each was, and why it went",
              [(a.actor_email, a.detail["before"]["tier"], a.detail["after"], a.detail["reason"]) for a in audit if not a.detail["after"]],
              [("admin@p", "tier_3", None, "Back to supervised after the review"), ("admin@p", "tier_2", None, "Supervised from here on")])

    app_dir = Path(__file__).resolve().parents[1] / "app"
    hard = re.compile(r"\.delete\((p|p\[\"existing\"\]|policy|existing)\)")
    check("nothing deletes a policy", [p for p in ("api/admin.py", "aurea_core/autonomy.py")
                                       if hard.search((app_dir / p).read_text(encoding="utf-8"))], [])
    boot = (app_dir / "db_bootstrap.py").read_text(encoding="utf-8")
    check("a deployed database gets the columns and the index over standing policies",
          ("ALTER TABLE autonomy_policy ADD COLUMN IF NOT EXISTS" in boot, "uq_policy_scope_live" in boot,
           "DROP CONSTRAINT IF EXISTS uq_policy_scope" in boot), (True, True, True))


async def main() -> int:
    try:
        await routes()
        await policies()
        await parity()
    finally:
        for db in ENGINES:
            await db.dispose()
    outside_the_orm()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
