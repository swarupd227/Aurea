"""Exports of the firm's own records: the client master, the transactions and the SIP registry (B-615, L200-8 India
section 2 and 5; gap analysis item 16).

**What leaves.** Three files, each a CSV of fixed columns, for the whole firm or one household:

  client_master   households, people, legal entities, mandates and accounts, read from the contract records the native
                  adapter produces (app/foundation/adapters/native.py), so the file carries what the contract carries
  transactions    every booked transaction, from the same contract records, with its account and household
  sip_registry    every SIP registration, with its fund, amount, day, dates, step-up and where its evidence is

**A PAN is masked here too.** It is shown masked everywhere (aurea_core/pan.py) and this file is no exception. Whether a
portability export should carry the whole identifier is the owner's decision, and is not taken here. Nested details (a
person's KYC and profile, a household's values, a mandate's suitability and constraints, a transaction's lineage) are not
in a CSV and are named in `LEFT_OUT`. Nothing about screening, monitoring, the access log or a staff note is in any file.

**Who.** Compliance, who answer an access request, and the administrator, who already holds the firm's import and its
client list (`decision_rights.DATA_EXPORTERS`). An adviser, operations and a client export nothing here.

**Every export is on the audit log**: who, which file, how many rows, which household if one, which data request if one,
that the PAN was masked and that account and folio numbers are as on record (the owner's decision, 26 Dec). Never the contents. A file opened in a spreadsheet runs nothing: a text cell that starts with
=, +, - or @ is written with a leading apostrophe (`safe`).

    summary(session, firm, role=)                               what can be exported, with row counts, and the exports made
    download(session, firm, user, dataset, household_id=, request=)   the file, and its audit entry
"""
from __future__ import annotations

import csv
import io
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, pan
from app.core import decision_rights
from app.models.enums import UserRole
from app.models.graph import Account, Household, LegalEntity, Mandate, Person
from app.models.identity import AuditEvent, User
from app.models.portfolio import Instrument, Transaction
from app.models.sip import Sip
from app.models.tenant import Firm

EXPORTERS = decision_rights.DATA_EXPORTERS
REFUSED = "An export of the client master, the transactions or the SIP registry is made by compliance or the administrator."
EVENT = "data.exported"
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
RECENT = 50

COLUMNS: dict[str, tuple[str, ...]] = {
    "client_master": ("record", "id", "household_id", "household", "name", "preferred_name", "email", "date_of_birth", "pan_masked",
                      "segment", "entity_type", "jurisdiction", "owner_id", "mandate_type", "model_portfolio", "mandate_id",
                      "account_number", "custodian", "currency", "registration_type", "status", "is_active", "closed_on", "left_on",
                      "deceased_on"),
    "transactions": ("id", "household_id", "household", "account_id", "account", "account_number", "trade_date", "txn_type", "symbol",
                     "quantity", "price", "amount", "currency"),
    "sip_registry": ("id", "household_id", "household", "account_id", "account", "account_number", "symbol", "fund", "amount", "currency",
                     "day_of_month", "starts_on", "ends_on", "ended_on", "end_reason", "step_up_percent", "step_up_every_months",
                     "step_up_cap", "last_month", "instalments_tried", "evidence_ref", "simulated", "recorded_by"),
}
DATASETS = {"client_master": "Client master", "transactions": "Transactions", "sip_registry": "SIP registry"}
LEFT_OUT = ["KYC and profile details", "Household values", "Mandate suitability and constraints", "Transaction lineage",
            "Screening, monitoring and the access log", "Staff notes and messages"]
PAN_SAID = {"state": "masked", "label": "PAN masked", "waits_for": "Owner: whether a portability export carries it whole"}


class ExportError(ValueError):
    """This cannot be exported, with the reason."""


def _role(role) -> UserRole | None:
    try:
        return UserRole(role)
    except ValueError:
        return None


