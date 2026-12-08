"""Missing pages B8 slice 4: the drain (design v17 §6.2 step 2).

After a switch-off, ``lemely.db.missing_pages_drain`` empties the feature behind it: it retires
live partial publications with ``shutdown``, withdraws drafts, current and replaced content,
supersedes claims (leased, queued or expired), makes already-deleted restorable content final,
refuses to run over an ended row that still holds content, and only then clears the pending
marker. It never touches an official result, writes no mail, and a notice is derived from the
rows it leaves behind, so no preference can suppress one.

The database is one throwaway per module, built from ``Base.metadata``; the four feature tables
are emptied before each test because a drain sweeps every record behind its switch.
"""

from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db import missing_pages_drain as drain
from lemely.db import missing_pages_repo as repo
from lemely.db import scheme_retention as retention
from lemely.db import upload_repo
from lemely.db.base import Base
from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.db.models import import_all_models
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.missing_pages import (
    FeatureSwitch,
    MarkingGeneration,
    ResultPublication,
    UploadSchemeVersion,
)
from lemely.db.models.ops import Notification, NotificationPreference
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.models.tutoring import EmailOutbox
from lemely.db.session import INCLUDE_DELETED
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.db.upload_repo import StudentUploadRepository
from tests.ci_gate import require_or_fail_in_ci
from tests.marking_fixtures import (
    seed_teacher_paper,
    seed_upload,
    seed_user,
    wait_for_lock_waiters,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

import_all_models()

CONTENT_COLUMNS = (
    "report",
    "report_sha256",
    "resolved_inputs",
    "scope_snapshot",
    "mark_scheme",
    "metadata_",
    "page_crops",
    "progress",
    "awarded_marks",
    "supplied_marks",
)

# --- plumbing -----------------------------------------------------------------


@pytest.fixture(scope="module")
def sm() -> Iterator[sessionmaker[Session]]:
    """One throwaway database for the module, built from the ORM."""
    from lemely.runtime.config import DatabaseSettings

    base_url = DatabaseSettings().url
    server_url = make_url(base_url).set(database="postgres")
    reachable = True
    try:
        probe = create_engine(server_url)
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        reachable = False
    require_or_fail_in_ci(reachable, "local Postgres not reachable")
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    dbname = f"lemely_s4_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    engine = create_engine(make_url(base_url).set(database=dbname))
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(autouse=True)
def _clean(sm: sessionmaker[Session]) -> None:
    """Empty the feature tables: a drain sweeps every record, so tests must not share rows."""
    with sm.begin() as session:
        session.execute(
            sa.text(
                "TRUNCATE publish_receipts, result_publications, marking_generations, "
                "upload_scheme_versions, feature_switches"
            )
        )


def _now() -> datetime:
    return datetime.now(UTC)


def _set_switches(
    sm: sessionmaker[Session],
    *,
    main: bool = False,
    mcq: bool = False,
    main_epoch: int = 1,
    mcq_epoch: int = 1,
) -> None:
    """Both rows as a switch-off leaves them: an off switch has a drain pending at its epoch."""
    with sm.begin() as session:
        session.execute(sa.delete(FeatureSwitch))
        for name, enabled, epoch in (
            (repo.MAIN_SWITCH, main, main_epoch),
            (repo.MCQ_SWITCH, mcq, mcq_epoch),
        ):
            session.add(
                FeatureSwitch(
                    name=name,
                    enabled=enabled,
                    epoch=epoch,
                    pending_drain_epoch=None if enabled else epoch,
                )
            )


def _switch(sm: sessionmaker[Session], name: str) -> FeatureSwitch:
    with sm() as session:
        return session.execute(
            sa.select(FeatureSwitch).where(FeatureSwitch.name == name)
        ).scalar_one()


def _user(sm: sessionmaker[Session], role: Role = Role.student) -> uuid.UUID:
    return seed_user(sm, role)


def _scheme_version(sm: sessionmaker[Session], upload: uuid.UUID) -> uuid.UUID:
    with sm.begin() as session:
        existing = session.execute(
            sa.select(UploadSchemeVersion.id).where(
                UploadSchemeVersion.upload_id == upload, UploadSchemeVersion.retired_at.is_(None)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing
        row = UploadSchemeVersion(
            upload_id=upload,
            version=1,
            source_kind="corpus",
            source_revision="rev-1",
            input_identity="scan+crops+paper",
            scheme_sha256="a" * 64,
            scheme={"questions": []},
        )
        session.add(row)
        session.flush()
        return row.id


def _generation(
    sm: sessionmaker[Session],
    *,
    upload: uuid.UUID | None = None,
    paper: uuid.UUID | None = None,
    state: str = "draft",
    number: int = 1,
    lane: str = "main",
    scope: str = "partial",
    format: str | None = "theory",
    **extra: Any,
) -> uuid.UUID:
    """A valid generation. Readable states carry a lease and a report; every one carries content."""
    values: dict[str, Any] = {
        "generation": number,
        "lane": lane,
        "scope": scope,
        "state": state,
        "claim_identity": "photos+paper",
        "consent_at": _now(),
        "main_epoch": 0,
        "mcq_epoch": 0,
        "lease_expires_at": _now() + timedelta(minutes=15),
        "format": format,
    }
    if upload is not None:
        values["upload_id"] = upload
        values["run_attempt"] = 0
    else:
        values["teacher_paper_id"] = paper
        values["run_stamp"] = _now()
    if state in ("claimed", "draft", "current", "replaced"):
        values.update(
            progress={"stage": "reading"},
            resolved_inputs={"pages": 3},
            scope_snapshot={"missing": ["q4"]},
            mark_scheme={"questions": []},
            metadata_={"board": "x"},
            page_crops=[{"page": 1}],
            review_row_ids=["r1"],
            flagged_leaf_ids=["q1"],
        )
    if state in ("draft", "current", "replaced"):
        values.update(
            lease_token=uuid.uuid4(),
            lease_acquired_at=_now(),
            completeness_basis="known_missing" if scope == "partial" else "unknown",
            evidence_version="ev-1",
            report={"total": 40},
            report_sha256="b" * 64,
            input_revision="rev",
            awarded_marks=24,
            supplied_marks=40,
        )
        if upload is not None:
            values["scheme_version_id"] = _scheme_version(sm, upload)
    values.update(extra)
    with sm.begin() as session:
        row = MarkingGeneration(**values)
        session.add(row)
        session.flush()
        return row.id


def _publication(
    sm: sessionmaker[Session],
    generation: uuid.UUID,
    *,
    student: uuid.UUID,
    upload: uuid.UUID | None = None,
    paper: uuid.UUID | None = None,
    reason: str | None = None,
    lease: int | None = None,
    scope: str = "partial",
    kind: str = "partial",
    authority: str = "owner_consent",
    approved_by: uuid.UUID | None = None,
) -> uuid.UUID:
    """A publication, live unless it names a retire reason."""
    with sm.begin() as session:
        row = ResultPublication(
            generation_id=generation,
            lane="main",
            scope=scope,
            upload_id=upload,
            teacher_paper_id=paper,
            kind=kind,
            student_id=student,
            authority=authority,
            approved_by=approved_by or student,
            idempotency_key=uuid.uuid4().hex,
            request_digest="d",
            retired_at=_now() if reason else None,
            retire_reason=reason,
            retired_lease=lease,
        )
        session.add(row)
        session.flush()
        return row.id


def _gen(sm: sessionmaker[Session], generation: uuid.UUID) -> MarkingGeneration:
    with sm() as session:
        return session.execute(
            sa.select(MarkingGeneration).where(MarkingGeneration.id == generation)
        ).scalar_one()


def _pub(sm: sessionmaker[Session], publication: uuid.UUID) -> ResultPublication:
    with sm() as session:
        return session.execute(
            sa.select(ResultPublication).where(ResultPublication.id == publication)
        ).scalar_one()


def _assert_cleared(row: MarkingGeneration) -> None:
    for column in CONTENT_COLUMNS:
        assert getattr(row, column) is None, column
    assert row.flagged_leaf_ids == []
    assert row.review_row_ids == []


class OwnUpload:
    """A student's own upload."""

    def __init__(self, sm: sessionmaker[Session]) -> None:
        self.sm = sm
        self.owner = _user(sm)
        self.upload = seed_upload(sm, self.owner)

    def generation(self, **gen: Any) -> uuid.UUID:
        return _generation(self.sm, upload=self.upload, **gen)

    def publish(self, generation: uuid.UUID, **kw: Any) -> uuid.UUID:
        return _publication(self.sm, generation, student=self.owner, upload=self.upload, **kw)

    def publish_in(self, session: Session, generation: uuid.UUID) -> Any:
        return repo.publish_in(
            session,
            generation_id=generation,
            scope="partial",
            student_id=self.owner,
            actor_id=self.owner,
            authority="owner_consent",
            acknowledged_leaf_ids=frozenset(),
            idempotency_key=uuid.uuid4().hex,
            input_revision_of=lambda _record: "rev",
        )


class Paper:
    """A teacher's paper, linked to a student unless ``linked`` is false."""

    def __init__(self, sm: sessionmaker[Session], *, linked: bool = True) -> None:
        self.sm = sm
        self.teacher = _user(sm, Role.teacher)
        self.student = _user(sm) if linked else None
        self.paper = seed_teacher_paper(sm, self.teacher, student_id=self.student)

    def generation(self, **gen: Any) -> uuid.UUID:
        return _generation(self.sm, paper=self.paper, **gen)

    def publish(self, generation: uuid.UUID, **kw: Any) -> uuid.UUID:
        assert self.student is not None
        kw.setdefault("authority", "teacher_publish")
        kw.setdefault("approved_by", self.teacher)
        return _publication(self.sm, generation, student=self.student, paper=self.paper, **kw)


def _epoch(sm: sessionmaker[Session], name: str = repo.MAIN_SWITCH) -> int:
    """The epoch a drain of ``name`` is bound to, as a preview reports it."""
    row = _switch(sm, name)
    return row.epoch if row.pending_drain_epoch is None else row.pending_drain_epoch


def _run(sm: sessionmaker[Session], name: str = repo.MAIN_SWITCH, **kw: Any) -> drain.DrainResult:
    """One drain batch in its own transaction, bound to the epoch the switch is draining."""
    actor = kw.pop("actor_id", None)
    epoch = kw.pop("epoch", None)
    with sm.begin() as session:
        return drain.drain(
            session, name, actor_id=actor, epoch=_epoch(sm, name) if epoch is None else epoch, **kw
        )


def _drain_all(sm: sessionmaker[Session], name: str = repo.MAIN_SWITCH) -> list[drain.DrainResult]:
    results: list[drain.DrainResult] = []
    while not results or not results[-1].done:
        results.append(_run(sm, name, batch_size=2))
        assert len(results) < 50
    return results


# --- the switch ---------------------------------------------------------------


def test_a_switch_that_is_on_cannot_be_drained(sm: sessionmaker[Session]) -> None:
    _set_switches(sm, main=True, mcq=True)
    up = OwnUpload(sm)
    generation = up.generation(state="current")
    live = up.publish(generation)
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        drain.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=1)
    assert caught.value.code == "not_draining"
    with pytest.raises(repo.MissingPagesError), sm.begin() as session:
        drain.preview_drain(session, repo.MAIN_SWITCH)
    assert _gen(sm, generation).state == "current"
    assert _pub(sm, live).retired_at is None


def test_an_unknown_or_absent_switch_is_not_found(sm: sessionmaker[Session]) -> None:
    with sm.begin() as session:
        session.execute(sa.delete(FeatureSwitch))
    for name in (repo.MAIN_SWITCH, "nonsense"):
        with pytest.raises(repo.NotFoundError), sm.begin() as session:
            drain.drain(session, name, actor_id=None, epoch=0)
        with pytest.raises(repo.NotFoundError), sm.begin() as session:
            drain.preview_drain(session, name)


# --- what a drain does to the feature's rows ----------------------------------


def test_a_live_publication_is_retired_with_shutdown_and_its_content_withdrawn(
    sm: sessionmaker[Session],
) -> None:
    up = OwnUpload(sm)
    generation = up.generation(state="current")
    live = up.publish(generation)
    _set_switches(sm)
    result = _run(sm)
    assert (result.publications_retired, result.generations_withdrawn) == (1, 1)
    publication = _pub(sm, live)
    assert publication.retire_reason == "shutdown"
    assert publication.retired_at is not None
    row = _gen(sm, generation)
    assert row.state == "withdrawn"
    assert row.hold_reason == "shutdown"
    _assert_cleared(row)
    assert row.evidence_version == "ev-1"  # the denylist test still needs it (§6.1)
    assert row.lease_token is not None  # lease fields and timestamps survive (§6.1)


def test_drafts_current_replaced_and_side_drafts_are_all_withdrawn(
    sm: sessionmaker[Session],
) -> None:
    paper = Paper(sm, linked=False)
    ids = {
        "current": paper.generation(state="current", number=1),
        "draft": paper.generation(state="draft", number=2),
        "replaced": paper.generation(state="replaced", number=3),
        "side": paper.generation(state="draft", number=4, lane="side"),
    }
    _set_switches(sm)
    result = _run(sm)
    assert result.generations_withdrawn == 4
    for generation in ids.values():
        row = _gen(sm, generation)
        assert row.state == "withdrawn"
        _assert_cleared(row)


def test_claims_leased_queued_and_expired_are_superseded_and_cleared(
    sm: sessionmaker[Session],
) -> None:
    leased = OwnUpload(sm).generation(
        state="claimed", lease_token=uuid.uuid4(), lease_acquired_at=_now()
    )
    queued = OwnUpload(sm).generation(state="claimed")  # never acquired
    expired = Paper(sm).generation(
        state="claimed",
        lease_token=uuid.uuid4(),
        lease_acquired_at=_now() - timedelta(hours=2),
        lease_expires_at=_now() - timedelta(hours=1),
    )
    side = Paper(sm, linked=False).generation(state="claimed", lane="side")
    _set_switches(sm)
    result = _run(sm)
    assert result.claims_superseded == 4
    for generation in (leased, queued, expired, side):
        row = _gen(sm, generation)
        assert row.state == "superseded"
        _assert_cleared(row)
    # The worker's token stays on the row but the row is no longer ``claimed``, so no fence
    # predicate can pass; the one-live-claim slot is free again.
    assert _gen(sm, leased).lease_token is not None


def test_an_official_result_is_never_touched(sm: sessionmaker[Session]) -> None:
    paper = Paper(sm)
    official = paper.generation(
        state="current", scope="complete", completeness_basis=None, evidence_version=None
    )
    official_publication = paper.publish(
        official,
        kind="official",
        scope="complete",
        authority="teacher_publish",
    )
    _set_switches(sm)
    result = _run(sm)
    assert (result.records, result.generations_withdrawn, result.publications_retired) == (0, 0, 0)
    assert _gen(sm, official).state == "current"
    assert _gen(sm, official).report is not None
    assert _pub(sm, official_publication).retired_at is None
    assert _switch(sm, repo.MAIN_SWITCH).pending_drain_epoch is None


def test_a_deleted_record_with_restorable_content_is_made_final(
    sm: sessionmaker[Session],
) -> None:
    """Retired by the owner's delete at stamp T with the lease at 3: restore could revive it."""
    up = OwnUpload(sm)
    generation = up.generation(state="current")
    restorable = up.publish(generation, reason="delete", lease=3)
    other = OwnUpload(sm)
    unlinked = other.publish(other.generation(state="current"), reason="unlink")
    stamp = _now()
    with sm.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == up.upload).values(deleted_at=stamp))
    _set_switches(sm)
    result = _run(sm)
    assert result.restorable_finalised == 1
    row = _pub(sm, restorable)
    assert (row.retire_reason, row.retired_lease) == ("shutdown", None)
    assert row.retired_at is not None
    assert _gen(sm, generation).state == "withdrawn"
    # A recipient revoked for another reason keeps that reason.
    assert _pub(sm, unlinked).retire_reason == "unlink"


