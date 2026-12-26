"""Prove India's anchor map (B-450, L200-3 India section 11; L200-6; B-575 for L200-7 section 11) and the two findings of B-455.

  - every rule on the map is a law figure with its source and as-of day, starts "not reviewed" and is in counsel's tracker;
  - every Indian figure the construction modules read is on the map, and a rule said to be applied nowhere is read nowhere;
  - nothing reads as confirmed until compliance records counsel's opinion from a document, and reading writes nothing;
  - what has not been read is listed under its anchor, never as a rule;
  - compliance, a branch leader or an administrator read it, from a tool, a card and a page in Compliance; nobody else;
  - a migrated client's model is never picked by chance (B-455);
  - the construction scoreboard's model coverage is worked from approved versions (B-455).

Runs against throwaway SQLite databases.

    python -m tests.verify_anchor_map
"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.agents.book_integration import BookIntegrationAgent, model_for_migrated
from app.aurea_core import (advertising, anchor_map as am, construction_scoreboard as cs, counsel_review, firm_time, frictions, law_figures,
                            model_governance, platform_admin, rate_card, tax_india)
from app.core.db import Base
from app.core.tools import CLIENT_TOOLS, OPEN_VIEWS, TOOLS, ToolChangeState, tools_for_role
from app.llm.executors import ExecutorError, ToolExecutors
from app.llm.follow_ups import FOLLOWS
from app.models.enums import BookBatchStatus, UserRole as R
from app.models.governance import LedgerEntry
from app.models.graph import Account, Household, Mandate, Person
from app.models.identity import User
from app.models.india_governance import CounselReview
from app.models.onboarding import BookIntegrationBatch
from app.models.portfolio import Holding, Instrument, ModelPortfolio, Price, TargetAllocation
from app.models.tenant import Firm

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))

PASS, FAIL = [], []
ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "backend" / "app"
READ_ROLES = {R.COMPLIANCE, R.BRANCH_LEADER, R.ADMIN}
ANCHOR_KEYS = ["investment_adviser", "mutual_funds", "portfolio_managers", "aif_sif", "income_tax", "platforms",
               "insurance", "bonds_deposits", "reit_invit", "loans_against_securities",
               "ia_program", "advertising", "complaints", "pmla", "enforcement",
               "cyber_resilience", "data_protection", "evidence_artefacts", "aa_exchange_norms"]
L200_6 = ANCHOR_KEYS[6:10]
L200_7 = ANCHOR_KEYS[10:15]
L200_8 = ANCHOR_KEYS[15:]
# The architecture modules whose Indian figures are L200-8's (B-621).
ARCHITECTURE_MODULES = ("incidents",)
# The compliance modules whose Indian figures are L200-7's (B-575); the same rule as the construction ones. KYC document ages are L200-1's, so kyc_india is not one.
COMPLIANCE_MODULES = ("ad_approval", "advice_practice", "adviser_certification", "complaints", "fiu_reports", "india_scoreboard",
                      "parties", "txn_monitoring")
# The modules that read an Indian construction figure. One that starts reading a new figure fails here until the map names it.
CONSTRUCTION_MODULES = ("adviser_fees", "consolidation", "distribution_separation", "fee_cap", "frictions", "gain_budget",
                        "illiquidity", "india_after_tax", "lrs", "manager_diligence", "mf_orders", "pms", "product_gates",
                        "program_costs", "program_selection", "tax_india", "transition", "pledges", "policy_values", "category_checks", "international_routes")
ADDED = ("in_ia_risk_profile_rule", "in_ia_suitability_rule", "in_ia_trade_consent_rule", "in_ia_direct_plan_rule",
         "in_pms_direct_plan_rule", "in_pms_segregation_rule", "in_pms_high_water_mark_rule", "in_pms_report_rule",
         "in_mf_categorisation_rule", "in_mf_overseas_securities_cap_usd", "in_mf_overseas_etf_cap_usd", "in_sif_framework_rule",
         "in_sif_derivative_statement_rule", "in_aif_category_rule", "in_aif_pass_through_rule", "in_aif_cat3_tax_rule",
         "in_fifo_rule", "in_no_wash_sale_rule", "in_same_day_netting_rule", "in_bonus_stripping_rule", "in_gaar_threshold")


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, am.AnchorError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:170]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


def rules_of(result: dict) -> dict:
    return {r["key"]: r for a in result["anchors"] for r in a["rules"]}


def map_checks() -> None:
    print("\n=== Every rule is a law figure with its source and day ===")
    today = datetime.now(timezone.utc).date() + timedelta(days=1)
    check("the anchors, in the document's order", [a.key for a in am.ANCHORS], ANCHOR_KEYS)
    check("no rule twice", sorted(k for k in set(am.KEYS) if am.KEYS.count(k) > 1), [])
    check("every key exists and is Indian", [k for k in am.KEYS if k not in law_figures.VERSIONS or not k.startswith("in_")], [])
    figures = [law_figures.get(k, today) for k in am.KEYS if k in law_figures.VERSIONS]
    check("each has a source and an as-of day that has come", [f.key for f in figures if len(f.source) < 10 or f.as_of > today], [])
    check("each key is in counsel's tracker", [k for k in am.KEYS if k not in counsel_review.india_keys()], [])
    check("the rows this item added are on the map", [k for k in ADDED if k not in am.KEYS], [])
    check("and each says it is assumed and what it was read from",
          [k for k in ADDED if not (law_figures.get(k, today).source.startswith("ASSUMED: ")
                                    and re.search(r"research notes|India edition", law_figures.get(k, today).source))], [])
    check("no rule claims confirmation or compliance",
          [f.key for f in figures if re.search(r"\bconfirmed by counsel\b|\bcompliant\b", f"{f.label} {f.source}", re.I)], [])
    check("a key within its column", [k for k in am.KEYS if len(k) > 80], [])
    check("the anti-avoidance line is the one the tax engine works to",
          law_figures.value("in_gaar_threshold"), tax_india.GAAR_THRESHOLD)
    check("the STT rows the cards read are on the map",
          [k for k in (frictions.STT_DELIVERY, frictions.STT_FUND_BUY, frictions.STT_FUND_EXCHANGE, frictions.STT_FUND_REDEEM)
           if k not in am.KEYS], [])

    print("\n=== What the construction modules read is on the map ===")
    missing = {}
    for name in CONSTRUCTION_MODULES + COMPLIANCE_MODULES + ARCHITECTURE_MODULES:
        source = (APP / "aurea_core" / f"{name}.py").read_text(encoding="utf-8")
        found = {k for k in re.findall(r"\"(in_[a-z0-9_]+)\"", source) if k in law_figures.VERSIONS}
        if found - set(am.KEYS):
            missing[name] = sorted(found - set(am.KEYS))
    check("every Indian figure they read is a rule here", missing, {})
    texts = [p.read_text(encoding="utf-8") for p in APP.rglob("*.py") if p.name not in ("law_figures.py", "anchor_map.py")]
    idle = [r.key for a in am.ANCHORS for r in a.rules if not r.applied_in]
    check("a rule said to be applied nowhere is read nowhere", [k for k in idle if any(k in t for t in texts)], [])
    check("the categorisation rule is applied nowhere (the overseas limits are read in the international routes, B-548)", sorted(idle), ["in_mf_categorisation_rule"])

    print("\n=== The L200-6 anchors: IRDAI, OBPP, DICGC, REIT and LAS ===")
    by = {a.key: a for a in am.ANCHORS}
    check("each holds only figures already in law_figures",
          [r.key for a in am.ANCHORS if a.key in L200_6 for r in a.rules if r.key not in law_figures.VERSIONS], [])
    check("the document's ULIP, REIT and lien figures are rules there",
          (sorted(r.key for r in by["insurance"].rules), [r.key for r in by["reit_invit"].rules],
           [r.key for r in by["loans_against_securities"].rules]),
          (["in_ulip_fmc_cap", "in_ulip_lock_in_years", "in_ulip_tax_premium_threshold"], ["in_reit_invit_rule"], ["in_pledge_rule"]))
    check("B-538's 2021 ULIP premium line is the insurance anchor's rule and is applied in policy values",
          [(r.key, r.applied_in) for r in by["insurance"].rules if r.key == "in_ulip_tax_premium_threshold"],
          [("in_ulip_tax_premium_threshold", ("Policy values",))])
    check("B-540's deposit insurance limit is the bonds-and-deposits anchor's rule, no longer unread", [r.key for r in by["bonds_deposits"].rules], ["in_dicgc_limit"])
    topics = " | ".join(u.topic for a in am.ANCHORS for u in a.unread)
    check("what the document names and nothing holds is listed unread, not as a rule",
          [t for t in ("Surrender-value", "Finance Act 2021 text", "Online bond platform", "margin and advance-rate", "Distribution character") if t not in topics], [])
    check("no OBPP or margin figure is invented",
          [k for k in law_figures.VERSIONS if re.search(r"obpp|las_margin|advance_rate", k)], [])
    check("every L200-6 anchor says what stands in for what is unread", [a.key for a in by.values() if a.key in L200_6 and not all(u.instead for u in a.unread)], [])

    print("\n=== The L200-7 anchors: IA program, advertisement, SCORES and ODR, PMLA, enforcement and PIT (B-575) ===")
    check("the held compliance figures are rules there", {k: sorted(r.key for r in by[k].rules) for k in L200_7}, {
        "ia_program": ["in_ia_individual_client_limit", "in_ia_individual_fee_limit", "in_ia_record_retention_years", "in_nism_validity_years"],
        "advertising": ["in_ad_code_start", "in_ad_preapproval_rule"],
        "complaints": ["in_complaint_ack_days", "in_complaint_pending_months", "in_complaint_resolve_days"],
        "pmla": ["in_kyc_bo_company", "in_kyc_bo_trust", "in_kyc_bo_unincorporated", "in_pml_cash_threshold",
                 "in_pml_ctr_due_day", "in_pml_str_working_days"],
        "enforcement": []})
    topics = " | ".join(u.topic for k in L200_7 for u in by[k].unread)
    check("what the document names and nothing holds is listed unread",
          [t for t in ("compliance audit", "IAASB", "Corporatisation", "disclaimers", "supervisory body", "content creators", "SCORES",
                       "dispute resolution", "Website disclosure", "FIU-IND", "Independent testing", "Adjudication", "Settlement",
                       "Published enforcement", "PIT") if t not in topics], [])
    check("no enforcement or insider-trading figure is invented",
          [k for k in law_figures.VERSIONS if re.search(r"^in_(pit|penalty|settlement_order|insider|finfluencer|odr)_", k)], [])
    check("the distributor anchor's points are with the platforms, fund-house due diligence unread",
          ({"in_euin_rule", "in_mf_commission_disclosure"} <= {r.key for r in by["platforms"].rules},
           any("due-diligence" in u.topic for u in by["platforms"].unread)), (True, True))
    check("the day the advertising check works to is the figure's",
          advertising.CODE_OPERATIVE, law_figures.get("in_ad_code_start", today).applies_from)
    print("\n=== The L200-8 anchors: cyber, data protection, evidence artefacts, Account Aggregator and exchange norms (B-621) ===")
    check("two assumed figures are rules, and the other two anchors hold none", {k: [(r.key, r.applied_in) for r in by[k].rules] for k in L200_8}, {
        "cyber_resilience": [("in_cert_in_report_hours", ("Incident register", "Drill timing"))],
        "data_protection": [("in_dpdp_duties_start", ("Deadlines",))],
        "evidence_artefacts": [], "aa_exchange_norms": []})
    check("both say they are assumed, in the figure and on the map",
          ([k for k in ("in_cert_in_report_hours", "in_dpdp_duties_start") if "assumed" not in f"{law_figures.get(k, today).label} {law_figures.get(k, today).source}".lower()],
           "assumed" in by["data_protection"].rules[0].topic), ([], True))
    check("each is read where the map says it is applied",
          ("in_cert_in_report_hours" in (APP / "aurea_core" / "incidents.py").read_text(encoding="utf-8"),
           "in_dpdp_duties_start" in (APP / "aurea_core" / "india_deadlines.py").read_text(encoding="utf-8")), (True, True))
    topics = " | ".join(u.topic for k in L200_8 for u in by[k].unread)
    check("what section 12 names and nothing holds is listed unread",
          [t for t in ("Cyber Resilience Framework", "CERT-In Directions", "log retention", "cloud", "System audit", "Data Protection Act 2023", "Aadhaar",
                       "payment system data", "Advice files", "suspicious-transaction", "EUIN", "SCORES", "Advertisement approval", "ReBIT",
                       "Consent artefact", "Exchange-platform") if t not in topics], [])
    check("every L200-8 point says what stands in for it", [u.topic for k in L200_8 for u in by[k].unread if len(u.instead) < 20], [])
    instead = " | ".join(u.instead for k in L200_8 for u in by[k].unread)
    check("what is built is named: masking, withdrawal, model-call records, the AI register, evaluation, change control, the access log, the incident register",
          [w for w in ("masked on each model call", "withdrawn with a reason, never deleted", "each model call writes one record", "AI register is read from the running code",
                       "an evaluation is a person's record", "changed prompt, model or tool list is recorded", "Failed sign-ins, staff reads of a household and refusals are logged",
                       "in the incident register") if w not in instead], [])
    check("and what is not: said as not built or not assessed, never as done",
          # B-609 and B-610 built the notice, consent by purpose and the request register, so two fewer points read not built;
          # their lines say what is not assessed.
          (instead.count("Not built") + instead.count("not built") >= 2, instead.count("not assessed") >= 3, "Astra runs none" in instead,
           re.findall(r"\bcompliant\b|\bcomplies\b|\bcomplete\b|\bfully\b", instead, re.I)), (True, True, True, []))
    check("the notice and consent by purpose are named as recorded, with the lawful basis not assessed (B-609)",
          ("a consent names its notice version and purposes" in instead, "lawful basis for each purpose is not assessed" in instead,
           (APP / "aurea_core" / "data_protection.py").exists()), (True, True, True))
    check("the request register is named as recorded, its response time not assessed and erasure a restriction (B-610)",
          ("the response time is not assessed" in instead, "an accepted erasure restricts and deletes nothing" in instead,
           (APP / "aurea_core" / "data_requests.py").exists()), (True, True, True))
    check("the modules those words point at exist",
          [p for p in ("llm/redaction.py", "aurea_core/withdrawal.py", "llm/usage.py", "aurea_core/ai_register.py", "aurea_core/ai_evaluation.py",
                       "aurea_core/ai_changes.py", "aurea_core/access_log.py", "aurea_core/incidents.py", "aurea_core/account_aggregator.py") if not (APP / p).exists()], [])
    check("no cyber framework, cloud, localisation, retention or Account Aggregator figure is invented",
          [k for k in law_figures.VERSIONS if re.search(r"^in_(cscrf|cloud|localis|log_retention|rebit|aa_|uidai|dpdp_(breach|notice|erasure))", k)], [])
    described = TOOLS["read_anchor_map"]
    check("the tool names every anchor it takes (the L200-6 four were missing)",
          [k for k in ANCHOR_KEYS if k not in described.description or k not in described.inputs[0].description], [])

    print("\n=== What has not been read is listed, never as a rule ===")
    check("each anchor lists what is not yet read", [a.key for a in am.ANCHORS if not a.unread], [])
    unread = {u.topic: u.instead for a in am.ANCHORS for u in a.unread}
    check("expense ratio caps stay with B-331", "B-331" in unread.get("Expense ratio caps", ""), True)
    check("exit-load norms and the exchange platforms are unread",
          [t for t in ("Exit-load norms", "BSE StAR MF order mechanics", "NSE NMF II order mechanics",
                       "Placement memorandum: drawdown, gate and valuation terms") if t not in unread], [])
    check("no expense ratio cap is held as a figure", [k for k in law_figures.VERSIONS if re.search(r"in_.*(_ter_|_ber_|expense_ratio)", k)], [])


def wiring_checks() -> None:
    print("\n=== The tool, who holds it, and where it opens ===")
    tool = TOOLS["read_anchor_map"]
    check("reading changes nothing", tool.change_state, ToolChangeState.NO)
    check("compliance, a branch leader or an administrator", tool.roles_required, READ_ROLES)
    check("nobody else holds it", [str(r) for r in R if r not in READ_ROLES
                                   and "read_anchor_map" in [getattr(t, "key", t) for t in tools_for_role(r)]], [])
    check("no client tool", "read_anchor_map" in CLIENT_TOOLS, False)
    check("open_view opens it for its readers", OPEN_VIEWS.get("anchor_map"),
          ("/studio/anchor-map", "Anchor map", {R.COMPLIANCE, R.BRANCH_LEADER}))
    check("open_view names it", "anchor_map" in TOOLS["open_view"].inputs[0].description, True)
    check("the conversation offers next steps", "read_anchor_map" in FOLLOWS, True)
    route = (APP / "api" / "anchor_map.py").read_text(encoding="utf-8")
    check("the route admits compliance and a branch leader only",
          re.search(r"require_roles\((.*?)\)\)", route).group(1), "UserRole.COMPLIANCE, UserRole.BRANCH_LEADER")
    check("the route only reads", [w for w in ("router.post", "router.put", "router.delete") if w in route], [])
    check("the route is registered", "anchor_map_api.router" in (APP / "api" / "router.py").read_text(encoding="utf-8"), True)

    front = ROOT / "frontend"
    read_ = lambda p: (front / p).read_text(encoding="utf-8")  # noqa: E731
    check("the tool draws a card and opens the view",
          ['case "read_anchor_map":' in read_(p) for p in ("app/workspace/components/artifacts/ArtifactRenderer.tsx", "lib/paneViews.ts")],
          [True, True])
    nav = read_("lib/nav.ts")
    check("the page is in the Compliance section", '"/studio/anchor-map"' in nav.split('key: "compliance"', 1)[1].split("] }", 1)[0], True)
    line = next(l for l in nav.splitlines() if 'href: "/studio/anchor-map"' in l)
    check("its menu entry is India's, for compliance and a branch leader", ('market: "IN"' in line, "roles: [C, B]" in line), (True, True))
    check("the pane and the page show one view", ("AnchorMapView" in read_("app/workspace/components/WorkPane.tsx"),
          "AnchorMapView" in read_("app/(app)/studio/anchor-map/page.tsx")), (True, True))
    card = read_("app/workspace/components/artifacts/AnchorMapCard.tsx")
    check("the card shows source, as-of day, where applied, counsel and what is unread", [w for w in (
        "anchor-map-card", "anchor-source", "anchor-as-of", "anchor-applied", "CounselChip", "anchor-unread", "Not applied", "anchor-assumed")
        if w not in card], [])
    check("an anchor with no rule draws no empty rule table", "anchor.rules.length > 0 &&" in card, True)
    check("no soft opacity on a status colour", re.findall(r"(?:ok|warn|crit|info)/\d", card), [])


def user(s, firm: Firm, name: str, role: R) -> User:
    u = User(id=uuid.uuid4(), firm_id=firm.id, email=f"{name.split()[0].lower()}@{firm.slug}.test", full_name=name, role=role,
             hashed_password="x", is_active=True)
    s.add(u)
    return u


async def reading_checks(s) -> None:
    firm = Firm(id=uuid.uuid4(), name="Neem", slug="neem-in", base_currency="INR", jurisdiction="IN", settings={})
    us = Firm(id=uuid.uuid4(), name="US", slug="us-a", base_currency="USD", jurisdiction="US", settings={})
    s.add_all([firm, us])
    await s.flush()
    people = {r: user(s, firm, f"{r.value.title()} Person", r) for r in R if r != R.SUPERADMIN}
    abroad = user(s, us, "Una Compliance", R.COMPLIANCE)
    await s.flush()
    today = firm_time.today(firm)
    comp = people[R.COMPLIANCE]

    def ex(u):
        return ToolExecutors(s, u.id, u.role, u.firm_id)

    async def count(model):
        return (await s.execute(select(func.count()).select_from(model))).scalar_one()

    print("\n=== A firm with no review: nothing reads as confirmed ===")
    before = (await count(CounselReview), await count(LedgerEntry))
    got = await am.view(s, firm, role=R.COMPLIANCE)
    rows = rules_of(got)
    check("every rule is read", sorted(rows), sorted(am.KEYS))
    check("every one is not reviewed", {r["counsel"]["state"] for r in rows.values()}, {"not_reviewed"})
    check("none confirmed", (got["counts"]["confirmed"], got["counts"]["not_reviewed"]), (0, len(am.KEYS)))
    check("each carries source, as-of day and where it is applied",
          [k for k, r in rows.items() if not (r["source"] and r["as_of"] and isinstance(r["applied_in"], list))], [])
    check("counts add up", (got["counts"]["rules"], got["counts"]["unread"], got["counts"]["not_applied"]),
          (len(am.KEYS), sum(len(a.unread) for a in am.ANCHORS), 1))
    check("it never says the firm is compliant", "nothing here says the firm is compliant" in got["note"], True)
    check("figures as a person reads them",
          (rows["in_pms_exit_load_y1"]["said"], rows["in_mf_cutoff_standard"]["said"], rows["in_fifo_rule"]["said"],
           rows["in_mf_overseas_etf_cap_usd"]["said"], rows["in_surcharge_new"]["said"]),
          ("3%", "15:00", "Rule", "USD 1,000,000,000", "Rate table"))
    check("a rupee figure is in rupees", rows["in_ia_fee_fixed_cap"]["said"].startswith(("Rs", "₹", "INR")), True)
    check("reading writes nothing", (await count(CounselReview), await count(LedgerEntry)), before)
    tracker = await counsel_review.overview(s, firm)
    states = {f["key"]: f["counsel"]["state"] for f in tracker["figures"]}
    check("counsel's tracker lists every rule, not reviewed", {states.get(k) for k in am.KEYS}, {"not_reviewed"})
    listed = dict(rate_card.listed_keys(today))
    check("a rule resting on a SEBI circular is on the February rate card",
          (listed.get("in_ia_trade_consent_rule"), listed.get("in_pms_high_water_mark_rule")), ("sebi_circular", "sebi_circular"))
    check("an Act's rule is not on the Budget's list", [k for k in ("in_fifo_rule", "in_gaar_threshold", "in_no_wash_sale_rule") if k in listed], [])

    print("\n=== Counsel's opinion, recorded by compliance, reads beside the rule ===")
    for key, outcome, note in (("in_fifo_rule", "confirmed", None),
                               ("in_aif_cat3_tax_rule", "not_confirmed", "No primary text was put to counsel.")):
        await counsel_review.record(s, firm, R.COMPLIANCE, by=comp.email, figure_key=key, reviewer="Counsel (invented)",
                                    reviewed_on=today, outcome=outcome, document="Opinion on file (invented)", note=note)
    got = await am.view(s, firm, role=R.COMPLIANCE)
    rows = rules_of(got)
    check("the reviewed two say what the reviewer said", (rows["in_fifo_rule"]["counsel"]["state"], rows["in_aif_cat3_tax_rule"]["counsel"]["state"]),
          ("confirmed", "not_confirmed"))
    check("and no other", (got["counts"]["confirmed"], got["counts"]["not_reviewed"]), (1, len(am.KEYS) - 2))
    check("a confirmed rule still says it was assumed from a note", rows["in_fifo_rule"]["assumed"], True)

    print("\n=== One anchor, and who may read ===")
    one = await am.view(s, firm, role=R.BRANCH_LEADER, anchor="AIF-SIF")
    check("one anchor by its key", ([a["key"] for a in one["anchors"]], one["counts"]["rules"] == len(one["anchors"][0]["rules"])),
          (["aif_sif"], True))
    await refused("an unknown anchor is refused with the anchors", am.view(s, firm, role=R.COMPLIANCE, anchor="banking"), "platforms")
    for role in R:
        if role not in READ_ROLES:
            await refused(f"{role.value} does not read it", am.view(s, firm, role=role), "compliance")
    await refused("nobody unnamed reads it", am.view(s, firm, role=None), "compliance")
    empty = await am.view(s, firm, role=R.COMPLIANCE, anchor="enforcement")
    check("an anchor with no rule held reads as unread alone",
          (empty["anchors"][0]["rules"], empty["counts"]["rules"], empty["counts"]["unread"] > 0), ([], 0, True))
    check("and says so in the conversation", "0 rule(s)" in am.said(empty) and "PIT" in am.said(empty), True)
    check("a US firm is told it is India's", (await am.view(s, us, role=R.COMPLIANCE))["applies"], False)

    print("\n=== In the conversation ===")
    answer = await ex(comp).execute("read_anchor_map", {})
    check("it names each anchor", [a.label for a in am.ANCHORS if a.label not in answer["message"]], [])
    check("and what is not yet read", ("Not yet read: " in answer["message"], "Exit-load norms" in answer["message"]), (True, True))
    check("the tool's rows keep counsel's word", rules_of(answer)["in_fifo_rule"]["counsel"]["state"], "confirmed")
    check("another firm's review is its own", rules_of(await am.view(s, Firm(id=uuid.uuid4(), name="O", slug="o-in", base_currency="INR",
          jurisdiction="IN", settings={}), role=R.COMPLIANCE))["in_fifo_rule"]["counsel"]["state"], "not_reviewed")
    for role in (R.ADVISER, R.RESEARCH_CIO, R.CLIENT):
        await refused(f"the tool refuses {role.value}", ex(people[role]).execute("read_anchor_map", {}), "")
    check("a US firm through the tool", (await ex(abroad).execute("read_anchor_map", {}))["applies"], False)
    check("open_view opens it", (await ex(comp).execute("open_view", {"view": "anchor_map"}))["view"], "/studio/anchor-map")
    await refused("open_view refuses an adviser", ex(people[R.ADVISER]).execute("open_view", {"view": "anchor_map"}), "")


async def migrated_model_checks(s) -> None:
    print("\n=== A migrated client's model is never picked by chance (B-455) ===")
    firm = Firm(id=uuid.uuid4(), name="Teak", slug="teak-in", base_currency="INR", jurisdiction="IN", settings={})
    s.add(firm)
    await s.flush()
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)

    async def model(name, days, retired=False):
        m = ModelPortfolio(id=uuid.uuid4(), firm_id=firm.id, name=name, drift_band=0.05, created_at=t0 + timedelta(days=days),
                           retired_on=t0.date() if retired else None)
        s.add(m)
        await s.flush()
        return m

    check("no model on file: none", await model_for_migrated(s, firm.id), None)
    debt = await model("Core Debt", 0)
    check("the only open model is taken", (await model_for_migrated(s, firm.id)).name, "Core Debt")
    growth = await model("Core Growth", 1)
    check("two with none named balanced: none, for a person", await model_for_migrated(s, firm.id), None)
    old = await model("Old Balanced", 2, retired=True)
    check("a retired balanced model takes nobody", await model_for_migrated(s, firm.id), None)
    balanced = await model("Core Balanced", 3)
    await model("Balanced Two", 4)
    check("the longest standing open balanced model, though the debt model is older", (await model_for_migrated(s, firm.id)).name,
          "Core Balanced")

    async def commit():
        batch = BookIntegrationBatch(id=uuid.uuid4(), firm_id=firm.id, source_firm="Acquired (invented)", status=BookBatchStatus.RECONCILED,
                                     feed={"clients": [], "securities": [], "holdings": []}, mappings={}, stats={}, committed={})
        s.add(batch)
        await s.flush()
        name = f"Client {uuid.uuid4().hex[:6]}"
        ctx = SimpleNamespace(session=s, firm=firm, subject=SimpleNamespace(id=batch.id))
        rec = SimpleNamespace(modified_payload=None, payload={"client_mappings": [{"inbound": name, "action": "create"}]})
        done = await BookIntegrationAgent().act(ctx, rec)
        made = (await s.execute(select(Mandate).where(Mandate.firm_id == firm.id, Mandate.name == f"{name} — Migrated"))).scalar_one()
        return done, made

    done, made = await commit()
    check("committing puts the new mandate on it and says so", (made.model_portfolio_id, "Core Balanced model" in done["note"]),
          (balanced.id, True))
    for m in (balanced, old):
        m.retired_on = t0.date()
    two = (await s.execute(select(ModelPortfolio).where(ModelPortfolio.firm_id == firm.id, ModelPortfolio.name == "Balanced Two"))).scalar_one()
    two.retired_on = t0.date()
    await s.flush()
    done, made = await commit()
    check("with no clear choice the mandate carries no model and the note says a person chooses",
          (made.model_portfolio_id, "a person chooses" in done["note"]), (None, True))
    check("neither of the two open models was given", {debt.id, growth.id} & {made.model_portfolio_id}, set())


async def coverage_checks(s) -> None:
    print("\n=== Model coverage on the construction scoreboard, from an approved version (B-455) ===")
    firm = Firm(id=uuid.uuid4(), name="Sal", slug="sal-in", base_currency="INR", jurisdiction="IN",
                settings={"licences": ["investment_adviser"]})
    s.add(firm)
    await s.flush()
    comp = user(s, firm, "Cora Compliance", R.COMPLIANCE)
    research = user(s, firm, "Rita Research", R.RESEARCH_CIO)
    manager = user(s, firm, "Pia Manager", R.PORTFOLIO_TEAM)
    await s.flush()
    today = firm_time.today(firm)

    async def product(symbol, real=True):
        i = Instrument(id=uuid.uuid4(), firm_id=firm.id, symbol=symbol, name=symbol, asset_class="equity", currency="INR", values_tags={})
        s.add(i)
        s.add(Price(firm_id=firm.id, instrument_id=i.id, as_of=today, close=100, currency="INR",
                    source="test" if real else "synthetic", is_real=real))
        await s.flush()
        return i

    nifty, made_up = await product("NIFTY"), await product("MADEUP", real=False)
    await platform_admin.save_model_portfolio(s, firm, research, name="Governed", description="d", drift_band=0.05)
    governed = (await s.execute(select(ModelPortfolio).where(ModelPortfolio.firm_id == firm.id))).scalar_one()

    async def mandate(name, value, model_id, instrument):
        home = Household(id=uuid.uuid4(), firm_id=firm.id, name=name)
        s.add(home)
        await s.flush()
        person = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name=f"{name} Holder")
        s.add(person)
        await s.flush()
        m = Mandate(id=uuid.uuid4(), firm_id=firm.id, person_id=person.id, name=f"{name} mandate", mandate_type="advisory",
                    suitability={}, constraints={"service_track": "investment_adviser"}, model_portfolio_id=model_id)
        s.add(m)
        await s.flush()
        a = Account(id=uuid.uuid4(), firm_id=firm.id, mandate_id=m.id, name=f"{name} account", currency="INR", cash_balance=0)
        s.add(a)
        await s.flush()
        s.add(Holding(firm_id=firm.id, account_id=a.id, instrument_id=instrument.id, quantity=value / 100, market_value=value,
                      cost_basis=value))
        await s.flush()

    await mandate("Amber", 750000, governed.id, nifty)
    await mandate("Birch", 250000, None, nifty)

    async def reading():
        view = await cs.view(s, firm, role=R.COMPLIANCE, user_id=comp.id)
        return next(m for m in view["metrics"] if m["key"] == "model_coverage")

    got = await reading()
    check("before approval the model's follower is outside", (got["assessed"], got["rate_pct"], sorted(r[3] for r in got["rows"])),
          (True, 0.0, ["Model not governed", "No model"]))
    await model_governance.propose(s, firm, research, model="Governed", lines=[{"symbol": "NIFTY", "target_weight": 1.0}],
                                   pack="A test proposal pack for the governed model.", pack_document="Pack on file", label="v1")
    await model_governance.decide(s, firm, manager, model="Governed", decision="approve", minutes_document="Minutes on file")
    got = await reading()
    check("an approved version's follower is inside", (got["numerator"]["value"], got["denominator"]["value"], got["rate_pct"]),
          (750000, 1000000, 75.0))
    check("the rest is named with why and its value", [(r[0], r[3]) for r in got["rows"]], [("Birch", "No model")])
    check("the same figure the Models page reads", (await model_governance.coverage(s, firm))["share"], 0.75)
    check("and it opens the models", got["view"], "/studio/models")
    await mandate("Cedar", 500000, governed.id, made_up)
    got = await reading()
    check("a mandate on a synthetic price changes neither side and is named",
          (got["numerator"]["value"], got["denominator"]["value"], got["data"]["unpriced"],
           [(r[0], r[3], r[4]) for r in got["rows"] if r[0] == "Cedar"]),
          (750000, 1000000, 1, [("Cedar", "No real price", "not assessed")]))
    for price in (await s.execute(select(Price).where(Price.firm_id == firm.id))).scalars().all():
        price.source, price.is_real = "synthetic", False
    await s.flush()
    got = await reading()
    check("on invented prices alone it is not assessed and says why",
          (got["assessed"], got["count"], got["missing"][0]), (False, "not assessed", "No managed assets on a real price to count"))


async def db_checks() -> None:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as s:
            await reading_checks(s)
            await migrated_model_checks(s)
            await coverage_checks(s)
    finally:
        await db.dispose()


async def main() -> int:
    map_checks()
    wiring_checks()
    await db_checks()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for label in FAIL:
        print(f"  FAILED: {label}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