def safe(value) -> str | int | float:
    """One cell. Text that a spreadsheet would run as a formula is written as text; a number stays a number."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    text = str(value)
    return "'" + text if text.startswith(FORMULA_STARTS) else text


def to_csv(columns: tuple[str, ...], rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([safe(row.get(c)) for c in columns])
    return out.getvalue()


async def _household(session: AsyncSession, firm: Firm, household_id: uuid.UUID | None) -> Household | None:
    if household_id is None:
        return None
    home = await session.get(Household, household_id)
    if home is None or home.firm_id != firm.id:
        raise ExportError("Household not found.")
    return home


async def _client_master(session: AsyncSession, firm: Firm, only: Household | None) -> list[dict]:
    """Households, people, entities, mandates and accounts, from the contract records, each with its household."""
    from app.foundation.adapters.native import NativeAdapter

    native = NativeAdapter()
    parties = await native.export(session, firm, "parties")
    accounts = await native.export(session, firm, "accounts")
    pans = {str(i): p for model in (Person, LegalEntity)
            for i, p in (await session.execute(select(model.id, model.pan).where(model.firm_id == firm.id))).all()}
    names = {r.external_id: r.name for r in parties if r.entity == "household"}
    home_of = {r.external_id: r.household_ref for r in parties if r.entity in ("person", "legal_entity")}
    rows: list[dict] = []
    for r in parties:
        if r.entity == "household":
            rows.append({"record": "household", "id": r.external_id, "household_id": r.external_id, "household": r.name, "name": r.name,
                         "segment": r.segment, "left_on": r.left_on})
        elif r.entity == "person":
            rows.append({"record": "person", "id": r.external_id, "household_id": r.household_ref, "household": names.get(r.household_ref),
                         "name": r.full_name, "preferred_name": r.preferred_name, "email": r.email, "date_of_birth": r.date_of_birth,
                         "pan_masked": pan.mask(pans.get(r.external_id)), "segment": r.segment, "deceased_on": r.deceased_on})
        else:
            rows.append({"record": "legal_entity", "id": r.external_id, "household_id": r.household_ref, "household": names.get(r.household_ref),
                         "name": r.name, "pan_masked": pan.mask(pans.get(r.external_id)), "entity_type": r.entity_type,
                         "jurisdiction": r.jurisdiction})
    mandate_home: dict[str, str | None] = {}
    for r in accounts:
        if r.entity == "mandate":
            owner = r.person_ref or r.entity_ref
            mandate_home[r.external_id] = home_of.get(owner)
            rows.append({"record": "mandate", "id": r.external_id, "household_id": home_of.get(owner), "household": names.get(home_of.get(owner)),
                         "name": r.name, "owner_id": owner, "mandate_type": r.mandate_type, "model_portfolio": r.model_portfolio,
                         "is_active": r.is_active})
        else:
            home = mandate_home.get(r.mandate_ref)
            rows.append({"record": "account", "id": r.external_id, "household_id": home, "household": names.get(home), "name": r.name,
                         "mandate_id": r.mandate_ref, "account_number": r.account_number, "custodian": r.custodian, "currency": r.currency,
                         "registration_type": r.registration_type, "status": r.status, "closed_on": r.closed_on})
    return [r for r in rows if only is None or r["household_id"] == str(only.id)]


async def _accounts(session: AsyncSession, firm: Firm) -> dict[uuid.UUID, dict]:
    """Each account with its household, through its mandate's owner."""
    homes = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm.id))).scalars().all()}
    owner_home = {i: h for model in (Person, LegalEntity)
                  for i, h in (await session.execute(select(model.id, model.household_id).where(model.firm_id == firm.id))).all()}
    mandate_home = {m.id: owner_home.get(m.person_id or m.entity_id)
                    for m in (await session.execute(select(Mandate).where(Mandate.firm_id == firm.id))).scalars().all()}
    out = {}
    for a in (await session.execute(select(Account).where(Account.firm_id == firm.id))).scalars().all():
        home = mandate_home.get(a.mandate_id)
        out[a.id] = {"household_id": str(home) if home else None, "household": homes.get(home), "account_id": str(a.id), "account": a.name,
                     "account_number": a.account_number, "currency": a.currency}
    return out


