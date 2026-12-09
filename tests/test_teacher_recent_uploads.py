"""GET /api/teacher/uploads/recent (redesign L6)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import sqlalchemy as sa
from fastapi.testclient import TestClient

from lemely.db.catalogue_repo import PRACTICAL_PAPER_MESSAGE
from lemely.db.models.enums import ReviewReason, ReviewStatus, Role, UploadStatus
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.web import create_app
from lemely.web.deps import AuthContext, get_auth_context, get_teacher_paper_repo
from lemely.web.routers.teacher import NO_SCHEME_MESSAGE
from tests.marking_fixtures import pg_sessionmaker, seed_teacher_paper, seed_user  # noqa: F401
from tests.test_teacher_paper_repo import _report, _school_with

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def _client(sm: sessionmaker[Session], user: uuid.UUID, role: Role) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(user), role=role.value
    )
    app.dependency_overrides[get_teacher_paper_repo] = lambda: TeacherPaperRepository(
        sm, stale_after=timedelta(minutes=15)
    )
    return TestClient(app)


def _uploads(sm: sessionmaker[Session], user: uuid.UUID, role: Role, query: str = "") -> list[dict]:
    return _client(sm, user, role).get(f"/api/teacher/uploads/recent{query}").json()["uploads"]


def test_rows_map_each_state(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    now = datetime.now(UTC)
    seed_teacher_paper(sm, t, original_filename="a.pdf", status=UploadStatus.pending)
    seed_teacher_paper(
        sm,
        t,
        original_filename="b.pdf",
        status=UploadStatus.processing,
        stage="queued",
        run_started_at=now,
    )
    seed_teacher_paper(
        sm,
        t,
        original_filename="c.pdf",
        status=UploadStatus.processing,
        stage="mark",
        progress_index=8,
        progress_total=14,
        run_started_at=now,
    )
    seed_teacher_paper(
        sm, t, original_filename="d.pdf", status=UploadStatus.failed, error="Grading failed: boom"
    )
    seed_teacher_paper(
        sm, t, original_filename="e.pdf", status=UploadStatus.failed, error=NO_SCHEME_MESSAGE
    )
    seed_teacher_paper(
        sm, t, original_filename="f.pdf", status=UploadStatus.failed, error=PRACTICAL_PAPER_MESSAGE
    )
    rows = {
        r["title"]: r
        for r in _client(sm, t, Role.teacher).get("/api/teacher/uploads/recent").json()["uploads"]
    }
    assert rows["a.pdf"]["kind"] == "queued"
    assert rows["b.pdf"]["kind"] == "queued"
    assert (rows["c.pdf"]["kind"], rows["c.pdf"]["done"], rows["c.pdf"]["total"]) == (
        "marking",
        8,
        14,
    )
    assert rows["d.pdf"]["kind"] == "stopped"
    assert rows["e.pdf"]["kind"] == "no_scheme"
    assert rows["f.pdf"]["kind"] == "refused"
    assert all(r["papers"] == 1 and r["namesNeedYou"] is None for r in rows.values())


def test_lists_only_the_callers_own_papers(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t, other = seed_user(sm, Role.teacher), seed_user(sm, Role.teacher)
    own = {seed_teacher_paper(sm, t) for _ in range(3)}
    foreign = seed_teacher_paper(sm, other)
    ids = {u["paperId"] for u in _uploads(sm, t, Role.teacher, "?limit=50")}
    assert ids == {str(i) for i in own}
    assert str(foreign) not in ids


def test_newest_first_and_limit_keeps_the_newest(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    base = datetime(2026, 1, 1, tzinfo=UTC)
    # Seeded out of order, so neither insertion order nor id order can pass for newest-first.
    middle = seed_teacher_paper(sm, t, created_at=base + timedelta(hours=1))
    oldest = seed_teacher_paper(sm, t, created_at=base)
    newest = seed_teacher_paper(sm, t, created_at=base + timedelta(hours=2))
    everything = [u["paperId"] for u in _uploads(sm, t, Role.teacher, "?limit=50")]
    assert everything == [str(newest), str(middle), str(oldest)]
    two = [u["paperId"] for u in _uploads(sm, t, Role.teacher, "?limit=2")]
    assert two == [str(newest), str(middle)]


def test_equal_created_at_orders_by_id_descending(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    ids = [seed_teacher_paper(sm, t, created_at=stamp) for _ in range(6)]
    got = [u["paperId"] for u in _uploads(sm, t, Role.teacher, "?limit=50")]
    assert got == [str(i) for i in sorted(ids, reverse=True)]
    assert [u["paperId"] for u in _uploads(sm, t, Role.teacher, "?limit=3")] == got[:3]


def test_limit_outside_one_to_fifty_is_rejected(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    client = _client(sm, t, Role.teacher)
    assert client.get("/api/teacher/uploads/recent?limit=0").status_code == 422
    assert client.get("/api/teacher/uploads/recent?limit=51").status_code == 422
    assert client.get("/api/teacher/uploads/recent?limit=1").status_code == 200
    assert client.get("/api/teacher/uploads/recent?limit=50").status_code == 200


def test_students_are_refused(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    s = seed_user(sm, Role.student)
    assert _client(sm, s, Role.student).get("/api/teacher/uploads/recent").status_code == 403


def _set_item_status(
    sm: sessionmaker[Session], paper_id: uuid.UUID, question_id: str, status: ReviewStatus
) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(ReviewQueueItem)
            .where(
                ReviewQueueItem.teacher_paper_id == paper_id,
                ReviewQueueItem.question_id == question_id,
            )
            .values(status=status)
        )


def test_to_review_counts_open_review_items_only(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    repo = TeacherPaperRepository(sm, stale_after=timedelta(minutes=15))
    flagged = seed_teacher_paper(sm, t, status=UploadStatus.processing)
    repo.finish(flagged, _report(question_ids=("1", "2", "3")), run_token=repo.run_token(flagged))
    clean = seed_teacher_paper(sm, t, status=UploadStatus.processing)
    repo.finish(
        clean,
        _report(question_ids=("1",), needs_review=False, confidence_score=0.95),
        run_token=repo.run_token(clean),
    )
    running = seed_teacher_paper(sm, t, status=UploadStatus.processing, stage="mark")

    def rows() -> dict[str, dict]:
        return {u["paperId"]: u for u in _uploads(sm, t, Role.teacher, "?limit=50")}

    def to_review() -> tuple[int | None, int | None, int | None]:
        got = rows()
        return tuple(got[str(p)]["toReview"] for p in (flagged, clean, running))  # type: ignore[return-value]

    assert to_review() == (3, 0, None)
    assert rows()[str(flagged)]["kind"] == "marked"
    assert rows()[str(flagged)]["code"] == "0625/31"
    # A second reason on a flagged question is a second item in the queue, so it counts.
    with sm.begin() as session:
        session.add(
            ReviewQueueItem(teacher_paper_id=flagged, question_id="1", reason=ReviewReason.manual)
        )
    assert to_review() == (4, 0, None)
    # Working the queue drops items out of the count; the report still lists the flags.
    _set_item_status(sm, flagged, "1", ReviewStatus.resolved)
    assert to_review() == (2, 0, None)
    _set_item_status(sm, flagged, "2", ReviewStatus.dismissed)
    assert to_review() == (1, 0, None)
    _set_item_status(sm, flagged, "3", ReviewStatus.resolved)
    assert to_review() == (0, 0, None)


def test_platform_admin_sees_paper_without_actionable_review_count(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    school_admin = seed_user(sm, Role.school_admin)
    platform_admin = seed_user(sm, Role.platform_admin)
    _school_with(sm, admin=school_admin, teachers=[teacher])
    repo = TeacherPaperRepository(sm, stale_after=timedelta(minutes=15))
    paper = seed_teacher_paper(sm, teacher, status=UploadStatus.processing)
    repo.finish(paper, _report(question_ids=("1", "2")), run_token=repo.run_token(paper))
    assert repo.open_review_counts([paper]) == {paper: 2}

    for user, role, count in (
        (teacher, Role.teacher, 2),
        (school_admin, Role.school_admin, 2),
        (platform_admin, Role.platform_admin, 0),
    ):
        rows = _uploads(sm, user, role)
        assert [(row["paperId"], row["toReview"]) for row in rows] == [(str(paper), count)]


def test_platform_admin_skips_review_count_query(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    from unittest.mock import patch

    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    platform_admin = seed_user(sm, Role.platform_admin)
    paper = seed_teacher_paper(sm, teacher, status=UploadStatus.processing)
    TeacherPaperRepository(sm, stale_after=timedelta(minutes=15)).finish(
        paper,
        _report(),
        run_token=TeacherPaperRepository(sm, stale_after=timedelta(minutes=15)).run_token(paper),
    )
    with patch.object(TeacherPaperRepository, "open_review_counts") as count:
        rows = _uploads(sm, platform_admin, Role.platform_admin)
    assert [row["paperId"] for row in rows] == [str(paper)]
    count.assert_not_called()


def test_complete_row_without_a_report_is_marked(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    seed_teacher_paper(sm, t, status=UploadStatus.complete)
    (row,) = _uploads(sm, t, Role.teacher)
    assert (row["kind"], row["toReview"], row["code"]) == ("marked", 0, None)


# -- school-admin scope (user decision, redesign L6) ---------------------------------------------
# A school admin sees colleagues' uploads in the same school and may start them again; a teacher
# sees their own only; nobody crosses a school. Enforced in the query, never in the page.


def _name(sm: sessionmaker[Session], user: uuid.UUID, display_name: str) -> None:
    from lemely.db.models.users import User

    with sm.begin() as s:
        s.get(User, user).display_name = display_name  # type: ignore[union-attr]


def _restart_client(sm: sessionmaker[Session], user: uuid.UUID, role: Role) -> TestClient:
    from unittest.mock import MagicMock

    from lemely.web.deps import (
        get_gemini_client,
        get_history_store,
        get_scheme_corpus_repo,
        get_settings,
        get_storage_backend,
    )
    from lemely.web.usage import UsageMeter, get_usage_meter

    client = _client(sm, user, role)
    for dep in (
        get_settings,
        get_storage_backend,
        get_history_store,
        get_gemini_client,
        get_scheme_corpus_repo,
    ):
        client.app.dependency_overrides[dep] = lambda: MagicMock()  # type: ignore[attr-defined]
    # The mocked settings would read as "enforce usage"; this test is about who may restart a
    # paper, not about credits (regrade is metered), so the meter does not enforce.
    client.app.dependency_overrides[get_usage_meter] = lambda: UsageMeter(sm, enforce=False)  # type: ignore[attr-defined]
    return client


def test_admin_rows_name_the_uploader_and_own_rows_do_not(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    colleague = seed_user(sm, Role.teacher)
    admin = seed_user(sm, Role.school_admin)
    _school_with(sm, admin=admin, teachers=[colleague])
    _name(sm, colleague, "Ms Haddad")
    mine = seed_teacher_paper(sm, admin, original_filename="mine.pdf")
    theirs = seed_teacher_paper(sm, colleague, original_filename="theirs.pdf")

    rows = {r["paperId"]: r for r in _uploads(sm, admin, Role.school_admin)}
    assert set(rows) == {str(mine), str(theirs)}
    assert rows[str(theirs)]["uploaderName"] == "Ms Haddad"
    assert rows[str(mine)]["uploaderName"] is None
    # A teacher sees only their own, never a name attached.
    own = _uploads(sm, colleague, Role.teacher)
    assert [(r["paperId"], r["uploaderName"]) for r in own] == [(str(theirs), None)]


def test_uploader_without_a_display_name_falls_back_to_their_email(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    colleague = seed_user(sm, Role.teacher)
    admin = seed_user(sm, Role.school_admin)
    _school_with(sm, admin=admin, teachers=[colleague])
    seed_teacher_paper(sm, colleague)
    [row] = _uploads(sm, admin, Role.school_admin)
    assert row["uploaderName"] == f"{colleague}@example.com"


def test_scope_never_crosses_a_school_or_lets_a_peer_teacher_in(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    t1, t2, t3 = (seed_user(sm, Role.teacher) for _ in range(3))
    admin_a, admin_b = seed_user(sm, Role.school_admin), seed_user(sm, Role.school_admin)
    _school_with(sm, admin=admin_a, teachers=[t1, t2])
    _school_with(sm, admin=admin_b, teachers=[t3])
    p1 = seed_teacher_paper(sm, t1)
    p2 = seed_teacher_paper(sm, t2)
    p3 = seed_teacher_paper(sm, t3)

    assert {r["paperId"] for r in _uploads(sm, admin_a, Role.school_admin)} == {str(p1), str(p2)}
    assert {r["paperId"] for r in _uploads(sm, admin_b, Role.school_admin)} == {str(p3)}
    assert {r["paperId"] for r in _uploads(sm, t1, Role.teacher)} == {str(p1)}


def test_start_again_is_allowed_for_the_same_school_admin_only(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    from unittest.mock import patch

    sm = pg_sessionmaker
    t1, t2, t3 = (seed_user(sm, Role.teacher) for _ in range(3))
    admin_a, admin_b = seed_user(sm, Role.school_admin), seed_user(sm, Role.school_admin)
    _school_with(sm, admin=admin_a, teachers=[t1, t2])
    _school_with(sm, admin=admin_b, teachers=[t3])
    paper = seed_teacher_paper(sm, t1, status=UploadStatus.failed, error="boom")

    with patch("lemely.web.routers.teacher._start_run_if_claimed") as start:
        same_school = _restart_client(sm, admin_a, Role.school_admin)
        assert same_school.post(f"/api/papers/{paper}/regrade").status_code == 202
        owner = _restart_client(sm, t1, Role.teacher)
        assert owner.post(f"/api/papers/{paper}/regrade").status_code == 202
        assert start.call_count == 2
        start.reset_mock()
        # Another school's admin and a peer teacher get the same answer as for an unknown paper.
        other_school = _restart_client(sm, admin_b, Role.school_admin)
        assert other_school.post(f"/api/papers/{paper}/regrade").status_code == 404
        peer = _restart_client(sm, t2, Role.teacher)
        assert peer.post(f"/api/papers/{paper}/regrade").status_code == 404
        start.assert_not_called()


def _seed_class(sm: sessionmaker[Session], teacher: uuid.UUID) -> uuid.UUID:
    from lemely.db.models.orgs import SchoolClass

    class_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(SchoolClass(id=class_id, teacher_id=teacher, name="4A"))
    return class_id


def _marked(sm: sessionmaker[Session], owner: uuid.UUID, **fields: object) -> uuid.UUID:
    return seed_teacher_paper(sm, owner, status=UploadStatus.complete, **fields)


def test_no_link_until_results_exist(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    _marked(sm, t)
    (row,) = _uploads(sm, t, Role.teacher)
    assert row["results"] is None


def test_class_set_links_to_its_class_exam(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    class_id = _seed_class(sm, t)
    _marked(sm, t, result_class_id=class_id, result_exam_key="0580:2024:m")
    (row,) = _uploads(sm, t, Role.teacher)
    assert row["results"] == {
        "kind": "class_exam",
        "classId": str(class_id),
        "examKey": "0580:2024:m",
        "studentId": None,
        "attemptId": None,
    }


def test_single_student_links_to_their_paper(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    from lemely.db.models.attempts import Attempt
    from lemely.db.models.enums import AttemptOrigin

    sm = pg_sessionmaker
    t, student = seed_user(sm, Role.teacher), seed_user(sm, Role.student)
    attempt_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            Attempt(
                id=attempt_id,
                user_id=student,
                subject_code="0625",
                paper_number=4,
                paper_variant=2,
                awarded_marks=30,
                maximum_marks=40,
                percentage=75.0,
                grade="B",
                recorded_at=datetime.now(UTC),
                origin=AttemptOrigin.past_paper,
            )
        )
    _marked(sm, t, student_id=student, result_attempt_id=attempt_id)
    (row,) = _uploads(sm, t, Role.teacher)
    assert row["results"] == {
        "kind": "student_paper",
        "classId": None,
        "examKey": None,
        "studentId": str(student),
        "attemptId": str(attempt_id),
    }


def test_a_class_the_teacher_does_not_teach_gives_no_link(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    t, other = seed_user(sm, Role.teacher), seed_user(sm, Role.teacher)
    foreign_class = _seed_class(sm, other)
    _marked(sm, t, result_class_id=foreign_class, result_exam_key="0580:2024:m")
    (row,) = _uploads(sm, t, Role.teacher)
    assert row["results"] is None


def test_a_colleagues_upload_gives_an_admin_no_link(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher, admin = seed_user(sm, Role.teacher), seed_user(sm, Role.school_admin)
    _school_with(sm, admin=admin, teachers=[teacher])
    class_id = _seed_class(sm, teacher)
    _marked(sm, teacher, result_class_id=class_id, result_exam_key="0580:2024:m")
    rows = _uploads(sm, admin, Role.school_admin)
    assert len(rows) == 1
    assert rows[0]["results"] is None
