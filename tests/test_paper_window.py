"""The pick-time window check against the catalogue (launch lane L3)."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from lemely.core import coverage_window as cw
from lemely.db.catalogue_repo import (
    INACTIVE_UPLOAD_MESSAGE,
    PAPER_REFUSAL_MESSAGES,
    PRACTICAL_PAPER_MESSAGE,
    CatalogueService,
    paper_refusal,
)
from lemely.db.models import Subject
from lemely.db.models.catalogue import SyllabusPaper
from lemely.db.models.enums import ExamBoard
from lemely.db.paper_window import window_refusal
from tests.marking_fixtures import pg_sessionmaker  # noqa: F401

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

TODAY = date(2026, 12, 8)

#: 0580 marks from 2016 (T0.3a), so its too-old sentence names 2016.
TOO_OLD_SENTENCE = cw.too_old_message(cw.first_year("0580"))


def _subject(
    sm: sessionmaker[Session],
    code: str,
    *,
    board: ExamBoard = ExamBoard.caie,
    active: bool = True,
) -> None:
    with sm.begin() as session:
        session.add(Subject(code=code, name=code, board=board, active=active))


def test_a_paper_before_2016_is_told_it_is_too_old(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    _subject(pg_sessionmaker, "0580")
    with pg_sessionmaker() as s:
        assert window_refusal(s, "0580", "May/June", 2015, today=TODAY) == TOO_OLD_SENTENCE
        assert window_refusal(s, "0580", "Feb/Mar", 2016, today=TODAY) is None


def test_a_series_without_a_public_scheme_is_told_it_is_too_new(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    _subject(pg_sessionmaker, "0580")
    with pg_sessionmaker() as s:
        assert window_refusal(s, "0580", "Oct/Nov", 2026, today=TODAY) == cw.PAPER_TOO_NEW_MESSAGE
        assert window_refusal(s, "0580", "May/June", 2026, today=TODAY) is None


def test_pearson_newest_series_use_the_subjects_board(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cw, "NOT_PUBLIC_FROM", {"edexcel": (2026, "may_june")})
    _subject(pg_sessionmaker, "4MA1", board=ExamBoard.edexcel)
    _subject(pg_sessionmaker, "0580")
    with pg_sessionmaker() as s:
        assert window_refusal(s, "4MA1", "May/June", 2026, today=TODAY) == cw.PAPER_TOO_NEW_MESSAGE
        assert window_refusal(s, "0580", "May/June", 2026, today=TODAY) is None


def test_an_unknown_subject_is_never_refused_by_the_window(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    with pg_sessionmaker() as s:
        assert window_refusal(s, "9999", "May/June", 1999, today=TODAY) is None


def test_the_marking_refusal_carries_the_window_and_the_older_checks_come_first(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cw, "today_utc", lambda: TODAY)
    _subject(pg_sessionmaker, "0580")
    _subject(pg_sessionmaker, "0606", active=False)
    _subject(pg_sessionmaker, "0610")
    _subject(pg_sessionmaker, "5070")
    with pg_sessionmaker.begin() as session:
        for code, number in (("0610", 5), ("0610", 6), ("5070", 3)):
            session.add(
                SyllabusPaper(
                    subject_code=code,
                    paper_number=number,
                    name="Practical",
                    duration_minutes=60,
                    total_marks=40,
                    practical=True,
                    source_document="x",
                    source_url="x",
                    syllabus_version="x",
                )
            )
    service = CatalogueService(pg_sessionmaker)
    assert service.marking_refusal("0580", 4, "May/June", 2015) == TOO_OLD_SENTENCE
    assert service.marking_refusal("0580", 4, "Oct/Nov", 2026) == cw.PAPER_TOO_NEW_MESSAGE
    assert service.marking_refusal("0580", 4, "May/June", 2023) is None
    # What PR-A already refuses keeps its sentence, even for an old paper.
    assert service.marking_refusal("0606", 1, "May/June", 2018) == INACTIVE_UPLOAD_MESSAGE
    assert service.marking_refusal("5070", 3, "May/June", 2018) == PRACTICAL_PAPER_MESSAGE
    # The IGCSE sciences mark their practical test (T0.3b): only the window judges it.
    assert service.marking_refusal("0610", 5, "May/June", 2023) is None
    assert service.marking_refusal("0610", 5, "Oct/Nov", 2026) == cw.PAPER_TOO_NEW_MESSAGE
    # Only Paper 5 is: another paper flagged practical (as 0625 flags Paper 6) is still refused.
    assert service.marking_refusal("0610", 6, "May/June", 2023) == PRACTICAL_PAPER_MESSAGE
    # A paper no source has is told it is not out yet, by the paper's number and variant.
    assert service.marking_refusal("0580", 4, "May/June", 2026, 1) == cw.PAPER_TOO_NEW_MESSAGE
    assert service.marking_refusal("0580", 4, "May/June", 2026, 2) is None
    assert service.window_refusal("0580", "May/June", 2026, 4, 1) == cw.PAPER_TOO_NEW_MESSAGE
    assert service.window_refusal("0580", "May/June", 2026) is None
    # No session named: today's behaviour.
    assert service.marking_refusal("0580", 4) is None
    with pg_sessionmaker() as s:
        assert paper_refusal(s, "0580", 4, "May/June", 2015) == TOO_OLD_SENTENCE


def test_the_window_sentences_are_marking_refusals() -> None:
    # The progress screen shows a stored refusal only when it is one of these.
    assert cw.window_refusal_messages() <= PAPER_REFUSAL_MESSAGES
