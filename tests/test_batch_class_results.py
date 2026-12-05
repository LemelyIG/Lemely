"""Batch class results for "Open" (cover-linking Task 8).

Real Postgres (throwaway database), the real routes and repositories. A released batch's papers
are the students' attempts, so "where does Open go" is answered from the class results of
those attempts. Every test names a case of the plan's Task 8 list; the last three prove the
wiring into the batch route, the release route and the recent row.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from fastapi.testclient import TestClient

from lemely.core.class_exams import ExamIdentity
from lemely.core.schemas import AccuracyReport, ExamMetadata
from lemely.db.class_exclusion_repo import ClassExclusionRepository
from lemely.db.class_repo import ClassService
from lemely.db.exam_cells_repo import ExamCellsRepository
from lemely.db.history_repo import DbHistoryStore
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.orgs import ClassEnrollment, SchoolClass
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.teacher_paper_repo import _stored_report
from lemely.db.upload_batch_repo import UploadBatchRepository
from lemely.web.deps import (
    get_class_exclusion_repository,
    get_class_service,
    get_exam_cells_repo,
    get_history_store,
)
from lemely.web.services.cover_link import batch_class_results, class_results_of
from tests.bulk_upload_fixtures import (
    Bulk,
    bulk,  # noqa: F401
    pg_sessionmaker,  # noqa: F401
    recent,
    seed_batch,
    seed_marked,
)
from tests.cover_link_fixtures import repo_for
from tests.test_attempt_repo import _report

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

EXAM = ExamMetadata(
    subject_code="0580",
    paper_number=4,
    paper_variant=2,
    session_month="May/June",
    session_year=2025,
)
IDENTITY = ExamIdentity("0580", 4, 2, "May/June", 2025)


def _report_for(exam: ExamMetadata) -> AccuracyReport:
    base = _report()
    return base.model_copy(
        update={"correction": base.correction.model_copy(update={"metadata": exam})}
    )


def _paper(
    bulk: Bulk,  # noqa: F811
    batch: uuid.UUID,
    student: uuid.UUID,
    *,
    exam: ExamMetadata = EXAM,
    **fields: Any,
) -> uuid.UUID:
    """A finished paper of ``exam`` linked to ``student``, in ``batch``."""
    values: dict[str, Any] = {
        "metadata_json": exam.model_dump(mode="json"),
        "report_json": _stored_report(_report_for(exam)),
    }
    values.update(fields)
    return seed_marked(bulk.sm, bulk.w.t1, batch, link_state="confirmed", student=student, **values)


def _class_id(sm: sessionmaker[Session], teacher: uuid.UUID, name: str) -> uuid.UUID:
    with sm() as session:
        return session.scalars(
            sa.select(SchoolClass.id).where(
                SchoolClass.teacher_id == teacher, SchoolClass.name == name
            )
        ).one()


def _release(bulk: Bulk, batch: uuid.UUID) -> dict[str, Any]:  # noqa: F811
    resp = bulk.client(bulk.w.t1).post(f"/api/papers/batches/{batch}/release")
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def _results(bulk: Bulk, batch: uuid.UUID, viewer: uuid.UUID) -> list[dict[str, Any]]:  # noqa: F811
    """``batch_class_results`` over the stored batch, as plain dicts."""
    repo = repo_for(bulk.sm)
    row = UploadBatchRepository(bulk.sm).get_visible(batch, bulk.w.t1, Role.teacher)
    assert row is not None
    found = batch_class_results(row, repo.list_batch(batch), viewer, repo=repo)
    return [r.model_dump() for r in found]


def _with_real_history(bulk: Bulk, user: uuid.UUID) -> TestClient:  # noqa: F811
    """A client of ``user`` whose L8 routes read the real attempts of the throwaway database."""
    client = bulk.client(user)
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[get_history_store] = lambda: DbHistoryStore(bulk.sm)
    overrides[get_class_service] = lambda: ClassService(bulk.sm)
    overrides[get_class_exclusion_repository] = lambda: ClassExclusionRepository(bulk.sm)
    overrides[get_exam_cells_repo] = lambda: ExamCellsRepository(bulk.sm)
    return client


# -- 1, 2: grouping and order ---------------------------------------------------------------


def test_three_released_class_papers_give_one_entry(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    c1 = _class_id(bulk.sm, w.t1, "C1")
    batch = seed_batch(bulk.sm, w.t1)
    for student in (w.amira, w.omar, bulk.ahmed):
        _paper(bulk, batch, student)
    _release(bulk, batch)
    assert _results(bulk, batch, w.t1) == [
        {"classId": str(c1), "className": "C1", "examKey": IDENTITY.key, "papers": 3}
    ]


def test_entries_sort_by_papers_then_class_name(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    c1, c4 = _class_id(bulk.sm, w.t1, "C1"), _class_id(bulk.sm, w.t1, "C4")
    batch = seed_batch(bulk.sm, w.t1)
    for student in (w.yusuf, w.amira, w.omar):
        _paper(bulk, batch, student)
    _release(bulk, batch)
    assert [(r["classId"], r["papers"]) for r in _results(bulk, batch, w.t1)] == [
        (str(c1), 2),
        (str(c4), 1),
    ]


def test_a_student_in_two_of_the_teachers_classes_counts_in_both(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    c1, c4 = _class_id(bulk.sm, w.t1, "C1"), _class_id(bulk.sm, w.t1, "C4")
    c2 = _class_id(bulk.sm, w.t2, "C2")  # a colleague's class: never an entry for T1
    with bulk.sm.begin() as session:
        session.add_all(
            [
                ClassEnrollment(class_id=c4, student_id=w.amira),
                ClassEnrollment(class_id=c2, student_id=w.amira),
            ]
        )
    batch = seed_batch(bulk.sm, w.t1)
    _paper(bulk, batch, w.amira)
    _release(bulk, batch)
    assert [(r["classId"], r["papers"]) for r in _results(bulk, batch, w.t1)] == [
        (str(c1), 1),
        (str(c4), 1),
    ]


def test_a_paper_without_a_live_attempt_is_not_counted(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    shown = _paper(bulk, batch, w.amira)
    unfinished = _paper(
        bulk, batch, w.omar, status=UploadStatus.processing, report_json=None
    )  # linked, but not marked yet: the student has no copy
    declined = _paper(bulk, batch, bulk.ahmed)
    with bulk.sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == declined)
            .values(link_state="declined", student_id=None)
        )
    _release(bulk, batch)
    (entry,) = _results(bulk, batch, w.t1)
    assert entry["papers"] == 1
    with bulk.sm() as session:
        assert session.get(TeacherPaper, shown).result_attempt_id is not None  # type: ignore[union-attr]
        assert session.get(TeacherPaper, unfinished).result_attempt_id is None  # type: ignore[union-attr]


def test_the_grouping_alone_counts_only_papers_with_a_student_copy(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    c1 = _class_id(bulk.sm, w.t1, "C1")
    batch = seed_batch(bulk.sm, w.t1)
    _paper(bulk, batch, w.amira)
    _paper(bulk, batch, w.omar, status=UploadStatus.processing, report_json=None)
    _release(bulk, batch)
    everyone = {w.amira: [(c1, "C1")], w.omar: [(c1, "C1")]}
    found = class_results_of(repo_for(bulk.sm).list_batch(batch), everyone)
    assert [(r.className, r.papers) for r in found] == [("C1", 1)]


# -- 3, 4: who sees them --------------------------------------------------------------------


def test_an_unreleased_batch_gives_no_entries(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    _paper(bulk, batch, w.amira)
    assert _results(bulk, batch, w.t1) == []
    body = bulk.client(w.t1).get(f"/api/papers/batches/{batch}").json()
    assert body["classResults"] == []


def test_the_released_check_stands_on_its_own(bulk: Bulk) -> None:  # noqa: F811
    # Papers that hold a student copy, read as part of a batch that is not released.
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    _paper(bulk, batch, w.amira)
    _release(bulk, batch)
    repo = repo_for(bulk.sm)
    row = UploadBatchRepository(bulk.sm).get_visible(batch, w.t1, Role.teacher)
    assert row is not None
    assert batch_class_results(row, repo.list_batch(batch), w.t1, repo=repo) != []
    open_row = replace(row, released_at=None)
    assert batch_class_results(open_row, repo.list_batch(batch), w.t1, repo=repo) == []


def test_a_school_admin_gets_no_entries(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    with bulk.sm.begin() as session:  # T2 teaches Amira too, yet T1's batch is not T2's
        session.add(ClassEnrollment(class_id=_class_id(bulk.sm, w.t2, "C2"), student_id=w.amira))
    batch = seed_batch(bulk.sm, w.t1)
    _paper(bulk, batch, w.amira)
    _release(bulk, batch)
    assert _results(bulk, batch, w.t1) != []  # the uploader has them
    assert _results(bulk, batch, w.a1) == []
    assert _results(bulk, batch, w.t2) == []
    admin = bulk.client(w.a1, Role.school_admin)
    assert admin.get(f"/api/papers/batches/{batch}").json()["classResults"] == []
    (row,) = recent(admin, "?limit=50")
    assert row["classResults"] == []


# -- 5, 6: the entries land where L8 reads ----------------------------------------------------


def test_the_class_exam_page_lists_the_released_papers_and_not_the_unreleased(
    bulk: Bulk,  # noqa: F811
) -> None:
    w = bulk.w
    c1 = _class_id(bulk.sm, w.t1, "C1")
    released, open_batch = seed_batch(bulk.sm, w.t1), seed_batch(bulk.sm, w.t1)
    _paper(bulk, released, w.amira)
    _paper(bulk, released, w.omar)
    _paper(bulk, open_batch, bulk.ahmed)
    body = _release(bulk, released)
    (entry,) = body["classResults"]
    assert entry == {
        "classId": str(c1),
        "className": "C1",
        "examKey": IDENTITY.key,
        "papers": 2,
    }

    page = _with_real_history(bulk, w.t1).get(
        f"/api/classes/{entry['classId']}/analytics/exams/{entry['examKey']}"
    )

    assert page.status_code == 200, page.text
    assert {s["studentId"] for s in page.json()["students"]} == {str(w.amira), str(w.omar)}
    assert page.json()["paperCount"] == 2


def test_the_student_paper_page_opens_for_the_teacher_and_not_for_a_colleague(
    bulk: Bulk,  # noqa: F811
) -> None:
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    paper = _paper(bulk, batch, w.amira)
    _release(bulk, batch)
    with bulk.sm() as session:
        attempt = session.get(TeacherPaper, paper).result_attempt_id  # type: ignore[union-attr]
    assert attempt is not None
    url = f"/api/teacher/students/{w.amira}/papers/{attempt}"

    mine = _with_real_history(bulk, w.t1).get(url)
    colleague = _with_real_history(bulk, w.t2).get(url)

    assert mine.status_code == 200, mine.text
    assert mine.json()["attemptId"] == str(attempt)
    assert colleague.status_code == 403, colleague.text


# -- the wiring ----------------------------------------------------------------------------------


def test_the_batch_and_the_release_answer_carry_the_entries(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    c1 = _class_id(bulk.sm, w.t1, "C1")
    batch = seed_batch(bulk.sm, w.t1)
    _paper(bulk, batch, w.amira)
    _paper(bulk, batch, w.omar)
    released = _release(bulk, batch)
    read = bulk.client(w.t1).get(f"/api/papers/batches/{batch}").json()
    expected = [{"classId": str(c1), "className": "C1", "examKey": IDENTITY.key, "papers": 2}]
    assert released["classResults"] == expected
    assert read["classResults"] == expected


def test_the_recent_row_of_a_released_batch_carries_the_entries(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    c1, c4 = _class_id(bulk.sm, w.t1, "C1"), _class_id(bulk.sm, w.t1, "C4")
    batch = seed_batch(bulk.sm, w.t1)
    for student in (w.amira, w.omar, w.yusuf):
        _paper(bulk, batch, student)
    waiting = seed_batch(bulk.sm, w.t1)
    _paper(bulk, waiting, bulk.ahmed)
    _release(bulk, batch)

    rows = {r["batchId"]: r for r in recent(bulk.client(w.t1), "?limit=50")}

    assert [(e["classId"], e["papers"]) for e in rows[str(batch)]["classResults"]] == [
        (str(c1), 2),
        (str(c4), 1),
    ]
    assert rows[str(waiting)]["classResults"] == []
