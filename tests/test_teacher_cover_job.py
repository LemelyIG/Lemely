"""The teacher marking job finds the student from the cover while it marks (cover linking, Task 6).

Real Postgres (throwaway database), the real repository and the real job. Fake: the cover reader,
storage and grader. The privacy test uses the real reader over a fake model client instead.
"""

from __future__ import annotations

import queue
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import structlog.testing
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from lemely.core.cover_match import MatchOutcome
from lemely.core.metered_actions import MeteredAction
from lemely.core.schemas import AccuracyReport, ExamMetadata
from lemely.db.catalogue_repo import CatalogueService
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.orgs import ClassEnrollment, School, SchoolClass
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.models.users import User
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.io.scan_metadata import CoverRead, CoverReading
from lemely.runtime.config import PathsSettings, Settings
from lemely.runtime.errors import ParseError
from lemely.runtime.events import EventType, bus
from lemely.web.routers import student as student_router
from lemely.web.routers import teacher as teacher_router
from lemely.web.services import grading as grading_service
from lemely.web.services.cover_link import read_and_match
from lemely.web.usage import MeteredJob
from tests.cover_link_fixtures import repo_for
from tests.marking_fixtures import pg_sessionmaker, seed_teacher_paper, seed_user  # noqa: F401
from tests.storage_fakes import FakeStorageBackend
from tests.test_self_review_repo import _question, _report, _scheme

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

EXAM = ExamMetadata(
    subject_code="0625",
    paper_number=3,
    paper_variant=1,
    session_month="May/June",
    session_year=2020,
)
OTHER_EXAM = ExamMetadata(
    subject_code="0580", paper_number=2, paper_variant=2, session_month="Feb/Mar", session_year=2021
)
NAME = "Amira Hassan"
AMIRA, OMAR, AHMED = "Amira Hassan", "Omar Said", "Ahmed Hassan"


@dataclass(frozen=True, slots=True)
class Teaching:
    """One teacher with one class; ``student`` maps a full name to the enrolled user."""

    teacher: uuid.UUID
    student: dict[str, uuid.UUID]


def _teaching(sm: sessionmaker[Session], *names: str) -> Teaching:
    teacher = seed_user(sm, Role.teacher)
    school, klass = uuid.uuid4(), uuid.uuid4()
    with sm.begin() as session:
        session.add(School(id=school, name="S1"))
        session.flush()
        session.add(SchoolClass(id=klass, teacher_id=teacher, school_id=school, name="C1"))
    students: dict[str, uuid.UUID] = {}
    for name in names:
        sid = seed_user(sm, Role.student)
        with sm.begin() as session:
            user = session.get(User, sid)
            assert user is not None
            user.display_name = name
            session.add(ClassEnrollment(class_id=klass, student_id=sid))
        students[name] = sid
    return Teaching(teacher, students)


def _batch(sm: sessionmaker[Session], owner: uuid.UUID, *, released: bool = False) -> uuid.UUID:
    bid = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            TeacherUploadBatch(
                id=bid,
                uploaded_by=owner,
                released_at=datetime.now(UTC) if released else None,
                released_by=owner if released else None,
            )
        )
    return bid


def _paper(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    batch: uuid.UUID | None,
    *,
    known: ExamMetadata | None = None,
) -> uuid.UUID:
    fields: dict[str, Any] = {"batch_id": batch}
    if known is not None:
        fields["metadata_json"] = known.model_dump(mode="json")
    return seed_teacher_paper(sm, owner, **fields)


class FakeExtractor:
    """Stands in for ``ScanMetadataExtractor``: counts its calls, replies as scripted."""

    def __init__(
        self,
        name: str | None = None,
        *,
        metadata: ExamMetadata | None = EXAM,
        error: Exception | None = None,
        before: Callable[[], object] | None = None,
    ) -> None:
        self.name, self.metadata, self.error, self.before = name, metadata, error, before
        self.pages: list[int] = []
        self.exam_only = 0

    @property
    def calls(self) -> int:
        return len(self.pages) + self.exam_only

    def read_cover(self, _scan_path: Path, *, pages: int = 2) -> CoverRead:
        self.pages.append(pages)
        if self.before is not None:
            self.before()
        if self.error is not None:
            raise self.error
        return CoverRead(metadata=self.metadata, candidate_name=self.name)

    def __call__(self, _scan_path: Path) -> ExamMetadata:
        self.exam_only += 1
        if self.error is not None:
            raise self.error
        assert self.metadata is not None
        return self.metadata


