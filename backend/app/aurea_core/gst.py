"""GST on a firm's fee (B-506): shown beside the fee, never inside it.

The firm's GSTIN and place of supply are what its administrator recorded from the registration certificate, with a
reason, on the audit log and the ledger. What stood before is kept. With none on file there is no tax line, and a bill
says so; nothing is added to a bill already issued, and an issued bill keeps the registration and the rate it was issued
under. The rate is a law figure (`in_gst_fee_rate`) that is assumed and not reviewed, and every place that shows the tax
says so.

The invoice's `amount` stays the fee, so the agreement's reconciliation and SEBI's fee cap read the fee alone. The tax
is `tax_rate` and `tax_amount` beside it; the debit takes both and a credit note offsets both. What this does not work is
in `NOT_WORKED`. Nothing here says a document meets the GST law.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time, law_figures, markets
from app.core.security import UserRole
from app.models.tenant import Firm
from app.provenance import ledger

RATE_KEY = "in_gst_fee_rate"
SETTING = "gst"                    # firm.settings["gst"]; only `record` writes it (platform_admin.RESERVED_SETTINGS)
GSTIN = re.compile(r"\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]{3}")     # the shape only: no check digit is worked
RATE_SAID = "rate assumed, not reviewed"
ADMIN_ONLY = "The firm's GST registration is its administrator's to record."
NOT_WORKED = ("The split between central, state and integrated tax", "A client's own GSTIN and place of supply",
              "Zero-rated supplies to a client outside India", "A service accounting code and the rest of a tax invoice's fields",
              "Tax on a Portfolio Manager's performance fee line, which has no invoice of its own", "Returns and filing")


class GstError(Exception):
    """A GST record that cannot be made, with a reason fit to show the user."""


def applies(firm) -> bool:
    market = markets.get(getattr(firm, "jurisdiction", None))
    return market is not None and market.code == "IN"


def registration(firm) -> dict | None:
    """The registration standing today, or None: none recorded, cancelled, or a firm GST is not worked for."""
    if not applies(firm):
        return None
    row = (firm.settings or {}).get(SETTING) or {}
    return row if row.get("gstin") else None


def status(firm) -> dict:
    """Where the firm stands, for its own people."""
    if not applies(firm):
        return {"applies": False, "recorded": False}
    today = firm_time.today(firm)
    row = registration(firm) or {}
    figure = law_figures.get(RATE_KEY, today)
    return {"applies": True, "recorded": bool(row), **{k: row.get(k) for k in (
        "gstin", "place_of_supply", "document", "recorded_by", "recorded_on")},
        "rate": figure.value, "said": RATE_SAID, "figure": figure.view(today), "not_worked": list(NOT_WORKED)}


def client_status(firm) -> dict:
    """What a client is told: whether a tax line is carried. Never who recorded it or from what."""
    s = status(firm)
    return {k: s.get(k) for k in ("applies", "recorded", "rate", "said")}


# ── The tax on a bill ────────────────────────────────────────────────────────

def tax_on(amount, rate) -> Decimal:
    return (Decimal(str(amount)) * Decimal(str(rate))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def worked(firm, amount, today: date) -> tuple[Decimal | None, Decimal | None, dict | None]:
    """(rate, tax, what the bill says about it) for a fee billed today. A firm outside India has none of the three."""
    if not applies(firm):
        return None, None, None
    row = registration(firm)
    if row is None:
        return None, None, {"state": "no_gstin"}
    figure = law_figures.get(RATE_KEY, today)
    rate = Decimal(str(figure.value))
    return rate, tax_on(amount, rate), {
        "state": "charged", "gstin": row["gstin"], "place_of_supply": row["place_of_supply"], "rate": figure.value,
        "source": figure.source, "as_of": figure.as_of.isoformat()}


async def stamp(session: AsyncSession, firm_id, drafts: list) -> dict:
    """Work each draft's tax from the registration as it stands. Drafts only: an issued bill is never touched. Returns
    the tax on the drafts with no block, by currency, for the run's summary."""
    firm = await session.get(Firm, firm_id)
    today = firm_time.today(firm)
    for inv in drafts:
        if inv.status != "draft":
            raise GstError("Tax is worked on a draft; an issued bill is never changed.")
        rate, tax, said = worked(firm, inv.amount, today)
        calc = {k: v for k, v in (inv.calculation or {}).items() if k != "gst"}
        inv.calculation = {**calc, "gst": said} if said else calc
        inv.tax_rate, inv.tax_amount = rate, tax
    return summed([i for i in drafts if not any(c["severity"] == "block" for c in (i.checks or []))])


