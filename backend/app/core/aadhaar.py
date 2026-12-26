"""A whole Aadhaar number is never kept and never sent to a model (B-601). Its last four digits are.

`NUMBER` is the platform's one shape for it (`kyc_india.AADHAAR_NUMBER`): twelve digits, together or in fours. The KYC
forms refuse that shape outright. Free text cannot, because a UTR, a folio or an account number can be twelve digits
too, so here a run is cut only when it is one:

  - the words before it say Aadhaar (any check digit: a mistyped number is still somebody's); or
  - nothing before it says it is something else, it starts 2 to 9 and its Verhoeff check digit holds.

Never cut: a part of a UUID, of a longer number (a card number), of a decimal or an amount with its currency, or of a
number written with "+" (a phone). In a column or a JSON key that holds an identifier (an account or folio number, a
reference), only a run that says it is an Aadhaar is cut.

`guard()` cuts every text the ORM writes. It does not see a bulk `update()` or raw SQL, a file's bytes, or a number
written with other separators or in words, and it changes nothing that was stored before it.
"""
from __future__ import annotations

import re

from sqlalchemy import JSON, String, event, inspect
from sqlalchemy.orm import Session

NUMBER = re.compile(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
_UUID = re.compile(r"(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SAYS_AADHAAR = re.compile(r"(?i)(?:aadhaar|aadhar|adhaar|adhar|आधार|\buidai?\b)[^\n\d]{0,30}$")
_SAYS_OTHER = re.compile(r"(?i)\b(?:a/c|acct|account|folio|demat|dp ?id|client id|ref|reference|utr|rrn|txn|transaction|order|receipt|"
                         r"invoice|certificate|policy|cheque|challan|card)\b[^\n\d]{0,20}$")
_AMOUNT_BEFORE = re.compile(r"(?:[₹$£€¥+]|\b(?:rs\.?|inr|nzd|usd|gbp|aud|eur|sgd))\s*$|\d[.,]$", re.I)
_AMOUNT_AFTER = re.compile(r"^[.,]\d|^\s?(?:inr|nzd|usd|gbp|aud|eur|sgd|rupees|dollars|units|shares)\b", re.I)
# A column or a JSON key that holds an identifier rather than words.
_IDENTIFIER = re.compile(r"(?i)(?:^|_)(?:id|number|no|folio|demat|reference|ref|hash|token|key|secret|password|external|config|"
                         r"account|isin|symbol|code|phone|mobile|sha|fingerprint|url|utr)s?(?:$|_)")

_D = ((0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 2, 3, 4, 0, 6, 7, 8, 9, 5), (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
      (3, 4, 0, 1, 2, 8, 9, 5, 6, 7), (4, 0, 1, 2, 3, 9, 5, 6, 7, 8), (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
      (6, 5, 9, 8, 7, 1, 0, 4, 3, 2), (7, 6, 5, 9, 8, 2, 1, 0, 4, 3), (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
      (9, 8, 7, 6, 5, 4, 3, 2, 1, 0))
_P = ((0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 5, 7, 6, 2, 8, 3, 0, 9, 4), (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
      (8, 9, 1, 6, 0, 4, 3, 5, 2, 7), (9, 4, 5, 3, 1, 2, 6, 8, 7, 0), (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
      (2, 7, 9, 3, 8, 0, 6, 4, 1, 5), (7, 0, 4, 6, 9, 1, 3, 2, 5, 8))


def checksum_holds(digits: str) -> bool:
    """Verhoeff, the check digit an Aadhaar number carries."""
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def _whole(text: str, m: re.Match, uuids: list[tuple[int, int]], labelled_only: bool) -> bool:
    start, end = m.span()
    if any(a <= start < b for a, b in uuids):
        return False
    before, after = text[max(0, start - 48):start], text[end:end + 12]
    if _SAYS_AADHAAR.search(before):
        return True
    if labelled_only or _SAYS_OTHER.search(before) or _AMOUNT_BEFORE.search(before) or _AMOUNT_AFTER.match(after):
        return False
    if re.match(r"[ -]?\d{4}", after) or re.search(r"\d{4}[ -]$", before):      # sixteen digits: a card, not this
        return False
    # Part of a longer run of letters and digits: a hash, a key, a reference. Twelve digits inside a SHA-1 pass the
    # check digit about one time in ten, and cutting them breaks the record that hash names (B-682).
    if re.search(r"[0-9A-Za-z]$", before) or re.match(r"[0-9A-Za-z]", after):
        return False
    digits = re.sub(r"\D", "", m.group())
    return digits[0] in "23456789" and checksum_holds(digits)


def cut(text: str, *, labelled_only: bool = False) -> str:
    """The text with every whole Aadhaar number cut to its last four."""
    if not text or not NUMBER.search(text):
        return text
    uuids = [u.span() for u in _UUID.finditer(text)]
    return NUMBER.sub(lambda m: f"XXXX XXXX {re.sub(chr(92) + 'D', '', m.group())[-4:]}"
                      if _whole(text, m, uuids, labelled_only) else m.group(), text)


def cut_value(value, key: str = ""):
    """The same through a dict or a list. A number held as a number is left alone."""
    if isinstance(value, str):
        if "aadhaar" in key.lower():                  # the key says what it is
            return cut(f"Aadhaar {value}")[len("Aadhaar "):]
        return cut(value, labelled_only=bool(_IDENTIFIER.search(key)))
    if isinstance(value, dict):
        return {k: cut_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [cut_value(v, key) for v in value]
    return value


def _before_flush(session: Session, _context, _instances) -> None:
    for obj, new in [(o, True) for o in session.new] + [(o, False) for o in session.dirty]:
        state = inspect(obj)
        if state.mapper.local_table.name == "ledger_entry":     # cut before it is hashed (provenance/ledger.py)
            continue
        for attr in state.mapper.column_attrs:
            if not isinstance(attr.columns[0].type, (String, JSON)) or attr.key not in state.dict:
                continue
            if not new and not state.attrs[attr.key].history.added:
                continue
            value = state.dict[attr.key]
            if not isinstance(value, (str, dict, list)):
                continue
            kept = cut_value(value, attr.key)
            if kept != value:
                setattr(obj, attr.key, kept)


def guard() -> None:
    """Listen on every session. Safe to call more than once."""
    if not event.contains(Session, "before_flush", _before_flush):
        event.listen(Session, "before_flush", _before_flush)