def _marked() -> AccuracyReport:
    return _report(
        [_question("1", matched=["p1"], maximum=2), _question("2", matched=["p1"], maximum=3)]
    )


def run_job(
    sm: sessionmaker[Session],
    repo: TeacherPaperRepository,
    paper_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    *,
    extractor: FakeExtractor | None = None,
    client: object | None = None,
    detection: bool = True,
    settings: Settings | None = None,
    resolved_with: list[ExamMetadata | None] | None = None,
) -> None:
    """Run the marking job once on a claimed paper, with a fake store, scheme and grader.

    ``resolved_with`` collects the exam each scheme lookup was given.
    """
    settings = settings or Settings()
    storage = FakeStorageBackend()
    row = repo.get(paper_id)
    assert row is not None
    storage.upload(settings.storage.bucket, row.storage_path, b"%PDF-1.4", "application/pdf")
    assert repo.claim_run(paper_id)
    if extractor is not None:
        monkeypatch.setattr(teacher_router, "ScanMetadataExtractor", lambda _client: extractor)
    monkeypatch.setattr(teacher_router, "_detection_available", lambda _settings: detection)

    def resolve(*_a: object, **kwargs: Any) -> object:
        if resolved_with is not None:
            resolved_with.append(kwargs.get("metadata"))
        return _scheme()

    monkeypatch.setattr(student_router, "resolve_mark_scheme", resolve)
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: [])
    monkeypatch.setattr(grading_service, "grade_paper", lambda *_a, **_k: _marked())
    teacher_router._run_grading_job(
        paper_id,
        settings,
        repo,
        storage,
        None,  # type: ignore[arg-type]
        client,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        catalogue=CatalogueService(sm),
        job=MeteredJob.unmetered(MeteredAction.MARK_PAPER),
        claim_token=repo.run_token(paper_id),
    )


def _attempts_of(sm: sessionmaker[Session], student: uuid.UUID) -> list[Attempt]:
    with sm() as session:
        return list(session.scalars(select(Attempt).where(Attempt.user_id == student)))


def _link(repo: TeacherPaperRepository, paper: uuid.UUID) -> tuple[str | None, uuid.UUID | None]:
    row = repo.get(paper)
    assert row is not None
    return row.link_state, row.student_id


# -- the link ---------------------------------------------------------------------------------


def test_a_confident_cover_links_the_student_and_writes_no_attempt_before_release(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher))

    run_job(sm, repo, paper, monkeypatch, extractor=FakeExtractor(NAME))

    assert _link(repo, paper) == ("auto", w.student[AMIRA])
    row = repo.get(paper)
    assert row is not None
    assert row.status is UploadStatus.complete
    assert row.result_attempt_id is None
    assert _attempts_of(sm, w.student[AMIRA]) == []


def test_the_same_cover_in_a_released_batch_gives_the_student_a_live_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher, released=True))

    run_job(sm, repo, paper, monkeypatch, extractor=FakeExtractor(NAME))

    assert _link(repo, paper) == ("auto", w.student[AMIRA])
    row = repo.get(paper)
    assert row is not None
    assert row.status is UploadStatus.complete
    live = _attempts_of(sm, w.student[AMIRA])
    assert len(live) == 1
    assert row.result_attempt_id == live[0].id
    assert _attempts_of(sm, w.student[OMAR]) == []


def test_an_initial_only_cover_is_weak_and_the_marks_are_still_saved(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AHMED, AMIRA)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher))

    run_job(sm, repo, paper, monkeypatch, extractor=FakeExtractor("A. Hassan"))

    assert _link(repo, paper) == ("weak", None)
    row = repo.get(paper)
    assert row is not None
    assert row.status is UploadStatus.complete
    assert row.report is not None
    candidates: list[Any] = row.link_candidates or []
    assert {c["studentId"] for c in candidates} == {str(w.student[AHMED]), str(w.student[AMIRA])}


def test_two_students_with_one_name_are_never_linked(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, OMAR)
    twin = seed_user(sm, Role.student)
    with sm.begin() as session:
        user = session.get(User, twin)
        assert user is not None
        user.display_name = OMAR
        klass = session.scalars(select(SchoolClass.id)).one()
        session.add(ClassEnrollment(class_id=klass, student_id=twin))
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher))

    run_job(sm, repo, paper, monkeypatch, extractor=FakeExtractor(OMAR))

    assert _link(repo, paper) == ("weak", None)


