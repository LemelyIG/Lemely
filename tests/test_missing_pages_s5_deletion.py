"""Missing pages B8 slice S5: delete and restore of a record that holds a partial (v17 §5.2).

Three paths: the new upload-addressed delete of an upload with no live attempt, the existing
attempt-addressed delete (which must supersede a claimed run so it cannot resume after a restore),
and the teacher's paper delete and restore. Each rule has a test that goes red without it. Every
read-back goes through a fresh session, and every refusal also proves nothing was written.

The database is one throwaway per module. Restore re-exposes content only through the one
reinstatement gate, so most tests here are one predicate each: the control (all conditions hold)
reinstates, and breaking exactly one condition refuses reinstatement while the plain record
restore still works.
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa

from lemely.core.deletion import RETENTION_DAYS, restore_deadline
from lemely.db import deletion_repo
from lemely.db import missing_pages_repo as repo
from lemely.db.deletion_repo import (
    DeletedUpload,
    PaperDeletionError,
    PaperDeletionService,
    PaperNotDeletableError,
    PaperNotFoundError,
    PaperNotRestorableError,
    RestoredUpload,
    TeacherPaperDeletionService,
    UseAttemptDeleteError,
)
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import ReviewReason, ReviewStatus, Role, UploadStatus
from lemely.db.models.missing_pages import MarkingGeneration
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.upload_repo import StudentUploadRepository
from tests.marking_fixtures import (
    holding_upload_row,
    seed_teacher_paper,
    seed_user,
    wait_for_lock_waiters,
)
from tests.mp_s5_support import (
    MAIN,
    REVISION,
    PaperWorld,
    UploadWorld,
    gen_row,
    generation,
    now,
    paper_row,
    paper_world,
    progress,
    progress_row,
    pub_row,
    publication,
    seed_attempt,
    set_switches,
    throwaway_database,
    upload_row,
    upload_world,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture(scope="module")
def sm() -> Iterator[sessionmaker[Session]]:
    with throwaway_database() as maker:
        yield maker


@pytest.fixture(autouse=True)
def _switches_on(sm: sessionmaker[Session]) -> None:
    set_switches(sm)


def _svc(sm: sessionmaker[Session]) -> PaperDeletionService:
    return PaperDeletionService(sm)


def _delete(w: UploadWorld) -> DeletedUpload:
    return _svc(w.sm).delete_upload(str(w.owner), str(w.upload))


def _restore(w: UploadWorld, *, rev: str | None = REVISION) -> RestoredUpload:
    return _svc(w.sm).restore_upload(str(w.owner), str(w.upload), current_input_revision=rev)


def _sql(sm: sessionmaker[Session], statement: str, **params: Any) -> None:
    with sm.begin() as session:
        session.execute(sa.text(statement), params)


def _cleared(row: MarkingGeneration) -> bool:
    return (
        row.report is None
        and row.report_sha256 is None
        and row.resolved_inputs is None
        and row.scope_snapshot is None
        and row.progress is None
        and row.flagged_leaf_ids == []
        and row.review_row_ids == []
    )


# --- upload-addressed delete ------------------------------------------------------------------


def test_a_lock_that_stays_busy_ends_the_delete_as_a_retryable_conflict(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm)
    with holding_upload_row(sm, w.upload), pytest.raises(PaperDeletionError) as caught:
        _delete(w)
    assert type(caught.value) is PaperDeletionError  # the route's plain 409, not a 404 or a hold
    assert "busy" in str(caught.value)
    assert upload_row(sm, w.upload).deleted_at is None
    assert w.publication is not None
    assert pub_row(sm, w.publication).retired_at is None


def test_delete_stamps_the_upload_once_and_releases_the_key(sm: sessionmaker[Session]) -> None:
    w = upload_world(sm)
    out = _delete(w)
    row = upload_row(sm, w.upload)
    assert row.deleted_at == out.deleted_at
    assert row.idempotency_key is None
    assert out.restore_deadline == restore_deadline(out.deleted_at)
    assert out.upload_id == w.upload


def test_delete_refuses_a_live_attempt_and_changes_nothing(sm: sessionmaker[Session]) -> None:
    w = upload_world(sm)
    attempt = seed_attempt(sm, w.owner, w.upload)
    with pytest.raises(UseAttemptDeleteError) as caught:
        _delete(w)
    assert caught.value.code == "use_attempt_delete"
    assert caught.value.attempt_id == attempt
    assert isinstance(caught.value, PaperNotDeletableError)  # the route's 409 mapping applies
    assert upload_row(sm, w.upload).deleted_at is None
    assert upload_row(sm, w.upload).idempotency_key is not None
    prog = progress_row(sm, w.upload)
    assert prog is not None
    assert prog.attempt == 3
    assert gen_row(sm, w.generation).state == "current"
    assert w.publication is not None
    assert pub_row(sm, w.publication).retired_at is None


def test_delete_ignores_an_attempt_that_is_itself_deleted(sm: sessionmaker[Session]) -> None:
    """The control for the refusal above: only a *live* attempt sends the caller elsewhere."""
    w = upload_world(sm)
    seed_attempt(sm, w.owner, w.upload, deleted_at=now() - timedelta(days=1))
    _delete(w)
    assert upload_row(sm, w.upload).deleted_at is not None


def test_delete_is_the_owners_only(sm: sessionmaker[Session]) -> None:
    w = upload_world(sm)
    stranger = seed_user(sm, Role.student)
    for who, which in ((str(stranger), str(w.upload)), (str(w.owner), "not-a-uuid"), ("x", "y")):
        with pytest.raises(PaperNotFoundError):
            _svc(sm).delete_upload(who, which)
    assert upload_row(sm, w.upload).deleted_at is None
    assert w.publication is not None
    assert pub_row(sm, w.publication).retired_at is None


def test_delete_of_a_deleted_upload_is_not_found(sm: sessionmaker[Session]) -> None:
    w = upload_world(sm)
    first = _delete(w)
    with pytest.raises(PaperNotFoundError):
        _delete(w)
    assert upload_row(sm, w.upload).deleted_at == first.deleted_at  # the stamp is kept


def test_delete_advances_the_progress_lease_and_resets_it_to_idle(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm, progress_attempt=3)
    _delete(w)
    row = progress_row(sm, w.upload)
    assert row is not None
    assert row.attempt == 4
    assert row.stage is None
    assert row.questions == []
    assert row.missing_pages == []
    assert row.delivery is None
    assert row.error is None


def test_delete_never_creates_a_progress_row(sm: sessionmaker[Session]) -> None:
    """No row means no official run was ever claimed: there is no lease to advance (§4.1)."""
    w = upload_world(sm, progress_attempt=None)
    _delete(w)
    assert progress_row(sm, w.upload) is None


def test_an_old_complete_worker_cannot_set_status_after_delete_and_restore(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm, progress_attempt=3, status=UploadStatus.processing)
    with sm.begin() as session:  # the run in flight holds the claim token
        token = session.execute(
            sa.update(Upload)
            .where(Upload.id == w.upload)
            .values(run_started_at=sa.func.now())
            .returning(Upload.run_started_at)
        ).scalar_one()
    _delete(w)
    _restore(w)
    wrote = StudentUploadRepository(sm).set_status(w.upload, UploadStatus.complete, token)
    assert wrote is False
    assert upload_row(sm, w.upload).status is not UploadStatus.complete


@pytest.mark.parametrize("lane", ["main", "side"])
def test_delete_supersedes_the_claimed_run_of_either_lane_and_clears_it(
    sm: sessionmaker[Session], lane: str
) -> None:
    w = upload_world(sm)
    claimed = generation(sm, upload=w.upload, state="claimed", number=2, lane=lane)
    out = _delete(w)
    row = gen_row(sm, claimed)
    assert row.state == "superseded"
    assert _cleared(row)
    assert row.finished_at is not None
    assert out.deleted_at >= row.finished_at - timedelta(seconds=1)


def test_delete_withdraws_a_waiting_main_draft_and_leaves_side_drafts_private(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm)
    main_draft = generation(sm, upload=w.upload, state="draft", number=2)
    side_draft = generation(sm, upload=w.upload, state="draft", number=3, lane="side")
    _delete(w)
    withdrawn = gen_row(sm, main_draft)
    assert withdrawn.state == "withdrawn"
    assert _cleared(withdrawn)
    side = gen_row(sm, side_draft)
    assert side.state == "draft"  # hidden with the record, until restore or purge
    assert side.report is not None


def test_delete_retires_the_live_partial_with_the_stamp_and_the_lease(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm, progress_attempt=3)
    out = _delete(w)
    assert w.publication is not None
    pub = pub_row(sm, w.publication)
    assert pub.retired_at == out.deleted_at
    assert pub.retire_reason == "delete"
    assert pub.retired_lease == 4
    kept = gen_row(sm, w.generation)
    assert kept.state == "current"  # kept for the window: it can be restored
    assert kept.report is not None


def test_delete_without_a_progress_row_does_not_keep_a_result_it_could_not_restore(
    sm: sessionmaker[Session],
) -> None:
    """A partial with no progress row is an inconsistency: retire it, and do not keep the report."""
    w = upload_world(sm, progress_attempt=None)
    _delete(w)
    assert w.publication is not None
    pub = pub_row(sm, w.publication)
    assert pub.retire_reason == "delete"
    assert pub.retired_lease is None
    gone = gen_row(sm, w.generation)
    assert gone.state == "superseded"
    assert _cleared(gone)


def test_delete_clears_a_current_result_that_has_no_publication(sm: sessionmaker[Session]) -> None:
    w = upload_world(sm, publish=False)
    _delete(w)
    assert gen_row(sm, w.generation).state == "superseded"


@pytest.mark.parametrize(
    ("byte_size", "expected"),
    [(1234, UploadStatus.pending), (None, UploadStatus.failed), (0, UploadStatus.failed)],
)
def test_a_processing_upload_is_never_left_processing_or_made_complete(
    sm: sessionmaker[Session], byte_size: int | None, expected: UploadStatus
) -> None:
    w = upload_world(sm, status=UploadStatus.processing, byte_size=byte_size)
    _delete(w)
    assert upload_row(sm, w.upload).status is expected
    if expected is UploadStatus.failed:
        prog = progress_row(sm, w.upload)
        assert prog is not None
        assert prog.error
        assert "boom" not in prog.error  # the retry guidance replaced the dead run's message


@pytest.mark.parametrize("status", [UploadStatus.pending, UploadStatus.failed])
def test_delete_leaves_a_non_processing_status_alone(
    sm: sessionmaker[Session], status: UploadStatus
) -> None:
    w = upload_world(sm, status=status)
    _delete(w)
    assert upload_row(sm, w.upload).status is status


@pytest.mark.parametrize("scenario", ["off", "absent"])
def test_delete_needs_no_active_feature(sm: sessionmaker[Session], scenario: str) -> None:
    """Cleanup only restricts or retires, so it never consults the switch (§4.1)."""
    w = upload_world(sm)
    claimed = generation(sm, upload=w.upload, state="claimed", number=2, lane="side")
    if scenario == "off":
        set_switches(sm, main=False, mcq=False, pending=1)
    else:
        set_switches(sm, main=None, mcq=None)
    _delete(w)
    assert w.publication is not None
    assert pub_row(sm, w.publication).retire_reason == "delete"
    assert gen_row(sm, claimed).state == "superseded"


def test_a_progress_row_that_appears_while_delete_waits_is_advanced_after_a_retry(
    sm: sessionmaker[Session],
) -> None:
    """First-ever claim x delete (§4.1): delete never upserts, it re-reads and retries from the top.

    The delete finds no progress row, queues on the upload lock a claim holds, the claim inserts
    the row and commits, and the delete must then advance that row, or the claim's worker keeps a
    lease that a restore would later accept.
    """
    w = upload_world(sm, progress_attempt=None)
    done: list[DeletedUpload] = []
    failures: list[BaseException] = []

    def run() -> None:
        try:
            done.append(_delete(w))
        except BaseException as exc:
            failures.append(exc)

    with holding_upload_row(sm, w.upload):
        thread = threading.Thread(target=run)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        progress(sm, w.upload, attempt=1, owner_kind="student")
    thread.join(timeout=20)
    assert not failures
    row = progress_row(sm, w.upload)
    assert row is not None
    assert row.attempt == 2
    assert w.publication is not None
    assert pub_row(sm, w.publication).retired_lease == 2


# --- upload-addressed restore -----------------------------------------------------------------


def test_restore_clears_the_deletion_and_reinstates_the_partial(sm: sessionmaker[Session]) -> None:
    w = upload_world(sm)
    _delete(w)
    out = _restore(w)
    assert upload_row(sm, w.upload).deleted_at is None
    assert out.publication_id == w.publication
    assert w.publication is not None
    pub = pub_row(sm, w.publication)
    assert (pub.retired_at, pub.retire_reason, pub.retired_lease) == (None, None, None)
    assert gen_row(sm, w.generation).state == "current"
    assert upload_row(sm, w.upload).idempotency_key is None  # the released key is not reused
    prog = progress_row(sm, w.upload)
    assert prog is not None
    assert prog.attempt == 4  # progress is not released


def _other_stamp(sm: sessionmaker[Session], w: UploadWorld) -> None:
    assert w.publication is not None
    _sql(
        sm,
        "UPDATE result_publications SET retired_at = retired_at - interval '1 second' "
        "WHERE id = :i",
        i=w.publication,
    )


def _other_reason(sm: sessionmaker[Session], w: UploadWorld) -> None:
    assert w.publication is not None
    _sql(
        sm,
        "UPDATE result_publications SET retire_reason = 'superseded', retired_lease = NULL "
        "WHERE id = :i",
        i=w.publication,
    )


def _lease_moved(sm: sessionmaker[Session], w: UploadWorld) -> None:
    _sql(sm, "UPDATE marking_progress SET attempt = attempt + 1 WHERE paper_id = :i", i=w.upload)


def _progress_gone(sm: sessionmaker[Session], w: UploadWorld) -> None:
    _sql(sm, "DELETE FROM marking_progress WHERE paper_id = :i", i=w.upload)


def _no_lease_recorded(sm: sessionmaker[Session], w: UploadWorld) -> None:
    assert w.publication is not None
    _sql(sm, "UPDATE result_publications SET retired_lease = NULL WHERE id = :i", i=w.publication)


def _not_current(sm: sessionmaker[Session], w: UploadWorld) -> None:
    _sql(sm, "UPDATE marking_generations SET state = 'replaced' WHERE id = :i", i=w.generation)


def _wrong_student(sm: sessionmaker[Session], w: UploadWorld) -> None:
    assert w.publication is not None
    other = seed_user(sm, Role.student)
    _sql(
        sm, "UPDATE result_publications SET student_id = :s WHERE id = :i", s=other, i=w.publication
    )


def _newer_draft(sm: sessionmaker[Session], w: UploadWorld) -> None:
    generation(sm, upload=w.upload, state="draft", number=2)


def _newer_known_failure(sm: sessionmaker[Session], w: UploadWorld) -> None:
    generation(sm, upload=w.upload, state="failed", number=2, basis="known_missing")


def _competing_publication(sm: sessionmaker[Session], w: UploadWorld) -> None:
    """An older generation holds a live partial: the only condition this case breaks."""
    _sql(sm, "UPDATE marking_generations SET generation = 5 WHERE id = :i", i=w.generation)
    other = generation(sm, upload=w.upload, state="replaced", number=2)
    publication(sm, other, student=w.owner, approved_by=w.owner, upload=w.upload)


@pytest.mark.parametrize(
    "break_it",
    [
        _other_stamp,
        _other_reason,
        _lease_moved,
        _progress_gone,
        _no_lease_recorded,
        _not_current,
        _wrong_student,
        _newer_draft,
        _newer_known_failure,
        _competing_publication,
    ],
)
def test_each_condition_alone_refuses_reinstatement_but_not_the_plain_restore(
    sm: sessionmaker[Session], break_it: Callable[[sessionmaker[Session], UploadWorld], None]
) -> None:
    w = upload_world(sm)
    _delete(w)
    break_it(sm, w)
    out = _restore(w)
    assert out.publication_id is None
    assert upload_row(sm, w.upload).deleted_at is None  # clearing deletion is separate (§5.2)
    assert w.publication is not None
    assert pub_row(sm, w.publication).retired_at is not None  # still hidden


def test_a_newer_failure_that_proves_nothing_does_not_block_reinstatement(
    sm: sessionmaker[Session],
) -> None:
    """The control for the blocking cases: a newer ``unknown``-basis failure invalidates nothing."""
    w = upload_world(sm)
    _delete(w)
    generation(sm, upload=w.upload, state="failed", number=2, basis="unknown")
    assert _restore(w).publication_id == w.publication


@pytest.mark.parametrize("state", ["claimed", "draft", "held"])
def test_a_newer_side_lane_run_does_not_block_reinstatement(
    sm: sessionmaker[Session], state: str
) -> None:
    """The side lane is private to the record: it never invalidates the published main result."""
    w = upload_world(sm)
    _delete(w)
    generation(sm, upload=w.upload, state=state, number=2, lane="side", basis="known_missing")
    assert _restore(w).publication_id == w.publication


def test_the_mcq_switch_does_not_block_a_theory_result_but_does_block_an_mcq_one(
    sm: sessionmaker[Session],
) -> None:
    theory = upload_world(sm)
    mcq = upload_world(sm)
    _sql(sm, "UPDATE marking_generations SET format = 'mcq' WHERE id = :i", i=mcq.generation)
    _delete(theory)
    _delete(mcq)
    set_switches(sm, main=True, mcq=False, pending=1)
    assert _restore(theory).publication_id == theory.publication
    assert _restore(mcq).publication_id is None


@pytest.mark.parametrize(
    "switches",
    [
        {"main": False, "pending": 1},  # off, draining
        {"main": False},  # off
        {"main": None},  # absent fails closed
        {"main_epoch": 1},  # on again after an off since the generation was claimed
    ],
)
def test_a_switch_that_is_off_or_crossed_refuses_reinstatement(
    sm: sessionmaker[Session], switches: dict[str, Any]
) -> None:
    w = upload_world(sm)
    _delete(w)
    set_switches(sm, **switches)
    out = _restore(w)
    assert out.publication_id is None
    assert upload_row(sm, w.upload).deleted_at is None  # the plain record restore is still allowed


def test_a_withdrawn_evidence_version_refuses_reinstatement(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    w = upload_world(sm)
    _delete(w)
    monkeypatch.setattr(repo, "EVIDENCE_DENYLIST", frozenset({"ev-1"}))
    assert _restore(w).publication_id is None


@pytest.mark.parametrize("rev", ["other", None])
def test_inputs_that_changed_or_are_unknown_refuse_reinstatement(
    sm: sessionmaker[Session], rev: str | None
) -> None:
    w = upload_world(sm)
    _delete(w)
    assert _restore(w, rev=rev).publication_id is None


def test_a_live_attempt_that_now_exists_is_never_shown_beside_a_partial(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm)
    _delete(w)
    seed_attempt(sm, w.owner, w.upload)
    out = _restore(w)
    assert out.publication_id is None
    assert upload_row(sm, w.upload).status is UploadStatus.complete
    assert w.publication is not None
    assert pub_row(sm, w.publication).retired_at is not None


def test_restore_never_brings_back_a_withdrawn_draft_a_superseded_run_or_the_key(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm)
    claimed = generation(sm, upload=w.upload, state="claimed", number=2, lane="side")
    draft = generation(sm, upload=w.upload, state="draft", number=3)
    _delete(w)
    _restore(w)
    for gid, state in ((claimed, "superseded"), (draft, "withdrawn")):
        row = gen_row(sm, gid)
        assert row.state == state
        assert _cleared(row)
    assert upload_row(sm, w.upload).idempotency_key is None


def test_a_publication_retired_by_an_earlier_delete_does_not_come_back_at_a_later_one(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm)
    set_switches(sm, main=False, pending=1)
    _delete(w)
    assert _restore(w).publication_id is None  # refused: the switch is off
    set_switches(sm)
    _delete(w)
    assert _restore(w).publication_id is None  # retired by the first delete, not this one
    assert w.publication is not None
    assert pub_row(sm, w.publication).retired_at is not None


@pytest.mark.parametrize("odd", ["processing", "complete"])
@pytest.mark.parametrize(
    ("byte_size", "expected"), [(1234, UploadStatus.pending), (None, UploadStatus.failed)]
)
def test_restore_never_leaves_processing_or_complete_without_an_attempt(
    sm: sessionmaker[Session], byte_size: int | None, expected: UploadStatus, odd: str
) -> None:
    w = upload_world(sm, byte_size=byte_size)
    _delete(w)
    _sql(
        sm, "UPDATE uploads SET status = CAST(:s AS uploadstatus) WHERE id = :i", s=odd, i=w.upload
    )
    out = _restore(w)
    assert out.status is expected
    assert upload_row(sm, w.upload).status is expected


def test_restore_refuses_after_the_window_and_changes_nothing(sm: sessionmaker[Session]) -> None:
    w = upload_world(sm)
    _delete(w)
    long_ago = now() - timedelta(days=RETENTION_DAYS + 1)
    _sql(sm, "UPDATE uploads SET deleted_at = :t WHERE id = :i", t=long_ago, i=w.upload)
    with pytest.raises(PaperNotRestorableError):
        _restore(w)
    assert upload_row(sm, w.upload).deleted_at == long_ago
    assert w.publication is not None
    assert pub_row(sm, w.publication).retired_at is not None


def test_restore_is_the_owners_only_and_only_for_a_deleted_upload(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm)
    stranger = seed_user(sm, Role.student)
    with pytest.raises(PaperNotFoundError):  # a live upload
        _restore(w)
    _delete(w)
    with pytest.raises(PaperNotFoundError):
        _svc(sm).restore_upload(str(stranger), str(w.upload), current_input_revision=REVISION)
    with pytest.raises(PaperNotFoundError):
        _svc(sm).restore_upload(str(w.owner), "not-a-uuid", current_input_revision=REVISION)
    assert upload_row(sm, w.upload).deleted_at is not None


def test_an_upload_the_attempt_path_deleted_is_left_to_the_attempt_restore(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm)
    attempt = seed_attempt(sm, w.owner, w.upload)
    _svc(sm).delete(str(w.owner), str(attempt))
    with pytest.raises(PaperNotRestorableError):
        _restore(w)
    assert upload_row(sm, w.upload).deleted_at is not None  # not half-restored


def test_restore_waits_for_a_switch_off_in_flight_and_then_refuses_reinstatement(
    sm: sessionmaker[Session],
) -> None:
    """Re-exposing content enters through the feature rows first (§4.1), so an off serializes."""
    w = upload_world(sm)
    _delete(w)
    out: list[RestoredUpload] = []
    failures: list[BaseException] = []

    def run() -> None:
        try:
            out.append(_restore(w))
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=run)
    with sm.begin() as holder:
        repo.lock_switches(holder, exclusive=True)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        repo.switch_off(holder, MAIN, actor_id=None, reason="test")
    thread.join(timeout=20)
    assert not failures
    assert out[0].publication_id is None


# --- the deleted list -------------------------------------------------------------------------


def test_the_deleted_list_has_a_no_attempt_upload_inside_the_window(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm)
    out = _delete(w)
    rows = _svc(sm).list_deleted_uploads(str(w.owner))
    assert [r.upload_id for r in rows] == [w.upload]
    assert rows[0].deleted_at == out.deleted_at
    assert rows[0].restore_deadline == restore_deadline(out.deleted_at)
    _restore(w)
    assert _svc(sm).list_deleted_uploads(str(w.owner)) == []


def test_the_deleted_list_leaves_out_other_students_old_rows_and_attempt_uploads(
    sm: sessionmaker[Session],
) -> None:
    w = upload_world(sm)
    _delete(w)
    other = upload_world(sm)
    _delete(other)
    old = upload_world(sm)
    _delete(old)
    _sql(
        sm,
        "UPDATE uploads SET deleted_at = :t WHERE id = :i",
        t=now() - timedelta(days=RETENTION_DAYS + 1),
        i=old.upload,
    )
    with_attempt = upload_world(sm)
    attempt = seed_attempt(sm, with_attempt.owner, with_attempt.upload)
    _svc(sm).delete(str(with_attempt.owner), str(attempt))
    assert [r.upload_id for r in _svc(sm).list_deleted_uploads(str(w.owner))] == [w.upload]
    assert [r.upload_id for r in _svc(sm).list_deleted_uploads(str(other.owner))] == [other.upload]
    assert _svc(sm).list_deleted_uploads(str(old.owner)) == []
    assert _svc(sm).list_deleted_uploads(str(with_attempt.owner)) == []
    assert _svc(sm).list_deleted_uploads("not-a-uuid") == []


# --- the existing attempt-addressed delete ----------------------------------------------------


def _upload_with_attempt(sm: sessionmaker[Session]) -> tuple[UploadWorld, uuid.UUID]:
    w = upload_world(sm, publish=False)
    return w, seed_attempt(sm, w.owner, w.upload)


@pytest.mark.parametrize("lane", ["main", "side"])
def test_attempt_delete_supersedes_a_claimed_run_so_it_cannot_resume_after_a_restore(
    sm: sessionmaker[Session], lane: str
) -> None:
    w, attempt = _upload_with_attempt(sm)
    claimed = generation(sm, upload=w.upload, state="claimed", number=2, lane=lane)
    _svc(sm).delete(str(w.owner), str(attempt))
    assert gen_row(sm, claimed).state == "superseded"
    assert _cleared(gen_row(sm, claimed))
    _svc(sm).restore(str(w.owner), str(attempt))
    assert gen_row(sm, claimed).state == "superseded"  # the side worker's claimed-row fence fails


def test_a_refused_attempt_delete_leaves_the_claimed_run_alone(sm: sessionmaker[Session]) -> None:
    """The step runs only after the existing refusal checks pass (here, the integrity hold)."""
    w, attempt = _upload_with_attempt(sm)
    claimed = generation(sm, upload=w.upload, state="claimed", number=2, lane="side")
    with sm.begin() as session:
        session.add(
            ReviewQueueItem(
                id=uuid.uuid4(),
                attempt_id=attempt,
                reason=ReviewReason.plagiarism_flag,
                status=ReviewStatus.open,
            )
        )
    with pytest.raises(PaperNotDeletableError):
        _svc(sm).delete(str(w.owner), str(attempt))
    assert gen_row(sm, claimed).state == "claimed"
    assert gen_row(sm, claimed).progress is not None


def test_attempt_delete_changes_nothing_else_about_the_features_rows(
    sm: sessionmaker[Session],
) -> None:
    """Its other behaviour is unchanged: no lease advance, drafts and the current result stay."""
    w, attempt = _upload_with_attempt(sm)
    draft = generation(sm, upload=w.upload, state="draft", number=2, lane="side")
    elsewhere = upload_world(sm)
    foreign_claim = generation(sm, upload=elsewhere.upload, state="claimed", number=2)
    _svc(sm).delete(str(w.owner), str(attempt))
    prog = progress_row(sm, w.upload)
    assert prog is not None
    assert prog.attempt == 3
    assert gen_row(sm, draft).state == "draft"
    assert gen_row(sm, w.generation).state == "current"
    assert gen_row(sm, foreign_claim).state == "claimed"  # another upload's run is not touched


# --- the teacher's paper ----------------------------------------------------------------------


def _tsvc(sm: sessionmaker[Session]) -> TeacherPaperDeletionService:
    return TeacherPaperDeletionService(sm)


def _tdelete(p: PaperWorld) -> datetime:
    out = _tsvc(p.sm).delete(str(p.teacher), str(p.paper))
    return out.deleted_at


def _trestore(p: PaperWorld, *, rev: str | None = REVISION) -> None:
    _tsvc(p.sm).restore(str(p.teacher), str(p.paper), current_input_revision=rev)


def _live(sm: sessionmaker[Session], p: PaperWorld) -> bool:
    return pub_row(sm, p.publication).retired_at is None


@pytest.mark.parametrize("lane", ["main", "side"])
def test_teacher_delete_supersedes_a_claimed_run_of_either_lane_so_a_late_worker_cannot_write(
    sm: sessionmaker[Session], lane: str
) -> None:
    p = paper_world(sm)
    claimed = generation(sm, paper=p.paper, state="claimed", number=2, lane=lane)
    _tdelete(p)
    _trestore(p)
    row = gen_row(sm, claimed)
    assert row.state == "superseded"
    assert _cleared(row)
    assert paper_row(sm, p.paper).deleted_at is None


def test_teacher_delete_withdraws_main_drafts_and_hides_side_drafts(
    sm: sessionmaker[Session],
) -> None:
    p = paper_world(sm)
    main_draft = generation(sm, paper=p.paper, state="draft", number=2)
    side_draft = generation(sm, paper=p.paper, state="draft", number=3, lane="side")
    _tdelete(p)
    assert gen_row(sm, main_draft).state == "withdrawn"
    assert _cleared(gen_row(sm, main_draft))
    assert gen_row(sm, side_draft).state == "draft"
    _trestore(p)
    assert gen_row(sm, main_draft).state == "withdrawn"  # a withdrawn draft is never restored


def test_teacher_delete_retires_the_live_partial_at_the_papers_own_stamp(
    sm: sessionmaker[Session],
) -> None:
    p = paper_world(sm)
    stamp = _tdelete(p)
    pub = pub_row(sm, p.publication)
    assert paper_row(sm, p.paper).deleted_at == stamp
    assert pub.retired_at == stamp
    assert pub.retire_reason == "delete"
    assert gen_row(sm, p.generation).state == "current"


def test_teacher_restore_reinstates_the_partial_when_every_condition_holds(
    sm: sessionmaker[Session],
) -> None:
    p = paper_world(sm)
    _tdelete(p)
    _trestore(p)
    pub = pub_row(sm, p.publication)
    assert (pub.retired_at, pub.retire_reason, pub.retired_lease) == (None, None, None)
    assert paper_row(sm, p.paper).deleted_at is None


def _t_other_stamp(sm: sessionmaker[Session], p: PaperWorld) -> None:
    _sql(
        sm,
        "UPDATE result_publications SET retired_at = retired_at - interval '1 second' "
        "WHERE id = :i",
        i=p.publication,
    )


def _t_other_reason(sm: sessionmaker[Session], p: PaperWorld) -> None:
    """Retired for another reason at the very stamp. An older partial retired by a delete keeps
    the restore on the locked path, so the reason alone is what must refuse this one."""
    _sql(sm, "UPDATE marking_generations SET generation = 5 WHERE id = :i", i=p.generation)
    older = generation(sm, paper=p.paper, state="replaced", number=2)
    publication(
        sm,
        older,
        student=p.student,
        approved_by=p.teacher,
        paper=p.paper,
        retired_at=now() - timedelta(days=1),
        retire_reason="delete",
    )
    _sql(
        sm, "UPDATE result_publications SET retire_reason = 'relink' WHERE id = :i", i=p.publication
    )


def _t_relinked_to_another_student(sm: sessionmaker[Session], p: PaperWorld) -> None:
    other = seed_user(sm, Role.student)
    _sql(sm, "UPDATE teacher_papers SET student_id = :s WHERE id = :i", s=other, i=p.paper)


def _t_unlinked(sm: sessionmaker[Session], p: PaperWorld) -> None:
    _sql(sm, "UPDATE teacher_papers SET student_id = NULL WHERE id = :i", i=p.paper)


def _t_not_current(sm: sessionmaker[Session], p: PaperWorld) -> None:
    _sql(sm, "UPDATE marking_generations SET state = 'replaced' WHERE id = :i", i=p.generation)


def _t_newer_draft(sm: sessionmaker[Session], p: PaperWorld) -> None:
    generation(sm, paper=p.paper, state="draft", number=2)


def _t_newer_known_failure(sm: sessionmaker[Session], p: PaperWorld) -> None:
    generation(sm, paper=p.paper, state="held", number=2, basis="known_missing_zero")


def _t_official_result_live(sm: sessionmaker[Session], p: PaperWorld) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == p.paper)
            .values(report_json={"total": 30})
        )


def _t_competing_publication(sm: sessionmaker[Session], p: PaperWorld) -> None:
    """An older generation holds a live partial: the only condition this case breaks."""
    _sql(sm, "UPDATE marking_generations SET generation = 5 WHERE id = :i", i=p.generation)
    other = generation(sm, paper=p.paper, state="replaced", number=2)
    publication(sm, other, student=p.student, approved_by=p.teacher, paper=p.paper)


@pytest.mark.parametrize(
    "break_it",
    [
        _t_other_stamp,
        _t_other_reason,
        _t_relinked_to_another_student,
        _t_unlinked,
        _t_not_current,
        _t_newer_draft,
        _t_newer_known_failure,
        _t_official_result_live,
        _t_competing_publication,
    ],
)
def test_each_teacher_condition_alone_refuses_reinstatement_but_not_the_plain_restore(
    sm: sessionmaker[Session], break_it: Callable[[sessionmaker[Session], PaperWorld], None]
) -> None:
    p = paper_world(sm)
    _tdelete(p)
    break_it(sm, p)
    _trestore(p)
    assert paper_row(sm, p.paper).deleted_at is None
    assert not _live(sm, p)


@pytest.mark.parametrize(
    "switches",
    [{"main": False, "pending": 1}, {"main": False}, {"main": None}, {"main_epoch": 1}],
)
def test_a_teacher_restore_does_not_reinstate_past_an_off_or_crossed_switch(
    sm: sessionmaker[Session], switches: dict[str, Any]
) -> None:
    p = paper_world(sm)
    _tdelete(p)
    set_switches(sm, **switches)
    _trestore(p)
    assert paper_row(sm, p.paper).deleted_at is None
    assert not _live(sm, p)


@pytest.mark.parametrize("rev", ["other", None])
def test_a_teacher_restore_with_changed_or_unknown_inputs_does_not_reinstate(
    sm: sessionmaker[Session], rev: str | None
) -> None:
    p = paper_world(sm)
    _tdelete(p)
    _trestore(p, rev=rev)
    assert not _live(sm, p)


def test_a_withdrawn_evidence_version_stops_a_teacher_reinstatement(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    p = paper_world(sm)
    _tdelete(p)
    monkeypatch.setattr(repo, "EVIDENCE_DENYLIST", frozenset({"ev-1"}))
    _trestore(p)
    assert not _live(sm, p)


def test_a_teacher_partial_retired_at_another_delete_does_not_come_back(
    sm: sessionmaker[Session],
) -> None:
    p = paper_world(sm)
    set_switches(sm, main=False, pending=1)
    _tdelete(p)
    _trestore(p)
    set_switches(sm)
    _tdelete(p)
    _trestore(p)
    assert not _live(sm, p)


def test_teacher_delete_needs_no_active_feature(sm: sessionmaker[Session]) -> None:
    p = paper_world(sm)
    claimed = generation(sm, paper=p.paper, state="claimed", number=2, lane="side")
    set_switches(sm, main=False, mcq=False, pending=1)
    _tdelete(p)
    assert not _live(sm, p)
    assert gen_row(sm, claimed).state == "superseded"


def test_a_teacher_restore_waits_for_a_switch_off_in_flight(sm: sessionmaker[Session]) -> None:
    p = paper_world(sm)
    _tdelete(p)
    failures: list[BaseException] = []

    def run() -> None:
        try:
            _trestore(p)
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=run)
    with sm.begin() as holder:
        repo.lock_switches(holder, exclusive=True)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        repo.switch_off(holder, MAIN, actor_id=None, reason="test")
    thread.join(timeout=20)
    assert not failures
    assert not _live(sm, p)


def test_a_stranger_teacher_restore_is_a_404_without_queueing_on_the_switches(
    sm: sessionmaker[Session],
) -> None:
    """A stranger is refused before the switch rows are requested."""
    p = paper_world(sm)
    _tdelete(p)  # retires the partial with reason 'delete', so the owner's restore would lock them
    stranger = seed_user(sm, Role.teacher)
    with sm.begin() as holder:
        repo.lock_switches(holder, exclusive=True)
        with pytest.raises(PaperNotFoundError):
            _tsvc(sm).restore(str(stranger), str(p.paper), current_input_revision=REVISION)
    assert paper_row(sm, p.paper).deleted_at is not None


def test_an_ordinary_teacher_restore_takes_no_feature_lock(sm: sessionmaker[Session]) -> None:
    """A paper without a retired partial restores while another transaction locks the switches."""
    teacher = seed_user(sm, Role.teacher)
    paper = seed_teacher_paper(sm, teacher)
    _tsvc(sm).delete(str(teacher), str(paper))
    failures: list[BaseException] = []

    def run() -> None:
        try:
            _tsvc(sm).restore(str(teacher), str(paper))
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=run)
    with sm.begin() as holder:
        repo.lock_switches(holder, exclusive=True)
        thread.start()
        thread.join(timeout=10)
        finished = not thread.is_alive()
    thread.join(timeout=20)
    assert finished
    assert not failures
    assert paper_row(sm, paper).deleted_at is None


# --- every delete and restore gives up on a busy lock as a 409, not a hang (review #4) ----------


def _expect_busy(
    sm: sessionmaker[Session], hold: str, call: Callable[[], object], **params: Any
) -> None:
    """Run ``call`` while another transaction holds ``hold``'s row: it must give up as busy.

    The call runs on a thread so that a path with no lock timeout fails this test instead of
    hanging it: after ten seconds the holder lets go, the call finishes unbothered, and the
    first assertion reports that it waited.
    """
    failures: list[BaseException] = []

    def run() -> None:
        try:
            call()
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=run)
    with sm.begin() as holder:
        holder.execute(sa.text(hold), params)
        thread.start()
        thread.join(timeout=10)
        gave_up = not thread.is_alive()
    thread.join(timeout=20)
    assert gave_up, "the call waited on the lock instead of giving up"
    assert len(failures) == 1
    assert type(failures[0]) is PaperDeletionError  # the route's plain 409, not a 404 or a hold
    assert "busy" in str(failures[0])


_HOLD_GENERATION = "SELECT id FROM marking_generations WHERE id = :record FOR UPDATE"
_HOLD_PAPER = "SELECT id FROM teacher_papers WHERE id = :record FOR UPDATE"


def test_a_busy_generation_lock_ends_the_attempt_delete_as_a_retryable_conflict(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deletion_repo, "_LOCK_TIMEOUT", "200ms")
    w, attempt = _upload_with_attempt(sm)
    _expect_busy(
        sm,
        _HOLD_GENERATION,
        lambda: _svc(sm).delete(str(w.owner), str(attempt)),
        record=w.generation,
    )
    assert upload_row(sm, w.upload).deleted_at is None
    assert gen_row(sm, w.generation).state == "current"


def test_a_busy_generation_lock_ends_the_teacher_delete_as_a_retryable_conflict(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deletion_repo, "_LOCK_TIMEOUT", "200ms")
    p = paper_world(sm)
    _expect_busy(sm, _HOLD_GENERATION, lambda: _tdelete(p), record=p.generation)
    assert paper_row(sm, p.paper).deleted_at is None
    assert _live(sm, p)


def test_a_busy_paper_row_ends_an_ordinary_teacher_restore_as_a_retryable_conflict(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restore that takes no feature lock still waits on the paper row, and still gives up."""
    monkeypatch.setattr(deletion_repo, "_LOCK_TIMEOUT", "200ms")
    teacher = seed_user(sm, Role.teacher)
    paper = seed_teacher_paper(sm, teacher)
    _tsvc(sm).delete(str(teacher), str(paper))
    _expect_busy(sm, _HOLD_PAPER, lambda: _tsvc(sm).restore(str(teacher), str(paper)), record=paper)
    assert paper_row(sm, paper).deleted_at is not None
