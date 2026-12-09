"""The pick-time check: is this paper inside the subject's window?

Reads one catalogue row (the subject's board) and nothing else, so a caller runs it before any
scheme lookup, hold or model call and a paper outside the window costs nothing. The window
itself, and the two sentences, live in :mod:`lemely.core.coverage_window`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa

from lemely.core import coverage_window
from lemely.db.models.academic import Subject

if TYPE_CHECKING:
    from datetime import date

    from sqlalchemy.orm import Session


def window_refusal(
    session: Session,
    code: str,
    session_month: str,
    session_year: int | None,
    *,
    today: date | None = None,
    paper_number: int | None = None,
    paper_variant: int | None = None,
    own_scheme: bool = False,
) -> str | None:
    """The sentence a paper outside its subject's window is told, or ``None`` to go ahead.

    ``session_month`` is the display month of an ``ExamMetadata`` ("May/June"). An unknown
    subject keeps today's behaviour (no refusal): only a catalogued subject has a window. Name
    the paper's number and variant to have a paper no source has judged too. ``own_scheme``
    lifts the "too old" refusal only: see :func:`lemely.core.coverage_window.refusal`.
    """
    board = session.scalars(sa.select(Subject.board).where(Subject.code == code)).first()
    if board is None:
        return None
    return coverage_window.refusal(
        code,
        board.value,
        session_month,
        session_year,
        today=today,
        paper_number=paper_number,
        paper_variant=paper_variant,
        own_scheme=own_scheme,
    )
