"""A New Zealand IRD number, checked by Inland Revenue's own algorithm (B-709).

Source: Inland Revenue, "Investment Income Reporting File Upload Specification" V1.6 (February 2026), s 4.3. An IRD number
is eight or nine digits: a seven or eight digit base and a trailing check digit. It is invalid below 10,000,000 or above
200,000,000 (the upper limit rose from 150,000,000; Inland Revenue news, 10 February 2026), and both ends are law
figures. The base is padded to eight digits and weighted 3, 2, 7, 6, 5, 4, 3, 2; the remainder on division by 11 gives the
check digit (0 for 0, else 11 less the remainder). Where that is 10 the weights 7, 4, 3, 2, 5, 2, 7, 6 are used, and a
second 10 is invalid.

This says a number is well formed. It does not say Inland Revenue issued it, or to whom: that comes from the document a
person read it off. An IRD number is a unique identifier another agency assigned (Privacy Act 2020, IPP 13): it is an
attribute on a file, shown masked, and never a key.
"""
from __future__ import annotations

import re

from app.aurea_core import law_figures

SOURCE = "Inland Revenue, Investment Income Reporting File Upload Specification V1.6 (February 2026), s 4.3"
RANGE = (int(law_figures.value("nz_ird_number_min")), int(law_figures.value("nz_ird_number_max")))
PRIMARY = (3, 2, 7, 6, 5, 4, 3, 2)
SECONDARY = (7, 4, 3, 2, 5, 2, 7, 6)
SAYS = "An IRD number is 8 or 9 digits ending in its check digit; this one does not pass Inland Revenue's check."


def digits(text) -> str | None:
    """The number as its digits, with the spaces and dashes it is usually written with taken out; None where it holds
    anything else."""
    raw = re.sub(r"[\s-]", "", str(text or ""))
    return raw if raw.isdigit() else None


def _check_digit(base: str, weights: tuple[int, ...]) -> int:
    remainder = sum(int(d) * w for d, w in zip(base, weights)) % 11
    return 0 if remainder == 0 else 11 - remainder


def valid(text) -> bool:
    raw = digits(text)
    if raw is None:
        return False
    raw = raw.lstrip("0") or "0"
    if len(raw) not in (8, 9) or not RANGE[0] <= int(raw) <= RANGE[1]:
        return False
    base = raw[:-1].zfill(8)
    digit = _check_digit(base, PRIMARY)
    if digit == 10:
        digit = _check_digit(base, SECONDARY)
    return digit != 10 and digit == int(raw[-1])


def normalised(text) -> str:
    """The digits alone, as it is kept. Call only on a valid number."""
    return (digits(text) or "").lstrip("0")


def masked(text) -> str:
    """All but the last three digits hidden, as it is shown."""
    raw = digits(text) or ""
    return "•" * max(len(raw.lstrip("0")) - 3, 0) + raw[-3:]
