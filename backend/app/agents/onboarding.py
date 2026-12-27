"""Onboarding · KYC · AML agent (spec Table 8) — deep implementation. Tier 2.

sense:  extract every uploaded document via document intelligence; screen the applicant and
        all associated parties (e.g. trustees) for AML/CFT.
think:  draft a suitability profile and mandate set-up grounded in the firm's playbook; surface
        every exception that needs a compliance decision (never auto-clears them).
act:    on compliance approval, materialise the prospect into the client brain as golden
        records (person / entity / household / mandate / account), KYC verified.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select

from app.agents._common import firm_voice, narrate
from app.atlas.base import AgentContext, BaseAgent, RecommendationDraft, Subject
from app.aurea_core import advisers, balance_sheet, billing, firm_time, india_onboarding, ips, knowledge, markets, model_governance, onboarding_household
from app.aurea_core.document_intel import DOC_LABELS, extract
from app.aurea_core import screening_lists
from app.core.db import utcnow
from app.models.enums import (
    AgentKey, AutonomyTier, EntityType, MandateType, OnboardingStatus,
)
from app.models.graph import Account, Household, LegalEntity, Mandate, Person, RelationshipEdge
from app.models.identity import User
from app.models.onboarding import (
    DisclosureDelivery, HeldAwayAsset, OnboardingCase, OnboardingDocument, OnboardingParty,
)
from app.models.portfolio import ModelPortfolio


async def _activation_gates(session, firm, case) -> dict:
    """Evaluate the activation gates for a case.

    Imported lazily and assembled here rather than reusing the API helper, so the agent
    does not depend on the API layer — but it calls the same aurea_core evaluators, so the
    UI and the enforcement can never disagree about what is blocking.
    """
    from app.aurea_core import (
        consents, disclosures, document_matrix, fees as fees_core, gates as gates_core, identity_checks, kyc_india, parties as parties_core, pep,
    )
    from app.models.onboarding import FeeSchedule

    party_rows = list((await session.execute(
        select(OnboardingParty).where(OnboardingParty.case_id == case.id)
    )).scalars().all())
    disc_rows = list((await session.execute(
        select(DisclosureDelivery).where(DisclosureDelivery.case_id == case.id)
    )).scalars().all())
    schedule = (
        await session.get(FeeSchedule, case.fee_schedule_id) if case.fee_schedule_id else None
    )
    from app.aurea_core import aml_review

    # Assets recorded as held elsewhere satisfy the gate, as they do on the page: with no count passed, a case that
    # listed them passed there and was refused here, and only one declaring none could activate.
    held_away = (await session.execute(select(HeldAwayAsset.id).where(HeldAwayAsset.case_id == case.id))).scalars().all()
    return gates_core.evaluate(
        case,
        party_status=parties_core.completeness_for(case.registration_type, party_rows,
                                                   await aml_review.decisions_for(session, [p.id for p in party_rows]),
                                                   market=firm.jurisdiction),
        disclosure_status=(disclosure := disclosures.status_for(
            firm.jurisdiction, case.registration_type, disc_rows, case.engagement_type
        )),
        fee_status=(fee := fees_core.status_for(case, schedule)),
        consent_status=consents.gate_status(await consents.for_case_rows(session, case), disclosure_items=disclosure["items"],
                                            fee_assigned=bool(fee and fee.get("assigned"))),
        registration_status=await document_matrix.check_case(session, case, firm),
        # India: an overdue or blocked KYC refuses activation here as it does on the page (B-384).
        kyc_status=kyc_india.gate(await kyc_india.case_status(session, firm, case)),
        identity_status=identity_checks.gate(await identity_checks.case_status(session, firm, case)),
        pep_status=await pep.gate(session, firm, case),
        held_away_count=len(held_away),
    )

RISK_TO_MODEL = {"conservative": "Balanced", "balanced": "Balanced", "growth": "Growth", "aggressive": "Growth"}


def _custodian_for(firm, case) -> str | None:
    """The custodian the case named, else the firm's own setting. An Indian firm with neither is left unnamed
    (a depository participant is recorded when it opens the account), never given an American custodian. Nor is a New
    Zealand firm (B-810): with none recorded the account's custodian is not on file."""
    home = markets.code(firm.jurisdiction)
    if home == "NZ":
        from app.agents.custodian_account_opener import custodian_on_file

        return custodian_on_file(firm, case)
    named = case.custodian_name or ((firm.settings or {}).get("default_custodian"))
    if named:
        return str(named)
    return None if home == "IN" else "BNY Pershing"