def test_a_deleted_records_hidden_side_draft_is_withdrawn(sm: sessionmaker[Session]) -> None:
    up = OwnUpload(sm)
    side = up.generation(state="draft", lane="side")
    with sm.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == up.upload).values(deleted_at=_now()))
    _set_switches(sm)
    assert _run(sm).generations_withdrawn == 1
    assert _gen(sm, side).state == "withdrawn"


def test_a_main_drain_sweeps_every_format(sm: sessionmaker[Session]) -> None:
    theory = OwnUpload(sm).generation(state="draft", format="theory")
    mcq = OwnUpload(sm).generation(state="draft", format="mcq")
    unknown = OwnUpload(sm).generation(state="claimed", format=None)
    _set_switches(sm)
    _run(sm)
    assert [_gen(sm, g).state for g in (theory, mcq, unknown)] == [
        "withdrawn",
        "withdrawn",
        "superseded",
    ]


def test_an_mcq_drain_sweeps_mcq_and_undetermined_formats_never_theory(
    sm: sessionmaker[Session],
) -> None:
    theory = OwnUpload(sm)
    theory_gen = theory.generation(state="current", format="theory")
    theory_pub = theory.publish(theory_gen)
    theory_claim = Paper(sm).generation(state="claimed", format="theory")
    mcq = OwnUpload(sm)
    mcq_gen = mcq.generation(state="current", format="mcq")
    mcq_pub = mcq.publish(mcq_gen)
    unknown_claim = OwnUpload(sm).generation(state="claimed", format=None)
    _set_switches(sm, main=True, mcq=False)
    result = _run(sm, repo.MCQ_SWITCH)
    assert result.done
    assert (_gen(sm, mcq_gen).state, _pub(sm, mcq_pub).retire_reason) == ("withdrawn", "shutdown")
    assert _gen(sm, unknown_claim).state == "superseded"
    assert (_gen(sm, theory_gen).state, _pub(sm, theory_pub).retired_at) == ("current", None)
    assert _gen(sm, theory_claim).state == "claimed"
    assert _switch(sm, repo.MCQ_SWITCH).pending_drain_epoch is None
    assert _switch(sm, repo.MAIN_SWITCH).enabled


