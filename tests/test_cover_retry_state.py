"""A retried cover read is persisted as its own state, with a timeout (PR #385 review item).

Retrying a failed cover read cleared ``link_state`` and returned ``reading``. A paper that was
already graded then read as ``no_name`` on the next batch or progress read, before the cover had
been read. ``teacher_papers.cover_read_started_at`` (migration 0075) is set when the failed read is
re-opened and cleared when the read concludes. While it is set and within the window the paper
reads ``reading``; past the window the worker is presumed lost, the paper reads ``read_failed``
and the teacher can retry again. A paper with no such marker reads as before.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from lemely.core.cover_match import MatchOutcome
from lemely.db.models.enums import UploadStatus
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.web.routers import teacher as teacher_router
from lemely.web.services.upload_batches import effective_link
from tests.bulk_upload_fixtures import (
    Bulk,
    bulk,  # noqa: F401
    pg_sessionmaker,  # noqa: F401
    recent,
    seed_batch,
    seed_marked,
    set_link_state,
)
from tests.cover_link_fixtures import repo_for, seed_world

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

WINDOW = timedelta(minutes=15)  # ``repo_for``'s stale window


def _backdate(sm: sessionmaker[Session], paper: uuid.UUID, age: timedelta) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .values(cover_read_started_at=datetime.now(UTC) - age)
        )


def _state(sm: sessionmaker[Session], paper: uuid.UUID) -> str:
    row = repo_for(sm).get(paper)
    assert row is not None
    link = effective_link(row, {})
    assert link is not None
    return link.state


def _graded_with_failed_read(sm: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID]:
    w = seed_world(sm)
    batch = seed_batch(sm, w.t1)
    paper = seed_marked(sm, w.t1, batch, link_state="read_failed")
    return w.t1, paper


def test_a_graded_paper_whose_cover_is_being_read_again_reads_reading_not_no_name(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher, paper = _graded_with_failed_read(sm)
    assert _state(sm, paper) == "read_failed"

    assert repo_for(sm).reset_cover_read(paper, actor_id=teacher) is True

    assert _state(sm, paper) == "reading"
    row = repo_for(sm).get(paper)
    assert row is not None
    assert row.cover_read_started_at is not None


def test_a_pending_retry_cannot_be_started_again_inside_the_window(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher, paper = _graded_with_failed_read(sm)
    repo = repo_for(sm)
    assert repo.reset_cover_read(paper, actor_id=teacher) is True
    assert repo.reset_cover_read(paper, actor_id=teacher) is False
    _backdate(sm, paper, WINDOW - timedelta(minutes=1))
    assert _state(sm, paper) == "reading"
    assert repo.reset_cover_read(paper, actor_id=teacher) is False


def test_a_retry_whose_worker_never_finishes_reads_read_failed_and_can_be_retried(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher, paper = _graded_with_failed_read(sm)
    repo = repo_for(sm)
    assert repo.reset_cover_read(paper, actor_id=teacher) is True
    _backdate(sm, paper, WINDOW + timedelta(minutes=1))

    assert _state(sm, paper) == "read_failed"
    assert repo.reset_cover_read(paper, actor_id=teacher) is True  # the recovery path
    assert _state(sm, paper) == "reading"
    assert repo.reset_cover_read(paper, actor_id=teacher) is False  # once per timeout


def test_a_timed_out_retry_still_needs_the_teacher_in_the_batch_counts(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    paper = seed_marked(bulk.sm, w.t1, batch, link_state="read_failed")
    queued: list[object] = []

    class _Held:
        def submit(self, fn: object, *args: object) -> None:
            queued.append((fn, args))

    monkeypatch.setattr(teacher_router, "_grading_pool", _Held())
    t1 = bulk.client(w.t1)

    resp = t1.post(f"/api/papers/{paper}/cover/retry")
    assert resp.status_code == 202, resp.text
    pending = t1.get(f"/api/papers/batches/{batch}").json()
    assert [p["link"]["state"] for p in pending["papers"]] == ["reading"]
    assert pending["namesNeedYou"] == 0

    _backdate(bulk.sm, paper, timedelta(hours=1))
    lost = t1.get(f"/api/papers/batches/{batch}").json()
    assert [p["link"]["state"] for p in lost["papers"]] == ["read_failed"]
    assert lost["namesNeedYou"] == 1
    assert t1.post(f"/api/papers/{paper}/cover/retry").status_code == 202


def test_the_student_picker_and_the_recent_row_agree_while_the_retry_is_pending(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    paper = seed_marked(bulk.sm, w.t1, batch, link_state="read_failed")

    class _Held:
        def submit(self, fn: object, *args: object) -> None:
            return None

    monkeypatch.setattr(teacher_router, "_grading_pool", _Held())
    t1 = bulk.client(w.t1)
    assert t1.post(f"/api/papers/{paper}/cover/retry").status_code == 202

    options = t1.get(f"/api/papers/{paper}/student-options").json()
    assert options["link"] == {"state": "reading", "student": None}
    (row,) = recent(t1)
    assert row["namesNeedYou"] == 0


def test_a_match_stored_after_the_retry_clears_the_marker(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = seed_marked(sm, w.t1, seed_batch(sm, w.t1), link_state="read_failed")
    repo = repo_for(sm)
    assert repo.reset_cover_read(paper, actor_id=w.t1) is True

    state = repo.record_match(paper, MatchOutcome("weak", None, ((w.amira, 0.9),), 0.9, 0.0))

    assert state == "weak"
    row = repo.get(paper)
    assert row is not None
    assert row.cover_read_started_at is None
    assert _state(sm, paper) == "weak"


def test_a_failed_read_after_the_retry_clears_the_marker(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher, paper = _graded_with_failed_read(sm)
    repo = repo_for(sm)
    retry = datetime.now(UTC)
    assert repo.reset_cover_read(paper, actor_id=teacher, retry_token=retry) is True

    repo.mark_read_failed(paper, retry_token=retry)

    row = repo.get(paper)
    assert row is not None
    assert (row.link_state, row.cover_read_started_at) == ("read_failed", None)
    assert _state(sm, paper) == "read_failed"
    assert repo.reset_cover_read(paper, actor_id=teacher) is True  # retryable at once


def test_confirming_a_student_during_the_retry_clears_the_marker(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = seed_marked(sm, w.t1, seed_batch(sm, w.t1), link_state="read_failed")
    repo = repo_for(sm)
    assert repo.reset_cover_read(paper, actor_id=w.t1) is True

    repo.set_student(paper, actor_id=w.t1, student_id=w.amira)

    row = repo.get(paper)
    assert row is not None
    assert (row.link_state, row.cover_read_started_at) == ("confirmed", None)


def test_a_timed_out_worker_cannot_overwrite_a_new_retry(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher, paper = _graded_with_failed_read(sm)
    repo = repo_for(sm)
    first = datetime.now(UTC) - timedelta(hours=1)
    second = datetime.now(UTC)
    assert repo.reset_cover_read(paper, actor_id=teacher, retry_token=first)
    assert repo.reset_cover_read(paper, actor_id=teacher, retry_token=second)
    outcome = MatchOutcome("no_name", None, (), 0.0, 0.0)
    assert repo.record_match(paper, outcome, retry_token=first) is None
    repo.mark_read_failed(paper, retry_token=first)
    assert _state(sm, paper) == "reading"
    assert repo.record_match(paper, outcome, retry_token=second) == "no_name"
    assert _state(sm, paper) == "no_name"


def test_a_paper_with_no_retry_reads_as_it_always_did(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = seed_batch(sm, w.t1)
    unread_graded = seed_marked(sm, w.t1, batch, link_state=None)
    queued = seed_marked(
        sm, w.t1, batch, link_state=None, status=UploadStatus.pending, report_json=None
    )
    assert _state(sm, unread_graded) == "no_name"
    assert _state(sm, queued) == "reading"
    set_link_state(sm, queued, "weak")
    assert _state(sm, queued) == "weak"
