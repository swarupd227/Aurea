"""Schema bootstrap. Enables pgvector and creates all tables from SQLAlchemy metadata.

For a greenfield, self-contained deployment this is simpler and more robust than running
Alembic migrations on first boot; Alembic can be layered on for schema evolution later."""
from __future__ import annotations

import asyncio

from sqlalchemy import text

from app.core.db import Base, engine
from app.core.logging import configure_logging, get_logger

# Importing models registers them on Base.metadata.
import app.models  # noqa: F401

log = get_logger("aurea.bootstrap")

SUPERADMIN_MIN_LENGTH = 12

# The tables a Foundation system may own (app/models/foundation.Sourced), each given its three columns below.
FOUNDATION_SOURCED_TABLES = ("household", "person", "legal_entity", "mandate", "account", "holding", "tax_lot", "txn",
                             "crm_contact", "crm_opportunity", "crm_activity")


_DEFAULT_SEGMENTS = [
    ("private_wealth",  "Private Wealth",  75,  500_000,  "High-net-worth individuals and families"),
    ("mass_affluent",   "Mass Affluent",   100, 100_000,  "Emerging affluent clients"),
    ("for_purpose",     "For Purpose",     50,  None,     "Charities, foundations, community and iwi organisations"),
    ("institutional",   "Institutional",   25,  5_000_000,"Institutional investors and family offices"),
    ("next_gen",        "Next Gen",        100, None,     "Next-generation heirs and young investors"),
]

_DEFAULT_MANDATE_TYPES = [
    ("discretionary",   "Discretionary",   "tier_2", "Full discretion to act within mandate guardrails"),
    ("advisory",        "Advisory",        "tier_1", "Recommendations require client or adviser approval"),
    ("execution_only",  "Execution Only",  "tier_1", "Client-directed, no advice provided"),
]

# (event_type, channel, enabled, recipients_json, config_json)
_DEFAULT_NOTIF_CONFIGS = [
    ("high_severity_flag",      "email",  True,  '["admin"]', '{"throttle_minutes": 30}'),
    ("high_severity_flag",      "in_app", True,  '[]',        '{}'),
    ("agent_paused",            "email",  True,  '["admin"]', '{}'),
    ("agent_paused",            "in_app", True,  '[]',        '{}'),
    ("recommendation_pending",  "in_app", True,  '[]',        '{}'),
    ("daily_digest",            "email",  False, '["admin"]', '{"digest_time": "08:00"}'),
    ("daily_digest",            "in_app", False, '[]',        '{}'),
]