# --- the pending marker, batches and replay -----------------------------------


def test_a_finished_drain_clears_the_marker_and_the_switch_can_come_back_on(
    sm: sessionmaker[Session],
) -> None:
    OwnUpload(sm).generation(state="draft")
    _set_switches(sm, main_epoch=4)
    admin = _user(sm)
    with pytest.raises(repo.MissingPagesError) as before, sm.begin() as session:
        repo.switch_on(session, repo.MAIN_SWITCH, actor_id=admin, reason="r")
    assert before.value.code == "drain_pending"
    result = _run(sm, actor_id=admin)
    assert (result.done, result.epoch) == (True, 4)
    row = _switch(sm, repo.MAIN_SWITCH)
    assert (row.enabled, row.epoch, row.pending_drain_epoch, row.changed_by) == (
        False,
        4,
        None,
        admin,
    )
    with sm.begin() as session:
        assert repo.switch_on(session, repo.MAIN_SWITCH, actor_id=admin, reason="r").enabled


def test_a_partial_batch_keeps_the_marker_and_goes_in_record_order(
    sm: sessionmaker[Session],
) -> None:
    uploads = [OwnUpload(sm) for _ in range(6)]
    for up in uploads:
        up.generation(state="draft")
    _set_switches(sm)
    first = _run(sm, batch_size=3)
    assert (first.done, first.records, first.remaining) == (False, 3, 3)
    assert _switch(sm, repo.MAIN_SWITCH).pending_drain_epoch == 1  # persisted across batches
    swept = {
        up.upload for up in uploads if _gen(sm, _generation_of(sm, up.upload)).state == "withdrawn"
    }
    assert swept == set(sorted(up.upload for up in uploads)[:3])  # deterministic: lowest ids
    second = _run(sm, batch_size=3)
    assert (second.done, second.records, second.remaining) == (True, 3, 0)
    assert _switch(sm, repo.MAIN_SWITCH).pending_drain_epoch is None


def _generation_of(sm: sessionmaker[Session], upload: uuid.UUID) -> uuid.UUID:
    with sm() as session:
        return session.execute(
            sa.select(MarkingGeneration.id).where(MarkingGeneration.upload_id == upload)
        ).scalar_one()


def test_batches_visit_records_in_a_fixed_order(sm: sessionmaker[Session]) -> None:
    """One record per batch: teacher papers first, then uploads, each by id."""
    generations: dict[tuple[str, uuid.UUID], uuid.UUID] = {}
    for _ in range(3):
        paper = Paper(sm)
        generations[("teacher_paper", paper.paper)] = paper.generation(state="draft")
    for _ in range(4):
        up = OwnUpload(sm)
        generations[("upload", up.upload)] = up.generation(state="draft")
    _set_switches(sm)

    def withdrawn() -> set[tuple[str, uuid.UUID]]:
        return {k for k, g in generations.items() if _gen(sm, g).state == "withdrawn"}

    visited: list[tuple[str, uuid.UUID]] = []
    for _ in generations:
        before = withdrawn()
        with sm.begin() as session:
            # Make the planner hash the UNION (it sorts a small one by luck), so only the
            # statement's own ORDER BY can put the records in order.
            session.execute(sa.text("SET LOCAL enable_sort = off"))
            drain.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=1, batch_size=1)
        (record,) = withdrawn() - before
        visited.append(record)
    assert visited == sorted(generations)


def test_a_batch_that_is_rolled_back_changes_nothing_and_can_be_run_again(
    sm: sessionmaker[Session],
) -> None:
    """The drain never commits: an interrupted batch leaves rows and marker as they were."""
    up = OwnUpload(sm)
    generation = up.generation(state="current")
    live = up.publish(generation)
    _set_switches(sm)
    with sm() as session:
        assert drain.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=1).done
        session.rollback()
    assert _gen(sm, generation).state == "current"
    assert _pub(sm, live).retired_at is None
    assert _switch(sm, repo.MAIN_SWITCH).pending_drain_epoch == 1
    assert _run(sm).done
    assert _gen(sm, generation).state == "withdrawn"


def test_a_replayed_drain_is_a_no_op(sm: sessionmaker[Session]) -> None:
    up = OwnUpload(sm)
    up.publish(up.generation(state="current"))
    _set_switches(sm)
    first_admin, second_admin = _user(sm), _user(sm)
    first = _run(sm, actor_id=first_admin)
    assert (first.done, first.generations_withdrawn, first.publications_retired) == (True, 1, 1)
    again = _run(sm, actor_id=second_admin)
    assert (again.done, again.records, again.notices) == (True, 0, 0)
    assert (again.generations_withdrawn, again.publications_retired) == (0, 0)
    assert _switch(sm, repo.MAIN_SWITCH).changed_by == first_admin  # the replay wrote nothing


def test_a_drain_with_nothing_to_sweep_still_clears_the_marker(
    sm: sessionmaker[Session],
) -> None:
    _set_switches(sm)
    result = _run(sm)
    assert (result.done, result.records) == (True, 0)
    assert _switch(sm, repo.MAIN_SWITCH).pending_drain_epoch is None


@contextmanager
def _ended_rows_may_leak(sm: sessionmaker[Session]) -> Iterator[None]:
    """Drop the ``cleared`` constraint so a test can plant what it says cannot exist; restore it."""
    table = cast("sa.Table", MarkingGeneration.__table__)
    cleared = next(c for c in table.constraints if c.name == "ck_marking_generations_cleared")
    with sm.begin() as session:
        session.execute(sa.schema.DropConstraint(cleared))
    try:
        yield
    finally:
        with sm.begin() as session:
            session.execute(
                sa.update(MarkingGeneration)
                .where(MarkingGeneration.state == "held")
                .values(mark_scheme=sa.null())
            )
            session.execute(sa.schema.AddConstraint(cleared))


def _set_leak(sm: sessionmaker[Session], generation: uuid.UUID, *, leaked: bool) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(MarkingGeneration)
            .where(MarkingGeneration.id == generation)
            .values(mark_scheme={"leak": True} if leaked else sa.null())
        )


def test_an_ended_row_that_still_holds_content_blocks_the_drain(
    sm: sessionmaker[Session],
) -> None:
    """The ``cleared`` constraint says this cannot happen; the drain checks anyway (§6.2)."""
    up = OwnUpload(sm)
    live_generation = up.generation(state="current")
    live = up.publish(live_generation)
    held = Paper(sm).generation(state="held", hold_reason="gate_failed")
    _set_switches(sm)
    with _ended_rows_may_leak(sm):
        _set_leak(sm, held, leaked=True)
        with pytest.raises(drain.DrainBlockedError) as caught, sm.begin() as session:
            drain.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=1)
        assert caught.value.code == "drain_blocked"
        assert caught.value.blockers == 1
        assert _switch(sm, repo.MAIN_SWITCH).pending_drain_epoch == 1
        assert _pub(sm, live).retired_at is None  # blocked before it wrote anything
        assert _gen(sm, live_generation).state == "current"
        _set_leak(sm, held, leaked=False)  # the operator's repair
    assert _run(sm).done  # the same drain completes once the row is clean


