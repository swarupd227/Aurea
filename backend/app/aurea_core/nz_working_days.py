"""Working days for New Zealand clocks, each naming the definition it uses (B-795; B-785 stays open).

Only one definition was read: the Privacy Act 2020's (s 7(1), `law_figures.nz_privacy_working_day`). A working day there is
not a Saturday or a Sunday, not a listed public holiday, and not a day from 25 December to 15 January. This module encodes
the weekend and the summer close-down and **does not model the public holidays** (national or regional), so a date it
gives can fall earlier than the Act's, never later. It says so wherever a date is shown (`PRIVACY_ACT_SAID`).

Every other New Zealand clock in the registers (the two working days for a complaint notice, the ten working day FMA
notices, the DIMS and custodian days) rests on a definition that was not read. Those count weekdays, as the DIMS limit
monitor does (`dims_limits.add_working_days`), and say so (`WEEKDAYS_SAID`). A general calculator that names each Act's
definition is B-785.
"""
from __future__ import annotations

from datetime import date, timedelta

PRIVACY_ACT = "privacy_act_2020"
WEEKDAYS = "weekdays"
PRIVACY_ACT_SAID = ("Privacy Act working days: no weekends and no day from 25 December to 15 January; public holidays are "
                    "not modelled, so a date here can fall earlier than the Act's")
WEEKDAYS_SAID = ("Working days counted as weekdays: the definition this clock uses was not read and public holidays are "
                 "not modelled, so a date here can fall earlier than the law's")
SAID = {PRIVACY_ACT: PRIVACY_ACT_SAID, WEEKDAYS: WEEKDAYS_SAID}


def in_summer_close_down(day: date) -> bool:
    """25 December to 15 January, both days included."""
    return (day.month == 12 and day.day >= 25) or (day.month == 1 and day.day <= 15)


def is_privacy_act_working_day(day: date) -> bool:
    """The Privacy Act 2020 s 7(1) working day, less the public holidays, which are not modelled."""
    return day.weekday() < 5 and not in_summer_close_down(day)


def add_privacy_act_working_days(start: date, n: int) -> date:
    """The `n`th Privacy Act working day after `start`. The day a request is received is not counted."""
    d, left = start, int(n)
    while left > 0:
        d += timedelta(days=1)
        if is_privacy_act_working_day(d):
            left -= 1
    return d


def privacy_act_working_days_between(start: date, end: date) -> int:
    """Privacy Act working days after `start` up to and including `end`; negative when `end` is before `start`."""
    if end < start:
        return -privacy_act_working_days_between(end, start)
    d, n = start, 0
    while d < end:
        d += timedelta(days=1)
        if is_privacy_act_working_day(d):
            n += 1
    return n


def add_weekdays(start: date, n: int) -> date:
    """The `n`th weekday after `start`, for a clock whose own definition of working day was not read."""
    d, left = start, int(n)
    while left > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            left -= 1
    return d


def weekdays_between(start: date, end: date) -> int:
    """Weekdays after `start` up to and including `end`; negative when `end` is before `start`."""
    if end < start:
        return -weekdays_between(end, start)
    d, n = start, 0
    while d < end:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def add_months(day: date, months: int) -> date:
    """The same day `months` later, or the month's last day where it has no such day."""
    import calendar

    y, m = divmod(day.month - 1 + int(months), 12)
    y, m = day.year + y, m + 1
    return date(y, m, min(day.day, calendar.monthrange(y, m)[1]))


def cite(keys, today: date) -> list[dict]:
    """Each figure used, with its source and whether that source was read on the page or seen only as an excerpt."""
    from app.aurea_core import law_figures

    out = []
    for k in keys:
        f = law_figures.get(k, today)
        out.append({**f.view(today), "read_on_page": "read on the page" in f.source and "page not opened" not in f.source,
                    "excerpt": "page not opened" in f.source, "guidance": f.label.startswith("GUIDANCE")})
    return out
