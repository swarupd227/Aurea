"""The client's copy of an invoice, as a PDF.

A bill the client cannot check is a bill they will dispute, so the document shows its
working: the bands, the balance each account contributed, the date it was valued on and how
old the oldest price was, and - plainly - that a snapshot was used. Credit notes show what
they offset. A document is dated the day it was issued, on every download; a draft or held
bill says it is not issued (B-506). Any GST shows beside the fee with the registration it was
issued under, and the rate as assumed and unreviewed (`gst.py`). Money is written as its
currency's people write it. Helvetica is a Latin-1 font, so text is made safe rather than
silently dropped.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from app.aurea_core import markets

NOT_ISSUED = {"draft": "Draft", "held": "Held", "void": "Void"}
# Signs the PDF's font has no glyph for, written as they are spelt.
_SPELT = {"₹": "Rs ", "€": "EUR "}


def _a(text) -> str:
    return str(text if text is not None else "").encode("latin-1", "replace").decode("latin-1")


def _money(amount, currency: str) -> str:
    out = markets.money(float(amount or 0), currency, dp=2)
    for sign, word in _SPELT.items():
        out = out.replace(sign, word)
    return out


def _day(iso: str) -> str:
    return f"{date.fromisoformat(iso[:10]):%d %B %Y}"


# A firm with no branding accent of its own gets the product's slate (the light theme's ink-soft,
# frontend/app/globals.css), not the retired gold.
DEFAULT_ACCENT = "#26384a"


def accent_rgb(branding: dict | None) -> tuple[int, int, int]:
    """The firm's branding accent as RGB, or the neutral default when it has none or it is not #rrggbb."""
    accent = str((branding or {}).get("accent") or "").strip()
    for candidate in (accent, DEFAULT_ACCENT):
        if len(candidate) == 7 and candidate.startswith("#"):
            try:
                return int(candidate[1:3], 16), int(candidate[3:5], 16), int(candidate[5:7], 16)
            except ValueError:
                continue
    return 38, 56, 74


def header_text_rgb(fill: tuple[int, int, int]) -> tuple[int, int, int]:
    """White on a dark band, near-black on a light one, so a pale accent still reads."""
    r, g, b = fill
    return (15, 29, 41) if (0.299 * r + 0.587 * g + 0.114 * b) > 170 else (255, 255, 255)