def test_the_teachers_choice_made_during_the_read_wins(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher))

    def teacher_confirms_omar() -> None:
        repo.set_student(paper, actor_id=w.teacher, student_id=w.student[OMAR])

    run_job(
        sm, repo, paper, monkeypatch, extractor=FakeExtractor(NAME, before=teacher_confirms_omar)
    )

    assert _link(repo, paper) == ("confirmed", w.student[OMAR])


def test_two_covers_that_read_as_one_student_both_end_weak_with_that_student_first(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    batch = _batch(sm, w.teacher)
    first, second = _paper(sm, w.teacher, batch), _paper(sm, w.teacher, batch)

    run_job(sm, repo, first, monkeypatch, extractor=FakeExtractor(OMAR))
    assert _link(repo, first) == ("auto", w.student[OMAR])
    run_job(sm, repo, second, monkeypatch, extractor=FakeExtractor(OMAR))

    for paper in (first, second):
        assert _link(repo, paper) == ("weak", None)
        row = repo.get(paper)
        assert row is not None
        assert row.status is UploadStatus.complete
        assert row.link_candidates is not None
        assert row.link_candidates[0]["studentId"] == str(w.student[OMAR])  # type: ignore[index]


# -- two jobs of one batch at once (review I1) ------------------------------------------------


def _after_the_next_snapshot(
    repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch, action: Callable[[], object]
) -> None:
    """Run ``action`` once, right after the next read of a batch's siblings.

    The job that made the read keeps what it saw, so ``action`` is another instance's whole
    write landing between this job's read of its siblings and its own write.
    """
    real, fired = repo.batch_outcomes, []

    def snapshot_then(batch_id: uuid.UUID) -> list[tuple[uuid.UUID, MatchOutcome]]:
        snapshot = real(batch_id)
        if not fired:
            fired.append(True)
            # The other instance is its own thread: a metered job cannot start inside the one
            # already running on this thread.
            errors: list[BaseException] = []

            def other_instance() -> None:
                try:
                    action()
                except BaseException as exc:
                    errors.append(exc)

            other = threading.Thread(target=other_instance)
            other.start()
            other.join(timeout=60)
            assert not other.is_alive(), "the other instance never finished"
            if errors:
                raise errors[0]
        return snapshot

    monkeypatch.setattr(repo, "batch_outcomes", snapshot_then)


@pytest.mark.parametrize("released", [False, True])
def test_a_cover_that_lands_while_its_sibling_is_being_matched_leaves_neither_auto(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    released: bool,
) -> None:
    """Two instances, one batch: the late job read its siblings before the other was written.

    Its snapshot is stale (the other paper looks unread), so it computes ``auto`` for the same
    student. The write must still end with both papers ``weak``, and a student who was already
    given the other paper's attempt must lose it.
    """
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    batch = _batch(sm, w.teacher, released=released)
    early, late = _paper(sm, w.teacher, batch), _paper(sm, w.teacher, batch)
    seen: list[int] = []

    def early_instance_finishes_the_whole_paper() -> None:
        run_job(sm, repo, early, monkeypatch, extractor=FakeExtractor(OMAR))
        seen.append(len(_attempts_of(sm, w.student[OMAR])))

    _after_the_next_snapshot(repo, monkeypatch, early_instance_finishes_the_whole_paper)

    run_job(sm, repo, late, monkeypatch, extractor=FakeExtractor(OMAR))

    assert seen == [1 if released else 0], "the early paper was not auto-linked when it landed"
    for paper in (early, late):
        assert _link(repo, paper) == ("weak", None)
        row = repo.get(paper)
        assert row is not None
        assert row.status is UploadStatus.complete
        assert row.link_candidates is not None
        assert row.link_candidates[0]["studentId"] == str(w.student[OMAR])  # type: ignore[index]
    assert _attempts_of(sm, w.student[OMAR]) == []


def test_two_jobs_of_one_batch_that_read_the_same_student_at_once_never_leave_either_auto(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two threads, both snapshots taken before either writes, so the write order is the OS's."""
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    real = repo.batch_outcomes
    both_have_read = threading.Barrier(2, timeout=30)

    def snapshot_then_wait(batch_id: uuid.UUID) -> list[tuple[uuid.UUID, MatchOutcome]]:
        snapshot = real(batch_id)
        both_have_read.wait()
        return snapshot

    monkeypatch.setattr(repo, "batch_outcomes", snapshot_then_wait)
    failures: list[BaseException] = []

    def job(paper: uuid.UUID) -> None:
        extractor: Any = FakeExtractor(OMAR)
        try:
            read_and_match(paper, Path("scan.pdf"), repo=repo, extractor=extractor, known=EXAM)
        except BaseException as exc:
            failures.append(exc)

    for _round in range(6):
        batch = _batch(sm, w.teacher)
        papers = [_paper(sm, w.teacher, batch), _paper(sm, w.teacher, batch)]
        threads = [threading.Thread(target=job, args=(p,)) for p in papers]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        assert not failures
        assert [_link(repo, p) for p in papers] == [("weak", None), ("weak", None)]


# -- three or more covers of one student (re-review I1) ---------------------------------------


@pytest.mark.parametrize("released", [False, True])
@pytest.mark.parametrize("papers", [3, 5])
def test_every_cover_of_one_student_stays_weak_however_many_papers_read_it(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    papers: int,
    released: bool,
) -> None:
    """One at a time: once two are demoted, nobody holds Omar, yet a third must not take him.

    Three covers read as Omar mean at least two are wrong, and the third has no better claim
    than the first two. In a released batch Omar must end with nobody's marks.
    """
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    batch = _batch(sm, w.teacher, released=released)
    ids = [_paper(sm, w.teacher, batch) for _ in range(papers)]

    for paper in ids:
        run_job(sm, repo, paper, monkeypatch, extractor=FakeExtractor(OMAR))

    assert [_link(repo, p) for p in ids] == [("weak", None)] * papers
    for paper in ids:
        row = repo.get(paper)
        assert row is not None
        assert row.status is UploadStatus.complete
        assert row.link_candidates is not None
        assert row.link_candidates[0]["studentId"] == str(w.student[OMAR])  # type: ignore[index]
    assert _attempts_of(sm, w.student[OMAR]) == []


@pytest.mark.parametrize("papers", [3, 5])
def test_three_or_more_jobs_of_one_batch_that_read_one_student_at_once_leave_none_auto(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    papers: int,
) -> None:
    """N threads, every snapshot taken before any write: the first stores ``auto``, the second
    demotes it, and each later one finds nobody holding Omar and must still store ``weak``."""
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    real = repo.batch_outcomes
    all_have_read = threading.Barrier(papers, timeout=30)

    def snapshot_then_wait(batch_id: uuid.UUID) -> list[tuple[uuid.UUID, MatchOutcome]]:
        snapshot = real(batch_id)
        all_have_read.wait()
        return snapshot

    monkeypatch.setattr(repo, "batch_outcomes", snapshot_then_wait)
    failures: list[BaseException] = []

    def job(paper: uuid.UUID) -> None:
        extractor: Any = FakeExtractor(OMAR)
        try:
            read_and_match(paper, Path("scan.pdf"), repo=repo, extractor=extractor, known=EXAM)
        except BaseException as exc:
            failures.append(exc)

    for _round in range(6):
        batch = _batch(sm, w.teacher)
        ids = [_paper(sm, w.teacher, batch) for _ in range(papers)]
        threads = [threading.Thread(target=job, args=(p,)) for p in ids]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        assert not failures
        assert [_link(repo, p) for p in ids] == [("weak", None)] * papers


def test_a_confirmed_holder_is_never_demoted_by_a_late_auto_match(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    batch = _batch(sm, w.teacher)
    chosen, late = _paper(sm, w.teacher, batch), _paper(sm, w.teacher, batch)
    omar = w.student[OMAR]
    repo.set_student(chosen, actor_id=w.teacher, student_id=omar)

    stored = repo.record_match(late, MatchOutcome("auto", omar, ((omar, 1.0),), 1.0, 1.0))

    assert stored == "weak"
    assert _link(repo, chosen) == ("confirmed", omar)
    assert _link(repo, late) == ("weak", None)


def test_a_match_that_was_not_stored_does_not_rewrite_another_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The teacher chose for this paper during the read, so its outcome is discarded.

    Its outcome (``Omar`` again) is no ground to demote the sibling that holds ``Omar``.
    """
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    batch = _batch(sm, w.teacher)
    holder, chosen = _paper(sm, w.teacher, batch), _paper(sm, w.teacher, batch)
    run_job(sm, repo, holder, monkeypatch, extractor=FakeExtractor(OMAR))
    assert _link(repo, holder) == ("auto", w.student[OMAR])

    def teacher_confirms_amira() -> None:
        repo.set_student(chosen, actor_id=w.teacher, student_id=w.student[AMIRA])

    run_job(
        sm,
        repo,
        chosen,
        monkeypatch,
        extractor=FakeExtractor(OMAR, before=teacher_confirms_amira),
    )

    assert _link(repo, chosen) == ("confirmed", w.student[AMIRA])
    assert _link(repo, holder) == ("auto", w.student[OMAR])


# -- the read ---------------------------------------------------------------------------------


def test_a_known_exam_is_read_from_one_page_and_left_as_chosen(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher), known=EXAM)
    extractor = FakeExtractor(NAME, metadata=OTHER_EXAM)

    run_job(sm, repo, paper, monkeypatch, extractor=extractor)

    assert extractor.pages == [1]
    row = repo.get(paper)
    assert row is not None
    assert row.metadata == EXAM
    assert _link(repo, paper) == ("auto", w.student[AMIRA])


def test_an_unknown_exam_is_read_from_two_pages_and_stored(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher))
    extractor = FakeExtractor(NAME, metadata=OTHER_EXAM)

    run_job(sm, repo, paper, monkeypatch, extractor=extractor)

    assert extractor.pages == [2]
    row = repo.get(paper)
    assert row is not None
    assert row.metadata == OTHER_EXAM


@pytest.mark.parametrize(
    ("name", "error", "state"),
    [
        (NAME, None, "auto"),
        ("A. Hassan", None, "weak"),
        ("Qwerty Zxcv", None, "no_match"),
        (None, None, "no_name"),
        (None, ParseError("unreadable"), "read_failed"),
        (NAME, RuntimeError("provider down"), "read_failed"),
    ],
)
def test_every_run_makes_exactly_one_extractor_call(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    name: str | None,
    error: Exception | None,
    state: str,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AHMED, AMIRA)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher))
    extractor = FakeExtractor(name, error=error)

    run_job(sm, repo, paper, monkeypatch, extractor=extractor)

    assert extractor.calls == 1
    assert _link(repo, paper)[0] == state
    row = repo.get(paper)
    assert row is not None
    assert row.status is UploadStatus.complete


def test_an_unconfigured_detection_records_no_name_and_makes_no_call(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher))
    extractor = FakeExtractor(NAME)

    run_job(sm, repo, paper, monkeypatch, extractor=extractor, detection=False)

    assert extractor.calls == 0
    assert _link(repo, paper) == ("no_name", None)
    row = repo.get(paper)
    assert row is not None
    assert row.status is UploadStatus.complete


def test_a_paper_outside_a_batch_keeps_the_exam_only_read(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, None)
    extractor = FakeExtractor(NAME)

    run_job(sm, repo, paper, monkeypatch, extractor=extractor)

    assert (extractor.pages, extractor.exam_only) == ([], 1)
    row = repo.get(paper)
    assert row is not None
    assert row.metadata == EXAM
    assert _link(repo, paper) == (None, None)


def test_a_paper_outside_a_batch_makes_no_call_when_detection_is_not_configured(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, None)
    extractor = FakeExtractor(NAME)

    run_job(sm, repo, paper, monkeypatch, extractor=extractor, detection=False)

    assert extractor.calls == 0
    assert _link(repo, paper) == (None, None)


@pytest.mark.parametrize(("known", "exam_only"), [(EXAM, 0), (None, 1)])
def test_a_paper_whose_link_is_already_decided_is_not_read_for_its_cover_again(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    known: ExamMetadata | None,
    exam_only: int,
) -> None:
    """A regrade of a confirmed paper pays for no cover read, and a read cannot move the choice."""
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher), known=known)
    repo.set_student(paper, actor_id=w.teacher, student_id=w.student[OMAR])
    extractor = FakeExtractor(NAME)

    run_job(sm, repo, paper, monkeypatch, extractor=extractor)

    assert (extractor.pages, extractor.exam_only) == ([], exam_only)
    assert _link(repo, paper) == ("confirmed", w.student[OMAR])


def test_a_paper_deleted_before_the_read_costs_no_call(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    repo = repo_for(pg_sessionmaker)
    extractor = FakeExtractor(NAME)

    metadata = read_and_match(
        uuid.uuid4(),
        Path("gone.pdf"),
        repo=repo,
        extractor=extractor,  # type: ignore[arg-type]
        known=EXAM,
    )

    assert metadata == EXAM
    assert extractor.calls == 0


# -- privacy ----------------------------------------------------------------------------------


def _leaks(*haystacks: object) -> bool:
    text = " ".join(str(h) for h in haystacks).lower()
    return "amira" in text or "hassan" in text


class _Client:
    """Just enough of ``GeminiClient`` for ``ScanMetadataExtractor.read_cover``.

    A call that is not told to bypass the cache leaves a file in ``cache_dir``, as the real
    client does.
    """

    def __init__(
        self, cache_dir: Path, *, reply: CoverReading | None, error: Exception | None
    ) -> None:
        self.cache_dir, self.reply, self.error = cache_dir, reply, error
        self.kwargs: list[dict[str, Any]] = []

    def model_for_tag(self, _tag: str) -> str:
        return "gemini-test"

    def generate_structured(self, **kwargs: Any) -> CoverReading:
        self.kwargs.append(kwargs)
        if kwargs.get("cache_mode") != "bypass":
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            (self.cache_dir / "entry.json").write_text(str(self.reply))
        if self.error is not None:
            raise self.error
        assert self.reply is not None
        return self.reply


@pytest.mark.parametrize("outcome", ["read_fails", "read_succeeds"])
def test_the_scanned_name_appears_in_no_log_event_row_or_cache(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    outcome: str,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher))
    cache = tmp_path / "cache"
    fails = outcome == "read_fails"
    client = _Client(
        cache,
        reply=None
        if fails
        else CoverReading(
            subject_code="0625",
            paper_number=3,
            paper_variant=1,
            session_month="May/June",
            session_year=2020,
            candidate_name=NAME,
        ),
        error=ParseError(f"could not parse the reply for {NAME}") if fails else None,
    )
    events = bus.subscribe_queue()
    try:
        with structlog.testing.capture_logs() as logs:
            run_job(
                sm,
                repo,
                paper,
                monkeypatch,
                client=client,
                settings=Settings(paths=PathsSettings(cache_dir=cache)),
            )
    finally:
        bus.unsubscribe_queue(events)
    seen = []
    while True:
        try:
            seen.append(events.get_nowait())
        except queue.Empty:
            break

    row = repo.get(paper)
    assert row is not None
    assert len(client.kwargs) == 1
    assert client.kwargs[0]["cache_mode"] == "bypass"
    assert client.kwargs[0]["log_raw"] is False
    assert row.status is UploadStatus.complete
    assert row.error is None
    assert not _leaks(logs), "a log line carries the name"
    assert not _leaks(*(repr(e) for e in seen if e is not None)), "a bus event carries the name"
    assert not _leaks(repr(row))
    assert not [p for p in tmp_path.rglob("*") if p.is_file()], "something was cached"
    assert not _leaks(*(p.name for p in tmp_path.rglob("*")))
    names = {e["event"] for e in logs}
    if fails:
        assert row.link_state == "read_failed"
        assert row.student_id is None
        assert "cover_read_failed" in names
        failed = next(e for e in logs if e["event"] == "cover_read_failed")
        assert failed["error_type"] == "ParseError"
        assert any(
            e is not None
            and e.type is EventType.WARNING
            and e.payload.get("message") == "Could not read this paper's cover."
            for e in seen
        )
    else:
        assert (row.link_state, row.student_id) == ("auto", w.student[AMIRA])
        assert {"cover_read", "cover_match"} <= names


def test_a_failure_while_matching_ends_read_failed_and_marking_carries_on(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher))

    def broken(*_a: object, **_k: object) -> object:
        raise RuntimeError(f"roster unavailable for {NAME}")

    monkeypatch.setattr(TeacherPaperRepository, "cover_roster", broken)

    resolved_with: list[ExamMetadata | None] = []
    with structlog.testing.capture_logs() as logs:
        run_job(
            sm,
            repo,
            paper,
            monkeypatch,
            extractor=FakeExtractor(NAME),
            resolved_with=resolved_with,
        )

    assert _link(repo, paper) == ("read_failed", None)
    row = repo.get(paper)
    assert row is not None
    assert row.status is UploadStatus.complete
    assert row.error is None
    assert row.metadata == EXAM
    assert resolved_with == [EXAM]  # the exam it did read still reaches the scheme lookup
    assert not _leaks(logs)


def test_a_failing_student_copy_sync_cannot_turn_the_kept_report_into_a_failure(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``finish`` already syncs, so the job must not sync again: a failure there would ``fail``."""
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher, released=True))

    def broken(*_a: object, **_k: object) -> object:
        raise RuntimeError("sync failed")

    monkeypatch.setattr(TeacherPaperRepository, "sync_released_attempt", broken)

    run_job(sm, repo, paper, monkeypatch, extractor=FakeExtractor(NAME))

    row = repo.get(paper)
    assert row is not None
    assert row.status is UploadStatus.complete
    assert row.error is None
    assert row.report is not None
    assert len(_attempts_of(sm, w.student[AMIRA])) == 1


# -- a failed run keeps the student's answers out of the log and the row (review I2) ----------

PLANTED = "zebra-answer-4271"


def _failures_of_the_finish() -> list[Exception]:
    return [
        OperationalError(
            "UPDATE teacher_papers SET report_json=%(report_json)s WHERE id=%(id)s",
            {"report_json": f"Q1 the student wrote {PLANTED}", "id": "x"},
            Exception("server closed the connection unexpectedly"),
        ),
        RuntimeError(f"the reply quoted {PLANTED}"),
    ]


@pytest.mark.parametrize("which", [0, 1])
def test_a_failed_run_logs_the_error_type_and_stores_no_exception_text(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    which: int,
) -> None:
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA, OMAR)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, _batch(sm, w.teacher))
    boom = _failures_of_the_finish()[which]

    def broken_finish(*_a: object, **_k: object) -> None:
        raise boom

    monkeypatch.setattr(TeacherPaperRepository, "finish", broken_finish)
    events = bus.subscribe_queue()
    try:
        with structlog.testing.capture_logs() as logs:
            run_job(sm, repo, paper, monkeypatch, extractor=FakeExtractor(NAME))
    finally:
        bus.unsubscribe_queue(events)
    seen = []
    while True:
        try:
            seen.append(events.get_nowait())
        except queue.Empty:
            break

    row = repo.get(paper)
    assert row is not None
    assert row.status is UploadStatus.failed
    assert row.error is not None
    assert PLANTED not in row.error
    assert row.error == teacher_router.GRADING_FAILED_MESSAGE
    assert PLANTED not in " ".join(str(e) for e in logs), "a log line carries the answers"
    assert PLANTED not in " ".join(repr(e) for e in seen if e is not None)
    failed = [e for e in logs if e["event"] == "teacher_grade_failed"]
    assert len(failed) == 1
    assert failed[0]["error_type"] == type(boom).__name__
    assert not failed[0].get("exc_info"), "a traceback prints the statement parameters"


