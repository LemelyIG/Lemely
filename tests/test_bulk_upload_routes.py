"""Bulk upload routes: batches, the student picker, release and the recent rows (Task 7).

Real Postgres (throwaway database), the real routes and repositories. Fake: storage, the marking
run an upload starts, the cover reader. Every test names a case of the plan's Task 7 list.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from structlog.testing import capture_logs

from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.orgs import ClassEnrollment
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.released_attempt import SYNC_FAILED
from lemely.db.teacher_paper_repo import TeacherPaperDeletedError, TeacherPaperRepository
from lemely.db.upload_batch_repo import UploadBatchRepository
from tests.bulk_upload_fixtures import (
    PDF,
    Bulk,
    FakeExtractor,
    bulk,  # noqa: F401
    fail_student_copies,
    make_batch,
    pg_sessionmaker,  # noqa: F401
    read_covers_with,
    recent,
    seed_batch,
    seed_marked,
    seed_weak,
    set_link_state,
    upload,
)
from tests.test_released_attempt import _attempts_of, _history_len

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def _paper_ids(sm: sessionmaker[Session], batch: str) -> list[str]:
    with sm() as session:
        rows = session.scalars(
            sa.select(TeacherPaper.id)
            .where(TeacherPaper.batch_id == uuid.UUID(batch))
            .order_by(TeacherPaper.created_at, TeacherPaper.id)
        )
        return [str(r) for r in rows]


# -- 3, 4: one batch, one recent row -----------------------------------------------------


def test_three_uploads_with_one_batch_id_make_one_batch_and_one_recent_row(bulk: Bulk) -> None:  # noqa: F811
    t1 = bulk.client(bulk.w.t1)
    batch = make_batch(t1)
    sent = [upload(t1, batch, name=f"s{i}.pdf") for i in range(3)]
    assert [r.status_code for r in sent] == [200, 200, 200]
    assert sorted(_paper_ids(bulk.sm, batch)) == sorted(r.json()["paperId"] for r in sent)
    (row,) = recent(t1)
    assert row["batchId"] == batch
    assert row["papers"] == 3


def test_an_upload_with_no_batch_id_makes_a_batch_of_one(bulk: Bulk) -> None:  # noqa: F811
    t1 = bulk.client(bulk.w.t1)
    paper = upload(t1).json()["paperId"]
    batch = bulk.row(uuid.UUID(paper)).batch_id
    assert batch is not None
    with bulk.sm() as session:
        owner = session.get(TeacherUploadBatch, batch)
        assert owner is not None
        assert (owner.uploaded_by, owner.released_at) == (bulk.w.t1, None)
    assert _paper_ids(bulk.sm, str(batch)) == [paper]
    (row,) = recent(t1)
    assert (row["batchId"], row["papers"], row["paperId"]) == (str(batch), 1, paper)


# -- 5: whose batch, and whether it is still open ------------------------------------------


def test_uploading_into_anothers_batch_is_404_and_into_a_released_one_is_409(bulk: Bulk) -> None:  # noqa: F811
    theirs = make_batch(bulk.client(bulk.w.t2))
    mine = str(seed_batch(bulk.sm, bulk.w.t1, released=True))
    t1 = bulk.client(bulk.w.t1)
    assert upload(t1, theirs).status_code == 404
    assert upload(t1, mine).status_code == 409
    assert upload(t1, "not-a-uuid").status_code == 422
    assert upload(t1, str(uuid.uuid4())).status_code == 404
    # Refused before anything was stored or inserted.
    assert bulk.storage._objects == {}
    with bulk.sm() as session:
        assert session.scalar(sa.select(sa.func.count(TeacherPaper.id))) == 0


@pytest.mark.parametrize(
    ("meanwhile", "status", "own_scheme"),
    [("released", 409, True), ("released", 409, False), ("removed", 404, True)],
)
def test_an_upload_refused_at_the_insert_discards_what_it_stored_but_not_the_batch_scheme(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: str,
    status: int,
    own_scheme: bool,
) -> None:
    """The batch changes after the route's check and before the insert: only this request's
    scan and own scheme go; the batch's shared scheme is not this request's to delete."""
    w = bulk.w
    t1 = bulk.client(w.t1)
    batch = make_batch(t1, scheme=True)
    batch_id = uuid.UUID(batch)
    batch_key = f"teacher/{w.t1}/batches/{batch_id.hex}/mark_scheme.pdf"
    bucket = bulk.settings.storage.bucket
    batches = UploadBatchRepository(bulk.sm)
    open_view = batches.get_for_upload(batch_id, actor_id=w.t1)  # what the route's check saw
    if meanwhile == "released":
        batches.release(batch_id, actor_id=w.t1)
    else:
        with bulk.sm.begin() as session:
            session.execute(sa.delete(TeacherUploadBatch).where(TeacherUploadBatch.id == batch_id))
    monkeypatch.setattr(UploadBatchRepository, "get_for_upload", lambda *_a, **_k: open_view)

    resp = upload(t1, batch, scheme=own_scheme)

    assert resp.status_code == status, resp.text
    assert set(bulk.storage._objects) == {(bucket, batch_key)}  # the scan and own scheme are gone
    with bulk.sm() as session:
        assert session.scalar(sa.select(sa.func.count(TeacherPaper.id))) == 0
    assert bulk.started == []


# -- 6: the batch's mark scheme -------------------------------------------------------------


def test_papers_in_a_batch_with_a_mark_scheme_share_its_scheme(bulk: Bulk) -> None:  # noqa: F811
    t1 = bulk.client(bulk.w.t1)
    batch = make_batch(t1, scheme=True)
    key = f"teacher/{bulk.w.t1}/batches/{uuid.UUID(batch).hex}/mark_scheme.pdf"
    assert bulk.storage.download(bulk.settings.storage.bucket, key) == PDF
    papers = [upload(t1, batch).json()["paperId"] for _ in range(2)]
    assert [bulk.row(uuid.UUID(p)).scheme_storage_path for p in papers] == [key, key]
    with bulk.sm() as session:
        stored = session.get(TeacherUploadBatch, uuid.UUID(batch))
        assert stored is not None
        assert stored.scheme_storage_path == key


def test_a_papers_own_scheme_wins_over_the_batchs(bulk: Bulk) -> None:  # noqa: F811
    t1 = bulk.client(bulk.w.t1)
    batch = make_batch(t1, scheme=True)
    paper = uuid.UUID(upload(t1, batch, scheme=True).json()["paperId"])
    own = bulk.row(paper).scheme_storage_path
    assert own == f"teacher/{bulk.w.t1}/{paper.hex}/mark_scheme.pdf"


def test_a_batch_without_a_scheme_gives_its_papers_none(bulk: Bulk) -> None:  # noqa: F811
    t1 = bulk.client(bulk.w.t1)
    paper = upload(t1, make_batch(t1)).json()["paperId"]
    assert bulk.row(uuid.UUID(paper)).scheme_storage_path is None


# -- 7, 8: the student picker ----------------------------------------------------------------


def test_the_picker_lists_suggestions_first_then_the_roster_and_no_one_elses(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    paper = seed_weak(bulk, w.t1, seed_batch(bulk.sm, w.t1), [bulk.ahmed, w.amira])
    resp = bulk.client(w.t1).get(f"/api/papers/{paper}/student-options")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["link"] == {"state": "weak", "student": None}
    assert [(o["displayName"], o["className"], o["suggested"]) for o in body["options"]] == [
        ("Ahmed Said", "C1", True),
        ("Amira Hassan", "C1", True),
        ("Omar Khaled", "C1", False),
        ("Yusuf Ali", "C4", False),
    ]
    ids = {o["studentId"] for o in body["options"]}
    assert str(w.zainab) not in ids
    assert str(w.layla) not in ids


def test_a_student_outside_the_uploaders_classes_is_403_whether_or_not_they_exist(
    bulk: Bulk,  # noqa: F811
) -> None:
    w = bulk.w
    paper = seed_weak(bulk, w.t1, seed_batch(bulk.sm, w.t1))
    t1 = bulk.client(w.t1)
    taught_elsewhere = t1.put(f"/api/papers/{paper}/student", json={"studentId": str(w.zainab)})
    nobody = t1.put(f"/api/papers/{paper}/student", json={"studentId": str(uuid.uuid4())})
    assert taught_elsewhere.status_code == nobody.status_code == 403
    assert taught_elsewhere.json() == nobody.json()
    assert bulk.row(paper).link_state == "weak"


def test_a_malformed_student_id_is_422(bulk: Bulk) -> None:  # noqa: F811
    paper = seed_weak(bulk, bulk.w.t1, seed_batch(bulk.sm, bulk.w.t1))
    resp = bulk.client(bulk.w.t1).put(
        f"/api/papers/{paper}/student", json={"studentId": "not-a-uuid"}
    )
    assert resp.status_code == 422


def test_a_student_another_paper_already_holds_is_409(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    seed_marked(bulk.sm, w.t1, batch, link_state="confirmed", student=w.amira)
    second = seed_weak(bulk, w.t1, batch)
    resp = bulk.client(w.t1).put(f"/api/papers/{second}/student", json={"studentId": str(w.amira)})
    assert resp.status_code == 409


def test_a_deleted_paper_is_hidden_from_the_picker_and_a_delete_mid_write_is_409(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = bulk.w
    paper = seed_weak(bulk, w.t1, seed_batch(bulk.sm, w.t1))
    t1 = bulk.client(w.t1)
    body = {"studentId": str(w.amira)}

    def deleted_meanwhile(*_args: object, **_kwargs: object) -> None:
        raise TeacherPaperDeletedError(str(paper))

    with monkeypatch.context() as scoped:
        scoped.setattr(TeacherPaperRepository, "set_student", deleted_meanwhile)
        assert t1.put(f"/api/papers/{paper}/student", json=body).status_code == 409

    with bulk.sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper).where(TeacherPaper.id == paper).values(deleted_at=sa.func.now())
        )
    assert t1.put(f"/api/papers/{paper}/student", json=body).status_code == 404
    assert t1.get(f"/api/papers/{paper}/student-options").status_code == 404


# -- 9, 10, 11: confirm, release, decline ------------------------------------------------------


def _confirmed_in_open_batch(bulk: Bulk) -> tuple[str, uuid.UUID]:  # noqa: F811
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    paper = seed_weak(bulk, w.t1, batch, [w.amira])
    resp = bulk.client(w.t1).put(f"/api/papers/{paper}/student", json={"studentId": str(w.amira)})
    assert resp.status_code == 200, resp.text
    assert resp.json()["link"] == {
        "state": "confirmed",
        "student": {"studentId": str(w.amira), "displayName": "Amira Hassan"},
    }
    return str(batch), paper


def test_confirming_before_release_shows_the_student_nothing(bulk: Bulk) -> None:  # noqa: F811
    _confirmed_in_open_batch(bulk)
    (row,) = recent(bulk.client(bulk.w.t1))
    assert row["results"] is None
    assert row["released"] is False
    assert row["link"]["state"] == "confirmed"
    assert _history_len(bulk.sm, bulk.w.amira) == 0


def test_release_shows_the_marking_once_and_a_second_release_changes_nothing(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    batch, paper = _confirmed_in_open_batch(bulk)
    t1 = bulk.client(w.t1)

    first = t1.post(f"/api/papers/batches/{batch}/release")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["released"] is True
    assert body["releasedAt"] is not None
    assert [(p["paperId"], p["released"], p["notShown"]) for p in body["papers"]] == [
        (str(paper), True, False)
    ]
    assert _history_len(bulk.sm, w.amira) == 1
    (row,) = recent(t1)
    assert row["released"] is True
    assert row["results"]["kind"] == "student_paper"
    assert row["results"]["studentId"] == str(w.amira)
    attempts = [a.id for a in _attempts_of(bulk.sm, w.amira, deleted=False)]

    second = t1.post(f"/api/papers/batches/{batch}/release")
    assert second.status_code == 200
    assert second.json()["releasedAt"] == body["releasedAt"]
    assert [a.id for a in _attempts_of(bulk.sm, w.amira, deleted=False)] == attempts
    assert _history_len(bulk.sm, w.amira) == 1


@pytest.mark.parametrize("kind", ["empty", "needs_a_name", "declined", "still_marking"])
def test_the_first_release_of_a_batch_with_nothing_ready_is_a_409_and_changes_nothing(
    bulk: Bulk,  # noqa: F811
    kind: str,
) -> None:
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    if kind == "needs_a_name":
        seed_weak(bulk, w.t1, batch, [w.amira])
    elif kind == "declined":
        seed_marked(bulk.sm, w.t1, batch, link_state="declined")
    elif kind == "still_marking":
        seed_marked(
            bulk.sm,
            w.t1,
            batch,
            link_state="confirmed",
            student=w.amira,
            status=UploadStatus.processing,
        )

    resp = bulk.client(w.t1).post(f"/api/papers/batches/{batch}/release")

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["code"] == "nothing_to_release"
    assert resp.json()["detail"]["message"]
    with bulk.sm() as session:
        released_at = session.scalar(
            sa.select(TeacherUploadBatch.released_at).where(TeacherUploadBatch.id == batch)
        )
    assert released_at is None
    assert _history_len(bulk.sm, w.amira) == 0


def test_a_repeat_release_stays_200_even_when_nothing_is_ready_any_more(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    batch, paper = _confirmed_in_open_batch(bulk)
    t1 = bulk.client(w.t1)
    first = t1.post(f"/api/papers/batches/{batch}/release")
    assert first.status_code == 200, first.text
    # The only ready paper is declined, so the batch has nothing ready; it is released already.
    assert t1.put(f"/api/papers/{paper}/student", json={"studentId": None}).status_code == 200

    again = t1.post(f"/api/papers/batches/{batch}/release")

    assert again.status_code == 200, again.text
    assert again.json()["releasedAt"] == first.json()["releasedAt"]
    assert again.json()["readyToRelease"] == 0


def test_declining_after_release_takes_the_marking_back(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    batch, paper = _confirmed_in_open_batch(bulk)
    t1 = bulk.client(w.t1)
    assert t1.post(f"/api/papers/batches/{batch}/release").status_code == 200
    assert _history_len(bulk.sm, w.amira) == 1

    resp = t1.put(f"/api/papers/{paper}/student", json={"studentId": None})

    assert resp.status_code == 200, resp.text
    assert resp.json()["link"] == {"state": "declined", "student": None}
    assert _history_len(bulk.sm, w.amira) == 0
    assert _attempts_of(bulk.sm, w.amira, deleted=False) == []
    (row,) = recent(t1)
    assert row["results"] is None


def test_the_batch_counts_say_what_needs_the_teacher(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    seed_marked(bulk.sm, w.t1, batch, link_state="confirmed", student=w.amira)
    seed_marked(bulk.sm, w.t1, batch, link_state="auto", student=w.omar)
    seed_weak(bulk, w.t1, batch)
    seed_marked(bulk.sm, w.t1, batch, link_state="no_name")
    seed_marked(bulk.sm, w.t1, batch, link_state="read_failed")
    seed_marked(bulk.sm, w.t1, batch, link_state="declined")
    body = bulk.client(w.t1).get(f"/api/papers/batches/{batch}").json()
    assert body["released"] is False
    assert body["namesNeedYou"] == 3  # weak, no_name, read_failed; declined is the teacher's call
    assert body["readyToRelease"] == 2
    assert body["classResults"] == []
    assert len(body["papers"]) == 6


def test_the_recent_row_carries_the_same_ready_count_as_the_batch(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    t1 = bulk.client(w.t1)
    mixed = seed_batch(bulk.sm, w.t1)
    seed_marked(bulk.sm, w.t1, mixed, link_state="confirmed", student=w.amira)
    seed_marked(bulk.sm, w.t1, mixed, link_state="auto", student=w.omar)
    seed_marked(bulk.sm, w.t1, mixed, link_state="declined")
    seed_marked(bulk.sm, w.t1, mixed, link_state="no_roster")
    # Nobody to name: declined and no_roster papers are not ready, so the row counts none.
    nobody = seed_batch(bulk.sm, w.t1)
    seed_marked(bulk.sm, w.t1, nobody, link_state="no_roster")
    seed_marked(bulk.sm, w.t1, nobody, link_state="declined")
    rows = {r["batchId"]: r for r in recent(t1, "?limit=50")}
    assert rows[str(mixed)]["readyToRelease"] == 2
    assert rows[str(nobody)]["readyToRelease"] == 0
    for batch, row in rows.items():
        assert (
            row["readyToRelease"] == t1.get(f"/api/papers/batches/{batch}").json()["readyToRelease"]
        )


def test_a_paper_still_being_read_is_reading_not_needing_the_teacher(bulk: Bulk) -> None:  # noqa: F811
    t1 = bulk.client(bulk.w.t1)
    batch = make_batch(t1)
    upload(t1, batch)
    body = t1.get(f"/api/papers/batches/{batch}").json()
    assert [p["link"]["state"] for p in body["papers"]] == ["reading"]
    assert (body["namesNeedYou"], body["readyToRelease"]) == (0, 0)


def test_a_deleted_paper_is_not_in_the_batch(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    keep = seed_marked(bulk.sm, w.t1, batch, link_state="confirmed", student=w.amira)
    gone = seed_marked(bulk.sm, w.t1, batch, link_state="confirmed", student=w.omar)
    with bulk.sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper).where(TeacherPaper.id == gone).values(deleted_at=sa.func.now())
        )
    body = bulk.client(w.t1).get(f"/api/papers/batches/{batch}").json()
    assert [p["paperId"] for p in body["papers"]] == [str(keep)]
    (row,) = recent(bulk.client(w.t1))
    assert row["papers"] == 1


# -- 12: the school admin ----------------------------------------------------------------------


def test_a_school_admin_reads_a_batch_but_cannot_release_it_and_sees_no_links(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    batch, _paper = _confirmed_in_open_batch(bulk)
    admin = bulk.client(w.a1, Role.school_admin)

    read = admin.get(f"/api/papers/batches/{batch}")
    assert read.status_code == 200
    seen = read.json()
    assert seen["batchId"] == batch
    assert len(seen["papers"]) == 1
    assert [p["link"] for p in seen["papers"]] == [None]  # the uploader's link is not shown
    assert [(p["released"], p["notShown"]) for p in seen["papers"]] == [(False, False)]
    assert (seen["namesNeedYou"], seen["readyToRelease"]) == (0, 0)
    mine = bulk.client(w.t1).get(f"/api/papers/batches/{batch}").json()
    assert mine["papers"][0]["link"]["state"] == "confirmed"  # the same batch, read by its owner
    assert mine["readyToRelease"] == 1
    assert admin.post(f"/api/papers/batches/{batch}/release").status_code == 403
    (row,) = recent(admin, "?limit=50")
    assert row["batchId"] == batch
    assert row.get("link") is None
    assert row.get("released") is None
    assert row.get("results") is None
    assert row.get("namesNeedYou") is None
    assert row.get("readyToRelease") is None
    assert row["uploaderName"] is not None
    with bulk.sm() as session:
        released_at = session.scalar(
            sa.select(TeacherUploadBatch.released_at).where(
                TeacherUploadBatch.id == uuid.UUID(batch)
            )
        )
    assert released_at is None


# -- 13: the student leaves the class ---------------------------------------------------------


def test_a_student_who_left_the_class_loses_the_link_and_the_results_target(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    batch, _paper = _confirmed_in_open_batch(bulk)
    t1 = bulk.client(w.t1)
    assert t1.post(f"/api/papers/batches/{batch}/release").status_code == 200
    (before,) = recent(t1)
    assert before["results"] is not None

    with bulk.sm.begin() as session:
        session.execute(sa.delete(ClassEnrollment).where(ClassEnrollment.student_id == w.amira))

    (row,) = recent(t1)
    assert row["results"] is None
    assert row["link"]["student"] is None


# -- 14: retrying a cover that could not be read ------------------------------------------------


def test_a_second_cover_retry_is_409_and_reads_the_cover_once(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = FakeExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    t1 = bulk.client(bulk.w.t1)
    paper = upload(t1).json()["paperId"]
    set_link_state(bulk.sm, uuid.UUID(paper), "read_failed")

    first = t1.post(f"/api/papers/{paper}/cover/retry")
    second = t1.post(f"/api/papers/{paper}/cover/retry")

    assert first.status_code == 202, first.text
    assert first.json()["state"] == "reading"
    assert second.status_code == 409
    assert extractor.reads == 1
    assert bulk.row(uuid.UUID(paper)).link_state == "no_name"


def test_a_cover_retry_on_a_paper_that_was_read_is_409_and_costs_nothing(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = FakeExtractor()
    read_covers_with(monkeypatch, extractor)
    paper = seed_weak(bulk, bulk.w.t1, seed_batch(bulk.sm, bulk.w.t1))
    resp = bulk.client(bulk.w.t1).post(f"/api/papers/{paper}/cover/retry")
    assert resp.status_code == 409
    assert extractor.reads == 0
    assert bulk.row(paper).link_state == "weak"


# -- the failed student copy: "Show and retry" ---------------------------------------------------


def _released_unshown(bulk: Bulk) -> uuid.UUID:  # noqa: F811
    """A finished, linked paper in a released batch whose student copy was never written."""
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1, released=True)
    return seed_marked(bulk.sm, w.t1, batch, link_state="confirmed", student=w.amira)


def test_a_paper_with_no_student_copy_is_flagged_and_show_clears_it(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    paper = _released_unshown(bulk)
    t1 = bulk.client(w.t1)
    batch = str(bulk.row(paper).batch_id)

    flagged = t1.get(f"/api/papers/batches/{batch}").json()["papers"]
    assert [(p["paperId"], p["notShown"], p["released"]) for p in flagged] == [
        (str(paper), True, False)
    ]
    assert recent(t1)[0]["notShown"] is True
    assert _history_len(bulk.sm, w.amira) == 0

    shown = t1.post(f"/api/papers/{paper}/show")

    assert shown.status_code == 200, shown.text
    assert shown.json()["notShown"] is False
    assert shown.json()["released"] is True
    assert _history_len(bulk.sm, w.amira) == 1
    assert recent(t1)[0]["notShown"] is False
    again = t1.post(f"/api/papers/{paper}/show")  # idempotent
    assert again.status_code == 200
    assert _history_len(bulk.sm, w.amira) == 1


def test_a_second_failure_keeps_the_marking_and_the_flag(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = bulk.w
    paper = _released_unshown(bulk)
    fail_student_copies(monkeypatch)

    resp = bulk.client(w.t1).post(f"/api/papers/{paper}/show")

    assert resp.status_code == 503
    assert resp.json()["detail"] == SYNC_FAILED
    row = bulk.row(paper)
    assert row.status.value == "complete"
    assert row.report_json is not None
    assert row.result_attempt_id is None
    assert _history_len(bulk.sm, w.amira) == 0
    assert recent(bulk.client(w.t1))[0]["notShown"] is True


def test_a_failed_copy_on_confirm_is_a_defined_503_and_the_link_is_unchanged(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1, released=True)
    paper = seed_marked(bulk.sm, w.t1, batch, link_state="no_match")
    fail_student_copies(monkeypatch)

    resp = bulk.client(w.t1).put(f"/api/papers/{paper}/student", json={"studentId": str(w.amira)})

    assert resp.status_code == 503
    assert resp.json()["detail"] == SYNC_FAILED
    row = bulk.row(paper)
    assert (row.link_state, row.student_id) == ("no_match", None)


def test_one_failed_copy_does_not_stop_the_release_of_the_rest(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w = bulk.w
    batch = seed_batch(bulk.sm, w.t1)
    first = seed_marked(bulk.sm, w.t1, batch, link_state="confirmed", student=w.amira)
    second = seed_marked(bulk.sm, w.t1, batch, link_state="confirmed", student=w.omar)
    calls = fail_student_copies(monkeypatch, times=1)

    with capture_logs() as logs:
        resp = bulk.client(w.t1).post(f"/api/papers/batches/{batch}/release")

    assert resp.status_code == 200, resp.text
    assert len(calls) == 2
    shown = {p["paperId"]: p["notShown"] for p in resp.json()["papers"]}
    assert sorted(shown.values()) == [False, True]
    assert _history_len(bulk.sm, w.amira) + _history_len(bulk.sm, w.omar) == 1
    failures = [e for e in logs if e["event"] == "release_student_copy_failed"]
    assert len(failures) == 1
    assert failures[0]["paper_id"] in {str(first), str(second)}
    assert failures[0]["error_type"] == "ReleasedAttemptSyncError"
    assert set(failures[0]) <= {"event", "log_level", "paper_id", "error_type"}