def test_a_refused_batch_leaves_nothing_behind_even_when_the_caller_commits(
    sm: sessionmaker[Session],
) -> None:
    """M1: the refusal comes after the batch's writes; a caller that catches it and commits the
    outer transaction must not keep them (a half-drained record, a marker still pending)."""
    up = OwnUpload(sm)
    current = up.generation(state="current")
    live = up.publish(current)
    queued = OwnUpload(sm).generation(state="claimed")
    paper = Paper(sm).generation(state="draft")
    held = Paper(sm).generation(state="held", hold_reason="gate_failed")
    _set_switches(sm)
    with _ended_rows_may_leak(sm):
        _set_leak(sm, held, leaked=True)
        with sm.begin() as session, pytest.raises(drain.DrainBlockedError):
            drain.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=1)
        # the transaction above committed: nothing of the refused batch may be in it
        assert (_gen(sm, current).state, _gen(sm, queued).state, _gen(sm, paper).state) == (
            "current",
            "claimed",
            "draft",
        )
        assert _gen(sm, current).report is not None
        assert _pub(sm, live).retired_at is None
        assert _switch(sm, repo.MAIN_SWITCH).pending_drain_epoch == 1
        _set_leak(sm, held, leaked=False)
    assert _run(sm).done
    assert _gen(sm, current).state == "withdrawn"


# --- concurrency --------------------------------------------------------------


def test_the_drain_holds_the_switch_rows_until_it_commits(sm: sessionmaker[Session]) -> None:
    """A publish arriving mid-drain queues behind it, and is then refused ``feature_off``."""
    up = OwnUpload(sm)
    generation = up.generation(state="draft", flagged_leaf_ids=[])
    _set_switches(sm, main=False, mcq=True)
    outcome: list[str] = []

    def late_publish() -> None:
        with sm.begin() as session:
            try:
                up.publish_in(session, generation)
            except repo.MissingPagesError as refusal:
                outcome.append(refusal.code)

    with sm.begin() as session:
        drain.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=1)
        thread = threading.Thread(target=late_publish)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        assert not outcome
    thread.join(timeout=10)
    assert outcome == ["feature_off"]
    with sm() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(ResultPublication)) == 0


def test_an_mcq_drain_holds_both_switch_rows_against_a_theory_publish(
    sm: sessionmaker[Session],
) -> None:
    """Theory is untouched by an MCQ drain, but still queues for the switch rows it holds.

    The theory record is not one the drain locks, so the wait can only be at the switch rows.
    """
    theory = OwnUpload(sm)
    generation = theory.generation(state="draft", flagged_leaf_ids=[])
    _set_switches(sm, main=True, mcq=False, main_epoch=0)  # the draft was claimed in epoch 0
    for _ in range(2):  # two records to sweep, so a batch of one leaves the marker alone
        OwnUpload(sm).generation(state="draft", format="mcq")
    outcome: list[object] = []

    def theory_publish() -> None:
        with sm.begin() as session:
            outcome.append(theory.publish_in(session, generation))

    with sm.begin() as session:
        assert not drain.drain(session, repo.MCQ_SWITCH, actor_id=None, epoch=1, batch_size=1).done
        thread = threading.Thread(target=theory_publish)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        assert not outcome
    thread.join(timeout=10)
    assert len(outcome) == 1  # published: main is on and theory never reads the MCQ switch
    assert _gen(sm, generation).state == "current"


def test_a_publish_that_races_the_switch_off_is_swept_by_the_drain(
    sm: sessionmaker[Session],
) -> None:
    with sm.begin() as session:
        for name in (repo.MAIN_SWITCH, repo.MCQ_SWITCH):
            session.add(FeatureSwitch(name=name, enabled=True, epoch=0))
    up = OwnUpload(sm)
    generation = up.generation(state="draft", flagged_leaf_ids=[])
    admin = _user(sm)

    def off_then_drain() -> None:
        with sm.begin() as session:
            repo.switch_off(session, repo.MAIN_SWITCH, actor_id=admin, reason="r")
        _drain_all(sm)

    with sm.begin() as publisher:
        published = up.publish_in(publisher, generation)  # holds the switch rows shared
        thread = threading.Thread(target=off_then_drain)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)  # the switch-off waits for the publish to commit
    thread.join(timeout=10)
    assert published.publication is not None
    row = _pub(sm, published.publication.id)
    assert (row.retire_reason, row.retired_at is not None) == ("shutdown", True)
    assert _gen(sm, generation).state == "withdrawn"
    assert _switch(sm, repo.MAIN_SWITCH).pending_drain_epoch is None


@pytest.mark.parametrize("kind", ["upload", "teacher_paper"])
def test_the_drain_waits_for_a_delete_holding_the_record(
    sm: sessionmaker[Session], kind: str
) -> None:
    """Delete and restore take no switch lock (§4.1), so the record lock is what orders them."""
    if kind == "upload":
        up = OwnUpload(sm)
        record, generation = up.upload, up.generation(state="draft")
        lock = sa.text("SELECT id FROM uploads WHERE id = :id FOR UPDATE")
    else:
        paper = Paper(sm)
        record, generation = paper.paper, paper.generation(state="draft")
        lock = sa.text("SELECT id FROM teacher_papers WHERE id = :id FOR UPDATE")
    _set_switches(sm)
    done = threading.Event()

    def run_drain() -> None:
        _run(sm)
        done.set()

    with sm.begin() as deleter:
        deleter.execute(lock, {"id": record})
        thread = threading.Thread(target=run_drain)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        assert not done.is_set()
        assert _gen(sm, generation).state == "draft"
    thread.join(timeout=10)
    assert done.is_set()
    assert _gen(sm, generation).state == "withdrawn"


# --- the epoch a request names (M2) -------------------------------------------


def test_a_request_for_another_epoch_is_refused_and_changes_nothing(
    sm: sessionmaker[Session],
) -> None:
    up = OwnUpload(sm)
    generation = up.generation(state="current")
    live = up.publish(generation)
    _set_switches(sm, main_epoch=2)
    for stale in (1, 3):
        with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
            drain.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=stale)
        assert caught.value.code == "stale_drain"
        with pytest.raises(repo.MissingPagesError) as previewed, sm.begin() as session:
            drain.preview_drain(session, repo.MAIN_SWITCH, epoch=stale)
        assert previewed.value.code == "stale_drain"
    assert _gen(sm, generation).state == "current"
    assert _pub(sm, live).retired_at is None
    assert _switch(sm, repo.MAIN_SWITCH).pending_drain_epoch == 2
    assert _run(sm, epoch=2).done  # the epoch it is draining is the one that works


def test_a_batch_from_an_earlier_shutdown_cannot_act_on_the_next_one(
    sm: sessionmaker[Session],
) -> None:
    """Off, drained, on, then off again: what the admin previewed at epoch 1 is not epoch 2's."""
    admin = _user(sm)
    with sm.begin() as session:
        for name in (repo.MAIN_SWITCH, repo.MCQ_SWITCH):
            session.add(FeatureSwitch(name=name, enabled=True, epoch=0))
    with sm.begin() as session:
        repo.switch_off(session, repo.MAIN_SWITCH, actor_id=admin, reason="first")
    with sm.begin() as session:
        first = drain.preview_drain(session, repo.MAIN_SWITCH)
    assert (first.epoch, first.pending) == (1, True)
    assert _run(sm, epoch=first.epoch).done
    with sm.begin() as session:
        repo.switch_on(session, repo.MAIN_SWITCH, actor_id=admin, reason="back")
    up = OwnUpload(sm)
    generation = up.generation(state="current", main_epoch=1)
    with sm.begin() as session:
        repo.switch_off(session, repo.MAIN_SWITCH, actor_id=admin, reason="second")
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        drain.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=first.epoch)
    assert caught.value.code == "stale_drain"
    assert _gen(sm, generation).state == "current"
    with sm.begin() as session:
        second = drain.preview_drain(session, repo.MAIN_SWITCH)
    assert (second.epoch, second.pending) == (2, True)
    assert _run(sm, epoch=second.epoch).done
    assert _gen(sm, generation).state == "withdrawn"


