"""Exports of the firm's own records: the client master, the transactions and the SIP registry (B-615, L200-8 India
section 2 and 5; gap analysis item 16).

**What leaves.** Three files, each a CSV of fixed columns, for the whole firm or one household:

  client_master   households, people, legal entities, mandates and accounts, read from the contract records the native
                  adapter produces (app/foundation/adapters/native.py), so the file carries what the contract carries
  transactions    every booked transaction, from the same contract records, with its account and household
  sip_registry    every SIP registration, with its fund, amount, day, dates, step-up and where its evidence is

  contract_records  (B-653) one JSON file of every contract record the native adapter produces, domain by domain: parties,
                  accounts, positions (holdings and tax lots), activity, prices (instruments and prices) and the CRM, with
                  the nested details a CSV cannot carry (a person's KYC and profile, a household's values, a mandate's
                  suitability and constraints, an entity's governance, a transaction's lineage). For one household it
                  carries that household's records, the instruments and prices it holds or traded, and the CRM contacts
                  recorded against that household with their opportunities and activities; a contact tied to no
                  household is the firm's and is in the firm's file alone.

**A PAN is masked here too.** It is shown masked everywhere (aurea_core/pan.py) and no file is an exception (the owner's
decision, 26 Dec; a whole PAN is B-652 and is not built). Account and folio numbers are as on record. Nothing about
screening, monitoring, the access log or a staff note is in any file.

**Inside the nested details, identifiers are masked by the name of their field** (`classify`), the conservative line until
the owner decides each: a PAN as everywhere; a government identifier (Aadhaar, passport, a tax id, a licence or other id
number) and a bank identifier (a bank account, IBAN, UPI address, card number) to the last four. A date of birth, a phone
number and an email address are left whole, as the client master already carries them. A field that names screening or
monitoring, and a free-text note (a household's notes, a CRM contact's notes, a CRM activity's detail, any nested note or
comment), is withheld. Two shapes are caught wherever they sit: a PAN, and twelve digits alone, which is how an Aadhaar
number is written. **This is by field name and those two shapes, not a reading of the text**: an identifier written
inside other free text, or under a field name this does not know, goes out as written, and `masking.rule` in the file
says so. The file and the audit entry both list, by field name and never by value, what was masked, what was left whole
and what was withheld.

**Who.** Compliance, who answer an access request, and the administrator, who already holds the firm's import and its
client list (`decision_rights.DATA_EXPORTERS`). An adviser, operations and a client export nothing here.

**Every export is on the audit log**: who, which file, how many rows, which household if one, which data request if one,
that the PAN was masked and that account and folio numbers are as on record (the owner's decision, 26 Dec); for the JSON
file also how many records of each kind and the field names masked, left whole and withheld. Never the contents. A file opened in a spreadsheet runs nothing: a text cell that starts with
=, +, - or @ is written with a leading apostrophe (`safe`).

    summary(session, firm, role=)                               what can be exported, with row counts, and the exports made
    download(session, firm, user, dataset, household_id=, request=)   the file, and its audit entry
"""
from __future__ import annotations

import csv
import io
import json
import re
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
# The rest of the contract (B-653): one JSON file, because the nested details are not columns.
CONTRACT = "contract_records"
JSON_DATASETS = {CONTRACT: "Contract records"}
EVERY = {**DATASETS, **JSON_DATASETS}
CONTRACT_DOMAINS = ("parties", "accounts", "positions", "activity", "prices", "crm")
# What no file carries, and what the JSON file alone carries.
LEFT_OUT = ["Screening, monitoring and the access log", "Staff notes and messages", "A whole PAN",
            "Government and bank identifiers beyond their last four"]
JSON_ONLY = ["KYC and profile details", "Household values", "Mandate suitability and constraints", "Entity governance",
             "Transaction lineage", "Holdings and tax lots", "Instruments and prices", "CRM contacts, opportunities and activities"]
PAN_SAID = {"state": "masked", "label": "PAN masked", "waits_for": "Owner: whether a portability export carries it whole"}

# -- What a nested field is, by its name (B-653) -------------------------------------------------------------
MASKED = {"pan": "PAN masked", "government_id": "Government identifier: last four", "bank": "Bank identifier: last four"}
MASK_RULE = ("By field name, and by two shapes wherever they sit (a PAN; twelve digits alone, as an Aadhaar number is written). "
             "Not a reading of the text: an identifier inside other free text, or under a field name not known here, is as written.")