def test_a_failed_exam_only_read_logs_the_error_type_and_tells_the_bus_a_fixed_sentence(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A paper outside a batch keeps the exam-only read; its failure is as quiet as the rest."""
    sm = pg_sessionmaker
    w = _teaching(sm, AMIRA)
    repo = repo_for(sm)
    paper = _paper(sm, w.teacher, None)
    extractor = FakeExtractor(error=ParseError(f"the reply quoted {PLANTED}"))
    events = bus.subscribe_queue()
    try:
        with structlog.testing.capture_logs() as logs:
            run_job(sm, repo, paper, monkeypatch, extractor=extractor)
    finally:
        bus.unsubscribe_queue(events)
    seen = []
    while True:
        try:
            seen.append(events.get_nowait())
        except queue.Empty:
            break

    assert PLANTED not in " ".join(str(e) for e in logs)
    assert PLANTED not in " ".join(repr(e) for e in seen if e is not None)
    failed = [e for e in logs if e["event"] == "teacher_detection_failed"]
    assert len(failed) == 1
    assert failed[0]["error_type"] == "ParseError"
    assert not failed[0].get("exc_info")
    warnings = [
        e.payload.get("message") for e in seen if e is not None and e.type is EventType.WARNING
    ]
    assert warnings == [teacher_router.DETECTION_FAILED_MESSAGE]
    row = repo.get(paper)
    assert row is not None
    assert row.status is UploadStatus.complete