def test_a_replay_of_a_finished_drain_names_the_epoch_it_finished(
    sm: sessionmaker[Session],
) -> None:
    _set_switches(sm, main_epoch=3)
    assert _run(sm, epoch=3).done
    assert _run(sm, epoch=3).done  # the marker is clear; the same epoch is a no-op replay
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        drain.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=2)
    assert caught.value.code == "stale_drain"
    with sm.begin() as session:
        assert drain.preview_drain(session, repo.MAIN_SWITCH).pending is False


def test_a_preview_only_shares_the_switch_rows(sm: sessionmaker[Session]) -> None:
    """No lock upgrade: two previews at once never wait on each other, so an admin screen that
    previews cannot deadlock with another that does."""
    _set_switches(sm)
    with sm.begin() as first:
        drain.preview_drain(first, repo.MAIN_SWITCH)
        with sm.begin() as second:
            second.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
            drain.preview_drain(second, repo.MAIN_SWITCH)


# --- giving the record back to ordinary work (I1) -----------------------------

STUDENT_STALE = timedelta(minutes=20)
PAPER_STALE = timedelta(minutes=15)


def _student_run(sm: sessionmaker[Session], up: OwnUpload) -> int:
    """The pinned student claim of the main lane: ``processing`` plus a progress attempt."""
    with sm.begin() as session:
        attempt = upload_repo.claim_run_in(session, up.upload, stale_after=STUDENT_STALE)
    assert attempt is not None
    return attempt


def _paper_repository(sm: sessionmaker[Session]) -> TeacherPaperRepository:
    return TeacherPaperRepository(sm, stale_after=PAPER_STALE)


def _paper_run(sm: sessionmaker[Session], paper: Paper) -> datetime:
    """The pinned teacher claim; returns the stamp (``run_started_at``) it set."""
    assert _paper_repository(sm).claim_run(paper.paper)
    return _paper_stamp(sm, paper.paper)


def _paper_stamp(sm: sessionmaker[Session], paper: uuid.UUID) -> datetime:
    with sm() as session:
        stamp = session.execute(
            sa.select(TeacherPaper.run_started_at).where(TeacherPaper.id == paper)
        ).scalar_one()
    assert stamp is not None
    return stamp


def _upload_status(sm: sessionmaker[Session], upload: uuid.UUID) -> UploadStatus:
    with sm() as session:
        return session.execute(
            sa.select(Upload.status)
            .where(Upload.id == upload)
            .execution_options(**{INCLUDE_DELETED: True})  # a deleted record's status is read too
        ).scalar_one()


def _paper_status(sm: sessionmaker[Session], paper: uuid.UUID) -> UploadStatus:
    with sm() as session:
        return session.execute(
            sa.select(TeacherPaper.status)
            .where(TeacherPaper.id == paper)
            .execution_options(**{INCLUDE_DELETED: True})
        ).scalar_one()


#: The public reason a released run shows; pinned as text because the UI shows it as written.
RELEASED_SENTENCE = (
    "This run was stopped because the feature was switched off. Mark it again to get results."
)


def _paper_error(sm: sessionmaker[Session], paper: uuid.UUID) -> str | None:
    with sm() as session:
        return session.execute(
            sa.select(TeacherPaper.error)
            .where(TeacherPaper.id == paper)
            .execution_options(**{INCLUDE_DELETED: True})
        ).scalar_one()


def _progress_error(sm: sessionmaker[Session], upload: uuid.UUID) -> str | None:
    with sm() as session:
        return session.execute(
            sa.select(MarkingProgress.error).where(MarkingProgress.paper_id == upload)
        ).scalar_one()


def _go_stale(sm: sessionmaker[Session], model: Any, record: uuid.UUID) -> None:
    """Age the run's clock past either stale window, so an ordinary claim may take it over."""
    with sm.begin() as session:
        session.execute(
            sa.update(model)
            .where(model.id == record)
            .values(updated_at=_now() - timedelta(hours=2))
        )


def _set_status(sm: sessionmaker[Session], model: Any, record: uuid.UUID, status: Any) -> None:
    with sm.begin() as session:
        session.execute(sa.update(model).where(model.id == record).values(status=status))


def test_a_superseded_main_claim_frees_its_upload_for_an_immediate_ordinary_retry(
    sm: sessionmaker[Session],
) -> None:
    up = OwnUpload(sm)
    attempt = _student_run(sm, up)
    generation = up.generation(state="claimed", run_attempt=attempt)
    repository = StudentUploadRepository(sm)
    assert repository.claim_run(up.upload, stale_after=STUDENT_STALE) is None  # held while live
    _set_switches(sm)
    result = _run(sm)
    assert (result.claims_superseded, result.runs_released) == (1, 1)
    assert _gen(sm, generation).state == "superseded"
    assert _upload_status(sm, up.upload) is UploadStatus.failed
    assert repository.claim_run(up.upload, stale_after=STUDENT_STALE) is not None
    # The worker of the retry starts its progress over: the next attempt, as a retry always got.
    assert MarkingProgressRepository(sm).reset(up.upload, owner_kind="student") == attempt + 1


def test_a_superseded_main_claim_frees_its_teacher_paper_for_an_immediate_ordinary_retry(
    sm: sessionmaker[Session],
) -> None:
    paper = Paper(sm)
    stamp = _paper_run(sm, paper)
    generation = paper.generation(state="claimed", run_stamp=stamp)
    assert not _paper_repository(sm).claim_run(paper.paper)  # held while live
    stamp = _paper_stamp(sm, paper.paper)
    _set_switches(sm)
    result = _run(sm)
    assert (result.claims_superseded, result.runs_released) == (1, 1)
    assert _gen(sm, generation).state == "superseded"
    assert _paper_status(sm, paper.paper) is UploadStatus.failed
    assert _paper_repository(sm).claim_run(paper.paper)
    assert _paper_stamp(sm, paper.paper) > stamp


def test_a_released_teacher_paper_carries_a_plain_reason_until_it_is_marked_again(
    sm: sessionmaker[Session],
) -> None:
    paper = Paper(sm)
    paper.generation(state="claimed", run_stamp=_paper_run(sm, paper))
    assert _paper_error(sm, paper.paper) is None
    _set_switches(sm)
    assert _run(sm).runs_released == 1
    assert _paper_error(sm, paper.paper) == RELEASED_SENTENCE
    assert _paper_repository(sm).claim_run(paper.paper)
    assert _paper_error(sm, paper.paper) is None


def test_a_released_upload_carries_a_plain_reason_on_its_progress_row_until_marked_again(
    sm: sessionmaker[Session],
) -> None:
    up = OwnUpload(sm)
    attempt = _student_run(sm, up)
    up.generation(state="claimed", run_attempt=attempt)
    assert _progress_error(sm, up.upload) is None
    _set_switches(sm)
    assert _run(sm).runs_released == 1
    assert _progress_error(sm, up.upload) == RELEASED_SENTENCE
    assert StudentUploadRepository(sm).claim_run(up.upload, stale_after=STUDENT_STALE) is not None
    # The worker of the new run starts its progress over: that is "marked again".
    assert MarkingProgressRepository(sm).reset(up.upload, owner_kind="student") == attempt + 1
    assert _progress_error(sm, up.upload) is None


def test_a_soft_deleted_processing_record_is_released_too(sm: sessionmaker[Session]) -> None:
    """On purpose: otherwise a later restore would bring back a record stuck in ``processing``
    that no run holds, and nothing could ever mark it again."""
    up = OwnUpload(sm)
    attempt = _student_run(sm, up)
    up.generation(state="claimed", run_attempt=attempt)
    paper = Paper(sm)
    paper.generation(state="claimed", run_stamp=_paper_run(sm, paper))
    now = _now()
    with sm.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == up.upload).values(deleted_at=now))
        session.execute(
            sa.update(TeacherPaper).where(TeacherPaper.id == paper.paper).values(deleted_at=now)
        )
    _set_switches(sm)
    result = _run(sm)
    assert (result.claims_superseded, result.runs_released) == (2, 2)
    assert _upload_status(sm, up.upload) is UploadStatus.failed
    assert _paper_status(sm, paper.paper) is UploadStatus.failed
    assert _progress_error(sm, up.upload) == RELEASED_SENTENCE
    assert _paper_error(sm, paper.paper) == RELEASED_SENTENCE


