"""An Indian firm's obligations grid and conflicts inventory (B-559).

Writes the Indian rows the firm does not have, and marks inactive (never deletes) the US rows `conflicts_wsp_backfill`
once wrote to every firm, with a history entry saying why. A US row whose words a person has since changed, or whose state
a person has changed, is theirs and is left alone. Nothing is evidenced or reviewed here, and where the firm has to say how
it mitigates or discloses a conflict the row says "Not recorded". The wording of each row is unreviewed by counsel.

Idempotent. Called by `seed.india_demo_backfill` and, for any Indian firm, `seed.conflicts_wsp_backfill`.
"""
from __future__ import annotations

from sqlalchemy import select

from app.aurea_core import compliance_artefacts, firm_time, licences, markets
from app.models.compliance_program import ComplianceProgramEvent, ConflictInventoryItem, WSPRule
from seed import conflicts_wsp_backfill as us

UNREAD = "Wording not reviewed by counsel."
WHY_INACTIVE = "A US rule on an Indian firm: marked inactive, not deleted (B-559)."
IA = ("investment_adviser",)
PMS = ("pms_discretionary", "pms_non_discretionary", "pms_advisory")
ANY: tuple[str, ...] = ()

# key, licences it needs (none: every Indian firm), obligation, who, activity, frequency, evidence
ROWS = [
    ("in.ia.agreement_mitc", IA, "Signed advisory agreement with the MITC before advice or fee (SEBI IA Master Circular)",
     "Compliance Officer", "The pre-advice gate holds advice and fee until it is on file.", "per_event", "The signed agreement."),
    ("in.ia.risk_profile", IA, "Risk profile complete and consented before advice (SEBI IA Regulations)",
     "Compliance Officer", "The pre-advice gate holds advice until it is on file.", "per_event", "The consented questionnaire."),
    ("in.ia.advice_record", IA, "Record of each recommendation and its rationale (SEBI IA Regulations)",
     "Principal Officer", "Advisers record advice with its facts and the alternatives rejected.", "per_event", "The advice file."),
    ("in.ia.advice_sample_audit", IA, "Internal sample of advice files", "Compliance Officer",
     "A drawn sample of advice files is reviewed.", "not_stated", "Review results by item."),
    ("in.ia.fee_invoice", IA, "Fee within the family cap, invoiced (SEBI IA Master Circular)", "Compliance Officer",
     "The billing run holds a fee over the cap.", "per_event", "The issued invoice."),
    ("in.ia.certificates", IA, "NISM certification current for those who advise", "Compliance Officer",
     "Certificates are recorded and renewal tasks raised.", "not_stated", "The certificate."),
    ("in.ia.annual_audit", IA, "Annual compliance audit (SEBI IA Master Circular para 1(xiv))", "Compliance Officer",
     "Compliance records the audit as filed on the calendar.", "annual", "The filing and its reference."),
    ("in.ia.half_yearly_report", IA, "Half-yearly report to IAASB (SEBI IA Master Circular para 30.4)", "Compliance Officer",
     "Compliance records the filing on the calendar.", "half_yearly", "The filing and its reference."),
    ("in.ia.segregation_certificate", IA, "Client-level segregation certificate (SEBI IA Master Circular)", "Compliance Officer",
     "Compliance records the certificate on the calendar.", "annual", "The filing and its reference."),
    ("in.ia.complaint_data", IA, "Complaint data published monthly (SEBI IA Master Circular paras 2.4, 7.5)", "Compliance Officer",
     "Compliance records the publication on the calendar.", "monthly", "The filing and its reference."),
    ("in.pms.monthly_report", PMS, "Portfolio manager's monthly report to SEBI and APMI", "Compliance Officer",
     "Compliance records the filing on the calendar.", "monthly", "The filing and its reference."),
    ("in.complaints.register", ANY, "Complaints registered and resolved on their clock (SEBI SCORES framework)", "Compliance Officer",
     "Each complaint and its steps are recorded.", "per_event", "The complaints register."),
    ("in.ads.preapproval", ANY, "Advertisements approved before use (SEBI Advertisement Code)", "Compliance Officer",
     "Compliance decides each submission.", "per_event", "The decision on the submission."),
    ("in.separation.group_trail", IA, "Advice kept apart from distribution (SEBI IA Regulations)", "Compliance Officer",
     "Compliance records group entities and trail from statements.", "not_stated", "Entity and trail records."),
    ("in.pmla.screening", ANY, "Sanctions and PEP screening hits decided (PMLA)", "Principal Officer",
     "A person decides each hit.", "per_event", "The decision and its reason."),
    ("in.pmla.monitoring", ANY, "Transaction alerts decided and FIU-IND reports recorded (PMLA)", "Principal Officer",
     "Compliance closes or escalates each alert.", "per_event", "Alert decisions and report references."),
    ("in.pmla.training", ANY, "Staff trained on money-laundering typologies (PMLA)", "Principal Officer",
     "Compliance records who was trained, on what and when.", "not_stated", "The training register."),
    ("in.pmla.independent_test", ANY, "Independent testing of the AML programme (PMLA)", "Designated Director",
     "Compliance records the test and its findings.", "not_stated", "The audit register."),
    ("in.pmla.escalation", ANY, "Escalation to the Principal Officer rehearsed", "Principal Officer",
     "Compliance records each rehearsal.", "not_stated", "The rehearsal record."),
    ("in.records.decision_ledger", ANY, "Books and records of each advice decision (SEBI record keeping)", "Compliance Officer",
     "Each decision is written to a hash-chained ledger.", "per_event", "The ledger entry."),
    ("in.change.register", ANY, "Regulatory changes read and turned into dated procedure updates", "Compliance Officer",
     "Compliance records each change, who read it, its impact and the procedure updated.", "not_stated", "The change register."),
    ("in.associations.register", ANY, "Arrangements with referrers and content creators recorded and reviewed (SEBI association restrictions)",
     "Compliance Officer", "Compliance records each arrangement from its document and each review of it.", "not_stated",
     "The association register."),
    ("in.channel.off_channel", ANY, "Advice given by phone or personal chat is recorded and kept", "Compliance Officer",
     "A person checks that advice given outside Astra is on record.", "not_stated", "The check, filed by the person."),
]

