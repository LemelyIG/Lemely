# ruff: noqa: F811
"""A student's run outside the subject's window is refused before any hold (L3)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import TYPE_CHECKING, cast

import pytest

from lemely.core import coverage_window as cw
from lemely.core.schemas import ExamMetadata
from lemely.db.models.enums import UploadStatus
from lemely.web.routers import student
from lemely.web.usage import get_usage_meter
from tests.sandbox_fixtures import in_process_sandbox  # noqa: F401
from tests.test_inactive_subject_upload import (
    _correct,
    _credits,
    _progress,
    _seed_subject,
    _status,
    assert_nothing_held_or_charged,
)
from tests.test_inactive_subject_upload import _forbid_scheme_work as _forbid_student_scheme_work
from tests.test_student_correct import (  # noqa: F401
    _mcq_scheme,
    client,
    corpus_repo,
    gemini_client,
    pg_sessionmaker,
    settings,
)
from tests.usage_helpers import enforcing_meter, give, jobs_for

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.upload_repo import StudentUploadRepository

TODAY = date(2026, 12, 8)
#: 0580 marks from 2016 (T0.3a), so its too-old sentence names 2016.
TOO_OLD_SENTENCE = cw.too_old_message(cw.first_year("0580"))
TOO_OLD = ("May/June", 2015, TOO_OLD_SENTENCE)
TOO_NEW = ("Oct/Nov", 2026, cw.PAPER_TOO_NEW_MESSAGE)
# Owner decision 128: 0580 May/June 2026 paper 41 (what ``_meta`` names) has no scheme anywhere.
NO_SCHEME = ("May/June", 2026, cw.PAPER_TOO_NEW_MESSAGE)


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cw, "today_utc", lambda: TODAY)


def _meta(month: str, year: int) -> ExamMetadata:
    return ExamMetadata(
        subject_code="0580",
        paper_number=4,
        paper_variant=1,
        session_month=month,  # type: ignore[arg-type]
        session_year=year,
    )


# -- the student's run: refused before the subject's chain is touched -------------------------


@pytest.mark.parametrize(("month", "year", "sentence"), [TOO_OLD, TOO_NEW, NO_SCHEME])
def test_a_student_run_outside_the_window_is_refused_before_any_hold(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    month: str,
    year: int,
    sentence: str,
) -> None:
    api, user_id, _ = client
    actor = uuid.UUID(user_id)
    give(pg_sessionmaker, actor, units=10_000)
    cast("FastAPI", api.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(
        pg_sessionmaker
    )
    before = _credits(pg_sessionmaker, actor)
    _seed_subject(pg_sessionmaker, "0580")
    calls = _forbid_student_scheme_work(monkeypatch)

    body, pid, _repo = _correct(client, monkeypatch, _meta(month, year), pg_sessionmaker)

    assert sentence in body
    assert '"phase": "complete"' not in body
    assert "no mark scheme" not in body.lower()
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert _progress(pg_sessionmaker, pid) == ("refused", sentence)
    assert calls == []
    # No usage job exists at all: nothing was reserved, held or charged.
    assert jobs_for(pg_sessionmaker, actor) == []
    assert_nothing_held_or_charged(pg_sessionmaker)
    assert _credits(pg_sessionmaker, actor) == before


def test_a_student_run_inside_the_window_goes_ahead(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0580")
    body, pid, _repo = _correct(client, monkeypatch, _meta("May/June", 2023), pg_sessionmaker)
    assert TOO_OLD_SENTENCE not in body
    assert cw.PAPER_TOO_NEW_MESSAGE not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete


def test_a_subject_the_catalogue_does_not_know_keeps_todays_behaviour(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body, pid, _repo = _correct(client, monkeypatch, _meta("May/June", 2015), pg_sessionmaker)
    assert TOO_OLD_SENTENCE not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete


def test_a_student_with_their_own_scheme_is_marked_on_a_pre_2016_paper(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Owner decision 147: the own scheme lifts "too old" only.
    _seed_subject(pg_sessionmaker, "0580")
    monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: _mcq_scheme())
    body, pid, _repo = _correct(
        client, monkeypatch, _meta("May/June", 2015), pg_sessionmaker, scheme_pdf=b"%PDF-1.4 ms"
    )
    assert TOO_OLD_SENTENCE not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete


def test_a_pre_2016_paper_with_the_built_in_scheme_is_still_refused(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0580")
    calls = _forbid_student_scheme_work(monkeypatch)
    body, pid, _repo = _correct(client, monkeypatch, _meta("May/June", 2015), pg_sessionmaker)
    assert TOO_OLD_SENTENCE in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert calls == []


def test_a_student_own_scheme_does_not_lift_the_too_new_refusal(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0580")
    calls = _forbid_student_scheme_work(monkeypatch)
    body, pid, _repo = _correct(
        client, monkeypatch, _meta("Oct/Nov", 2026), pg_sessionmaker, scheme_pdf=b"%PDF-1.4 ms"
    )
    assert cw.PAPER_TOO_NEW_MESSAGE in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert calls == []