def test_a_superseded_side_claim_leaves_the_ordinary_runs_status_alone(
    sm: sessionmaker[Session],
) -> None:
    """A side claim never held the record's status (§4.1.1), whatever stamp or attempt it stored."""
    up = OwnUpload(sm)
    attempt = _student_run(sm, up)
    side_upload = up.generation(state="claimed", lane="side", run_attempt=attempt)
    paper = Paper(sm)
    stamp = _paper_run(sm, paper)
    side_paper = paper.generation(state="claimed", lane="side", run_stamp=stamp)
    _set_switches(sm)
    result = _run(sm)
    assert (result.claims_superseded, result.runs_released) == (2, 0)
    assert _gen(sm, side_upload).state == _gen(sm, side_paper).state == "superseded"
    assert _upload_status(sm, up.upload) is UploadStatus.processing
    assert _paper_status(sm, paper.paper) is UploadStatus.processing
    assert _paper_stamp(sm, paper.paper) == stamp
    assert _progress_error(sm, up.upload) is _paper_error(sm, paper.paper) is None
    # the ordinary runs are still live: an ordinary claim is still refused
    assert StudentUploadRepository(sm).claim_run(up.upload, stale_after=STUDENT_STALE) is None
    assert not _paper_repository(sm).claim_run(paper.paper)


def test_a_newer_ordinary_run_keeps_its_status_when_an_older_main_claim_is_superseded(
    sm: sessionmaker[Session],
) -> None:
    up = OwnUpload(sm)
    first_attempt = _student_run(sm, up)
    old_upload_claim = up.generation(state="claimed", run_attempt=first_attempt)
    _go_stale(sm, Upload, up.upload)
    assert _student_run(sm, up) == first_attempt + 1  # an ordinary claim takes the stale run over
    paper = Paper(sm)
    first_stamp = _paper_run(sm, paper)
    old_paper_claim = paper.generation(state="claimed", run_stamp=first_stamp)
    _go_stale(sm, TeacherPaper, paper.paper)
    assert _paper_repository(sm).claim_run(paper.paper)
    second_stamp = _paper_stamp(sm, paper.paper)
    assert second_stamp != first_stamp
    _set_switches(sm)
    result = _run(sm)
    assert (result.claims_superseded, result.runs_released) == (2, 0)
    assert _gen(sm, old_upload_claim).state == _gen(sm, old_paper_claim).state == "superseded"
    assert _upload_status(sm, up.upload) is UploadStatus.processing
    assert _paper_status(sm, paper.paper) is UploadStatus.processing
    assert _paper_stamp(sm, paper.paper) == second_stamp
    assert _progress_error(sm, up.upload) is _paper_error(sm, paper.paper) is None


def test_a_finished_ordinary_run_keeps_its_result_status(sm: sessionmaker[Session]) -> None:
    up = OwnUpload(sm)
    attempt = _student_run(sm, up)
    up.generation(state="claimed", run_attempt=attempt)
    _set_status(sm, Upload, up.upload, UploadStatus.complete)
    paper = Paper(sm)
    stamp = _paper_run(sm, paper)
    paper.generation(state="claimed", run_stamp=stamp)
    _set_status(sm, TeacherPaper, paper.paper, UploadStatus.complete)
    _set_switches(sm)
    result = _run(sm)
    assert (result.claims_superseded, result.runs_released) == (2, 0)
    assert _upload_status(sm, up.upload) is UploadStatus.complete
    assert _paper_status(sm, paper.paper) is UploadStatus.complete
    assert _progress_error(sm, up.upload) is _paper_error(sm, paper.paper) is None


def test_an_mcq_drain_leaves_a_theory_claim_and_its_processing_record_alone(
    sm: sessionmaker[Session],
) -> None:
    theory = OwnUpload(sm)
    theory_attempt = _student_run(sm, theory)
    theory_claim = theory.generation(state="claimed", run_attempt=theory_attempt, format="theory")
    mcq = OwnUpload(sm)
    mcq_attempt = _student_run(sm, mcq)
    mcq_claim = mcq.generation(state="claimed", run_attempt=mcq_attempt, format="mcq")
    _set_switches(sm, main=True, mcq=False)
    result = _run(sm, repo.MCQ_SWITCH)
    assert (result.claims_superseded, result.runs_released) == (1, 1)
    assert _gen(sm, mcq_claim).state == "superseded"
    assert _upload_status(sm, mcq.upload) is UploadStatus.failed
    assert _gen(sm, theory_claim).state == "claimed"
    assert _upload_status(sm, theory.upload) is UploadStatus.processing


def test_the_drain_takes_a_student_uploads_progress_row_before_the_upload(
    sm: sessionmaker[Session],
) -> None:
    """§4.1: progress, then upload, the order the pinned claim takes. Holding the progress row
    makes the drain wait there while it holds nothing of the upload; a drain that locked the
    upload first would be holding it, and the claim's next step would deadlock against it."""
    up = OwnUpload(sm)
    attempt = _student_run(sm, up)
    generation = up.generation(state="claimed", run_attempt=attempt)
    _set_switches(sm)
    done = threading.Event()

    def run_drain() -> None:
        _run(sm)
        done.set()

    with sm.begin() as claimer:
        claimer.execute(
            sa.select(MarkingProgress.paper_id)
            .where(MarkingProgress.paper_id == up.upload)
            .with_for_update()
        )
        thread = threading.Thread(target=run_drain)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        assert not done.is_set()
        claimer.execute(
            sa.text("SELECT id FROM uploads WHERE id = :id FOR UPDATE NOWAIT"), {"id": up.upload}
        )
    thread.join(timeout=10)
    assert done.is_set()
    assert _gen(sm, generation).state == "superseded"


def test_the_drain_takes_a_teacher_papers_batch_row_before_the_paper(
    sm: sessionmaker[Session],
) -> None:
    teacher = _user(sm, Role.teacher)
    batch = uuid.uuid4()
    with sm.begin() as session:
        session.add(TeacherUploadBatch(id=batch, uploaded_by=teacher))
    paper = seed_teacher_paper(sm, teacher, batch_id=batch)
    generation = _generation(sm, paper=paper, state="draft")
    _set_switches(sm)
    done = threading.Event()

    def run_drain() -> None:
        _run(sm)
        done.set()

    with sm.begin() as holder:
        holder.execute(
            sa.select(TeacherUploadBatch.id).where(TeacherUploadBatch.id == batch).with_for_update()
        )
        thread = threading.Thread(target=run_drain)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        assert not done.is_set()
        holder.execute(
            sa.text("SELECT id FROM teacher_papers WHERE id = :id FOR UPDATE NOWAIT"),
            {"id": paper},
        )
    thread.join(timeout=10)
    assert done.is_set()
    assert _gen(sm, generation).state == "withdrawn"


# --- scheme copies: kept, with a retention clock (owner decision of 2026-12-04) -----------------


def _version(sm: sessionmaker[Session], version: uuid.UUID) -> UploadSchemeVersion:
    with sm() as session:
        return session.execute(
            sa.select(UploadSchemeVersion).where(UploadSchemeVersion.id == version)
        ).scalar_one()


def _version_state(
    sm: sessionmaker[Session], version: uuid.UUID
) -> tuple[dict[str, object] | None, bool, str, int]:
    row = _version(sm, version)
    return (row.scheme, row.retired_at is None, row.scheme_sha256, row.version)


@pytest.mark.parametrize("switch", [repo.MAIN_SWITCH, repo.MCQ_SWITCH])
def test_the_drain_keeps_every_scheme_copy_and_its_live_slot(
    sm: sessionmaker[Session], switch: str
) -> None:
    """The drain never erases a copy: the thirty-day job does, later (``test_scheme_retention``).

    Withdrawn material keeps pointing at its copy, a theory generation that survives an MCQ drain
    keeps its copy, and the live slot stays taken. Nothing is emptied or retired, so a rerun that
    still needs a copy can read it for thirty days. (The clock is the next tests'.)
    """
    up = OwnUpload(sm)
    up.generation(state="draft", number=1, format="mcq")
    shared = _scheme_version(sm, up.upload)
    up.generation(state="current", number=2, format="theory", scheme_version_id=shared)
    lone = OwnUpload(sm)
    lone.generation(state="draft", format="mcq")
    only_withdrawn = _scheme_version(sm, lone.upload)
    orphan = OwnUpload(sm)
    orphan_version = _scheme_version(sm, orphan.upload)  # nothing points at it
    _set_switches(sm, main=switch == repo.MCQ_SWITCH, mcq=False)
    before = {v: _version_state(sm, v) for v in (shared, only_withdrawn, orphan_version)}
    assert all(state[0] == {"questions": []} and state[1] for state in before.values())
    result = _run(sm, switch)
    assert result.done
    assert {v: _version_state(sm, v) for v in before} == before