async def bootstrap() -> None:
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
        # Lightweight, idempotent column additions (so existing DBs upgrade without a reseed).
        await conn.execute(text("ALTER TABLE firm ADD COLUMN IF NOT EXISTS llm_config JSON DEFAULT '{}'"))
        await conn.execute(text("ALTER TABLE skill ADD COLUMN IF NOT EXISTS visibility VARCHAR(16) DEFAULT 'private'"))
        await conn.execute(text("ALTER TABLE skill ADD COLUMN IF NOT EXISTS shared_with JSON DEFAULT '[]'"))
        await conn.execute(text("ALTER TABLE pending_actions ADD COLUMN IF NOT EXISTS shown JSON"))
        # B-498: a withdrawn message is kept, not deleted.
        await conn.execute(text("ALTER TABLE message ADD COLUMN IF NOT EXISTS withdrawn_at TIMESTAMP WITH TIME ZONE"))
        await conn.execute(text("ALTER TABLE message ADD COLUMN IF NOT EXISTS withdrawn_by VARCHAR(160)"))
        await conn.execute(text("ALTER TABLE household ADD COLUMN IF NOT EXISTS review_cadence_months INTEGER"))
        # India row 4: PAN, per person and per entity (aurea_core/pan.py).
        await conn.execute(text("ALTER TABLE person ADD COLUMN IF NOT EXISTS pan VARCHAR(10)"))
        await conn.execute(text("ALTER TABLE legal_entity ADD COLUMN IF NOT EXISTS pan VARCHAR(10)"))
        await conn.execute(text("ALTER TABLE protection_policy ADD COLUMN IF NOT EXISTS benefit_years INTEGER"))
        # India row 5: cover basis, riders, group cover and who is paid (aurea_core/protection.py).
        await conn.execute(text("ALTER TABLE protection_policy ADD COLUMN IF NOT EXISTS cover_basis VARCHAR(16) DEFAULT 'any_cause'"))
        await conn.execute(text("ALTER TABLE protection_policy ADD COLUMN IF NOT EXISTS rider_of UUID"))
        await conn.execute(text("ALTER TABLE protection_policy ADD COLUMN IF NOT EXISTS group_cover BOOLEAN DEFAULT FALSE"))
        await conn.execute(text("ALTER TABLE protection_policy ADD COLUMN IF NOT EXISTS nominee VARCHAR(200)"))
        await conn.execute(text("ALTER TABLE protection_policy ADD COLUMN IF NOT EXISTS nominee_relationship VARCHAR(40)"))
        await conn.execute(text("ALTER TABLE protection_policy ADD COLUMN IF NOT EXISTS mwp BOOLEAN DEFAULT FALSE"))
        await conn.execute(text("ALTER TABLE estate_document ADD COLUMN IF NOT EXISTS named JSON"))
        # Wave F: MFA columns on app_user
        await conn.execute(text("ALTER TABLE app_user ADD COLUMN IF NOT EXISTS mfa_secret VARCHAR(64)"))
        await conn.execute(text("ALTER TABLE app_user ADD COLUMN IF NOT EXISTS mfa_enabled BOOLEAN NOT NULL DEFAULT FALSE"))
        # B-159: a won deal names the onboarding case it opened, and a probability nobody gave is none.
        await conn.execute(text("ALTER TABLE crm_opportunity ADD COLUMN IF NOT EXISTS onboarding_case_id UUID "
                                "REFERENCES onboarding_case(id) ON DELETE SET NULL"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_crm_opportunity_onboarding_case_id ON crm_opportunity(onboarding_case_id)"))
        await conn.execute(text("ALTER TABLE crm_opportunity ALTER COLUMN probability_pct DROP NOT NULL"))
        # B-470: the part of an Indian statement file that speaks to one folio or demat (aurea_core/statement_files.py).
        await conn.execute(text("ALTER TABLE custody_statement ADD COLUMN IF NOT EXISTS source_kind VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE custody_statement ADD COLUMN IF NOT EXISTS reference VARCHAR(60)"))
        await conn.execute(text("ALTER TABLE custody_statement ADD COLUMN IF NOT EXISTS file_id UUID"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_custody_statement_file_id ON custody_statement(file_id)"))
        # B-472: who owns a break and the day it is expected to clear (aurea_core/recon_queue.py).
        await conn.execute(text("ALTER TABLE recon_break ADD COLUMN IF NOT EXISTS owner_id UUID"))
        await conn.execute(text("ALTER TABLE recon_break ADD COLUMN IF NOT EXISTS expected_by DATE"))
        # B-158: one entry per number from here on. Appends already take the firm's lock; this
        # refuses one that ever goes round it. Entries written before carry the forks the lock
        # came too late for, and stay as they are, so the index starts after them.
        try:
            async with conn.begin_nested():
                await conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_ledger_entry_firm_seq ON ledger_entry (firm_id, seq) "
                    "WHERE created_at >= TIMESTAMPTZ '2026-11-05 00:00:00+00'"))
        except Exception as exc:  # a fork written since the cut-off: the lock still holds, say so
            log.warning("ledger_unique_index_skipped", error=str(exc))
        # Ensure server-side default exists even if column was created without one by create_all()
        await conn.execute(text("ALTER TABLE app_user ALTER COLUMN mfa_enabled SET DEFAULT FALSE"))
        # Wave G: Surveillance flag resolution + escalation
        await conn.execute(text("ALTER TABLE surveillance_flag ADD COLUMN IF NOT EXISTS resolution_note TEXT"))
        await conn.execute(text("ALTER TABLE surveillance_flag ADD COLUMN IF NOT EXISTS resolved_by VARCHAR(200)"))
        await conn.execute(text("ALTER TABLE surveillance_flag ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE surveillance_flag ADD COLUMN IF NOT EXISTS escalated BOOLEAN NOT NULL DEFAULT FALSE"))
        await conn.execute(text("ALTER TABLE surveillance_flag ADD COLUMN IF NOT EXISTS escalated_to VARCHAR(200)"))
        await conn.execute(text("ALTER TABLE surveillance_flag ADD COLUMN IF NOT EXISTS escalated_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE surveillance_flag ADD COLUMN IF NOT EXISTS escalation_note TEXT"))
        # Wave G: Task assignment
        await conn.execute(text("ALTER TABLE task ADD COLUMN IF NOT EXISTS assigned_to UUID REFERENCES app_user(id) ON DELETE SET NULL"))
        await conn.execute(text("ALTER TABLE task ADD COLUMN IF NOT EXISTS assigned_by UUID REFERENCES app_user(id) ON DELETE SET NULL"))
        # Wave G: Research document publishing workflow
        await conn.execute(text("ALTER TABLE research_document ADD COLUMN IF NOT EXISTS status VARCHAR(16) NOT NULL DEFAULT 'published'"))
        await conn.execute(text("ALTER TABLE research_document ADD COLUMN IF NOT EXISTS published_by VARCHAR(200)"))
        await conn.execute(text("ALTER TABLE research_document ADD COLUMN IF NOT EXISTS submitted_by VARCHAR(200)"))
        await conn.execute(text("ALTER TABLE research_document ADD COLUMN IF NOT EXISTS submitted_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE research_document ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE research_document ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1"))
        # Wave H: Onboarding SLA
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS sla_days INTEGER NOT NULL DEFAULT 30"))
        # Wave H: Agent scheduler
        await conn.execute(text("ALTER TABLE agent_config ADD COLUMN IF NOT EXISTS schedule_cron VARCHAR(64)"))
        await conn.execute(text("ALTER TABLE agent_config ADD COLUMN IF NOT EXISTS schedule_enabled BOOLEAN NOT NULL DEFAULT FALSE"))
        # Wave I: Holding alerts on SurveillanceFlag
        await conn.execute(text("ALTER TABLE surveillance_flag ADD COLUMN IF NOT EXISTS kind VARCHAR(32)"))
        await conn.execute(text("ALTER TABLE surveillance_flag ADD COLUMN IF NOT EXISTS attributes JSONB NOT NULL DEFAULT '{}'::jsonb"))
        # Wave J: L100 additions — benchmark per model, NIGO tracking
        await conn.execute(text("ALTER TABLE model_portfolio ADD COLUMN IF NOT EXISTS benchmark_symbol VARCHAR(32)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS nigo_flag BOOLEAN NOT NULL DEFAULT FALSE"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS nigo_reason TEXT"))
        # Wave K: L200 additions — registration type, AML risk rating, EDD/PTE status, BO table
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS registration_type VARCHAR(32)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS nigo_root_cause VARCHAR(32)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS aml_risk_tier VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS aml_risk_score NUMERIC(5,2)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS edd_status VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS pte_status VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS readiness_score INTEGER"))
        await conn.execute(text(
            "ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS screening_log JSONB NOT NULL DEFAULT '[]'::jsonb"
        ))
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS beneficial_owner (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                firm_id UUID NOT NULL REFERENCES firm(id) ON DELETE CASCADE,
                case_id UUID NOT NULL REFERENCES onboarding_case(id) ON DELETE CASCADE,
                legal_name VARCHAR(200) NOT NULL,
                dob VARCHAR(16),
                address TEXT,
                id_number VARCHAR(64),
                ownership_pct NUMERIC(5,2),
                is_control_person BOOLEAN NOT NULL DEFAULT FALSE,
                is_stale BOOLEAN NOT NULL DEFAULT FALSE,
                notes TEXT,
                created_at TIMESTAMPTZ DEFAULT now(),
                updated_at TIMESTAMPTZ DEFAULT now()
            )
        """))
        await conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_beneficial_owner_case_id ON beneficial_owner(case_id)"
        ))
        # Wave L: Phase 3 mock integrations — CIP, custodian, transfer tracking
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS cip_status VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS cip_score NUMERIC(4,2)"))
        await conn.execute(text(
            "ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS cip_flags JSONB NOT NULL DEFAULT '[]'::jsonb"
        ))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS cip_reference_id VARCHAR(64)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS custodian_name VARCHAR(32)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS custodian_account_id VARCHAR(64)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS custodian_push_status VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS custodian_push_at TIMESTAMPTZ"))
        # B-510: how a mandate's fee terms ended, and which terms replaced them.
        for column in ("end_document VARCHAR(300)", "end_reason VARCHAR(300)", "replaces_id UUID", "replaced_on DATE"):
            await conn.execute(text(f"ALTER TABLE fee_arrangement ADD COLUMN IF NOT EXISTS {column}"))
        # L200 Track A step 2: fee schedule, billing method, householding, maker/checker.
        # create_all() creates new tables but never adds columns to existing ones.
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS fee_schedule_id UUID REFERENCES fee_schedule(id) ON DELETE SET NULL"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS billing_method VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS billing_frequency VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS householding BOOLEAN NOT NULL DEFAULT FALSE"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS billable_aum NUMERIC(18,2)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS fee_set_by VARCHAR(200)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS fee_set_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS fee_confirmed_by VARCHAR(200)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS fee_confirmed_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS activated_at TIMESTAMPTZ"))
        # L200 Track A steps 1, 3 and 5; §5 off-platform assets.
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS engagement_type VARCHAR(32)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS agreement_status VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS agreement_envelope_id VARCHAR(128)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS agreement_sent_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS agreement_signed_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS discretion_granted BOOLEAN"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS proxy_voting VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS ips_accepted_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS ips_accepted_by VARCHAR(200)"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS held_away_captured_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE onboarding_case ADD COLUMN IF NOT EXISTS held_away_none_declared BOOLEAN NOT NULL DEFAULT FALSE"))
        # L200 §5 transfer controls — ACAT title verification and third-party wire callback.
        await conn.execute(text("ALTER TABLE transfer_request ADD COLUMN IF NOT EXISTS delivering_firm VARCHAR(120)"))
        await conn.execute(text("ALTER TABLE transfer_request ADD COLUMN IF NOT EXISTS delivering_account_title VARCHAR(200)"))
        await conn.execute(text("ALTER TABLE transfer_request ADD COLUMN IF NOT EXISTS title_match_status VARCHAR(16) NOT NULL DEFAULT 'not_checked'"))
        await conn.execute(text("ALTER TABLE transfer_request ADD COLUMN IF NOT EXISTS title_match_note TEXT"))
        await conn.execute(text("ALTER TABLE transfer_request ADD COLUMN IF NOT EXISTS is_third_party BOOLEAN NOT NULL DEFAULT FALSE"))
        await conn.execute(text("ALTER TABLE transfer_request ADD COLUMN IF NOT EXISTS callback_verified_at TIMESTAMPTZ"))
        await conn.execute(text("ALTER TABLE transfer_request ADD COLUMN IF NOT EXISTS callback_verified_by VARCHAR(200)"))
        await conn.execute(text("ALTER TABLE transfer_request ADD COLUMN IF NOT EXISTS callback_number VARCHAR(48)"))
        await conn.execute(text("ALTER TABLE transfer_request ADD COLUMN IF NOT EXISTS reject_reason TEXT"))
        # L200-1 §4: registration type onto the live account record (previously stranded on
        # OnboardingCase and never propagated past intake), plus inherited-account RMD fields.
        await conn.execute(text("ALTER TABLE account ADD COLUMN IF NOT EXISTS registration_type VARCHAR(32)"))
        await conn.execute(text("ALTER TABLE account ADD COLUMN IF NOT EXISTS original_owner_death_date DATE"))
        await conn.execute(text("ALTER TABLE account ADD COLUMN IF NOT EXISTS rmd_election_method VARCHAR(24)"))
        # L100 §5.11: a client leaving, or dying, and the accounts closing behind them.
        await conn.execute(text("ALTER TABLE account ADD COLUMN IF NOT EXISTS status VARCHAR(16) NOT NULL DEFAULT 'active'"))
        await conn.execute(text("ALTER TABLE account ADD COLUMN IF NOT EXISTS closed_on DATE"))
        await conn.execute(text("ALTER TABLE mandate ADD COLUMN IF NOT EXISTS exit_hold VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE person ADD COLUMN IF NOT EXISTS deceased_on DATE"))
        await conn.execute(text("ALTER TABLE household ADD COLUMN IF NOT EXISTS left_on DATE"))
        # B-713: a household's own currency, recorded by a person; none means the firm's.
        await conn.execute(text("ALTER TABLE household ADD COLUMN IF NOT EXISTS currency VARCHAR(3)"))
        # B-182: every planning fact carries a date, a policy's too.
        await conn.execute(text("ALTER TABLE protection_policy ADD COLUMN IF NOT EXISTS as_of DATE"))
        await conn.execute(text("ALTER TABLE product_decision ADD COLUMN IF NOT EXISTS diversified BOOLEAN NOT NULL DEFAULT FALSE"))
        # A questionnaire can be one person's or one entity's, not only the household's.
        await conn.execute(text("ALTER TABLE risk_assessment ADD COLUMN IF NOT EXISTS person_id UUID REFERENCES person(id) ON DELETE SET NULL"))
        await conn.execute(text("ALTER TABLE risk_assessment ADD COLUMN IF NOT EXISTS entity_id UUID REFERENCES legal_entity(id) ON DELETE SET NULL"))
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS transfer_request (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                firm_id UUID NOT NULL REFERENCES firm(id) ON DELETE CASCADE,
                case_id UUID NOT NULL REFERENCES onboarding_case(id) ON DELETE CASCADE,
                transfer_type VARCHAR(16) NOT NULL,
                direction VARCHAR(8) NOT NULL,
                amount NUMERIC(18,2),
                asset_description TEXT,
                status VARCHAR(24) NOT NULL DEFAULT 'initiated',
                provider VARCHAR(32),
                provider_ref VARCHAR(128),
                custodian VARCHAR(32),
                notes TEXT,
                initiated_at TIMESTAMPTZ,
                settled_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ DEFAULT now(),
                updated_at TIMESTAMPTZ DEFAULT now()
            )
        """))
        await conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_transfer_request_case_id ON transfer_request(case_id)"
        ))
        await conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_transfer_request_status ON transfer_request(status)"
        ))

        # The fee schedule confirmed under maker/checker at onboarding, propagated onto the
        # mandate it was set for — without this, the client-facing fee panel had no way back
        # to it and silently fell back to a segment-based estimate for every household, even
        # one with a firm-confirmed schedule on file.
        await conn.execute(text("ALTER TABLE mandate ADD COLUMN IF NOT EXISTS fee_schedule_id UUID REFERENCES fee_schedule(id) ON DELETE SET NULL"))

        # B-161: where each Foundation-owned row came from. Empty on every row Astra made itself, so a native firm
        # reads exactly as before; a row a sync brought in carries its connector, its id there and when it was read.
        for table in FOUNDATION_SOURCED_TABLES:
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS source_system VARCHAR(64)"))
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS external_id VARCHAR(128)"))
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS as_of TIMESTAMPTZ"))

        # B-193: the age an income stream stops being paid. Empty on every stream recorded before, which is for life.
        await conn.execute(text("ALTER TABLE income_stream ADD COLUMN IF NOT EXISTS end_age INTEGER"))
        # B-180: the guardrail spending terms a client agreed, on the IPS. Empty on every version recorded before.
        await conn.execute(text("ALTER TABLE investment_policy ADD COLUMN IF NOT EXISTS guardrail_spending JSON"))
        # B-429: per-class bands, sleeve limits and a credit floor on the IPS. Empty on every version recorded before.
        await conn.execute(text("ALTER TABLE investment_policy ADD COLUMN IF NOT EXISTS bands JSON"))
        await conn.execute(text("ALTER TABLE investment_policy ADD COLUMN IF NOT EXISTS sleeve_limits JSON"))
        # B-255: the currency a segment's minimum is stated in. Empty on every row before, which was US dollars.
        await conn.execute(text("ALTER TABLE firm_segment ADD COLUMN IF NOT EXISTS currency VARCHAR(8)"))
        # B-290: the ticket-size category a product sits in (SIF, PMS, AIF). Empty on every decision recorded before: not gated.
        await conn.execute(text("ALTER TABLE product_decision ADD COLUMN IF NOT EXISTS category VARCHAR(12)"))
        await conn.execute(text("ALTER TABLE product_decision ADD COLUMN IF NOT EXISTS tier INTEGER"))
        # B-393: whether a client who lives abroad came on a visit that year. Empty on every record before: not recorded.
        await conn.execute(text("ALTER TABLE residency_record ADD COLUMN IF NOT EXISTS visiting_india BOOLEAN"))
        # India money in and bank rules (B-388): a mandate's event day and the request it replaces; the registered bank a payment goes to.
        await conn.execute(text("ALTER TABLE debit_mandate ADD COLUMN IF NOT EXISTS event_on DATE"))
        await conn.execute(text("ALTER TABLE debit_mandate ADD COLUMN IF NOT EXISTS supersedes_reference VARCHAR(60)"))
        await conn.execute(text("ALTER TABLE cash_request ADD COLUMN IF NOT EXISTS bank_link_id UUID REFERENCES bank_link(id) ON DELETE SET NULL"))
        await conn.execute(text("ALTER TABLE standing_instruction ADD COLUMN IF NOT EXISTS bank_link_id UUID REFERENCES bank_link(id) ON DELETE SET NULL"))
        # B-397: what a schedule says a rider or a critical-illness cover does, as recorded. Empty on every policy before.
        await conn.execute(text("ALTER TABLE protection_policy ADD COLUMN IF NOT EXISTS terms_stated VARCHAR(500)"))
        # B-394: a step-up as a term of the SIP registration, and the goal a SIP saves towards. Every SIP before is level.
        await conn.execute(text("ALTER TABLE sip ADD COLUMN IF NOT EXISTS step_up_percent NUMERIC(5,2)"))
        await conn.execute(text("ALTER TABLE sip ADD COLUMN IF NOT EXISTS step_up_every_months INTEGER"))
        await conn.execute(text("ALTER TABLE sip ADD COLUMN IF NOT EXISTS step_up_cap NUMERIC(20,2)"))
        await conn.execute(text("ALTER TABLE sip ADD COLUMN IF NOT EXISTS goal_id UUID REFERENCES goal(id) ON DELETE SET NULL"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_sip_goal_id ON sip (goal_id)"))
        # B-386: whether a KYC record's KRA status was said on that record or carried over. Empty on every record before: read from the chain.
        await conn.execute(text("ALTER TABLE kyc_record ADD COLUMN IF NOT EXISTS kra_status_stated BOOLEAN"))
        # B-390: a party's father's name, which screening compares beside the date of birth. Empty on every party before.
        await conn.execute(text("ALTER TABLE onboarding_party ADD COLUMN IF NOT EXISTS father_name VARCHAR(200)"))
        # B-399: the risk profile a recorded recommendation rests on, frozen when made. Empty on every record before: "not kept".
        await conn.execute(text("ALTER TABLE advice_recommendation ADD COLUMN IF NOT EXISTS risk_basis JSON"))
        await conn.execute(text("ALTER TABLE advice_recommendation ADD COLUMN IF NOT EXISTS product_citations JSON"))   # B-564
        # B-398: a will's witnesses and whether its executor has been told. Empty on every record before: not recorded.
        await conn.execute(text("ALTER TABLE will_status ADD COLUMN IF NOT EXISTS witnesses JSON"))
        await conn.execute(text("ALTER TABLE will_status ADD COLUMN IF NOT EXISTS executor_told BOOLEAN"))
        await conn.execute(text("ALTER TABLE will_status ADD COLUMN IF NOT EXISTS executor_told_on DATE"))
        # B-391: whether an NRI means to send the money abroad again, as they said at intake. Empty on every record before: not recorded.
        await conn.execute(text("ALTER TABLE residency_record ADD COLUMN IF NOT EXISTS repatriation_intent VARCHAR(20)"))
        # B-428: a version's return build-up, methodology note, cross-checks and vintage name. Empty on every version
        # recorded before. A vintage names one version of a firm's.
        await conn.execute(text("ALTER TABLE assumption_set_version ADD COLUMN IF NOT EXISTS vintage VARCHAR(24)"))
        await conn.execute(text("ALTER TABLE assumption_set_version ADD COLUMN IF NOT EXISTS vintage_on DATE"))
        await conn.execute(text("ALTER TABLE assumption_set_version ADD COLUMN IF NOT EXISTS methodology TEXT"))
        await conn.execute(text("ALTER TABLE assumption_set_version ADD COLUMN IF NOT EXISTS components JSON"))
        await conn.execute(text("ALTER TABLE assumption_set_version ADD COLUMN IF NOT EXISTS cross_checks JSON"))
        await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_assumption_set_vintage ON assumption_set_version (firm_id, vintage)"))
        # B-431: a governed model changes only through an approved version; a retired one takes no new follower.
        await conn.execute(text("ALTER TABLE model_portfolio ADD COLUMN IF NOT EXISTS governed BOOLEAN NOT NULL DEFAULT FALSE"))
        await conn.execute(text("ALTER TABLE model_portfolio ADD COLUMN IF NOT EXISTS retired_on DATE"))
        # B-438: the scheme an equity savings fund's stated return belongs to. Empty on every return before: not needed.
        await conn.execute(text("ALTER TABLE india_stated_return ADD COLUMN IF NOT EXISTS instrument_id UUID REFERENCES instrument(id) ON DELETE SET NULL"))
        # B-537: a SIF line's structured suitability items. Empty on every line before: not recorded.
        await conn.execute(text("ALTER TABLE program_option ADD COLUMN IF NOT EXISTS shorting_understood BOOLEAN"))
        await conn.execute(text("ALTER TABLE program_option ADD COLUMN IF NOT EXISTS interval_liquidity_understood BOOLEAN"))
        # B-441: the cost comparison a program-selection version keeps. Empty on every version recorded before: not kept.
        await conn.execute(text("ALTER TABLE program_selection ADD COLUMN IF NOT EXISTS cost_comparison JSON"))
        # B-434: the exit load a redemption's confirmation shows.
        await conn.execute(text("ALTER TABLE mf_order_record ADD COLUMN IF NOT EXISTS exit_load_charged NUMERIC(20,2)"))
        # B-442: the screens an IPS version buys only what is recorded compliant with, and its substitutes. Empty on every
        # version recorded before: none required and none named.
        await conn.execute(text("ALTER TABLE investment_policy ADD COLUMN IF NOT EXISTS required_screens JSON"))
        await conn.execute(text("ALTER TABLE investment_policy ADD COLUMN IF NOT EXISTS substitutions JSON"))
        # B-479: a consent request's last day, chase days and a no that asks for changes, and a campaign's terms for the
        # requests raised under it. Empty on every request and campaign before: no last day and no chase.
        await conn.execute(text("ALTER TABLE trade_consent ADD COLUMN IF NOT EXISTS expires_on DATE"))
        await conn.execute(text("ALTER TABLE trade_consent ADD COLUMN IF NOT EXISTS chase_days JSON"))
        await conn.execute(text("ALTER TABLE trade_consent ADD COLUMN IF NOT EXISTS wants_changes BOOLEAN"))
        await conn.execute(text("ALTER TABLE model_campaign ADD COLUMN IF NOT EXISTS consent_expires_on DATE"))
        await conn.execute(text("ALTER TABLE model_campaign ADD COLUMN IF NOT EXISTS chase_days JSON"))
        # B-480: a campaign's stated minimum trade. Empty on every campaign before: no minimum.
        await conn.execute(text("ALTER TABLE model_campaign ADD COLUMN IF NOT EXISTS min_trade NUMERIC(18,2)"))
        # B-465: a later month's debit result. Empty on every row recorded before, which are first debits.
        await conn.execute(text("ALTER TABLE mandate_debit ADD COLUMN IF NOT EXISTS instalment_month VARCHAR(7)"))
        await conn.execute(text("ALTER TABLE mandate_debit ADD COLUMN IF NOT EXISTS sip_id UUID REFERENCES sip(id) ON DELETE SET NULL"))
        # B-469: an election's quantity and evidence, tax as stated, and who verified. Empty on every entitlement before.
        for column in ("elected_quantity NUMERIC(24,6)", "evidence_ref VARCHAR(300)", "tax_deducted NUMERIC(20,2)", "verified_by VARCHAR(200)"):
            await conn.execute(text(f"ALTER TABLE corporate_action_entitlement ADD COLUMN IF NOT EXISTS {column}"))
        # B-506: GST beside a fee. Empty on every bill before, which is never given one.
        await conn.execute(text("ALTER TABLE invoice ADD COLUMN IF NOT EXISTS tax_rate NUMERIC(6,4)"))
        await conn.execute(text("ALTER TABLE invoice ADD COLUMN IF NOT EXISTS tax_amount NUMERIC(20,2)"))

        # Seed default segments and mandate type configs for each firm (idempotent).
        firms = (await conn.execute(text("SELECT id FROM firm"))).fetchall()
        for (firm_id,) in firms:
            for slug, label, fee_bps, min_aum, desc in _DEFAULT_SEGMENTS:
                await conn.execute(text(
                    "INSERT INTO firm_segment (id, firm_id, slug, label, fee_tier_bps, min_aum_usd, description, is_active, created_at, updated_at) "
                    "VALUES (gen_random_uuid(), :fid, :slug, :label, :fee, :aum, :desc, true, now(), now()) "
                    "ON CONFLICT (firm_id, slug) DO NOTHING"
                ), {"fid": firm_id, "slug": slug, "label": label, "fee": fee_bps, "aum": min_aum, "desc": desc})
            for slug, label, tier, desc in _DEFAULT_MANDATE_TYPES:
                await conn.execute(text(
                    "INSERT INTO mandate_type_config (id, firm_id, slug, label, default_autonomy_tier, description, created_at, updated_at) "
                    "VALUES (gen_random_uuid(), :fid, :slug, :label, :tier, :desc, now(), now()) "
                    "ON CONFLICT (firm_id, slug) DO NOTHING"
                ), {"fid": firm_id, "slug": slug, "label": label, "tier": tier, "desc": desc})
            for ev, ch, en, recip, cfg in _DEFAULT_NOTIF_CONFIGS:
                await conn.execute(text(
                    "INSERT INTO notification_config (id, firm_id, event_type, channel, enabled, recipients, config, created_at, updated_at) "
                    "VALUES (gen_random_uuid(), :fid, :ev, :ch, :en, CAST(:recip AS json), CAST(:cfg AS json), now(), now()) "
                    "ON CONFLICT (firm_id, event_type, channel) DO NOTHING"
                ), {"fid": firm_id, "ev": ev, "ch": ch, "en": en, "recip": recip, "cfg": cfg})

        # The platform owner (idempotent). Its password is never in the code (B-144): it is created only from
        # AUREA_SUPERADMIN_PASSWORD, and an existing one is changed with `python -m seed.rotate_superadmin`.
        sa_exists = (await conn.execute(
            text("SELECT id FROM app_user WHERE email = 'superadmin@aurea.platform' LIMIT 1")
        )).fetchone()
        if not sa_exists:
            from app.core.config import settings as _settings

            firm_row = (await conn.execute(text("SELECT id FROM firm LIMIT 1"))).fetchone()
            given = _settings.superadmin_password or ""
            if firm_row and len(given) >= SUPERADMIN_MIN_LENGTH:
                from app.core.security import hash_password as _hp
                await conn.execute(text(
                    "INSERT INTO app_user "
                    "(id, firm_id, email, full_name, hashed_password, role, is_active, mfa_enabled, created_at, updated_at) "
                    "VALUES (gen_random_uuid(), :fid, 'superadmin@aurea.platform', "
                    "'Platform Superadmin', :hp, 'superadmin', true, false, now(), now())"
                ), {"fid": firm_row[0], "hp": _hp(given)})
            elif firm_row:
                log.warning("superadmin_not_created",
                            reason=f"set AUREA_SUPERADMIN_PASSWORD (at least {SUPERADMIN_MIN_LENGTH} characters) to create it")

    # B-538: health restoration, no-claim bonus and portability, and a unit-linked statement's charge lines.
    async with engine.begin() as conn:
        for column in ("restoration VARCHAR(200)", "no_claim_bonus_percent NUMERIC(5,2)", "no_claim_bonus_max_percent NUMERIC(6,2)",
                       "ported_from VARCHAR(120)", "ported_credit_months INTEGER"):
            await conn.execute(text(f"ALTER TABLE health_policy ADD COLUMN IF NOT EXISTS {column}"))
        await conn.execute(text("ALTER TABLE policy_value_statement ADD COLUMN IF NOT EXISTS charge_lines JSON"))
        # B-567: the record a complaint step links.
        await conn.execute(text("ALTER TABLE complaint_event ADD COLUMN IF NOT EXISTS link_kind VARCHAR(16)"))
        await conn.execute(text("ALTER TABLE complaint_event ADD COLUMN IF NOT EXISTS link_id VARCHAR(36)"))

    # B-603: evidence is withdrawn, never deleted. Empty on every row before: not withdrawn.
    async with engine.begin() as conn:
        for table in ("disclosure_delivery", "onboarding_party", "held_away_asset", "client_document", "account_beneficiary"):
            for column in ("withdrawn_at TIMESTAMPTZ", "withdrawn_by VARCHAR(200)", "withdrawal_reason TEXT"):
                await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column}"))

    # B-632: a person's name in its own script, recorded by a person. Empty on every row before: not recorded.
    async with engine.begin() as conn:
        await conn.execute(text("ALTER TABLE person ADD COLUMN IF NOT EXISTS native_name VARCHAR(200)"))

    # B-623: an autonomy policy taken off is kept, marked. One scope has one policy among those still standing, so the
    # constraint over every row gives way to an index over the rows not withdrawn.
    async with engine.begin() as conn:
        for column in ("withdrawn_at TIMESTAMPTZ", "withdrawn_by VARCHAR(200)", "withdrawal_reason TEXT"):
            await conn.execute(text(f"ALTER TABLE autonomy_policy ADD COLUMN IF NOT EXISTS {column}"))
        await conn.execute(text("ALTER TABLE autonomy_policy DROP CONSTRAINT IF EXISTS uq_policy_scope"))
        await conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_policy_scope_live ON autonomy_policy "
                                "(firm_id, agent_key, mandate_type) WHERE withdrawn_at IS NULL"))

    # B-602: one record per model call, and its stamp on the reply and the proposal. Empty on every row before: not recorded.
    async with engine.begin() as conn:
        for column in ("surface VARCHAR(24)", "prompt_fp VARCHAR(64)", "tools_fp VARCHAR(64)", "request_fp VARCHAR(64)",
                       "stop_reason VARCHAR(24)", "thread_id UUID", "message_id UUID", "run_id UUID", "user_id UUID",
                       "latency_ms INTEGER", "first_token_ms INTEGER"):
            await conn.execute(text(f"ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS {column}"))
        # B-633 cache tokens, B-628 a call on a model with no price, B-624 the temperature sent. Empty on every row before.
        for column in ("cache_write_tokens INTEGER", "cache_read_tokens INTEGER", "unpriced BOOLEAN", "temperature DOUBLE PRECISION"):
            await conn.execute(text(f"ALTER TABLE llm_usage ADD COLUMN IF NOT EXISTS {column}"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_llm_usage_message_id ON llm_usage (message_id)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_llm_usage_run_id ON llm_usage (run_id)"))
        await conn.execute(text("ALTER TABLE messages ADD COLUMN IF NOT EXISTS model_stamp JSON"))
        await conn.execute(text("ALTER TABLE recommendation ADD COLUMN IF NOT EXISTS model_stamp JSON"))
        # B-606: a use's owner as a named person. B-608: change control read from fingerprints.
        await conn.execute(text("ALTER TABLE ai_use_case ADD COLUMN IF NOT EXISTS owner_user_id UUID REFERENCES app_user(id) ON DELETE SET NULL"))
        # B-626 whose a risk tier is: the seed's, or a person's. Existing seeded rows are marked by seed.ai_governance_backfill.
        await conn.execute(text("ALTER TABLE ai_use_case ADD COLUMN IF NOT EXISTS tier_basis VARCHAR(16)"))
        # B-631 an evaluation Astra ran: marked as that, with each case's outcome.
        await conn.execute(text("ALTER TABLE ai_evaluation ADD COLUMN IF NOT EXISTS run_by_astra BOOLEAN"))
        await conn.execute(text("ALTER TABLE ai_evaluation ADD COLUMN IF NOT EXISTS run_detail JSON"))
        # B-612: how long a drill's rehearsed report took, in minutes, as its record states (aurea_core/incidents.py).
        await conn.execute(text("ALTER TABLE drill_record ADD COLUMN IF NOT EXISTS report_minutes INTEGER"))
        for column in ("use_key VARCHAR(64)", "origin VARCHAR(16)", "reason TEXT", "actor_user_id UUID", "answers_id UUID",
                       "evaluation_ids JSON"):
            await conn.execute(text(f"ALTER TABLE ai_change_log_entry ADD COLUMN IF NOT EXISTS {column}"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_ai_change_log_entry_use_key ON ai_change_log_entry (use_key)"))
        # B-609: the notice version, purposes and kinds of data on a consent (aurea_core/data_protection.py).
        for column in ("notice_id UUID REFERENCES data_notice(id) ON DELETE SET NULL", "purposes JSON", "data_categories JSON"):
            await conn.execute(text(f"ALTER TABLE consent_record ADD COLUMN IF NOT EXISTS {column}"))
        # B-795 (New Zealand): an extension's day and the Act's reason for an extension or a refusal, on a data request step.
        for column in ("until DATE", "ground VARCHAR(32)"):
            await conn.execute(text(f"ALTER TABLE data_request_step ADD COLUMN IF NOT EXISTS {column}"))

        # B-751: a custodian a person recorded is named in full; the column held a connector's short key (32).
        await conn.execute(text("ALTER TABLE onboarding_case ALTER COLUMN custodian_name TYPE VARCHAR(120)"))

    log.info("schema_bootstrapped", tables=len(Base.metadata.tables))


def main() -> None:
    configure_logging()
    asyncio.run(bootstrap())


if __name__ == "__main__":
    main()