async def _transactions(session: AsyncSession, firm: Firm, only: Household | None) -> list[dict]:
    from app.foundation.adapters.native import NativeAdapter

    accounts = {str(k): v for k, v in (await _accounts(session, firm)).items()}
    rows = []
    for r in await NativeAdapter().export(session, firm, "activity"):
        account = accounts.get(r.account_ref) or {"account_id": r.account_ref}
        if only is not None and account.get("household_id") != str(only.id):
            continue
        rows.append({**account, "id": r.external_id, "trade_date": r.trade_date, "txn_type": r.txn_type, "symbol": r.symbol,
                     "quantity": r.quantity, "price": r.price, "amount": r.amount})
    return sorted(rows, key=lambda r: (str(r["trade_date"]), r["id"]))


async def _sip_registry(session: AsyncSession, firm: Firm, only: Household | None) -> list[dict]:
    accounts = await _accounts(session, firm)
    funds = {i.id: i for i in (await session.execute(select(Instrument).where(Instrument.firm_id == firm.id))).scalars().all()}
    rows = []
    for s in (await session.execute(select(Sip).where(Sip.firm_id == firm.id).order_by(Sip.starts_on, Sip.created_at))).scalars().all():
        account = accounts.get(s.account_id) or {"account_id": str(s.account_id)}
        if only is not None and account.get("household_id") != str(only.id):
            continue
        fund = funds.get(s.instrument_id)
        rows.append({**account, "id": str(s.id), "symbol": fund.symbol if fund else None, "fund": fund.name if fund else None,
                     "amount": s.amount, "currency": firm.base_currency, "day_of_month": s.day_of_month, "starts_on": s.starts_on,
                     "ends_on": s.ends_on, "ended_on": s.ended_on, "end_reason": s.end_reason, "step_up_percent": s.step_up_percent,
                     "step_up_every_months": s.step_up_every_months, "step_up_cap": s.step_up_cap, "last_month": s.last_month,
                     "instalments_tried": len([h for h in (s.history or []) if h.get("status") != "paused"]),
                     "evidence_ref": s.evidence_ref, "simulated": bool(s.simulated), "recorded_by": s.recorded_by})
    return rows


_BUILDERS = {"client_master": _client_master, "transactions": _transactions, "sip_registry": _sip_registry}


async def rows_of(session: AsyncSession, firm: Firm, dataset: str, household_id: uuid.UUID | None = None) -> list[dict]:
    if dataset not in _BUILDERS:
        raise ExportError(f"The export is one of {', '.join(DATASETS)}.")
    return await _BUILDERS[dataset](session, firm, await _household(session, firm, household_id))


async def prepare(session: AsyncSession, firm: Firm, *, role, dataset: str, household_id: uuid.UUID | None = None, request: str | None = None) -> dict:
    """What a download would carry, checked: who, which file, whose, and the data request it answers if one is named."""
    if _role(role) not in EXPORTERS:
        raise ExportError(REFUSED)
    key = (dataset or "").strip().lower()
    rows = await rows_of(session, firm, key, household_id)
    reference = None
    if request:
        from app.aurea_core import data_requests

        try:
            asked = await data_requests._one(session, firm, request)
        except data_requests.DataRequestError as exc:
            raise ExportError(str(exc))
        if asked.kind != "access":
            raise ExportError(f"{asked.reference} is not an access request.")
        if asked.household_id is None or asked.household_id != household_id:
            raise ExportError(f"{asked.reference} is about another household, or none: export that household's file.")
        reference = asked.reference
    today = firm_time.today(firm)
    scope = "household" if household_id else "firm"
    return {"dataset": key, "label": DATASETS[key], "rows": rows, "count": len(rows), "household_id": household_id, "request": reference,
            "filename": f"{key.replace('_', '-')}-{scope}-{today.isoformat()}.csv"}