def _clock(sm: sessionmaker[Session], version: uuid.UUID) -> datetime | None:
    return _version(sm, version).unused_since


@pytest.mark.parametrize("switch", [repo.MAIN_SWITCH, repo.MCQ_SWITCH])
def test_the_drain_starts_the_retention_clock_on_a_copy_no_live_work_uses_any_more(
    sm: sessionmaker[Session], switch: str
) -> None:
    """A copy only drained work used is marked; one a surviving generation uses is not.

    The MCQ drain leaves the theory ``current`` generation, so the copy it shares with the
    withdrawn MCQ draft keeps no clock; the main drain withdraws that one too, and the copy is
    marked. A copy nothing ever pointed at is not the drain's business.
    """
    up = OwnUpload(sm)
    up.generation(state="draft", number=1, format="mcq")
    shared = _scheme_version(sm, up.upload)
    up.generation(state="current", number=2, format="theory", scheme_version_id=shared)
    lone = OwnUpload(sm)
    lone.generation(state="draft", format="mcq")
    only_withdrawn = _scheme_version(sm, lone.upload)
    orphan = OwnUpload(sm)
    orphan_version = _scheme_version(sm, orphan.upload)  # nothing points at it
    _set_switches(sm, main=switch == repo.MCQ_SWITCH, mcq=False)
    assert {_clock(sm, v) for v in (shared, only_withdrawn, orphan_version)} == {None}
    before = datetime.now(UTC)

    assert _run(sm, switch).done

    started = _clock(sm, only_withdrawn)
    assert started is not None
    assert before <= started <= datetime.now(UTC)
    assert (_clock(sm, shared) is None) == (switch == repo.MCQ_SWITCH)
    assert _clock(sm, orphan_version) is None


def test_a_superseded_claim_lets_go_of_its_scheme_copy_too(sm: sessionmaker[Session]) -> None:
    up = OwnUpload(sm)
    version = _scheme_version(sm, up.upload)
    up.generation(state="claimed", scheme_version_id=version)
    _set_switches(sm)

    assert _run(sm).done

    assert _clock(sm, version) is not None


def test_a_replayed_drain_does_not_move_a_running_clock(sm: sessionmaker[Session]) -> None:
    up = OwnUpload(sm)
    up.generation(state="draft")
    version = _scheme_version(sm, up.upload)
    _set_switches(sm)
    assert _run(sm).done
    started = _clock(sm, version)
    assert started is not None

    assert _run(sm).done  # the replay of a finished drain

    assert _clock(sm, version) == started


def test_a_copy_reused_after_the_drain_loses_its_clock_and_gets_a_new_one_next_drain(
    sm: sessionmaker[Session],
) -> None:
    up = OwnUpload(sm)
    up.generation(state="draft", number=1)
    version = _scheme_version(sm, up.upload)
    _set_switches(sm)
    assert _run(sm).done
    first = _clock(sm, version)
    assert first is not None

    with sm.begin() as session:
        stored = session.get(UploadSchemeVersion, version)
        assert stored is not None
        reused = retention.find_reusable_scheme(
            session,
            up.upload,
            "rev-1",
            source_kind=stored.source_kind,
            input_identity=stored.input_identity,
        )
        assert reused is not None
        assert reused.id == version
    assert _clock(sm, version) is None
    up.generation(state="current", number=2, scheme_version_id=version)

    _set_switches(sm, main_epoch=2, mcq_epoch=2)  # switched off again
    assert _run(sm).done

    second = _clock(sm, version)
    assert second is not None
    assert second > first


def test_the_drain_takes_the_scheme_row_after_the_records_own_locks(
    sm: sessionmaker[Session],
) -> None:
    """The version row is the last lock (§4.1 order, then the copy): a drain waiting for it already
    holds the upload, so a claim path that reuses a copy must take the record first, as here."""
    up = OwnUpload(sm)
    generation = up.generation(state="draft")
    version = _scheme_version(sm, up.upload)
    _set_switches(sm)
    done = threading.Event()

    def run_drain() -> None:
        _run(sm)
        done.set()

    with sm.begin() as holder:
        holder.execute(
            sa.text("SELECT id FROM upload_scheme_versions WHERE id = :id FOR NO KEY UPDATE"),
            {"id": version},
        )
        thread = threading.Thread(target=run_drain)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        assert not done.is_set()
        with pytest.raises(OperationalError), holder.begin_nested():
            holder.execute(
                sa.text("SELECT id FROM uploads WHERE id = :id FOR UPDATE NOWAIT"),
                {"id": up.upload},
            )
    thread.join(timeout=10)
    assert done.is_set()
    assert _gen(sm, generation).state == "withdrawn"
    assert _clock(sm, version) is not None


# --- notices, mail and the preview --------------------------------------------


def _all_off(sm: sessionmaker[Session], user: uuid.UUID) -> None:
    flags = {
        c.name: False
        for c in NotificationPreference.__table__.columns
        if isinstance(c.type, sa.Boolean)
    }
    assert flags
    with sm.begin() as session:
        session.add(NotificationPreference(user_id=user, **flags))


def _notice(
    sm: sessionmaker[Session], kind: drain.RecordKind, record: uuid.UUID, user: uuid.UUID
) -> drain.Notice | None:
    with sm() as session:
        return drain.shutdown_notice(session, record_kind=kind, record_id=record, user_id=user)


@pytest.fixture
def delivery_built(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend D4's teacher-to-student delivery exists, to prove the rule that is waiting for it."""
    monkeypatch.setattr(drain, "TEACHER_STUDENT_DELIVERY", True)


def test_the_uploader_of_a_record_is_told_on_it(sm: sessionmaker[Session]) -> None:
    up = OwnUpload(sm)
    up.publish(up.generation(state="current"))
    paper = Paper(sm)
    paper.generation(state="current")
    _set_switches(sm)
    _run(sm)
    assert _notice(sm, "upload", up.upload, up.owner) == drain.Notice(
        "upload", up.upload, up.owner, "owner"
    )
    assert _notice(sm, "teacher_paper", paper.paper, paper.teacher) == drain.Notice(
        "teacher_paper", paper.paper, paper.teacher, "owner"
    )
    stranger = _user(sm)
    assert _notice(sm, "upload", up.upload, stranger) is None
    assert _notice(sm, "teacher_paper", paper.paper, stranger) is None
    assert _notice(sm, "upload", paper.paper, up.owner) is None  # a record of the other kind


def test_a_teacher_papers_student_is_told_nothing_while_delivery_is_off(
    sm: sessionmaker[Session],
) -> None:
    """Fail closed: teacher-to-student delivery is D4 and not built, so a stored publication
    naming the paper's student grants nothing."""
    assert drain.TEACHER_STUDENT_DELIVERY is False
    paper = Paper(sm)
    paper.publish(paper.generation(state="current"))
    _set_switches(sm)
    with sm.begin() as session:
        assert drain.preview_drain(session, repo.MAIN_SWITCH).notices == (
            drain.Notice("teacher_paper", paper.paper, paper.teacher, "owner"),
        )
    _run(sm)
    assert paper.student is not None
    assert _notice(sm, "teacher_paper", paper.paper, paper.student) is None
    assert _notice(sm, "teacher_paper", paper.paper, paper.teacher) is not None


@pytest.mark.usefixtures("delivery_built")
def test_a_teacher_papers_current_student_is_told_once_delivery_exists(
    sm: sessionmaker[Session],
) -> None:
    paper = Paper(sm)
    paper.publish(paper.generation(state="current"))
    _set_switches(sm)
    _run(sm)
    assert paper.student is not None
    assert _notice(sm, "teacher_paper", paper.paper, paper.student) == drain.Notice(
        "teacher_paper", paper.paper, paper.student, "student"
    )


@pytest.mark.usefixtures("delivery_built")
def test_a_recipient_revoked_after_the_drain_is_no_longer_told(sm: sessionmaker[Session]) -> None:
    """The publication keeps the old student's id forever; only the paper's own link grants."""
    paper = Paper(sm)
    paper.publish(paper.generation(state="current"))
    _set_switches(sm)
    _run(sm)
    old = paper.student
    assert old is not None
    assert _notice(sm, "teacher_paper", paper.paper, old) is not None
    new = _user(sm)
    for linked in (new, None):  # relinked to someone else, then unlinked
        with sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == paper.paper)
                .values(student_id=linked)
            )
        assert _notice(sm, "teacher_paper", paper.paper, old) is None
        assert _notice(sm, "teacher_paper", paper.paper, new) is None  # never delivered to them
    assert _notice(sm, "teacher_paper", paper.paper, paper.teacher) is not None