OWNER_DECIDES = ["Whether a government or bank identifier leaves whole in a portability or access export",
                 "Whether a date of birth, phone number or email address is masked",
                 "Whether staff notes and CRM activity detail leave in a portability export",
                 "Whether a nested field that names screening or monitoring leaves in any export"]
_GOV_TOKENS = {"aadhaar", "aadhar", "uid", "uidai", "passport", "ssn", "tin", "itin", "ein", "nino", "ird", "ckyc", "gstin", "din", "voter", "epic", "nhi"}
_GOV_PARTS = ("tax_id", "taxid", "tax_number", "tax_identification", "tax_file", "taxpayer", "national_id", "national_insurance", "social_security",
              "driving_licence", "driving_license", "drivers_licence", "drivers_license", "licence_number", "license_number", "id_number",
              "identity_number", "identification_number", "document_number", "kyc_number", "registration_number")
_BANK_TOKENS = {"iban", "upi", "vpa"}
_BANK_PARTS = ("bank_account", "bank_acct", "bank_number", "card_number", "account_iban")
_NUMBER_TOKENS = {"account", "acct", "number", "no", "num"}
_WHOLE_TOKENS = {"dob", "birth", "birthdate", "phone", "mobile", "telephone", "tel", "email", "folio"}
_WHOLE_PARTS = ("date_of_birth", "account_number", "account_no", "folio_number", "demat")
_WITHHELD_TOKENS = {"screening", "screened", "screen", "sanction", "sanctions", "pep", "aml", "adverse", "monitoring", "watchlist", "edd",
                    "suspicious", "str", "sar", "investigation", "alert", "alerts", "note", "notes", "comment", "comments"}
# A record's own free text: a staff note, which no file carries.
_WITHHELD_FIELDS = {("household", "notes"), ("crm_contact", "notes"), ("crm_activity", "detail")}
# A record's own identifiers, and what the owner has decided or not yet decided about each.
_WHOLE_FIELDS = {("person", "email"), ("person", "date_of_birth"), ("crm_contact", "email"), ("crm_contact", "phone"),
                 ("account", "account_number")}
PAN_SHAPE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}[0-9]{4}[A-Z](?![A-Za-z0-9])")
AADHAAR_SHAPE = re.compile(r"^\s*\d{4}[\s-]?\d{4}[\s-]?\d{4}\s*$")
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}")
_NAME = re.compile(r"^[A-Za-z0-9_]{1,48}$")
FIELDS_LISTED = 200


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


