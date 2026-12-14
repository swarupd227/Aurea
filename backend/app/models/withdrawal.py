"""Evidence is withdrawn, never deleted (B-603).

A row taken off keeps everything it held, marked with who, when and why. Every ORM read leaves it out, so a gate, a matrix or a
list sees what it saw when the row was deleted, and a reader written later does too: the filter is applied here, once, to every
SELECT through any session, rather than asked of each query. A caller that needs the withdrawn rows says so with
`execution_options(include_withdrawn=True)`. Taking one off is `aurea_core/withdrawal.py`.
The filter reaches ORM selects only: `exists().where(Model...)` and `Model.__table__` go round it, so write
`select(Model.id).where(...).exists()`.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, Text, event
from sqlalchemy.orm import Mapped, Session, mapped_column, with_loader_criteria


class Withdrawable:
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    withdrawn_by: Mapped[str | None] = mapped_column(String(200), default=None)
    withdrawal_reason: Mapped[str | None] = mapped_column(Text, default=None)


_HIDDEN = [with_loader_criteria(Withdrawable, lambda cls: cls.withdrawn_at.is_(None), include_aliases=True)]


def hide(entity, criteria) -> None:
    """Leave out, too, the rows that only stand behind a withdrawn one (a database cascade used to take them with it)."""
    _HIDDEN.append(with_loader_criteria(entity, criteria, include_aliases=True))


@event.listens_for(Session, "do_orm_execute")
def _leave_out_withdrawn(state) -> None:
    # A column load refreshes a row already in hand, the one just withdrawn included.
    if state.is_select and not state.is_column_load and not state.execution_options.get("include_withdrawn", False):
        state.statement = state.statement.options(*_HIDDEN)