NOT_RECORDED = "Not recorded."
# key, title, how it harms, mitigation, disclosure. Mitigation and disclosure name only what the platform itself enforces.
CONFLICTS = [
    ("in.advice_vs_distribution", "Advice against distribution",
     "A group company is paid trail on money the firm is paid to advise on.",
     "Group entities and trail are recorded from statements and flagged; a regular plan is not bought on an adviser's track.", NOT_RECORDED),
    ("in.referral_arrangements", "Referral arrangements", "Who is recommended may follow who pays for the introduction.",
     NOT_RECORDED, NOT_RECORDED),
    ("in.second_opinion_fee", "Second-opinion fee on assets held with others",
     "A fee on assets distributed elsewhere may sit beside the commission already paid on them.",
     "Each fee is recorded and read against the cap on file.", NOT_RECORDED),
    ("in.platform_revenue_share", "Platform revenue share", "The platform or product used may follow what it pays the firm.",
     NOT_RECORDED, NOT_RECORDED),
    ("in.group_products", "Group products", "The firm or its group earns twice when a client holds a group product.",
     "A conflicted product is offered only after compliance signs it off.",
     "A message naming a conflicted product carries its disclosure."),
]


async def add(s, firm) -> int:
    """How many rows were written or marked inactive."""
    if markets.code(firm.jurisdiction) != "IN":
        return 0
    today = firm_time.today(firm)
    held = {licence.key for licence in licences.held(firm)}
    rules = {r.rule_key: r for r in (await s.execute(select(WSPRule).where(WSPRule.firm_id == firm.id))).scalars().all()}
    conflicts = {c.conflict_key: c for c in (await s.execute(
        select(ConflictInventoryItem).where(ConflictInventoryItem.firm_id == firm.id))).scalars().all()}
    # A row a person has changed since (including switching it back on) is theirs.
    touched = {(e.subject, e.subject_key) for e in (await s.execute(select(ComplianceProgramEvent).where(
        ComplianceProgramEvent.firm_id == firm.id, ComplianceProgramEvent.kind.in_(("added", "changed"))))).scalars().all()}
    n = 0

    def history(subject: str, key: str, field: str, before, after) -> None:
        s.add(ComplianceProgramEvent(firm_id=firm.id, subject=subject, subject_key=key, kind="changed", happened_on=today,
                                     note=WHY_INACTIVE, changes={field: [before, after]}, recorded_by="seed"))

    for spec in us.WSP_ROWS:
        row = rules.get(spec["rule_key"])
        if row and row.is_active and not row.change_log and ("rule", row.rule_key) not in touched \
                and row.obligation == spec["obligation"]:
            row.is_active = False
            history("rule", row.rule_key, "is_active", True, False)
            n += 1
    for spec in us.CONFLICTS:
        row = conflicts.get(spec["conflict_key"])
        if row and row.status == "active" and ("conflict", row.conflict_key) not in touched and all(
                getattr(row, f) == spec[f] for f in ("title", "mechanism_of_harm", "mitigation", "disclosure")):
            row.status = "retired"
            history("conflict", row.conflict_key, "status", "active", "retired")
            n += 1
    for key, needs, obligation, role, activity, frequency, evidence in ROWS:
        if key in rules or (needs and not held & set(needs)):
            continue
        s.add(WSPRule(firm_id=firm.id, rule_key=key, obligation=obligation, designated_role=role, supervisory_activity=activity,
                      frequency=frequency, evidence_description=f"{evidence} {UNREAD}", is_active=True, change_log=[],
                      evidence_automated=key in compliance_artefacts.READERS))
        n += 1
    for key, title, harm, mitigation, disclosure in CONFLICTS:
        if key in conflicts:
            continue
        s.add(ConflictInventoryItem(firm_id=firm.id, conflict_key=key, title=title, mechanism_of_harm=harm, mitigation=mitigation,
                                    disclosure=disclosure, owner="Compliance", status="active", notes=UNREAD))
        n += 1
    await s.flush()
    return n