@pytest.mark.usefixtures("delivery_built")
def test_a_recipient_revoked_before_the_drain_is_not_told(sm: sessionmaker[Session]) -> None:
    paper = Paper(sm)
    paper.publish(paper.generation(state="current"), reason="unlink")
    _set_switches(sm)
    _run(sm)
    assert paper.student is not None
    assert _notice(sm, "teacher_paper", paper.paper, paper.student) is None
    assert _notice(sm, "teacher_paper", paper.paper, paper.teacher) is not None


@pytest.mark.usefixtures("delivery_built")
def test_an_uploader_only_result_tells_the_uploader_and_nobody_else(
    sm: sessionmaker[Session],
) -> None:
    paper = Paper(sm)  # linked, but the result was never delivered: no publication
    paper.generation(state="current")
    _set_switches(sm)
    _run(sm)
    assert _notice(sm, "teacher_paper", paper.paper, paper.teacher) is not None
    assert paper.student is not None
    assert _notice(sm, "teacher_paper", paper.paper, paper.student) is None


@pytest.mark.usefixtures("delivery_built")
def test_a_side_draft_tells_only_its_owner(sm: sessionmaker[Session]) -> None:
    paper = Paper(sm)
    paper.generation(state="draft", lane="side")
    up = OwnUpload(sm)
    up.generation(state="draft", lane="side")
    _set_switches(sm)
    _run(sm)
    notice = _notice(sm, "teacher_paper", paper.paper, paper.teacher)
    assert notice is not None
    assert notice.role == "owner"
    assert paper.student is not None
    assert _notice(sm, "teacher_paper", paper.paper, paper.student) is None
    owner_notice = _notice(sm, "upload", up.upload, up.owner)
    assert owner_notice is not None
    assert owner_notice.role == "owner"


@pytest.mark.parametrize("deleted_before_drain", [True, False])
@pytest.mark.parametrize("kind", ["upload", "teacher_paper"])
def test_a_deleted_record_has_no_notice_and_a_restored_one_has_it_again(
    sm: sessionmaker[Session], kind: drain.RecordKind, deleted_before_drain: bool
) -> None:
    """Delete hides the record and so its notice; the evidence is kept and restore cannot revive
    the content, so the notice returns with the record."""
    model: Any
    if kind == "upload":
        up = OwnUpload(sm)
        record, owner, model = up.upload, up.owner, Upload
        up.publish(up.generation(state="current"), reason="delete", lease=3)
    else:
        paper = Paper(sm, linked=False)
        record, owner, model = paper.paper, paper.teacher, TeacherPaper
        paper.generation(state="current")

    def set_deleted(at: datetime | None) -> None:
        with sm.begin() as session:
            session.execute(sa.update(model).where(model.id == record).values(deleted_at=at))

    if deleted_before_drain:
        set_deleted(_now())
    _set_switches(sm)
    with sm.begin() as session:
        previewed = drain.preview_drain(session, repo.MAIN_SWITCH).notices
    assert bool(previewed) is (not deleted_before_drain)  # the preview tells who will see one now
    _run(sm)
    if deleted_before_drain:
        assert _notice(sm, kind, record, owner) is None
        set_deleted(None)  # restored
    else:
        assert _notice(sm, kind, record, owner) is not None
        set_deleted(_now())
        assert _notice(sm, kind, record, owner) is None
        set_deleted(None)
    notice = _notice(sm, kind, record, owner)
    assert notice == drain.Notice(kind, record, owner, "owner")


def test_a_notice_for_an_unknown_kind_of_record_is_refused(sm: sessionmaker[Session]) -> None:
    with pytest.raises(ValueError, match="unknown record kind"), sm() as session:
        drain.shutdown_notice(
            session,
            record_kind=cast("drain.RecordKind", "attempt"),
            record_id=uuid.uuid4(),
            user_id=uuid.uuid4(),
        )


def test_a_claim_that_never_showed_anything_tells_nobody(sm: sessionmaker[Session]) -> None:
    up = OwnUpload(sm)
    up.generation(state="claimed")
    _set_switches(sm)
    _run(sm)
    assert _notice(sm, "upload", up.upload, up.owner) is None


def test_a_notice_cannot_be_switched_off_and_the_drain_writes_no_mail(
    sm: sessionmaker[Session],
) -> None:
    up = OwnUpload(sm)
    up.publish(up.generation(state="current"))
    _all_off(sm, up.owner)
    _set_switches(sm)
    with sm() as session:
        before = (
            session.scalar(sa.select(sa.func.count()).select_from(EmailOutbox)),
            session.scalar(sa.select(sa.func.count()).select_from(Notification)),
        )
    _run(sm)
    assert _notice(sm, "upload", up.upload, up.owner) is not None  # visible with every type off
    with sm() as session:
        after = (
            session.scalar(sa.select(sa.func.count()).select_from(EmailOutbox)),
            session.scalar(sa.select(sa.func.count()).select_from(Notification)),
        )
    assert after == before  # no outbox row (no withdrawal email), no notification row


@pytest.mark.parametrize("delivery", [False, True])
def test_the_preview_counts_what_the_drain_leaves(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, delivery: bool
) -> None:
    monkeypatch.setattr(drain, "TEACHER_STUDENT_DELIVERY", delivery)
    up = OwnUpload(sm)  # a live result
    up.publish(up.generation(state="current"))
    uploader_only = Paper(sm)  # an uploader-only result
    uploader_only.generation(state="current")
    delivered = Paper(sm)  # delivered to its student
    delivered.publish(delivered.generation(state="current"))
    revoked = Paper(sm)  # delivered, then revoked
    revoked.publish(revoked.generation(state="current"), reason="unlink")
    side = OwnUpload(sm)  # a side draft
    side.generation(state="draft", lane="side")
    claim = OwnUpload(sm)  # a claim that showed nothing
    claim.generation(state="claimed")
    deleted = OwnUpload(sm)  # deleted and restorable: nobody can see its notice until restored
    deleted.publish(deleted.generation(state="current"), reason="delete", lease=2)
    with sm.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == deleted.upload).values(deleted_at=_now())
        )
    records: list[tuple[drain.RecordKind, uuid.UUID, list[uuid.UUID]]] = [
        ("upload", up.upload, [up.owner]),
        ("upload", side.upload, [side.owner]),
        ("upload", claim.upload, [claim.owner]),
        ("upload", deleted.upload, [deleted.owner]),
    ]
    for paper in (uploader_only, delivered, revoked):
        assert paper.student is not None
        records.append(("teacher_paper", paper.paper, [paper.teacher, paper.student]))
    _set_switches(sm)

    with sm.begin() as session:
        preview = drain.preview_drain(session, repo.MAIN_SWITCH)
    assert (preview.live_publications, preview.restorable_publications) == (2, 1)
    assert (preview.generations_to_withdraw, preview.claims_to_supersede) == (6, 1)
    assert (preview.records, preview.blockers) == (7, 0)
    assert (preview.epoch, preview.pending) == (1, True)
    with sm() as session:  # previewing writes nothing
        assert (
            session.scalar(
                sa.select(sa.func.count())
                .select_from(MarkingGeneration)
                .where(MarkingGeneration.state == "withdrawn")
            )
            == 0
        )
    assert _switch(sm, repo.MAIN_SWITCH).pending_drain_epoch == 1

    written = sum(r.notices for r in _drain_all(sm))
    derived = {
        (kind, record, person, notice.role)
        for kind, record, people in records
        for person in people
        if (notice := _notice(sm, kind, record, person)) is not None
    }
    expected = 6 if delivery else 5  # the delivered paper's student only once delivery exists
    assert len(preview.notices) == written == len(derived) == expected
    assert {(n.record_kind, n.record_id, n.user_id, n.role) for n in preview.notices} == derived


def test_a_notice_carries_no_marks_or_answers() -> None:
    assert set(drain.Notice.__dataclass_fields__) == {"record_kind", "record_id", "user_id", "role"}