def render_invoice_pdf(view: dict, *, firm_name: str, branding: dict | None = None, base_currency: str = "INR") -> bytes:
    """`view` is `billing_views.invoice_document`'s: its `issued_on` is the firm's day of issue."""
    from fpdf import FPDF

    calc = view.get("calculation") or {}
    cur = view["currency"]
    credit = view["kind"] == "credit_note"
    unissued = NOT_ISSUED.get(view["status"])
    issued_on = None if unissued else view.get("issued_on")
    money = lambda v: _money(v, cur)  # noqa: E731

    pdf = FPDF()
    if issued_on and view.get("issued_at"):
        # The file carries the day of issue too, so a second download is the same document.
        stamp = datetime.fromisoformat(view["issued_at"])
        pdf.set_creation_date(stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc))
    pdf.add_page()
    pdf.set_auto_page_break(auto=True, margin=15)
    fill = accent_rgb(branding)
    pdf.set_fill_color(*fill)
    pdf.rect(0, 0, 210, 18, "F")
    pdf.set_text_color(*header_text_rgb(fill))
    pdf.set_font("Helvetica", "B", 14)
    pdf.set_xy(10, 4)
    title = "Credit note" if credit else f"{unissued} fee invoice - not issued" if unissued else "Fee invoice"
    pdf.cell(0, 10, _a(f"{firm_name}  -  {title}"), ln=True)

    def heading(text: str) -> None:
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(0, 8, _a(text), ln=True)
        pdf.set_font("Helvetica", "", 10)

    def line(text: str) -> None:
        pdf.cell(0, 6, _a(text), ln=True)

    pdf.set_text_color(30, 30, 30)
    pdf.set_y(24)
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 9, _a(view.get("household_name") or view["mandate_name"]), ln=True)
    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(100, 100, 100)
    line(f"{view.get('number') or 'No number'}   |   Period {view['period_start']} to {view['period_end']}")
    # The days the fee is for, where they are kept (B-510): a part period, a last part or a bill raised again.
    if view.get("covered_from") and view.get("covered_to"):
        line(f"Days charged: {view['covered_from']} to {view['covered_to']}")
    if view.get("pro_rata_of"):
        line(f"Pro rata of {view['pro_rata_of']}, billed again after the fee terms ended")
    elif view.get("final_part"):
        line("Last part of the fee terms")
    if credit and view.get("credit_of"):
        line(f"Offsets {view['credit_of']}" + (f" - {view['credit_reason']}" if view.get("credit_reason") else ""))
    if view["status"] == "credited":
        line("Credited in full: this invoice is offset by a credit note.")
    gst = view.get("gst") or {}
    taxed = view.get("tax_amount") is not None
    if taxed:
        line(f"GSTIN: {gst.get('gstin') or 'not recorded'}   |   Place of supply: {gst.get('place_of_supply') or 'not recorded'}")
    pdf.ln(4)

    pdf.set_text_color(30, 30, 30)
    pdf.set_font("Helvetica", "B", 13)
    fee_label = "Credited" if credit else "Fee for the period"
    pdf.cell(0, 8, _a(f"{fee_label}:  {money(abs(view['amount']))}"), ln=True)
    if taxed:
        rate = f"{float(view.get('tax_rate') or 0) * 100:g}%"
        pdf.cell(0, 8, _a(f"GST at {rate}{' credited' if credit else ''}:  {money(abs(view['tax_amount']))}"), ln=True)
        pdf.cell(0, 8, _a(f"{'Total credited' if credit else 'Total'}:  {money(abs(view['total']))}"), ln=True)
        pdf.set_font("Helvetica", "", 8)
        line("The GST rate is assumed and not reviewed by counsel.")
    pdf.ln(2)

    if not credit:
        sched = calc.get("schedule") or {}
        heading("How this was worked out")
        line(f"  Fee schedule: {sched.get('name', '-')}")
        line(f"  Billed {calc.get('billing_frequency', '')} in {calc.get('billing_method', '')}")
        line(f"  Balance billed on: {money(calc.get('billable_value') or 0)}")
        if calc.get("group_value"):
            line(f"  Household balance (combined, to reach the breakpoint): {money(calc['group_value'])}")
        for row in calc.get("breakdown") or []:
            line(f"    {row['band']}: {money(row['amount'])}")
        if calc.get("annual_fee") is not None:
            line(f"  Annual fee {money(calc['annual_fee'])} ({calc.get('effective_bps') or 0:g} bps), "
                 f"one of {calc.get('periods_per_year', '')} periods")
        frac = calc.get("period_fraction")
        if frac is not None and frac < 1:
            line(f"  In force for {frac:.0%} of the period - prorated")
        pdf.ln(3)

        accounts = calc.get("accounts") or []
        if accounts:
            heading("Accounts included")
            for a in accounts:
                line(f"  {a['account_name']}: {money(a['value'])}  (cash {money(a['cash'])})")
            pdf.ln(3)

        val = calc.get("valuation") or {}
        if val:
            heading("Valuation")
            line(f"  A single valuation taken on {val.get('basis_date')}; the oldest price used is "
                 f"{val.get('oldest_price_date') or 'not recorded'}.")
            if val.get("synthetic_price_symbols"):
                line("  Valued on estimated prices: " + ", ".join(val["synthetic_price_symbols"]))
            if val.get("declared_price_symbols"):
                line("  Valued on the manager's stated valuation, not a market price: " + ", ".join(val["declared_price_symbols"]))
            if val.get("unpriced_symbols"):
                line("  No market price, valued at the recorded amount: " + ", ".join(val["unpriced_symbols"]))
            pdf.ln(3)

        heading("Payment")
        status = {"posted": "Taken from the account's cash.", "insufficient_cash": "Not yet paid - the account's cash did not cover it.",
                  "no_authority": "Not taken from the account: no authority to debit fees is on file.",
                  "nothing_due": "Nothing due."}.get(view.get("debit_status") or "", "Not yet taken.")
        if view.get("set_off_from") and view.get("debit_status") == "posted":
            status = f"Covered by what was taken on {view['set_off_from']}."
        line("  " + ("Nothing is due on this document: it has not been issued." if unissued else status))

        # A Portfolio Manager's performance fee has no invoice of its own: shown, never added to this one.
        apart = view.get("performance_fees") or []
        if apart and not unissued:
            pdf.ln(3)
            heading("Taken separately, not part of this invoice")
            for p in apart:
                line(f"  Performance fee for the period: {_money(p['amount'], p['currency'])}, taken {_day(p['taken_on'])}")

    pdf.set_y(-20)
    pdf.set_font("Helvetica", "I", 8)
    pdf.set_text_color(160, 160, 160)
    dated = f"Issued {_day(issued_on)}" if issued_on else "Not issued"
    pdf.cell(0, 6, _a(f"{firm_name}  |  {dated}  |  Confidential"), align="C")
    return bytes(pdf.output())