def summed(invoices: list) -> dict:
    """{"tax_by_currency": ...} over the bills that carry tax, or nothing at all."""
    out: dict[str, float] = {}
    for inv in invoices:
        if inv.tax_amount is not None:
            out[inv.currency] = round(out.get(inv.currency, 0.0) + float(inv.tax_amount), 2)
    return {"tax_by_currency": out} if out else {}


def total(inv) -> Decimal:
    """What a bill asks for: the fee and any tax on it."""
    return Decimal(str(inv.amount or 0)) + Decimal(str(inv.tax_amount or 0))


def offset(inv) -> dict:
    """The tax columns of the credit note that offsets a bill."""
    return {"tax_rate": inv.tax_rate, "tax_amount": None if inv.tax_amount is None else -Decimal(str(inv.tax_amount))}


def carried(inv) -> dict:
    """The tax statement a credit note keeps from the bill it offsets."""
    said = (inv.calculation or {}).get(SETTING)
    return {SETTING: said} if said else {}


# ── Recording the registration ───────────────────────────────────────────────

def _yes(value) -> bool:
    return value if isinstance(value, bool) else str(value or "").strip().lower() in ("true", "yes", "y", "1")


def prepare(firm: Firm, role, *, gstin=None, place_of_supply=None, document=None, reason=None, withdraw=None) -> dict:
    """What recording would change. Writes nothing."""
    if role != UserRole.ADMIN:
        raise GstError(ADMIN_ONLY)
    if not applies(firm):
        raise GstError("A GSTIN is recorded for a firm in India; no tax is worked for this firm's market.")
    before = (firm.settings or {}).get(SETTING) or {}
    cancel = _yes(withdraw)
    number = re.sub(r"\s", "", str(gstin or "")).upper()
    place = " ".join(str(place_of_supply or "").split())
    if cancel:
        if not before.get("gstin"):
            raise GstError("No GSTIN is on file, so there is none to record as cancelled.")
        number, place = None, None
    else:
        if not GSTIN.fullmatch(number):
            raise GstError("A GSTIN is 15 characters, as the certificate prints it: the state's two digits, the PAN's ten and "
                           "three more.")
        if not 2 <= len(place) <= 80:
            raise GstError("Give the place of supply as the certificate or the firm's tax adviser states it (a state).")
    paper = str(document or "").strip()
    if len(paper) < 4:
        raise GstError("Say which document this is from and where it is filed (the registration certificate or the order).")
    why = str(reason or "").strip()
    if len(why) < 4:
        raise GstError("Say why it changes, for the audit log.")
    if not cancel and (before.get("gstin"), before.get("place_of_supply")) == (number, place):
        raise GstError("Nothing changes: that GSTIN and place of supply are already recorded.")
    return {"before": before, "gstin": number, "place_of_supply": place, "document": paper, "reason": why}


def card_rows(firm: Firm, p: dict) -> list[tuple[str, str]]:
    figure = law_figures.get(RATE_KEY, firm_time.today(firm))

    def change(key: str) -> str:
        return f"{p['before'].get(key) or 'not recorded'} → {p[key] or 'cancelled'}"

    effect = (f"{figure.value:.0%} shown beside each fee, {RATE_SAID} by counsel" if p["gstin"]
              else "No tax line on bills drafted or issued from now")
    return [("GSTIN", change("gstin")), ("Place of supply", change("place_of_supply")), ("Evidence", p["document"]),
            ("Reason", p["reason"]), ("GST on a fee", effect),
            ("Bills already issued", "Not changed: no tax is added or removed after issue")]


async def record(session: AsyncSession, firm: Firm, actor, **terms) -> dict:
    from app.aurea_core import platform_admin

    p = prepare(firm, actor.role, **terms)
    before = p["before"]
    history = list(before.get("history") or [])
    if before:
        history.append({k: v for k, v in before.items() if k != "history"})
    today = firm_time.today(firm).isoformat()
    row = {**{k: p[k] for k in ("gstin", "place_of_supply", "document", "reason")}, "recorded_by": actor.email,
           "recorded_on": today, "history": history}
    firm.settings = {**(firm.settings or {}), SETTING: row}
    content = {k: row[k] for k in ("gstin", "place_of_supply", "document", "reason", "recorded_on")}
    platform_admin.audit(session, firm.id, actor, "gst_registration.recorded", subject=firm.name, detail={
        **content, "before": {k: before.get(k) for k in ("gstin", "place_of_supply")}})
    await ledger.append_entry(session, firm_id=firm.id, event_type="gst_registration_recorded", actor=actor.email, content=content)
    await session.flush()
    return status(firm)
