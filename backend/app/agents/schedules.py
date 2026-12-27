"""Default run cadence for the agents that declare `scheduled = True`.

These are seeded into `AgentConfig.schedule_cron` / `schedule_enabled` and are editable
per firm in Admin — the worker reads the config, never this file, so a firm can change
cadence without a deploy. This is only the starting point.

Cadence is a product decision, not a technical default. Two things shaped these:

  Fan-out. Eight of the thirteen run per household. Putting all of them on a daily timer
  across a real book would generate far more recommendations than an adviser can read,
  and an ignored queue is worse than no queue.

  Rate of change. Drift moves with the market and is checked through the day. A 12-month
  reverse-churning threshold does not change between Tuesdays. Tax planning is seasonal.
  Matching cadence to how fast the underlying thing actually moves is what keeps the
  output worth reading.

Runs are staggered across hours and days of the month so the book is not swept by
everything at once.
"""
from __future__ import annotations

import re

from app.models.enums import AgentKey

# crontab(5) numbers the week from Sunday; APScheduler numbers it from Monday, and
# CronTrigger.from_crontab does not translate between them. A firm typing the standard
# "0 5 * * 1" for Monday in Admin would silently get Tuesday. Names are unambiguous in
# both, so numeric weekdays are rewritten to names before the expression is parsed.
_CRONTAB_DOW = {"0": "sun", "1": "mon", "2": "tue", "3": "wed",
                "4": "thu", "5": "fri", "6": "sat", "7": "sun"}


def _dow_to_names(field: str) -> str:
    """Rewrite a crontab day-of-week field to weekday names. Non-numeric parts pass
    through untouched, so an expression already using names is left exactly as written."""
    def sub(token: str) -> str:
        return _CRONTAB_DOW.get(token, token)

    parts = []
    for item in field.split(","):
        # Preserve any step suffix (e.g. "1-5/2") while translating the range itself.
        base, sep, step = item.partition("/")
        if "-" in base:
            lo, _, hi = base.partition("-")
            base = f"{sub(lo)}-{sub(hi)}"
        else:
            base = sub(base)
        parts.append(base + sep + step)
    return ",".join(parts)


def normalise_cron(expr: str) -> str:
    """Translate a standard 5-field crontab expression into one APScheduler reads the
    same way. Only the day-of-week field can differ, so only that field is touched."""
    fields = re.split(r"\s+", (expr or "").strip())
    if len(fields) != 5:
        return expr  # not a 5-field expression; let the parser report it
    fields[4] = _dow_to_names(fields[4])
    return " ".join(fields)

# agent -> (cron, why this cadence)
DEFAULT_SCHEDULES: dict[str, tuple[str, str]] = {
    # ── Through the day ──────────────────────────────────────────────────────
    AgentKey.DRIFT_REBALANCING: (
        "0 */6 * * *",
        "Drift moves with the market; four checks a day catches a band breach the same day.",
    ),

    # ── Daily, off-peak ──────────────────────────────────────────────────────
    AgentKey.ADVERSE_MEDIA_PEP: (
        "30 2 * * *",
        "L200: rescreening runs continuously against list updates. Sanctions lists change daily.",
    ),
    AgentKey.ABANDONMENT_RECOVERY: (
        "45 2 * * *",
        "Stalled applications age daily; catching one a day late costs a day of the SLA.",
    ),
    AgentKey.PIPELINE_FOLLOW_UP: (
        "15 7 * * 1-5",
        "A prospect's silence is measured in weeks, and the follow-up is a person's morning call, so "
        "a weekday look before the day starts is enough and a weekend one is noise.",
    ),
    AgentKey.PRODUCT_MATCH: (
        "0 7 * * 1",
        "A product's fit changes when its target market, the shelf or a client's facts are recorded; a Monday look "
        "puts new lists in front of the week's meetings, and refreshes rather than stacks the ones still open.",
    ),
    AgentKey.WARM_INTRODUCTION: (
        "30 7 * * 1",
        "Who knows a prospect changes when someone records a link, which is weekly at most; a Monday look "
        "puts the asks in front of the week's calls.",
    ),
    AgentKey.CONDUCT_SURVEILLANCE: (
        "0 3 * * *",
        "Supervises the recommendations made that day — surveillance that lags is not supervision.",
    ),
    AgentKey.RECONCILIATION: (
        "30 6 * * 1-5",
        "Each business day, just after the morning price run, so the queue operations opens is "
        "already sorted. Statements arrive on business days; a weekend run would find nothing new.",
    ),
    AgentKey.IPS_MONITORING: (
        "45 6 * * 1-5",
        "Each business day, just after the morning price run, so a breach of a client's own terms "
        "is in front of someone the day it appears. Holdings only reprice on business days.",
    ),
    AgentKey.CLIENT_CARE: (
        "0 6 * * *",
        "Volatility and at-risk signals are time-sensitive; before the adviser's day starts.",
    ),

    AgentKey.DIMS_LIMIT_MONITOR: (
        "50 6 * * 1-5",
        "Each business day, just after the morning price run: a limit break's working days start the day it is first "
        "seen, so it is read the day the prices show it.",
    ),
    AgentKey.SCHEME_WATCH: (
        "15 7 * * 1-5",
        "Each business day, after the morning price run: a watch trigger's clock starts the day it is raised, so it is "
        "read the day the facts show it.",
    ),

    # ── Weekly ───────────────────────────────────────────────────────────────
    AgentKey.NEXT_BEST_ACTION: (
        "0 5 * * mon",
        "Sets up the adviser's week. Daily would re-surface the same actions before anyone acted.",
    ),

    # ── Monthly, staggered across the first week ─────────────────────────────
    AgentKey.TAX_INTELLIGENCE: (
        "0 4 1 * *",
        "Seasonal rather than continuous — harvesting and allowances are managed against year end.",
    ),
    AgentKey.REGULATORY_COUNTDOWN: (
        "0 4 2 * *",
        "Counts down to fixed statutory dates; a month's resolution is ample.",
    ),
    AgentKey.WALLET_SHARE_SCOUT: (
        "0 5 3 * *",
        "Held-away balances move slowly and the conversation is periodic, not reactive.",
    ),
    AgentKey.BEHAVIOURAL_FINANCE: (
        "0 5 4 * *",
        "Needs decision history to accumulate before a pattern means anything.",
    ),
    AgentKey.ESTATE_SUCCESSION: (
        "0 4 5 * *",
        "Governance and succession gaps change on the scale of months.",
    ),
    AgentKey.GLIDE_PATH: (
        "0 4 6 * *",
        "Step-down schedules are annual; monthly is already generous.",
    ),
    AgentKey.REVERSE_CHURNING: (
        "0 3 7 * *",
        "A 12-month inactivity threshold does not need checking more often than monthly.",
    ),
    AgentKey.PROTECTION_PLANNING: (
        "0 4 8 * *",
        "Income, cover and debts change on the scale of months, and a gap someone has decided on "
        "stays quiet for six of them, so a monthly look is all that is worth reading.",
    ),
    AgentKey.BILLING: (
        "30 5 3 * *",
        "Proposes a run on the 3rd, after month-end prices settle. A bill already issued for its "
        "period is never proposed again, so quarterly and annual arrangements simply wait their turn.",
    ),
}


def default_for(agent_key) -> tuple[str, str] | None:
    return DEFAULT_SCHEDULES.get(agent_key)