async def download(session: AsyncSession, firm: Firm, user: User, dataset: str, *, household_id: uuid.UUID | None = None,
                   request: str | None = None) -> tuple[str, str, int]:
    """The file's name, its text and its row count; and one audit entry that says who took what, never its contents."""
    from app.aurea_core import platform_admin

    p = await prepare(session, firm, role=user.role, dataset=dataset, household_id=household_id, request=request)
    text = to_csv(COLUMNS[p["dataset"]], p["rows"])
    platform_admin.audit(session, firm.id, user, EVENT, subject=p["dataset"], detail={
        "dataset": p["dataset"], "rows": p["count"], "scope": "household" if household_id else "firm",
        "household_id": str(household_id) if household_id else None, "request": p["request"], "pan": "masked", "account_numbers": "account and folio numbers as on record", "format": "csv"})
    await session.flush()
    return p["filename"], text, p["count"]


async def summary(session: AsyncSession, firm: Firm, *, role) -> dict:
    if _role(role) not in EXPORTERS:
        raise ExportError(REFUSED)

    async def count(model) -> int:
        return (await session.execute(select(func.count()).select_from(model).where(model.firm_id == firm.id))).scalar_one()

    counts = {"client_master": sum([await count(m) for m in (Household, Person, LegalEntity, Mandate, Account)]),
              "transactions": await count(Transaction), "sip_registry": await count(Sip)}
    events = (await session.execute(select(AuditEvent).where(AuditEvent.firm_id == firm.id, AuditEvent.event_type == EVENT)
                                    .order_by(AuditEvent.created_at.desc()).limit(RECENT))).scalars().all()
    people = {u.id: u for u in (await session.execute(select(User).where(User.id.in_({e.actor_id for e in events if e.actor_id})))).scalars().all()} if events else {}
    home_ids = {uuid.UUID(e.detail["household_id"]) for e in events if (e.detail or {}).get("household_id")}
    homes = {str(h.id): h.name for h in (await session.execute(select(Household).where(
        Household.firm_id == firm.id, Household.id.in_(home_ids)))).scalars().all()} if home_ids else {}
    made = []
    for e in events:
        d, who = e.detail or {}, people.get(e.actor_id)
        made.append({"at": firm_time.today(firm, e.created_at).isoformat() if e.created_at else None,
                     "by": (who.full_name or who.email) if who else "No longer on file",
                     "role": str(getattr(who.role, "value", who.role)) if who else None,
                     "dataset": d.get("dataset"), "label": DATASETS.get(d.get("dataset") or "", d.get("dataset")), "rows": d.get("rows"),
                     "scope": d.get("scope"), "household": homes.get(d.get("household_id") or ""), "request": d.get("request"), "pan": d.get("pan")})
    return {"as_of": firm_time.today(firm).isoformat(), "pan": PAN_SAID, "format": "CSV", "left_out": LEFT_OUT,
            "made_by": "Compliance or the administrator", "audit": "Each export is on the audit log: who, which file and how many rows",
            "datasets": [{"key": k, "label": v, "rows": counts[k], "columns": len(COLUMNS[k])} for k, v in DATASETS.items()],
            "exports": made, "exports_shown": len(made)}


def said(v: dict) -> str:
    sets = "; ".join(f"{d['label']} {d['rows']} row(s)" for d in v["datasets"])
    return (f"Three files can be exported as CSV, for the firm or one household: {sets}. They download from the Data exports page, "
            f"and each export is on the audit log with who took it and how many rows, never its contents; {v['exports_shown']} on record. "
            "A PAN is masked in every file; whether a portability export should carry it whole is the owner's decision.")