class OnboardingAgent(BaseAgent):
    key = AgentKey.ONBOARDING_KYC_AML
    name = "Onboarding · KYC · AML"
    lifecycle_stage = "acquire_onboard"
    default_tier = AutonomyTier.TIER_2

    async def sense(self, ctx: AgentContext) -> dict:
        s = ctx.session
        case = await s.get(OnboardingCase, ctx.subject.id) if ctx.subject.id else None
        if case is None:
            return {"applicable": False}

        docs = (
            await s.execute(select(OnboardingDocument).where(OnboardingDocument.case_id == case.id))
        ).scalars().all()

        # Document intelligence: extract + persist structured fields with confidence.
        extracted_docs = []
        trustees: list[str] = []
        for d in docs:
            res = extract(d.doc_type, d.raw_text)
            d.extracted = res.fields
            d.field_confidence = res.field_confidence
            d.confidence = res.confidence
            d.verified = res.confidence >= 0.9 and not res.missing
            if d.doc_type == "trust_deed":
                trustees.extend(res.fields.get("trustees", []) or [])
            extracted_docs.append({
                "id": str(d.id), "doc_type": d.doc_type, "label": DOC_LABELS.get(d.doc_type, d.doc_type),
                "filename": d.filename, "fields": res.fields, "field_confidence": res.field_confidence,
                "confidence": res.confidence, "missing": res.missing, "low_confidence": res.low_confidence,
            })

        # AML/CFT screening across the applicant and associated parties.
        parties = [case.prospect_name]
        parties += [p for p in (case.intake or {}).get("associated_parties", [])]
        parties += trustees
        screening = await screening_lists.screen_names(s, ctx.firm.id, sorted(set(p for p in parties if p)))
        case.screening = screening
        case.status = OnboardingStatus.SCREENING

        await s.flush()
        return {
            "applicable": True,
            "case": {"id": str(case.id), "name": case.prospect_name, "is_entity": case.is_entity,
                     "entity_type": case.entity_type, "segment": case.segment, "intake": case.intake},
            "documents": extracted_docs,
            "screening": screening,
            "trustees": trustees,
        }

    async def think(self, ctx: AgentContext, sensed: dict) -> list[RecommendationDraft]:
        if not sensed.get("applicable"):
            return []
        s = ctx.session
        case = sensed["case"]
        intake = case["intake"] or {}
        screening = sensed["screening"]
        docs = sensed["documents"]

        # Suitability draft.
        risk_profile = (intake.get("risk_profile") or "balanced").lower()
        mandate_type = MandateType.ADVISORY if intake.get("mandate_preference") != "discretionary" else MandateType.DISCRETIONARY
        model_name = RISK_TO_MODEL.get(risk_profile, "Balanced")
        # A model that is retiring or retired takes no new client (B-431).
        closed = await model_governance.closed_to_new(s, firm_id=ctx.firm.id)
        model = (
            await s.execute(
                select(ModelPortfolio).where(ModelPortfolio.firm_id == ctx.firm.id, ModelPortfolio.id.notin_(closed),
                                             ModelPortfolio.name.ilike(f"%{model_name}%"))
            )
        ).scalars().first()

        # An Indian mandate takes the gain budget the intake gave and no other (B-425). So does a New Zealand one: 10,000
        # nobody stated is not a budget, and a gain budget is not applied to a New Zealand taxpayer at all (B-704).
        # Elsewhere, as before.
        constraints = {"cgt_budget": intake.get("cgt_budget", 10000),
                       "values_exclusions": intake.get("values_exclusions", [])}
        if markets.code(ctx.firm.jurisdiction) in ("IN", "NZ") and intake.get("cgt_budget") in (None, ""):
            del constraints["cgt_budget"]

        proposal = {
            "suitability": {
                "risk_profile": risk_profile,
                "objectives": intake.get("objectives", []),
                "time_horizon_years": intake.get("time_horizon_years"),
                # Only carried through if intake actually captured it. Defaulting here
                # would write an unassessed "medium" into the mandate and make it
                # indistinguishable from a real assessment for the rest of the client's
                # life — which is how the drift agent ended up enforcing an equity
                # ceiling nobody had ever measured.
                "capacity_for_loss": intake.get("capacity_for_loss"),
            },
            "mandate": {
                "mandate_type": mandate_type.value,
                "model_portfolio": model.name if model else model_name,
                "model_portfolio_id": str(model.id) if model else None,
                "constraints": constraints,
            },
            "segment": case["segment"],
        }

        # Exceptions — escalate, never auto-clear.
        exceptions: list[str] = []
        if screening["status"] == "blocked":
            exceptions.append("Sanctions match — onboarding must not proceed without compliance escalation.")
        elif screening["status"] == "review":
            exceptions.append("PEP / adverse-media hit — enhanced due diligence required before approval.")
        # An HUF is formed by a declaration, not a deed (India row 4).
        required = ({"passport", "drivers_licence"} if not case["is_entity"]
                    else {"huf_declaration"} if case.get("entity_type") == "huf" else {"trust_deed"})
        present = {d["doc_type"] for d in docs}
        # India: either photo ID answers, and identity the KYC registry holds is not asked for again (B-385).
        required = await india_onboarding.required_identity(s, ctx.firm, await s.get(OnboardingCase, ctx.subject.id), required, present)
        for missing_doc in required - present:
            exceptions.append(f"Missing required document: {DOC_LABELS.get(missing_doc, missing_doc)}.")
        for d in docs:
            if d["missing"]:
                exceptions.append(f"{d['label']}: could not extract {', '.join(d['missing'])}.")
            if d["low_confidence"]:
                exceptions.append(f"{d['label']}: low-confidence field(s) {', '.join(d['low_confidence'])} — verify.")
        if not intake.get("source_of_wealth"):
            exceptions.append("Source of wealth not documented.")

        # Persist proposal + exceptions to the case and move to review.
        case_obj = await s.get(OnboardingCase, ctx.subject.id)
        case_obj.proposal = proposal
        case_obj.exceptions = exceptions
        case_obj.status = OnboardingStatus.REVIEW
        await s.flush()

        citations = await knowledge.retrieve(
            ctx.session, ctx.firm.id, "onboarding suitability KYC values exclusions mandate", k=2
        )

        # Confidence reflects screening + document quality.
        doc_conf = sum(d["confidence"] for d in docs) / len(docs) if docs else 0.6
        screen_penalty = 0.4 if screening["status"] == "blocked" else (0.75 if screening["status"] == "review" else 1.0)
        confidence = round(min(doc_conf, 0.97) * screen_penalty, 3)

        rationale = await self._rationale(ctx, case, proposal, screening, docs, exceptions, citations)

        title = f"Onboard {case['name']} — {model_name} {mandate_type.value} mandate"
        status_word = {"clear": "AML clear", "review": "AML review needed", "blocked": "AML BLOCKED"}[screening["status"]]
        summary = (
            f"{len(docs)} document(s) extracted, {status_word}; "
            + (f"{len(exceptions)} exception(s) for compliance." if exceptions else "ready for compliance sign-off.")
        )

        return [RecommendationDraft(
            title=title, summary=summary, rationale=rationale, confidence=confidence,
            priority=1 if screening["status"] == "blocked" else (2 if exceptions else 3),
            subject=Subject("onboarding_case", ctx.subject.id, case["name"]),
            payload={"proposal": proposal, "exceptions": exceptions, "documents": docs,
                     "screening_status": screening["status"], "screening": screening},
            evidence={"data_confidence": confidence, "n_documents": len(docs),
                      "screening_status": screening["status"], "n_screening_hits": screening["n_hits"]},
            citations=citations,
        )]

    async def _rationale(self, ctx, case, proposal, screening, docs, exceptions, citations) -> str:
        hits = [h for p in screening["parties"] for h in p["hits"]]
        fallback = (
            f"Onboarding pack prepared for {case['name']}. Identity and supporting documents were "
            f"extracted via document intelligence ({len(docs)} document(s)). AML/CFT screening status: "
            f"{screening['status']}"
            + (f" — {len(hits)} hit(s) requiring enhanced due diligence." if hits else " — no hits.")
            + f" A {proposal['mandate']['model_portfolio']} {proposal['mandate']['mandate_type']} mandate "
            "is proposed based on the stated risk profile. "
            + (f"{len(exceptions)} exception(s) require a compliance decision; the agent has escalated "
               "rather than cleared them." if exceptions else "No exceptions — ready for sign-off.")
        )
        prompt = (
            f"Summarise an onboarding & KYC pack for compliance sign-off. Applicant: {case['name']} "
            f"({'entity' if case['is_entity'] else 'individual'}, segment {case['segment']}). "
            f"AML status: {screening['status']}; hits: {hits}. Proposed mandate: "
            f"{proposal['mandate']}. Exceptions (must be decided by a human, not auto-cleared): "
            f"{exceptions}. Be precise; do not clear any exception yourself."
        )
        return await narrate(ctx, task="advice", system=firm_voice(ctx), prompt=prompt, fallback=fallback)

    async def act(self, ctx: AgentContext, recommendation) -> dict:
        """On compliance approval, materialise the prospect into the client brain."""
        s = ctx.session
        case = await s.get(OnboardingCase, ctx.subject.id)
        if case is None:
            return {"executed": False, "note": "Case not found."}
        if case.status == OnboardingStatus.APPROVED:
            return {"executed": True, "note": "Already materialised.", **case.materialized}

        # Activation gates, enforced here rather than only in the UI.
        #
        # L200 §5 phrases its controls as gates "before account activation" — a disabled
        # button is a hint, not a control. Approving a case whose disclosures were never
        # delivered, whose parties were never screened, or whose identity was never
        # verified is exactly the exam finding those controls exist to prevent.
        gate_result = await _activation_gates(s, ctx.firm, case)
        if gate_result["blocks_activation"]:
            blocking = [g for g in gate_result["gates"] if g["blocks"]]
            return {
                "executed": False,
                "blocked_by": [g["key"] for g in blocking],
                "note": (
                    "Activation blocked by "
                    + "; ".join(f"{g['label']} — {g['detail']}" for g in blocking)
                ),
            }

        payload = recommendation.modified_payload or recommendation.payload or {}
        proposal = payload.get("proposal", case.proposal or {})
        mandate_cfg = proposal.get("mandate", {})

        # A case opened into a household joins it; only one with none named makes a new household (B-385).
        try:
            household = await onboarding_household.resolve(s, ctx.firm, (case.intake or {}).get("household_id"))
        except onboarding_household.HouseholdError as exc:
            return {"executed": False, "note": str(exc)}
        joined, holder = household is not None, None
        if joined:
            holder = await onboarding_household.member(s, household, case.prospect_name, entity=case.is_entity)
        else:
            household = Household(firm_id=ctx.firm.id, name=case.prospect_name,
                                  segment=case.segment, values={})
            s.add(household)
            await s.flush()

        created = {"household_id": str(household.id)}
        if joined:
            created["joined_household"] = True
        if holder is not None:
            created["existing_holder"] = True
        owner_person_id = None
        owner_entity_id = None

        if holder is not None and case.is_entity:
            owner_entity_id = holder.id
            created["entity_id"] = str(holder.id)
        elif holder is not None:
            owner_person_id = holder.id
            created["person_id"] = str(holder.id)
        elif case.is_entity:
            parties = (case.intake or {}).get("associated_parties", [])
            entity = LegalEntity(
                firm_id=ctx.firm.id, household_id=household.id, name=case.prospect_name,
                # Cases opened before onboarding_start stored "llc" and "corp", which EntityType does not have (B-141).
                entity_type=EntityType({"llc": "company", "corp": "company"}.get(case.entity_type, case.entity_type) or "trust"),
                # An HUF is run by its karta for its members; a trust by its trustees.
                governance=({"karta": (case.intake or {}).get("karta"), "members": parties}
                            if case.entity_type == "huf" else {"trustees": parties}),
                # The firm's own jurisdiction as markets.py reads it, not the column's default.
                # One with no market stays as written, so nothing downstream reads it as New Zealand.
                jurisdiction=markets.code(ctx.firm.jurisdiction),
                impact_objectives={},
            )
            s.add(entity)
            await s.flush()
            owner_entity_id = entity.id
            created["entity_id"] = str(entity.id)
        else:
            person = Person(
                firm_id=ctx.firm.id, household_id=household.id, full_name=case.prospect_name,
                preferred_name=case.prospect_name.split()[0], email=(case.intake or {}).get("email"),
                segment=case.segment,
                kyc={"status": "verified", "id_verified": True, "aml_screened": True,
                     "screening_status": (case.screening or {}).get("status"), "as_of": utcnow().isoformat()},
                profile={"risk_profile": proposal.get("suitability", {}).get("risk_profile")},
            )
            s.add(person)
            await s.flush()
            owner_person_id = person.id
            created["person_id"] = str(person.id)

        mandate = Mandate(
            firm_id=ctx.firm.id, person_id=owner_person_id, entity_id=owner_entity_id,
            name=f"{case.prospect_name} — {mandate_cfg.get('model_portfolio', 'Balanced')}",
            mandate_type=MandateType(mandate_cfg.get("mandate_type", "advisory")),
            suitability=proposal.get("suitability", {}),
            constraints=mandate_cfg.get("constraints", {}),
            # The proposal carries the id as text; Postgres casts it and SQLite does not.
            model_portfolio_id=uuid.UUID(str(mandate_cfg["model_portfolio_id"])) if mandate_cfg.get("model_portfolio_id") else None,
        )
        s.add(mandate)
        await s.flush()
        created["mandate_id"] = str(mandate.id)

        # What the client accepted at onboarding is this model and these constraints, so they are the
        # first version of the IPS the mandate is monitored against.
        if case.ips_accepted_at:
            await ips.carry_from_onboarding(s, mandate, accepted_on=firm_time.today(ctx.firm, case.ips_accepted_at),
                                            by=case.ips_accepted_by, document=f"Accepted at onboarding: {case.prospect_name}")

        # The fee terms the case confirmed under maker/checker become the mandate's billing
        # arrangement - the thing a bill is later reconciled to (L200 Track A step 2). The
        # activation gate already refuses a case whose fee is unset or unconfirmed.
        if case.fee_schedule_id and case.billing_method and case.billing_frequency:
            arrangement = await billing.activate_arrangement(
                s, firm_id=ctx.firm.id, mandate=mandate, fee_schedule_id=case.fee_schedule_id,
                billing_method=case.billing_method, billing_frequency=case.billing_frequency,
                householding=bool(case.householding), effective_from=firm_time.today(ctx.firm),
                set_by=case.fee_set_by, set_at=case.fee_set_at,
                confirmed_by=case.fee_confirmed_by, confirmed_at=case.fee_confirmed_at,
                source="onboarding",
                agreed_billable_aum=float(case.billable_aum) if case.billable_aum is not None else None,
            )
            created["fee_arrangement_id"] = str(arrangement.id)

        account = Account(firm_id=ctx.firm.id, mandate_id=mandate.id,
                          name=f"{case.prospect_name.split()[0]} Account", custodian=_custodian_for(ctx.firm, case),
                          currency=ctx.firm.base_currency, cash_balance=0,
                          registration_type=india_onboarding.account_registration(ctx.firm, case),
                          lineage={"source": "onboarding", "as_of": utcnow().isoformat()})
        s.add(account)
        await s.flush()
        created["account_id"] = str(account.id)

        # Link the adviser who opened the case, or the firm's only one; with several and none named, a person
        # assigns one (aurea_core/onboarding_start.adviser_for), rather than the first the database returns.
        from app.aurea_core.onboarding_start import adviser_for

        adviser = await adviser_for(s, ctx.firm, case)
        if joined and await advisers.adviser_of(s, ctx.firm.id, household.id):
            adviser = None      # the household already has its recorded adviser; opening a case does not change who
        if adviser:
            s.add(RelationshipEdge(
                firm_id=ctx.firm.id, kind="adviser", from_type="user", from_id=adviser.id,
                to_type="entity" if owner_entity_id else "person",
                to_id=owner_entity_id or owner_person_id,
            ))

        # What they declared they hold elsewhere belongs on the household, not left on the case.
        await balance_sheet.carry_from_onboarding(s, case, household_id=household.id, today=firm_time.today(ctx.firm))

        case.status = OnboardingStatus.APPROVED
        case.materialized = created
        # Stamped at the moment activation actually happens — the anchor for cycle time.
        case.activated_at = utcnow()
        await s.flush()
        # The pipeline deal this case came from now names the client it made (B-159).
        from app.aurea_core import pipeline
        await pipeline.on_activation(s, case, household.id)
        return {"executed": True, "note": f"{case.prospect_name} materialised into the client brain as golden records.",
                **created}

    async def rollback(self, ctx: AgentContext, recommendation) -> dict:
        """Undo materialisation — delete the created graph nodes and reopen the case."""
        s = ctx.session
        case = await s.get(OnboardingCase, ctx.subject.id)
        if case is None or not case.materialized:
            return {"reversed": False, "note": "Nothing to reverse."}
        refs = case.materialized
        kept = onboarding_household.keep_on_reversal(refs)
        await onboarding_household.undo_carried(s, case)
        # Delete in dependency order; cascades handle children.
        for model, key in ((Account, "account_id"), (Mandate, "mandate_id"),
                           (Person, "person_id"), (LegalEntity, "entity_id"), (Household, "household_id")):
            if refs.get(key) and key not in kept:
                obj = await s.get(model, uuid.UUID(str(refs[key])))
                if obj:
                    await s.delete(obj)
        case.materialized = {}
        case.status = OnboardingStatus.REVIEW
        await s.flush()
        from app.aurea_core import pipeline
        await pipeline.on_reversal(s, case)
        return {"reversed": True, "note": f"Reversed onboarding of {case.prospect_name}; "
                "graph nodes removed and the case reopened for compliance."}