def classify(key: str, inside: str | None = None) -> str | None:
    """What a nested field is, from its name alone: pan, government_id, bank, whole (an identifier left as written),
    withheld, or None for anything else. `inside` is the class of the field it sits in, so the number inside a `passport`
    or a `bank` block is that block's."""
    name = str(key).strip().lower()
    tokens = set(re.split(r"[^a-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key).strip()).lower())) - {""}
    joined = "_".join(t for t in re.split(r"[^a-z0-9]+", name) if t)
    if "pan" in tokens:
        return "pan"
    if tokens & _WITHHELD_TOKENS:
        return "withheld"
    if tokens & _GOV_TOKENS or any(p in joined for p in _GOV_PARTS):
        return "government_id"
    if tokens & _BANK_TOKENS or any(p in joined for p in _BANK_PARTS) or ("bank" in tokens and tokens & _NUMBER_TOKENS):
        return "bank"
    if inside in ("government_id", "bank"):
        return inside
    if "bank" in tokens:
        return "bank"            # a block: its own fields are read with this as `inside`
    if tokens & _WHOLE_TOKENS or any(p in joined for p in _WHOLE_PARTS):
        return "whole"
    return None


def last_four(value) -> str:
    """An identifier with only its last four characters showing. Four or fewer shows none."""
    text = re.sub(r"\s+", "", str(value))
    return "\u2022" * 6 + (text[-4:] if len(text) > 4 else "")


def _an_identifier(value) -> bool:
    """Whether a leaf inside an identifier's block is the identifier itself: it has a digit and at least four characters,
    and is not a day."""
    if isinstance(value, bool) or value is None:
        return False
    text = str(value)
    return len(re.sub(r"\W", "", text)) >= 4 and any(ch.isdigit() for ch in text) and not _ISO_DAY.match(text)


class Masking:
    """What one export masked, left whole and withheld, by field name. It never holds a value."""

    def __init__(self) -> None:
        self.masked: dict[str, dict[str, int]] = {k: {} for k in MASKED}
        self.whole: dict[str, int] = {}
        self.withheld: dict[str, int] = {}

    @staticmethod
    def _path(path: tuple[str, ...]) -> str:
        return ".".join(p if p == "[]" or _NAME.match(p) else "(other field)" for p in path)

    def note(self, kind: str, path: tuple[str, ...]) -> None:
        book = self.whole if kind == "whole" else self.withheld if kind == "withheld" else self.masked[kind]
        name = self._path(path)
        book[name] = book.get(name, 0) + 1

    def report(self) -> dict:
        def listed(book: dict[str, int]) -> dict:
            names = sorted(book)
            return {"fields": names[:FIELDS_LISTED], "more": max(0, len(names) - FIELDS_LISTED), "values": sum(book.values())}
        return {"rule": MASK_RULE, "masked": {k: {"label": MASKED[k], **listed(v)} for k, v in self.masked.items()},
                "left_whole": listed(self.whole), "withheld": listed(self.withheld),
                "pan": "masked", "account_numbers": "account and folio numbers as on record", "owner_decides": OWNER_DECIDES}


def _leaf(value, kind: str | None, path: tuple[str, ...], seen: Masking):
    if value is None or isinstance(value, bool):
        return value
    if kind == "pan":
        seen.note("pan", path)
        return last_four(value)
    if kind in ("government_id", "bank"):
        if _an_identifier(value):
            seen.note(kind, path)
            return last_four(value)
        return value
    if isinstance(value, str) and PAN_SHAPE.search(value):
        seen.note("pan", path)
        return PAN_SHAPE.sub(lambda m: last_four(m.group(0)), value)
    if kind == "whole":             # a phone number can be twelve digits: a field named as one is not read as an Aadhaar number
        seen.note("whole", path)
        return value
    if isinstance(value, str) and AADHAAR_SHAPE.match(value):
        seen.note("government_id", path)
        return last_four(value)
    return value


def _walk(value, kind: str | None, path: tuple[str, ...], seen: Masking):
    """A nested value with its identifiers masked and its withheld fields dropped. `kind` is the class of the field it is."""
    if isinstance(value, dict):
        out = {}
        for key, inner in value.items():
            inner_kind = classify(key, kind)
            if inner_kind == "withheld":
                seen.note("withheld", path + (str(key),))
                continue
            out[key] = _walk(inner, inner_kind, path + (str(key),), seen)
        return out
    if isinstance(value, (list, tuple)):
        return [_walk(x, kind, path + ("[]",), seen) for x in value]
    return _leaf(value, kind, path, seen)


def masked_record(entity: str, record: dict, seen: Masking) -> dict:
    """One contract record as it leaves: its nested details walked, its own free-text note withheld, and its own
    identifiers noted as left whole. The record's ids, names and figures are as on record."""
    out = {"entity": entity}
    for key, value in record.items():
        if (entity, key) in _WITHHELD_FIELDS:
            if value not in (None, ""):
                seen.note("withheld", (entity, key))
            continue
        if isinstance(value, (dict, list)):
            out[key] = _walk(value, None, (entity, key), seen)
        elif (entity, key) in _WHOLE_FIELDS:
            if value not in (None, ""):
                seen.note("whole", (entity, key))
            out[key] = value
        elif key == "pan_masked":
            if value:
                seen.note("pan", (entity, "pan"))
            out[key] = value
        else:
            out[key] = _leaf(value, None, (entity, key), seen) if isinstance(value, str) and key not in ("external_id", "source", "contract_version") else value
    return out


async def _contract(session: AsyncSession, firm: Firm, only: Household | None) -> tuple[dict, Masking, dict[str, int]]:
    """Every contract record the native adapter produces, by domain, masked; for one household, that household's alone."""
    from app.foundation import contract as c
    from app.foundation.adapters.native import NativeAdapter

    native = NativeAdapter()
    records = {d: await native.export(session, firm, d) for d in CONTRACT_DOMAINS}
    pans = {str(i): p for model in (Person, LegalEntity)
            for i, p in (await session.execute(select(model.id, model.pan).where(model.firm_id == firm.id))).all()}
    not_included: list[dict] = []
    if only is not None:
        hid = str(only.id)
        owners = {r.external_id for r in records["parties"] if r.entity != "household" and r.household_ref == hid}
        mandates = {r.external_id for r in records["accounts"] if r.entity == "mandate" and (r.person_ref or r.entity_ref) in owners}
        accounts = {r.external_id for r in records["accounts"] if r.entity == "account" and r.mandate_ref in mandates}
        holdings = {r.external_id for r in records["positions"] if r.entity == "holding" and r.account_ref in accounts}
        symbols = ({r.symbol for r in records["positions"] if r.entity == "holding" and r.account_ref in accounts}
                   | {r.symbol for r in records["activity"] if r.account_ref in accounts and r.symbol})
        crm = records["crm"]
        records = {
            "parties": [r for r in records["parties"] if (r.external_id == hid if r.entity == "household" else r.household_ref == hid)],
            "accounts": [r for r in records["accounts"] if r.external_id in mandates or r.external_id in accounts],
            "positions": [r for r in records["positions"] if (r.external_id in holdings if r.entity == "holding" else r.holding_ref in holdings)],
            "activity": [r for r in records["activity"] if r.account_ref in accounts],
            "prices": [r for r in records["prices"] if r.symbol in symbols],
        }
        from app.models.crm import CrmContact

        contacts = {str(i) for i in (await session.execute(select(CrmContact.id).where(
            CrmContact.firm_id == firm.id, CrmContact.household_id == only.id))).scalars().all()}
        records["crm"] = [r for r in crm if (r.external_id in contacts if r.entity == "crm_contact" else r.contact_ref in contacts)]
        not_included.append({"domain": "crm", "what": "contacts recorded against no household, or another",
                             "count": len([r for r in crm if r.entity == "crm_contact" and r.external_id not in contacts])})
    seen = Masking()
    counts: dict[str, int] = {}
    domains: dict[str, list[dict]] = {}
    for domain in CONTRACT_DOMAINS:
        rows = []
        for r in records[domain]:
            plain = r.model_dump(mode="json")
            if r.entity in ("person", "legal_entity"):
                plain["pan_masked"] = pan.mask(pans.get(r.external_id))
            rows.append(masked_record(r.entity, plain, seen))
            counts[r.entity] = counts.get(r.entity, 0) + 1
        domains[domain] = rows
    document = {"contract_version": c.CONTRACT_VERSION, "exported_on": firm_time.today(firm).isoformat(),
                "scope": "household" if only is not None else "firm", "household_id": str(only.id) if only is not None else None,
                "source": native.key, "records": counts, "not_included": not_included, "masking": seen.report(), "domains": domains}
    return document, seen, counts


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
    if key not in EVERY:
        raise ExportError(f"The export is one of {', '.join(EVERY)}.")
    document = masking = records = None
    if key == CONTRACT:
        document, masking, records = await _contract(session, firm, await _household(session, firm, household_id))
        rows = []
    else:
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
    json_file = key in JSON_DATASETS
    return {"dataset": key, "label": EVERY[key], "rows": rows, "count": sum(records.values()) if json_file else len(rows),
            "household_id": household_id, "request": reference, "format": "json" if json_file else "csv",
            "document": document, "masking": masking, "records": records,
            "filename": f"{key.replace('_', '-')}-{scope}-{today.isoformat()}.{'json' if json_file else 'csv'}"}


async def download(session: AsyncSession, firm: Firm, user: User, dataset: str, *, household_id: uuid.UUID | None = None,
                   request: str | None = None) -> tuple[str, str, int]:
    """The file's name, its text and its row count; and one audit entry that says who took what, never its contents."""
    from app.aurea_core import platform_admin

    p = await prepare(session, firm, role=user.role, dataset=dataset, household_id=household_id, request=request)
    detail = {"dataset": p["dataset"], "rows": p["count"], "scope": "household" if household_id else "firm",
              "household_id": str(household_id) if household_id else None, "request": p["request"], "pan": "masked",
              "account_numbers": "account and folio numbers as on record", "format": p["format"]}
    if p["format"] == "json":
        text = json.dumps(p["document"], ensure_ascii=False, indent=1, default=str)
        report = p["masking"].report()
        # Field names and counts, never a value: what was masked, what was left whole and what was withheld.
        detail.update({"records": p["records"], "masked": {k: v["fields"] for k, v in report["masked"].items()},
                       "left_whole": report["left_whole"]["fields"], "withheld": report["withheld"]["fields"],
                       "fields_not_listed": sum(v["more"] for v in report["masked"].values()) + report["left_whole"]["more"] + report["withheld"]["more"],
                       "masking_rule": "field name and two shapes (PAN, twelve digits); not a reading of free text"})
    else:
        text = to_csv(COLUMNS[p["dataset"]], p["rows"])
    platform_admin.audit(session, firm.id, user, EVENT, subject=p["dataset"], detail=detail)
    await session.flush()
    return p["filename"], text, p["count"]


async def summary(session: AsyncSession, firm: Firm, *, role) -> dict:
    if _role(role) not in EXPORTERS:
        raise ExportError(REFUSED)

    async def count(model) -> int:
        return (await session.execute(select(func.count()).select_from(model).where(model.firm_id == firm.id))).scalar_one()

    from app.models.crm import CrmActivity, CrmContact, CrmOpportunity
    from app.models.portfolio import Holding, Price, TaxLot

    counts = {"client_master": sum([await count(m) for m in (Household, Person, LegalEntity, Mandate, Account)]),
              "transactions": await count(Transaction), "sip_registry": await count(Sip)}
    counts[CONTRACT] = counts["client_master"] + counts["transactions"] + sum([await count(m) for m in (
        Instrument, Price, Holding, TaxLot, CrmContact, CrmOpportunity, CrmActivity)])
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
                     "dataset": d.get("dataset"), "label": EVERY.get(d.get("dataset") or "", d.get("dataset")), "rows": d.get("rows"),
                     "scope": d.get("scope"), "household": homes.get(d.get("household_id") or ""), "request": d.get("request"), "pan": d.get("pan"),
                     "format": str(d.get("format") or "csv").upper(),
                     # For the JSON file: how many field names were masked, left whole and withheld. Names are on the audit log.
                     "masked_fields": sum(len(v) for v in (d.get("masked") or {}).values()) if d.get("format") == "json" else None,
                     "whole_fields": len(d.get("left_whole") or []) if d.get("format") == "json" else None,
                     "withheld_fields": len(d.get("withheld") or []) if d.get("format") == "json" else None})
    return {"as_of": firm_time.today(firm).isoformat(), "pan": PAN_SAID, "format": "CSV and JSON", "left_out": LEFT_OUT, "json_only": JSON_ONLY,
            "made_by": "Compliance or the administrator", "audit": "Each export is on the audit log: who, which file and how many rows",
            "datasets": [{"key": k, "label": v, "rows": counts[k], "columns": len(COLUMNS[k]), "format": "CSV"} for k, v in DATASETS.items()]
                        + [{"key": k, "label": v, "rows": counts[k], "columns": None, "format": "JSON"} for k, v in JSON_DATASETS.items()],
            "masking": {"rule": MASK_RULE, "masked": list(MASKED.values()),
                        "left_whole": ["Date of birth", "Phone", "Email", "Account and folio numbers"],
                        "withheld": ["Screening and monitoring fields", "Notes and comments"], "owner_decides": OWNER_DECIDES},
            "exports": made, "exports_shown": len(made)}


def said(v: dict) -> str:
    sets = "; ".join(f"{d['label']} ({d['format']}) {d['rows']} row(s)" for d in v["datasets"])
    return (f"Four files can be exported, for the firm or one household: {sets}. The contract records file is JSON and carries the "
            "holdings, tax lots, prices, CRM and the nested details the CSV files leave out. They download from the Data exports page, "
            f"and each export is on the audit log with who took it and how many rows, never its contents; {v['exports_shown']} on record. "
            "A PAN is masked in every file; whether a portability export should carry it whole is the owner's decision. In the JSON file a "
            "government or bank identifier shows its last four, by the name of its field; a date of birth, phone and email are as on "
            "record; screening and monitoring fields and staff notes are withheld. That masking goes by field name and two shapes, not by "
            "reading free text, and which of these leave whole is the owner's to decide.")
