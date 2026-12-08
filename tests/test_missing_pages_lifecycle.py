"""Missing pages B8 slice 3: the generation lifecycle (design v17 §4.1, §4.1.1, §2.2, §2.3).

``lemely.db.missing_pages_lifecycle`` owns what happens to a ``claimed`` generation after it is
inserted: the one worker that acquires it, the write fence every worker write passes, the lease
renewals, the expiry that turns a dead or never-started claim into ``failed``
(``worker_lost`` / ``queue_expired``), the 24-hour bound and the no-relabel check. The claim entry
itself waits for slice 2's ``claim_run_in``.

Each rule has a test that goes red without it. Races use two real connections; the database is one
throwaway per module, built from ``Base.metadata`` (the migration's own tests prove the schema
matches it). Seeds take their times from the database clock, never the test host's.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db import missing_pages_lifecycle as life
from lemely.db import missing_pages_repo as repo
from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.missing_pages import FeatureSwitch, MarkingGeneration, UploadSchemeVersion
from lemely.db.models.teacher_papers import TeacherPaper
from tests.ci_gate import require_or_fail_in_ci
from tests.marking_fixtures import (
    seed_teacher_paper,
    seed_upload,
    seed_user,
    wait_for_lock_waiters,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

import_all_models()

DT = sa.DateTime(timezone=True)
PHOTOS = "scan.pdf"  # what the seeded records report as their photos (original_filename)
PAPER = "0580/42/MJ24"
CLAIM = life.make_claim_identity(PHOTOS, PAPER)
STAMP = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
PARTIAL_OR_UNKNOWN = ["partial", "unverified_completeness"]  # the scopes that fail the record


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
    dbname = f"lemely_s3_{uuid.uuid4().hex[:12]}"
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


def _set_switches(
    sm: sessionmaker[Session],
    *,
    main: bool | None = True,
    mcq: bool | None = True,
    main_epoch: int = 0,
    mcq_epoch: int = 0,
) -> None:
    """Make the two switch rows exactly this (``None`` removes the row, which fails closed)."""
    with sm.begin() as session:
        session.execute(sa.delete(FeatureSwitch))
        for name, enabled, epoch in (
            (repo.MAIN_SWITCH, main, main_epoch),
            (repo.MCQ_SWITCH, mcq, mcq_epoch),
        ):
            if enabled is not None:
                session.add(
                    FeatureSwitch(
                        name=name,
                        enabled=enabled,
                        epoch=epoch,
                        pending_drain_epoch=None if enabled else epoch,
                    )
                )


@pytest.fixture
def switches_on(sm: sessionmaker[Session]) -> Iterator[None]:
    _set_switches(sm)
    yield
    _set_switches(sm, main=False, mcq=False)


def _clock(offset: timedelta = timedelta(0)) -> Any:
    """The database clock plus ``offset``, as an expression a seed can store."""
    return sa.func.clock_timestamp(type_=DT) + offset


def _claim(
    sm: sessionmaker[Session],
    *,
    upload: uuid.UUID | None = None,
    paper: uuid.UUID | None = None,
    run_attempt: int = 0,
    run_stamp: datetime = STAMP,
    state: str = "claimed",
    number: int = 1,
    lane: str = "main",
    expires: timedelta = timedelta(minutes=10),
    acquired_ago: timedelta | None = None,
    stage: str | None = None,
    basis: str | None = None,
    evidence: str | None = None,
    claim: str = CLAIM,
    input_revision: str | None = None,
    **extra: Any,
) -> uuid.UUID:
    """A generation that has not produced a result: ``claimed`` or ended without one.

    ``acquired_ago`` makes it acquired (a token, acquired that long ago); ``stage`` is the last
    committed progress stage. A ``claimed`` row carries its stage in ``progress``; an ended row
    holds no content, so it takes none.
    """
    values: dict[str, Any] = {
        "generation": number,
        "lane": lane,
        "scope": "partial",
        "state": state,
        "claim_identity": claim,
        "consent_at": _clock(),
        "main_epoch": 0,
        "mcq_epoch": 0,
        "format": "theory",
        "lease_expires_at": _clock(expires),
        "input_revision": input_revision,
        "completeness_basis": basis,
        "evidence_version": evidence,
    }
    if upload is not None:
        values.update(upload_id=upload, run_attempt=run_attempt)
    else:
        values.update(teacher_paper_id=paper, run_stamp=run_stamp)
    if acquired_ago is not None:
        values.update(lease_token=uuid.uuid4(), lease_acquired_at=_clock(-acquired_ago))
    if stage is not None and state == "claimed":
        values["progress"] = {"stage": stage}
    values.update(extra)
    with sm.begin() as session:
        row = MarkingGeneration(**values)
        session.add(row)
        session.flush()
        return row.id


def _row(sm: sessionmaker[Session], generation: uuid.UUID) -> MarkingGeneration:
    with sm() as session:
        return session.execute(
            sa.select(MarkingGeneration).where(MarkingGeneration.id == generation)
        ).scalar_one()


def _inputs(record: Upload | TeacherPaper) -> life.CurrentInputs:
    """The record's photos as seen now: its file name, which the seeds fix at ``scan.pdf``."""
    return life.CurrentInputs(photos=record.original_filename or "")


class Run:
    """One record a generation can run on; the two kinds share this interface."""

    kind: str
    sm: sessionmaker[Session]
    ids: dict[str, uuid.UUID]

    def claim(self, **kw: Any) -> uuid.UUID:
        raise NotImplementedError

    def advance_official(self) -> None:
        """An ordinary run takes the record over: the stamp or the attempt moves."""
        raise NotImplementedError

    def delete(self) -> None:
        raise NotImplementedError

    def status(self) -> UploadStatus:
        raise NotImplementedError

    def lock_row(self, session: Session, *, nowait: bool = False) -> None:
        """Lock the record row alone, as a competing writer does (``nowait``: raise if held)."""
        raise NotImplementedError

    def publisher(self) -> dict[str, Any]:
        """Who publishes this record's result, and to whom, as ``publish_in`` takes it."""
        raise NotImplementedError

    def rename_photos(self, name: str) -> None:
        raise NotImplementedError

    def set_updated_at(self, offset: timedelta) -> None:
        raise NotImplementedError

    def updated_at(self) -> datetime:
        raise NotImplementedError


class StudentRun(Run):
    kind = "student"

    def __init__(
        self,
        sm: sessionmaker[Session],
        *,
        attempt: int = 0,
        status: UploadStatus = UploadStatus.processing,
    ) -> None:
        self.sm = sm
        owner = seed_user(sm, Role.student)
        self.owner = owner
        self.upload = seed_upload(sm, owner, status=status)
        self.ids = {"upload_id": self.upload}
        self.attempt = attempt
        if attempt:
            with sm.begin() as session:
                session.add(MarkingProgress(paper_id=self.upload, owner_kind="student"))
                session.flush()
                session.execute(
                    sa.update(MarkingProgress)
                    .where(MarkingProgress.paper_id == self.upload)
                    .values(attempt=attempt)
                )

    def claim(self, **kw: Any) -> uuid.UUID:
        kw.setdefault("run_attempt", self.attempt)
        return _claim(self.sm, upload=self.upload, **kw)

    def advance_official(self) -> None:
        with self.sm.begin() as session:
            if session.get(MarkingProgress, self.upload) is None:
                session.add(MarkingProgress(paper_id=self.upload, owner_kind="student"))
                session.flush()
            session.execute(
                sa.update(MarkingProgress)
                .where(MarkingProgress.paper_id == self.upload)
                .values(attempt=MarkingProgress.attempt + 1)
            )

    def delete(self) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(Upload).where(Upload.id == self.upload).values(deleted_at=_clock())
            )

    def status(self) -> UploadStatus:
        with self.sm() as session:
            return session.execute(
                sa.select(Upload.status).where(Upload.id == self.upload)
            ).scalar_one()

    def lock_row(self, session: Session, *, nowait: bool = False) -> None:
        session.execute(
            sa.select(Upload.id).where(Upload.id == self.upload).with_for_update(nowait=nowait)
        )

    def publisher(self) -> dict[str, Any]:
        return {
            "student_id": self.owner,
            "actor_id": self.owner,
            "authority": "owner_consent",
        }

    def scheme_version(self) -> uuid.UUID:
        """The upload's scheme version, which a readable student generation must name."""
        with self.sm.begin() as session:
            row = UploadSchemeVersion(
                upload_id=self.upload,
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

    def rename_photos(self, name: str) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(Upload).where(Upload.id == self.upload).values(original_filename=name)
            )

    def set_updated_at(self, offset: timedelta) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(Upload).where(Upload.id == self.upload).values(updated_at=_clock(offset))
            )

    def updated_at(self) -> datetime:
        with self.sm() as session:
            return session.execute(
                sa.select(Upload.updated_at).where(Upload.id == self.upload)
            ).scalar_one()


class TeacherRun(Run):
    kind = "teacher"

    def __init__(
        self, sm: sessionmaker[Session], *, status: UploadStatus = UploadStatus.processing
    ) -> None:
        self.sm = sm
        teacher = seed_user(sm, Role.teacher)
        self.teacher = teacher
        self.paper = seed_teacher_paper(sm, teacher, status=status, run_started_at=STAMP)
        self.ids = {"paper_id": self.paper}

    def claim(self, **kw: Any) -> uuid.UUID:
        return _claim(self.sm, paper=self.paper, **kw)

    def advance_official(self) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == self.paper)
                .values(run_started_at=STAMP + timedelta(minutes=1))
            )

    def delete(self) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == self.paper)
                .values(deleted_at=_clock())
            )

    def status(self) -> UploadStatus:
        with self.sm() as session:
            return session.execute(
                sa.select(TeacherPaper.status).where(TeacherPaper.id == self.paper)
            ).scalar_one()

    def lock_row(self, session: Session, *, nowait: bool = False) -> None:
        session.execute(
            sa.select(TeacherPaper.id)
            .where(TeacherPaper.id == self.paper)
            .with_for_update(nowait=nowait)
        )

    def publisher(self) -> dict[str, Any]:
        return {"student_id": None, "actor_id": self.teacher, "authority": "teacher_publish"}

    def rename_photos(self, name: str) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == self.paper)
                .values(original_filename=name)
            )

    def set_updated_at(self, offset: timedelta) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == self.paper)
                .values(updated_at=_clock(offset))
            )

    def updated_at(self) -> datetime:
        with self.sm() as session:
            return session.execute(
                sa.select(TeacherPaper.updated_at).where(TeacherPaper.id == self.paper)
            ).scalar_one()


@pytest.fixture(params=["student", "teacher"])
def run(request: pytest.FixtureRequest, sm: sessionmaker[Session]) -> Run:
    """The checks every record shares run on a student upload and on a teacher paper."""
    return StudentRun(sm) if request.param == "student" else TeacherRun(sm)


def _lock(session: Session, run: Run, *, switches: bool = True) -> life.Locked:
    return life.lock(
        session,
        upload_id=run.ids.get("upload_id"),
        paper_id=run.ids.get("paper_id"),
        switches=switches,
    )


def _worker(generation: uuid.UUID, token: uuid.UUID, **over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "generation_id": generation,
        "lease_token": token,
        "inputs_of": _inputs,
        "policy": life.DEFAULT_POLICY,
    }
    args.update(over)
    return args


def _acquire(sm: sessionmaker[Session], generation: uuid.UUID, **over: Any) -> life.Acquired | None:
    args: dict[str, Any] = {
        "generation_id": generation,
        "inputs_of": _inputs,
        "policy": life.DEFAULT_POLICY,
    }
    args.update(over)
    with sm.begin() as session:
        return life.acquire(session, **args)


def _acquired_claim(run: Run, **kw: Any) -> tuple[uuid.UUID, uuid.UUID]:
    """A claimed generation that a worker has acquired through the real path: (id, token)."""
    generation = run.claim(**kw)
    got = _acquire(run.sm, generation)
    assert got is not None, "fixture: the claim should have been acquired"
    return generation, got.lease_token


def _in_thread(fn: Callable[[], Any]) -> tuple[threading.Thread, dict[str, Any]]:
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:
            box["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    return thread, box


def _join(thread: threading.Thread) -> None:
    thread.join(timeout=15)
    assert not thread.is_alive(), "the thread is still blocked"


def _after_lock_wait_past_expiry(
    run: Run, generation: uuid.UUID, op: Callable[[Session], Any]
) -> dict[str, Any]:
    """Run ``op`` in a transaction that begins, then waits on the record lock past the lease.

    The holder keeps the record row locked until the generation's lease has ended, so ``op``'s
    transaction starts (and ``now()`` is fixed) while the lease is alive and reads it after.
    """
    sm = run.sm

    def work() -> Any:
        with sm.begin() as session:
            return op(session)

    with sm.begin() as holder:
        run.lock_row(holder)
        remaining = holder.execute(
            sa.select(
                sa.func.extract(
                    "epoch", MarkingGeneration.lease_expires_at - sa.func.clock_timestamp()
                )
            ).where(MarkingGeneration.id == generation)
        ).scalar_one()
        thread, box = _in_thread(work)
        assert wait_for_lock_waiters(sm, 1)
        time.sleep(float(remaining) + 0.4)
    _join(thread)
    return box


# --- constants and errors ----------------------------------------------------------


def test_the_lease_and_the_windows_are_the_proposed_values() -> None:
    from lemely.runtime.config import GradingSettings
    from lemely.web.routers.student import MARKING_RUN_STALE_AFTER

    assert timedelta(minutes=15) == life.LEASE
    assert life.queue_window(lane="main", teacher=True) == timedelta(minutes=15)
    assert life.queue_window(lane="side", teacher=True) == timedelta(minutes=60)
    assert life.queue_window(lane="main", teacher=False) == timedelta(minutes=20)
    assert life.queue_window(lane="side", teacher=False) == timedelta(minutes=20)
    assert life.RUN_BOUND == 2
    assert timedelta(hours=24) == life.RUN_BOUND_WINDOW
    # The main-lane clocks the lease must never outlive are the pin's own.
    policy = life.DEFAULT_POLICY
    assert policy.student_main_stale_after == MARKING_RUN_STALE_AFTER
    assert policy.teacher_main_stale_after == timedelta(
        seconds=GradingSettings().stale_run_after_seconds
    )


def test_the_refusals_carry_their_http_status() -> None:
    assert life.StaleGenerationError("token").code == "stale_generation"
    assert life.StaleGenerationError("token").status == 409
    assert life.TryLaterError().code == "try_later"
    assert life.TryLaterError().status == 429


# --- acquire (§4.1.1, "Acquire") -------------------------------------------------------


def test_acquire_gives_the_first_worker_a_token_and_a_full_lease(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation = run.claim(stage="queued")
    got = _acquire(sm, generation)
    assert got is not None
    row = _row(sm, generation)
    assert row.lease_token == got.lease_token
    assert row.lease_acquired_at is not None
    assert row.state == "claimed"
    assert row.lease_expires_at == got.lease_expires_at
    assert row.lease_expires_at is not None
    lease = row.lease_expires_at - row.lease_acquired_at
    assert abs(lease - life.LEASE) < timedelta(seconds=1)
    assert got.known_missing_earlier is False


def test_a_duplicate_delivery_acquires_nothing(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation = run.claim()
    first = _acquire(sm, generation)
    assert first is not None
    assert _acquire(sm, generation) is None
    assert _row(sm, generation).lease_token == first.lease_token


def test_two_deliveries_racing_acquire_exactly_one(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation = run.claim()
    barrier = threading.Barrier(2)

    def deliver() -> life.Acquired | None:
        barrier.wait()
        return _acquire(sm, generation)

    pairs = [_in_thread(deliver) for _ in range(2)]
    for thread, _ in pairs:
        _join(thread)
    results = [box["value"] for _, box in pairs]
    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    assert _row(sm, generation).lease_token == winners[0].lease_token


def test_a_job_that_waited_past_its_queue_window_acquires_nothing(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation = run.claim(expires=timedelta(minutes=-1))
    assert _acquire(sm, generation) is None
    row = _row(sm, generation)
    assert row.lease_token is None
    assert row.lease_acquired_at is None


def test_acquire_reads_the_clock_after_the_lock_wait(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """The queue window ends while the job waits for the record lock: ``now()`` would still win."""
    generation = run.claim(expires=timedelta(seconds=1.5))

    def op(session: Session) -> life.Acquired | None:
        return life.acquire(
            session, generation_id=generation, inputs_of=_inputs, policy=life.DEFAULT_POLICY
        )

    box = _after_lock_wait_past_expiry(run, generation, op)
    assert "error" not in box
    assert box["value"] is None
    assert _row(sm, generation).lease_token is None


@pytest.mark.parametrize(
    "switches",
    [
        {"main": False},
        {"main": None},
        {"main_epoch": 1},
        {"mcq": False, "mcq_epoch": 0},
    ],
    ids=["main-off", "main-row-absent", "epoch-moved", "mcq-off-undetermined-format"],
)
def test_acquire_refuses_when_the_switches_do_not_let_the_claim_run(
    sm: sessionmaker[Session], run: Run, switches: dict[str, Any]
) -> None:
    _set_switches(sm, **switches)
    try:
        generation = run.claim(format=None)  # an undetermined format needs both switches on
        assert _acquire(sm, generation) is None
        assert _row(sm, generation).lease_token is None
    finally:
        _set_switches(sm, main=False, mcq=False)


def test_a_theory_claim_acquires_while_only_mcq_is_off(sm: sessionmaker[Session], run: Run) -> None:
    _set_switches(sm, mcq=False)
    try:
        assert _acquire(sm, run.claim(format="theory")) is not None
    finally:
        _set_switches(sm, main=False, mcq=False)


def test_acquire_refuses_a_deleted_record(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation = run.claim()
    run.delete()
    assert _acquire(sm, generation) is None
    assert _row(sm, generation).lease_token is None


def test_acquire_refuses_a_claim_an_ordinary_run_has_overtaken(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation = run.claim()
    run.advance_official()
    assert _acquire(sm, generation) is None
    assert _row(sm, generation).lease_token is None


def test_acquire_refuses_when_the_photos_changed_after_the_claim(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation = run.claim()
    run.rename_photos("replaced.pdf")
    assert _acquire(sm, generation) is None


def test_acquire_tells_the_worker_when_a_proven_missing_set_is_known(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    run.claim(state="held", number=1, basis="known_missing", evidence="ev-1")
    generation = run.claim(number=2)
    got = _acquire(sm, generation)
    assert got is not None
    assert got.known_missing_earlier is True


# --- the write fence (§4.1 "worker write requires all of") ----------------------------------


def test_a_progress_write_commits_the_stage_and_extends_the_lease(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation, token = _acquired_claim(run, expires=timedelta(minutes=10))
    # Shorten the lease so an extension is visible.
    with sm.begin() as session:
        session.execute(
            sa.update(MarkingGeneration)
            .where(MarkingGeneration.id == generation)
            .values(lease_expires_at=_clock(timedelta(minutes=1)))
        )
    with sm.begin() as session:
        new_expiry = life.write_progress(
            session, stage="reading", detail={"page": 2}, **_worker(generation, token)
        )
    row = _row(sm, generation)
    assert row.progress == {"stage": "reading", "page": 2}
    assert row.lease_expires_at == new_expiry
    assert row.lease_expires_at is not None
    assert row.lease_expires_at - datetime.now(UTC) > timedelta(minutes=10)
    assert row.state == "claimed"


def test_a_worker_with_another_token_writes_nothing(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """A planted worker with the right generation, attempt and photos still has no token."""
    generation, _ = _acquired_claim(run)
    before = _row(sm, generation)
    with pytest.raises(life.StaleGenerationError) as caught, sm.begin() as session:
        life.write_progress(session, stage="reading", **_worker(generation, uuid.uuid4()))
    assert caught.value.reason == "token"
    after = _row(sm, generation)
    assert after.progress == before.progress
    assert after.lease_expires_at == before.lease_expires_at


def test_a_worker_that_never_acquired_cannot_write(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation = run.claim()
    with pytest.raises(life.StaleGenerationError), sm.begin() as session:
        life.write_progress(session, stage="reading", **_worker(generation, uuid.uuid4()))


def test_a_result_that_arrives_after_the_lease_is_refused(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation, token = _acquired_claim(run)
    with sm.begin() as session:
        session.execute(
            sa.update(MarkingGeneration)
            .where(MarkingGeneration.id == generation)
            .values(lease_expires_at=_clock(timedelta(seconds=-1)))
        )
    with pytest.raises(life.StaleGenerationError) as caught, sm.begin() as session:
        life.write_progress(session, stage="reading", **_worker(generation, token))
    assert caught.value.reason == "lease"
    assert _row(sm, generation).progress is None


def test_the_fence_reads_the_clock_after_the_lock_wait(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation, token = _acquired_claim(run)
    with sm.begin() as session:
        session.execute(
            sa.update(MarkingGeneration)
            .where(MarkingGeneration.id == generation)
            .values(lease_expires_at=_clock(timedelta(seconds=1.5)))
        )

    def op(session: Session) -> datetime:
        return life.write_progress(session, stage="reading", **_worker(generation, token))

    box = _after_lock_wait_past_expiry(run, generation, op)
    assert isinstance(box.get("error"), life.StaleGenerationError)
    assert _row(sm, generation).progress is None


@pytest.mark.parametrize("target", ["old", "new"])
@pytest.mark.parametrize("op", ["progress", "renew", "hold", "fail"])
def test_after_takeover_the_old_worker_can_write_nothing(
    sm: sessionmaker[Session], switches_on: None, run: Run, op: str, target: str
) -> None:
    """A takeover is a new generation; the old worker is refused on both, whatever it writes."""
    first = run.claim(expires=timedelta(seconds=-1), acquired_ago=timedelta(minutes=20))
    old_token = _row(sm, first).lease_token
    assert old_token is not None
    # The expiry runs through the real path: the next claim's cleanup.
    with sm.begin() as session:
        assert [e.generation_id for e in life.expire_claims_for(session, **run.ids)] == [first]
    second, new_token = _acquired_claim(run, number=2)
    assert new_token != old_token
    generation = first if target == "old" else second
    kwargs = _worker(generation, old_token)
    before = _row(sm, generation)
    with pytest.raises(life.StaleGenerationError), sm.begin() as session:
        if op == "progress":
            life.write_progress(session, stage="reading", **kwargs)
        elif op == "renew":
            life.renew(session, **kwargs)
        elif op == "hold":
            life.end_without_result(session, state="held", reason="gate_failed", **kwargs)
        else:
            life.end_without_result(session, state="failed", reason="grading_failed", **kwargs)
    after = _row(sm, generation)
    assert (after.state, after.progress, after.lease_expires_at, after.hold_reason) == (
        before.state,
        before.progress,
        before.lease_expires_at,
        before.hold_reason,
    )


def test_a_worker_is_refused_once_the_feature_epoch_moves(
    sm: sessionmaker[Session], run: Run
) -> None:
    _set_switches(sm)
    try:
        generation, token = _acquired_claim(run)
        _set_switches(sm, main_epoch=1)
        with pytest.raises(life.StaleGenerationError) as caught, sm.begin() as session:
            life.write_progress(session, stage="reading", **_worker(generation, token))
        assert caught.value.reason == "epoch"
        assert _row(sm, generation).progress is None
    finally:
        _set_switches(sm, main=False, mcq=False)


def test_a_worker_is_refused_while_the_feature_is_off(sm: sessionmaker[Session], run: Run) -> None:
    _set_switches(sm)
    try:
        generation, token = _acquired_claim(run)
        _set_switches(sm, main=False, main_epoch=0)
        with pytest.raises(life.StaleGenerationError), sm.begin() as session:
            life.renew(session, **_worker(generation, token))
    finally:
        _set_switches(sm, main=False, mcq=False)


def test_a_worker_is_refused_on_a_deleted_record(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation, token = _acquired_claim(run)
    run.delete()
    with pytest.raises(life.StaleGenerationError), sm.begin() as session:
        life.write_progress(session, stage="reading", **_worker(generation, token))
    assert _row(sm, generation).progress is None


def test_an_ordinary_run_ends_a_feature_run(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """Teacher: the paper's run stamp moves. Student: the progress attempt moves."""
    generation, token = _acquired_claim(run)
    run.advance_official()
    with pytest.raises(life.StaleGenerationError) as caught, sm.begin() as session:
        life.write_progress(session, stage="reading", **_worker(generation, token))
    assert caught.value.reason == ("stamp" if run.kind == "teacher" else "attempt")
    assert _row(sm, generation).progress is None


def test_a_student_fence_matches_the_attempt_when_a_progress_row_exists(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    run = StudentRun(sm, attempt=3)
    generation, token = _acquired_claim(run)  # claimed at attempt 3
    with sm.begin() as session:
        life.renew(session, **_worker(generation, token))  # the control: attempt still 3
    run.advance_official()
    with pytest.raises(life.StaleGenerationError), sm.begin() as session:
        life.renew(session, **_worker(generation, token))


@pytest.mark.parametrize("revision", [None, "rev-1"], ids=["before-resolution", "resolved"])
def test_a_worker_is_refused_when_the_inputs_changed(
    sm: sessionmaker[Session], switches_on: None, run: Run, revision: str | None
) -> None:

    def moved(record: Upload | TeacherPaper) -> life.CurrentInputs:
        return life.CurrentInputs(photos="other.pdf", revision="rev-2")

    def same(record: Upload | TeacherPaper) -> life.CurrentInputs:
        return life.CurrentInputs(photos=PHOTOS, revision=revision)

    generation = run.claim(input_revision=revision)
    got = _acquire(sm, generation, inputs_of=same)
    assert got is not None
    token = got.lease_token
    with sm.begin() as session:  # the control: the inputs the generation was claimed on
        life.renew(session, **_worker(generation, token, inputs_of=same))
    with pytest.raises(life.StaleGenerationError) as caught, sm.begin() as session:
        life.renew(session, **_worker(generation, token, inputs_of=moved))
    assert caught.value.reason == "inputs"


def test_the_inputs_are_read_after_the_record_lock(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """A page replacement that commits while the worker waits for the lock is seen (TOCTOU)."""
    generation, token = _acquired_claim(run)

    def work() -> datetime:
        with sm.begin() as session:
            return life.renew(session, **_worker(generation, token))

    with sm.begin() as holder:
        run.lock_row(holder)
        thread, box = _in_thread(work)
        assert wait_for_lock_waiters(sm, 1)
        _rename_in(holder, run, "replaced.pdf")  # uncommitted until the holder leaves the block
    _join(thread)
    assert isinstance(box.get("error"), life.StaleGenerationError)
    assert box["error"].reason == "inputs"


def _rename_in(session: Session, run: Run, name: str) -> None:
    model: Any = Upload if run.kind == "student" else TeacherPaper
    key = run.ids.get("upload_id") or run.ids["paper_id"]
    session.execute(sa.update(model).where(model.id == key).values(original_filename=name))


# --- the fence against a switch change, in both lock orders (§6.2) -------------------------


def test_a_write_waits_for_a_switch_off_in_progress_and_is_then_refused(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """Off first: the write queues on the switch lock, then sees the new epoch and writes nothing.

    A writer that checked the switch before locking would read the old row, not queue, and write.
    """
    generation, token = _acquired_claim(run)
    admin = seed_user(sm, Role.student)

    def work() -> datetime:
        with sm.begin() as session:
            return life.write_progress(session, stage="reading", **_worker(generation, token))

    with sm.begin() as off:
        repo.switch_off(off, repo.MAIN_SWITCH, actor_id=admin, reason="r")
        thread, box = _in_thread(work)
        assert wait_for_lock_waiters(sm, 1)
    _join(thread)
    assert isinstance(box.get("error"), life.StaleGenerationError)
    assert box["error"].reason == "epoch"
    assert _row(sm, generation).progress is None


def test_a_switch_off_waits_for_a_write_in_progress_and_the_write_stands(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """Write first: it commits whole, then the off completes; nothing lands after the off."""
    generation, token = _acquired_claim(run)
    admin = seed_user(sm, Role.student)
    done = threading.Event()

    def turn_off() -> None:
        with sm.begin() as session:
            repo.switch_off(session, repo.MAIN_SWITCH, actor_id=admin, reason="r")
        done.set()

    with sm.begin() as session:
        life.write_progress(session, stage="reading", **_worker(generation, token))
        thread, _ = _in_thread(turn_off)
        assert wait_for_lock_waiters(sm, 1)
        assert not done.is_set()
    _join(thread)
    assert done.is_set()
    assert _row(sm, generation).progress == {"stage": "reading"}
    with sm() as session:
        switch = session.get(FeatureSwitch, repo.MAIN_SWITCH)
        assert switch is not None
        assert switch.epoch == 1


def test_a_student_fence_takes_the_progress_row_before_the_upload(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The pinned claim locks progress then upload (§4.1); a fence that held the upload first
    would deadlock against it. While the worker queues on the progress row, the upload is free."""
    run = StudentRun(sm, attempt=1)
    generation, token = _acquired_claim(run)

    def work() -> datetime:
        with sm.begin() as session:
            return life.renew(session, **_worker(generation, token))

    with sm.begin() as claim:
        claim.execute(
            sa.select(MarkingProgress.paper_id)
            .where(MarkingProgress.paper_id == run.upload)
            .with_for_update()
        )
        thread, box = _in_thread(work)
        assert wait_for_lock_waiters(sm, 1)
        claim.execute(  # NOWAIT raises if the queued worker already holds the upload row
            sa.text("SELECT id FROM uploads WHERE id = :u FOR UPDATE NOWAIT"), {"u": run.upload}
        )
    _join(thread)
    assert "error" not in box


# --- publish_in and acquire share one lock order (§4.1) --------------------------------------


def _publishable_draft(run: Run) -> uuid.UUID:
    """A main generation ``publish_in`` publishes: a draft with its stored report."""
    extra: dict[str, Any] = {
        "report": {"total": 40},
        "report_sha256": "b" * 64,
        "resolved_inputs": {"pages": 3},
        "scope_snapshot": {"missing": ["q4"]},
        "awarded_marks": 24,
        "supplied_marks": 40,
        "flagged_leaf_ids": [],
    }
    if isinstance(run, StudentRun):
        extra["scheme_version_id"] = run.scheme_version()
    return run.claim(
        state="draft",
        acquired_ago=timedelta(minutes=1),
        basis="known_missing",
        evidence="ev-1",
        input_revision="rev",
        **extra,
    )


def _publish_job(sm: sessionmaker[Session], run: Run, draft: uuid.UUID) -> Callable[[], Any]:
    def job() -> repo.Published | repo.Replayed:
        with sm.begin() as session:
            return repo.publish_in(
                session,
                generation_id=draft,
                scope="partial",
                acknowledged_leaf_ids=frozenset(),
                idempotency_key=uuid.uuid4().hex,
                input_revision_of=lambda _record: "rev",
                **run.publisher(),
            )

    return job


def _acquire_job(sm: sessionmaker[Session], claim: uuid.UUID) -> Callable[[], Any]:
    return lambda: _acquire(sm, claim)


@pytest.mark.parametrize("first", ["publish", "acquire"])
def test_publish_and_acquire_racing_on_one_record_do_not_deadlock(
    sm: sessionmaker[Session], switches_on: None, run: Run, first: str
) -> None:
    """Both queue on the record lock, in either order; both finish and neither is a deadlock victim.

    The two take the same locks in the same order, so whoever the record lock reaches first leaves
    the other nothing to wait for but that lock. An acquire that took a generation row before the
    record would hold it while the publish, holding the record, waited for it.
    """
    draft = _publishable_draft(run)
    claim = run.claim(number=2, lane="side")
    jobs = {"publish": _publish_job(sm, run, draft), "acquire": _acquire_job(sm, claim)}
    order = [first, "acquire" if first == "publish" else "publish"]
    started: dict[str, tuple[threading.Thread, dict[str, Any]]] = {}
    with sm.begin() as holder:
        run.lock_row(holder)
        for queued, name in enumerate(order, start=1):
            started[name] = _in_thread(jobs[name])
            assert wait_for_lock_waiters(sm, queued)
    for thread, _ in started.values():
        _join(thread)
    published, acquired = started["publish"][1], started["acquire"][1]
    assert "error" not in published, published.get("error")  # a victim shows as a database error
    assert "error" not in acquired, acquired.get("error")
    assert isinstance(published["value"], repo.Published)
    assert published["value"].generation_id == draft
    assert acquired["value"] is not None
    assert _row(sm, claim).lease_token == acquired["value"].lease_token


@pytest.mark.parametrize("who", ["publish", "acquire"])
def test_publish_and_acquire_take_the_switches_before_the_record_or_a_generation(
    sm: sessionmaker[Session], switches_on: None, run: Run, who: str
) -> None:
    """Queued on a switch-off's exclusive lock, neither holds the record or any generation.

    Both then agree with every other feature writer (switches first), so a switch-off, which holds
    the switches and takes nothing else, can never be one side of a cycle with them.
    """
    draft = _publishable_draft(run)
    claim = run.claim(number=2, lane="side")
    job = _publish_job(sm, run, draft) if who == "publish" else _acquire_job(sm, claim)
    off = sm()
    try:
        repo.lock_switches(off, exclusive=True)
        thread, box = _in_thread(job)
        assert wait_for_lock_waiters(sm, 1)
        with sm.begin() as probe:  # NOWAIT raises if the queued job already holds any of these
            run.lock_row(probe, nowait=True)
            probe.execute(
                sa.text(
                    "SELECT id FROM marking_generations WHERE id IN (:a, :b) FOR UPDATE NOWAIT"
                ),
                {"a": draft, "b": claim},
            )
    finally:
        off.rollback()
        off.close()
    _join(thread)
    assert "error" not in box, box.get("error")


# --- renewal and the main-lane ceilings (§4.1.1 "Renew", "Main-lane equivalent") -------------


def test_a_teacher_main_renewal_moves_the_paper_clock_and_never_outlives_it(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    run = TeacherRun(sm)
    generation, token = _acquired_claim(run)
    run.set_updated_at(timedelta(minutes=-10))
    policy = life.LeasePolicy(teacher_main_stale_after=timedelta(minutes=5))
    with sm.begin() as session:
        expiry = life.renew(session, **_worker(generation, token, policy=policy))
    window = expiry - datetime.now(UTC)
    assert timedelta(minutes=4) < window <= timedelta(minutes=5, seconds=1)  # not the 15 min lease
    assert datetime.now(UTC) - run.updated_at() < timedelta(minutes=1)  # the paper clock moved


def test_a_teacher_side_renewal_leaves_the_paper_clock_alone(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    run = TeacherRun(sm)
    generation, token = _acquired_claim(run, lane="side")
    run.set_updated_at(timedelta(minutes=-10))
    before = run.updated_at()
    policy = life.LeasePolicy(teacher_main_stale_after=timedelta(minutes=5))
    with sm.begin() as session:
        expiry = life.renew(session, **_worker(generation, token, policy=policy))
    assert expiry - datetime.now(UTC) > timedelta(minutes=14)  # the full lease, not the 5 min cap
    assert run.updated_at() == before


def test_a_student_main_lease_never_extends_past_the_run_clock(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    run = StudentRun(sm)
    generation, token = _acquired_claim(run)
    clock = life.DEFAULT_POLICY.student_main_stale_after  # 30 min of silence
    run.set_updated_at(-(clock - timedelta(minutes=2)))  # the upload was last written 28 min ago
    with sm.begin() as session:
        expiry = life.renew(session, **_worker(generation, token))
    window = expiry - datetime.now(UTC)
    assert (
        timedelta(minutes=1) < window < timedelta(minutes=2, seconds=5)
    )  # last write + 30 min, not +15


def test_a_student_main_run_past_its_clock_cannot_renew(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """Work that cannot fit before the ordinary clock is not started."""
    run = StudentRun(sm)
    generation, token = _acquired_claim(run)
    run.set_updated_at(-(life.DEFAULT_POLICY.student_main_stale_after + timedelta(minutes=5)))
    before = _row(sm, generation).lease_expires_at
    with pytest.raises(life.StaleGenerationError) as caught, sm.begin() as session:
        life.renew(session, **_worker(generation, token))
    assert caught.value.reason == "lease"
    assert _row(sm, generation).lease_expires_at == before


def test_a_student_side_run_that_waits_past_twenty_minutes_keeps_its_lease(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    run = StudentRun(sm)
    generation, token = _acquired_claim(run, lane="side")
    run.set_updated_at(timedelta(minutes=-30))
    with sm.begin() as session:
        expiry = life.renew(session, **_worker(generation, token))
    assert expiry - datetime.now(UTC) > timedelta(minutes=14)


# --- hold and fail clear the row and keep its lease fields -----------------------------------


@pytest.mark.parametrize("state", ["held", "failed"])
def test_a_worker_can_end_its_generation_without_a_result(
    sm: sessionmaker[Session], switches_on: None, run: Run, state: str
) -> None:
    generation, token = _acquired_claim(
        run,
        stage="reading",
        basis="known_missing",
        evidence="ev-1",
        mark_scheme={"q": 1},
        metadata_={"m": 1},
        page_crops=[1],
        flagged_leaf_ids=["q1"],
        review_row_ids=["r1"],
        resolved_inputs={"p": 1},
        scope_snapshot={"s": 1},
    )
    with sm.begin() as session:
        life.end_without_result(
            session, state=state, reason="gate_failed", **_worker(generation, token)
        )
    row = _row(sm, generation)
    assert (row.state, row.hold_reason) == (state, "gate_failed")
    assert row.finished_at is not None
    for column in (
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
    ):
        assert getattr(row, column) is None, column
    assert row.flagged_leaf_ids == [] and row.review_row_ids == []
    # What survives the clearing (§6.1).
    assert (row.completeness_basis, row.evidence_version) == ("known_missing", "ev-1")
    assert row.claim_identity == CLAIM
    assert row.lease_token == token and row.lease_acquired_at is not None


def test_a_reason_code_is_a_fixed_code_never_text(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation, token = _acquired_claim(run)
    for bad in ("Gate failed!", "x" * 41, ""):
        with pytest.raises(repo.ShapeError), sm.begin() as session:
            life.end_without_result(session, state="held", reason=bad, **_worker(generation, token))
    with pytest.raises(repo.ShapeError), sm.begin() as session:
        life.end_without_result(
            session, state="current", reason="gate_failed", **_worker(generation, token)
        )
    assert _row(sm, generation).state == "claimed"


# --- expiry (§4.1.1 "Expire") ----------------------------------------------------------------


def _expire(run: Run) -> list[life.ExpiredClaim]:
    with run.sm.begin() as session:
        return life.expire_claims_for(session, **run.ids)


def test_a_claim_never_acquired_ends_queue_expired_and_is_not_counted(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation = run.claim(expires=timedelta(minutes=-1), stage="queued")
    expired = _expire(run)
    assert [(e.generation_id, e.reason) for e in expired] == [(generation, "queue_expired")]
    row = _row(sm, generation)
    assert (row.state, row.hold_reason) == ("failed", "queue_expired")
    assert row.progress is None and row.finished_at is not None
    assert row.lease_token is None and row.lease_acquired_at is None  # never acquired
    with sm.begin() as session:
        locked = _lock(session, run, switches=False)
        assert life.acquired_runs_in_window(session, locked) == 0


def test_an_acquired_run_that_stopped_ends_worker_lost_and_keeps_its_basis(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """Killed between the Step B commit and the option check: the proof survives (§2.2)."""
    generation = run.claim(
        expires=timedelta(minutes=-1),
        acquired_ago=timedelta(minutes=20),
        stage="grading",
        basis="known_missing",
        evidence="ev-1",
        mark_scheme={"q": 1},
        flagged_leaf_ids=["q1"],
    )
    expired = _expire(run)
    assert [(e.generation_id, e.reason) for e in expired] == [(generation, "worker_lost")]
    row = _row(sm, generation)
    assert (row.state, row.hold_reason) == ("failed", "worker_lost")
    assert row.mark_scheme is None and row.progress is None and row.flagged_leaf_ids == []
    assert (row.completeness_basis, row.evidence_version) == ("known_missing", "ev-1")
    assert row.lease_token is not None and row.lease_acquired_at is not None
    with sm.begin() as session:
        locked = _lock(session, run, switches=False)
        assert life.acquired_runs_in_window(session, locked) == 1  # a crash is counted


def test_an_acquired_run_that_ran_out_of_time_in_the_queue_is_queue_expired_and_counted(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation = run.claim(
        expires=timedelta(minutes=-1), acquired_ago=timedelta(minutes=20), stage="queued"
    )
    assert [e.reason for e in _expire(run)] == ["queue_expired"]
    assert _row(sm, generation).hold_reason == "queue_expired"
    with sm.begin() as session:
        locked = _lock(session, run, switches=False)
        assert life.acquired_runs_in_window(session, locked) == 1  # an earlier step may have cost


def test_an_acquired_run_with_no_committed_stage_is_worker_lost(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    run.claim(expires=timedelta(minutes=-1), acquired_ago=timedelta(minutes=20))
    assert [e.reason for e in _expire(run)] == ["worker_lost"]


def test_a_live_claim_is_left_alone(sm: sessionmaker[Session], switches_on: None, run: Run) -> None:
    generation = run.claim(expires=timedelta(minutes=5), stage="queued")
    assert _expire(run) == []
    assert _row(sm, generation).state == "claimed"


def test_expiry_is_judged_after_the_lock_wait(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """The lease ends while the cleanup waits for the record lock; ``now()`` would call it live."""
    generation = run.claim(expires=timedelta(seconds=1.5), acquired_ago=timedelta(minutes=1))

    def op(session: Session) -> list[life.ExpiredClaim]:
        return life.expire_claims_for(session, **run.ids)

    box = _after_lock_wait_past_expiry(run, generation, op)
    assert "error" not in box
    assert [e.generation_id for e in box["value"]] == [generation]
    assert _row(sm, generation).state == "failed"


def test_expiry_needs_no_active_switch_and_is_idempotent(
    sm: sessionmaker[Session], run: Run
) -> None:
    _set_switches(sm, main=None, mcq=None)  # no switch rows at all
    generation = run.claim(expires=timedelta(minutes=-1))
    assert [e.generation_id for e in _expire(run)] == [generation]
    assert _expire(run) == []
    _set_switches(sm, main=False, mcq=False)


def test_expiry_on_a_deleted_record_finds_nothing_to_do(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    run.claim(expires=timedelta(minutes=-1))
    run.delete()
    assert _expire(run) == []  # delete retires its claims itself (superseded); not this path


@pytest.mark.parametrize("scope", PARTIAL_OR_UNKNOWN)
def test_an_expired_main_claim_that_owns_the_run_frees_the_record_for_the_pinned_claim(
    sm: sessionmaker[Session], switches_on: None, run: Run, scope: str
) -> None:
    run.claim(expires=timedelta(minutes=-1), scope=scope)
    assert run.status() is UploadStatus.processing
    _expire(run)
    assert run.status() is UploadStatus.failed  # the pinned claim condition now admits


def test_an_expired_complete_scope_main_claim_keeps_todays_record_status(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The same rule as a run that ends without a result (§4.1 "Record status after a run")."""
    run = TeacherRun(sm)
    generation = run.claim(expires=timedelta(minutes=-1), scope="complete")
    assert [e.generation_id for e in _expire(run)] == [generation]
    assert _row(sm, generation).state == "failed"
    assert run.status() is UploadStatus.processing


def test_an_expired_main_claim_leaves_a_record_an_ordinary_run_took_over(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    run.claim(expires=timedelta(minutes=-1))
    run.advance_official()  # an ordinary claim moved the stamp or attempt: it owns the record now
    _expire(run)
    assert run.status() is UploadStatus.processing


def test_an_expired_side_claim_never_touches_the_record_status(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    run.claim(expires=timedelta(minutes=-1), lane="side")
    _expire(run)
    assert run.status() is UploadStatus.processing


@pytest.mark.parametrize("status", [UploadStatus.pending, UploadStatus.complete])
def test_an_expired_main_claim_leaves_a_record_that_is_not_processing(
    sm: sessionmaker[Session], switches_on: None, status: UploadStatus
) -> None:
    for run in (StudentRun(sm, status=status), TeacherRun(sm, status=status)):
        run.claim(expires=timedelta(minutes=-1))
        _expire(run)
        assert run.status() is status


# --- the 24-hour bound (§2.3 "Spend bound") --------------------------------------------------


def _bound(sm: sessionmaker[Session], run: Run) -> None:
    with sm.begin() as session:
        life.check_run_bound(session, _lock(session, run))


@pytest.mark.parametrize("state", ["held", "failed", "superseded", "withdrawn", "claimed"])
def test_a_third_acquired_run_in_a_day_is_refused_whatever_ended_the_others(
    sm: sessionmaker[Session], switches_on: None, run: Run, state: str
) -> None:
    run.claim(number=1, state="failed", acquired_ago=timedelta(hours=3))
    _bound(sm, run)  # the control: one acquired run is within the bound
    run.claim(number=2, state=state, acquired_ago=timedelta(hours=1))
    with pytest.raises(life.TryLaterError) as caught:
        _bound(sm, run)
    assert (caught.value.code, caught.value.status) == ("try_later", 429)


def test_a_run_that_never_acquired_or_acquired_a_day_ago_does_not_count(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    run.claim(number=1, state="failed", acquired_ago=timedelta(hours=25))
    run.claim(number=2, state="failed", hold_reason="queue_expired")  # never acquired
    run.claim(number=3, state="failed", acquired_ago=timedelta(hours=1))
    _bound(sm, run)
    with sm.begin() as session:
        assert life.acquired_runs_in_window(session, _lock(session, run)) == 1


def test_both_lanes_count_together(sm: sessionmaker[Session], switches_on: None, run: Run) -> None:
    run.claim(number=1, lane="main", state="failed", acquired_ago=timedelta(hours=2))
    run.claim(number=2, lane="side", state="held", acquired_ago=timedelta(hours=1))
    with pytest.raises(life.TryLaterError):
        _bound(sm, run)


def test_the_bound_is_per_record(sm: sessionmaker[Session], switches_on: None) -> None:
    busy, fresh = StudentRun(sm), StudentRun(sm)
    for number in (1, 2):
        busy.claim(number=number, state="failed", acquired_ago=timedelta(hours=number))
    with pytest.raises(life.TryLaterError):
        _bound(sm, busy)
    _bound(sm, fresh)


def test_the_bound_is_counted_under_the_record_lock(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """A claim that waits for the record sees the run that acquired while it waited."""
    run.claim(number=1, state="failed", acquired_ago=timedelta(hours=3))
    second = run.claim(number=2)

    def count() -> None:
        with sm.begin() as session:
            life.check_run_bound(session, _lock(session, run))

    with sm.begin() as acquiring:
        assert (
            life.acquire(
                acquiring, generation_id=second, inputs_of=_inputs, policy=life.DEFAULT_POLICY
            )
            is not None
        )
        thread, box = _in_thread(count)
        assert wait_for_lock_waiters(sm, 1)
    _join(thread)
    assert isinstance(box.get("error"), life.TryLaterError)


# --- no relabelling by retry (§2.2) ------------------------------------------------------------


def _finish_basis_check(run: Run, generation: uuid.UUID, basis: str | None) -> None:
    with run.sm.begin() as session:
        locked, row = life.lock_generation(session, generation, switches=False)
        life.check_no_relabel(locked, row, basis=basis)


def _earlier(run: Run, **over: Any) -> None:
    values: dict[str, Any] = {
        "number": 1,
        "state": "held",
        "basis": "known_missing",
        "evidence": "ev-1",
    }
    values.update(over)
    run.claim(**values)


def test_a_run_cannot_finish_unknown_on_photos_an_earlier_run_proved_missing(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    _earlier(run)
    generation = run.claim(number=2)
    with pytest.raises(repo.MissingPagesError) as caught:
        _finish_basis_check(run, generation, "unknown")
    assert caught.value.code == "missing_found_earlier"
    # The control: finishing on the proof is fine, and so is no classification yet.
    for basis in ("known_missing", "known_missing_zero", None):
        _finish_basis_check(run, generation, basis)


@pytest.mark.parametrize(
    ("earlier", "blocks"),
    [
        ({"basis": "known_missing_zero", "state": "failed"}, True),
        ({"lane": "side"}, True),  # either lane
        ({"state": "superseded"}, True),  # the basis survives every ending
        ({"state": "withdrawn"}, True),
        ({"input_revision": "rev-old"}, True),  # a changed scheme is not a changed claim
        ({"basis": "unknown"}, False),
        ({"basis": None}, False),
        ({"claim": life.make_claim_identity("other-photos", PAPER)}, False),  # changed pages
        ({"claim": life.make_claim_identity(PHOTOS, "0580/22/MJ24")}, False),  # another paper
    ],
    ids=[
        "zero-basis",
        "side-lane",
        "superseded",
        "withdrawn",
        "changed-scheme",
        "unknown-earlier",
        "unclassified-earlier",
        "changed-photos",
        "different-paper",
    ],
)
def test_what_counts_as_the_same_photos_and_paper(
    sm: sessionmaker[Session],
    switches_on: None,
    run: Run,
    earlier: dict[str, Any],
    blocks: bool,
) -> None:
    _earlier(run, **earlier)
    generation = run.claim(number=2, input_revision="rev-new")
    if blocks:
        with pytest.raises(repo.MissingPagesError):
            _finish_basis_check(run, generation, "unknown")
    else:
        _finish_basis_check(run, generation, "unknown")


def test_leaving_the_paper_out_is_not_a_way_around_it(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """A claim with no confirmed paper is matched on the photos alone."""
    _earlier(run)  # proven on photos + paper
    generation = run.claim(number=2, claim=life.make_claim_identity(PHOTOS, None))
    with pytest.raises(repo.MissingPagesError):
        _finish_basis_check(run, generation, "unknown")


def test_a_withdrawn_evidence_version_no_longer_blocks(
    sm: sessionmaker[Session], switches_on: None, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    _earlier(run, evidence="ev-bad")
    generation = run.claim(number=2)
    with pytest.raises(repo.MissingPagesError):
        _finish_basis_check(run, generation, "unknown")
    monkeypatch.setattr(repo, "EVIDENCE_DENYLIST", frozenset({"ev-bad"}))
    _finish_basis_check(run, generation, "unknown")


def test_a_later_generation_does_not_block_an_earlier_one(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    _earlier(run, number=3)  # proven later than the generation under check
    generation = run.claim(number=2, state="failed")
    _finish_basis_check(run, generation, "unknown")


def test_a_killed_worker_leaves_the_proof_the_next_run_cannot_relabel(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """Killed after the Step B commit: expiry keeps the basis, so a retry cannot finish unknown."""
    run.claim(
        expires=timedelta(minutes=-1),
        acquired_ago=timedelta(minutes=20),
        stage="grading",
        basis="known_missing",
        evidence="ev-1",
    )
    _expire(run)
    retry, token = _acquired_claim(run, number=2)
    with sm.begin() as session:
        locked, row = life.lock_generation(session, retry, switches=False)
        assert life.known_missing_earlier(locked, row) is True
    with pytest.raises(repo.MissingPagesError):
        _finish_basis_check(run, retry, "unknown")
    # A run that cannot start Step A holds with the same code before any paid call.
    with sm.begin() as session:
        life.end_without_result(
            session, state="held", reason=life.MISSING_FOUND_EARLIER, **_worker(retry, token)
        )
    assert _row(sm, retry).hold_reason == "missing_found_earlier"


def test_a_claim_identity_round_trips_and_refuses_a_separator() -> None:
    assert life.split_claim_identity(life.make_claim_identity("p", "c")) == ("p", "c")
    assert life.split_claim_identity(life.make_claim_identity("p", None)) == ("p", "")
    assert life.split_claim_identity("legacy-text") == ("legacy-text", "")
    with pytest.raises(ValueError, match="separator"):
        life.make_claim_identity("a\nb", "c")


# --- the first progress row appears while a call queues for the upload (§4.1) -------------------

NO_TOKEN: Any = None


def _insert_first_progress(session: Session, run: StudentRun) -> None:
    """What the pinned first official claim does under the upload lock: progress row, attempt 1."""
    session.add(MarkingProgress(paper_id=run.upload, owner_kind="student"))
    session.flush()
    session.execute(
        sa.update(MarkingProgress).where(MarkingProgress.paper_id == run.upload).values(attempt=1)
    )


def _while_the_first_claim_commits(run: StudentRun, work: Callable[[], Any]) -> dict[str, Any]:
    """Run ``work`` so that it queues for the upload while the first official claim holds it.

    ``work`` reads "no progress row" and then waits; the claim inserts the row and commits.
    """
    with run.sm.begin() as claim:
        run.lock_row(claim)
        thread, box = _in_thread(work)
        assert wait_for_lock_waiters(run.sm, 1)
        _insert_first_progress(claim, run)
    _join(thread)
    return box


@pytest.mark.parametrize("lane", ["side", "main"])
def test_a_worker_claimed_at_attempt_zero_is_refused_once_the_first_progress_row_appears(
    sm: sessionmaker[Session], switches_on: None, lane: str
) -> None:
    """It read "no row, attempt 0" before queueing for the upload and must not write on that."""
    run = StudentRun(sm)  # no progress row: attempt 0
    generation, token = _acquired_claim(run, lane=lane)

    def work() -> datetime:
        with sm.begin() as session:
            return life.write_progress(session, stage="reading", **_worker(generation, token))

    box = _while_the_first_claim_commits(run, work)
    assert isinstance(box.get("error"), life.StaleGenerationError), box
    assert box["error"].reason == "attempt"
    assert _row(sm, generation).progress is None


def test_the_lock_reads_the_attempt_the_first_claim_committed_while_it_queued(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    run = StudentRun(sm)

    def work() -> int:
        with sm.begin() as session:
            return _lock(session, run).official_attempt

    box = _while_the_first_claim_commits(run, work)
    assert box.get("value") == 1, box


def test_expiry_leaves_a_record_the_first_official_claim_took_while_it_queued(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The expired claim was at attempt 0; the ordinary run now at attempt 1 owns the record."""
    run = StudentRun(sm)
    generation = run.claim(expires=timedelta(minutes=-1))

    def work() -> list[life.ExpiredClaim]:
        with sm.begin() as session:
            return life.expire_claims_for(session, **run.ids)

    box = _while_the_first_claim_commits(run, work)
    assert [e.generation_id for e in box.get("value", [])] == [generation], box
    assert run.status() is UploadStatus.processing


def test_a_restart_keeps_what_the_caller_wrote_before_the_lock(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The restart rolls back to a savepoint, not the transaction: the caller's write commits."""
    run, other = StudentRun(sm), StudentRun(sm)

    def work() -> int:
        with sm.begin() as session:
            session.execute(
                sa.update(Upload).where(Upload.id == other.upload).values(original_filename="x.pdf")
            )
            return _lock(session, run).official_attempt

    box = _while_the_first_claim_commits(run, work)
    assert box.get("value") == 1, box  # it did restart: the attempt is the committed row's
    with sm() as session:
        kept = session.execute(
            sa.select(Upload.original_filename).where(Upload.id == other.upload)
        ).scalar_one()
    assert kept == "x.pdf"


def test_the_lock_gives_up_after_three_laps_and_holds_nothing(
    sm: sessionmaker[Session], switches_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = StudentRun(sm)
    calls: list[bool] = []

    def always_appears(session: Session, upload_id: uuid.UUID, *, lock: bool) -> int | None:
        calls.append(lock)
        return None if lock else 5  # never a row to lock, always a row once the upload is held

    monkeypatch.setattr(life, "_progress_attempt", always_appears)
    with sm.begin() as session:
        with pytest.raises(life.LockOrderError) as caught:
            _lock(session, run)
        assert (caught.value.code, caught.value.status) == ("try_again", 503)
        assert len(calls) == 2 * 3  # a locked read and a re-read per lap, three laps
        with sm.begin() as probe:  # NOWAIT raises if the failed laps still hold the upload
            run.lock_row(probe, nowait=True)


def test_a_lock_that_stays_busy_is_503_try_again_and_holds_nothing(
    sm: sessionmaker[Session], switches_on: None, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lap queued behind a stuck holder gives up: the retry is bounded by a lock timeout too.

    The statement timeout is only a net. Without a lock timeout the wait ends there, as a database
    error, and the assertion on the error type fails instead of the test hanging.
    """
    monkeypatch.setattr(life, "_LOCK_TIMEOUT", "200ms")
    with sm.begin() as holder:
        run.lock_row(holder)
        with sm.begin() as session:
            session.execute(sa.text("SET LOCAL statement_timeout = '3s'"))
            with pytest.raises(life.LockOrderError) as caught:
                _lock(session, run)
            assert (caught.value.code, caught.value.status) == ("try_again", 503)
            with sm.begin() as probe:  # the failed lap's shared switch lock must be gone
                probe.execute(sa.text("SET LOCAL lock_timeout = '300ms'"))
                repo.lock_switches(probe, exclusive=True)


@pytest.mark.parametrize("prior", [None, "300ms"])
@pytest.mark.parametrize("outcome", ["locked", "busy"])
def test_the_lock_leaves_the_callers_lock_timeout_as_it_found_it(
    sm: sessionmaker[Session],
    switches_on: None,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
    prior: str | None,
) -> None:
    """``SET LOCAL`` lasts to the end of the transaction, which the caller goes on using.

    A bound the caller set is its own to keep: the module's value is 30 s in that case, so a wait
    that ends in ``LockOrderError`` ended at the caller's 300 ms (the statement timeout would
    otherwise end it first, as a database error), and the setting is the same afterwards.
    """
    monkeypatch.setattr(life, "_LOCK_TIMEOUT", "200ms" if prior is None else "30s")
    show = sa.text("SELECT current_setting('lock_timeout')")
    with sm.begin() as session:
        session.execute(sa.text("SET LOCAL statement_timeout = '3s'"))
        if prior is not None:
            session.execute(sa.text(f"SET LOCAL lock_timeout = '{prior}'"))
        before = session.execute(show).scalar_one()
        if outcome == "busy":
            with sm.begin() as holder:
                run.lock_row(holder)
                with pytest.raises(life.LockOrderError):
                    _lock(session, run)
        else:
            _lock(session, run)
        assert session.execute(show).scalar_one() == before


@pytest.mark.parametrize("sqlstate", ["55P03", "40P01"])
def test_a_lock_timeout_and_a_deadlock_in_a_lap_are_both_503_try_again(
    sm: sessionmaker[Session],
    switches_on: None,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    sqlstate: str,
) -> None:
    """The database aborts a deadlock victim; the lap is rolled back and the caller sees a 503."""

    class _Failure(Exception):
        pass

    _Failure.sqlstate = sqlstate  # type: ignore[attr-defined]

    def fails(*_args: Any, **_kwargs: Any) -> life.Locked:
        raise OperationalError("SELECT 1", {}, _Failure(sqlstate))

    monkeypatch.setattr(life, "_lock_lap", fails)
    with sm.begin() as session, pytest.raises(life.LockOrderError) as caught:
        _lock(session, run)
    assert (caught.value.code, caught.value.status) == ("try_again", 503)


@pytest.mark.parametrize("sqlstate", ["23505", "40001", "57014"])
def test_any_other_database_error_in_a_lap_is_not_swallowed_as_busy(
    sm: sessionmaker[Session],
    switches_on: None,
    run: Run,
    monkeypatch: pytest.MonkeyPatch,
    sqlstate: str,
) -> None:
    class _Failure(Exception):
        pass

    _Failure.sqlstate = sqlstate  # type: ignore[attr-defined]

    def fails(*_args: Any, **_kwargs: Any) -> life.Locked:
        raise OperationalError("SELECT 1", {}, _Failure(sqlstate))

    monkeypatch.setattr(life, "_lock_lap", fails)
    with sm.begin() as session, pytest.raises(OperationalError):
        _lock(session, run)


# --- a main run that ends with no result frees its record (§4.1.1 "Expire", §4.1) ------------


def _end(run: Run, generation: uuid.UUID, token: uuid.UUID, state: str) -> None:
    with run.sm.begin() as session:
        life.end_without_result(
            session, state=state, reason="gate_failed", **_worker(generation, token)
        )


@pytest.mark.parametrize("scope", PARTIAL_OR_UNKNOWN)
@pytest.mark.parametrize("state", ["held", "failed"])
def test_a_partial_or_unknown_main_run_that_ends_without_a_result_frees_the_record(
    sm: sessionmaker[Session], switches_on: None, run: Run, state: str, scope: str
) -> None:
    """Left ``processing`` it would strand the student's upload and the teacher's paper until the
    ordinary stale clock, though the run is over and nothing was saved (§4.1 "Record status after
    a run": a main partial or unknown run that holds or fails leaves the record ``failed``)."""
    generation, token = _acquired_claim(run, scope=scope)
    assert run.status() is UploadStatus.processing
    _end(run, generation, token, state)
    assert _row(sm, generation).state == state
    assert run.status() is UploadStatus.failed  # the pinned claim condition now admits


@pytest.mark.parametrize("state", ["held", "failed"])
def test_a_complete_scope_main_run_that_ends_without_a_result_keeps_todays_status(
    sm: sessionmaker[Session], switches_on: None, state: str
) -> None:
    """§4.1 "Record status after a run": complete runs keep today's behaviour, so the feature's
    release never fails a record a complete (teacher) main run was marking."""
    run = TeacherRun(sm)  # a student upload never has a complete-scope generation
    generation, token = _acquired_claim(run, scope="complete")
    _end(run, generation, token, state)
    assert _row(sm, generation).state == state
    assert run.status() is UploadStatus.processing


def test_a_side_run_that_ends_without_a_result_never_touches_the_record_status(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation, token = _acquired_claim(run, lane="side")
    _end(run, generation, token, "held")
    assert run.status() is UploadStatus.processing


@pytest.mark.parametrize("status", [UploadStatus.pending, UploadStatus.complete])
def test_a_main_run_that_ends_leaves_a_record_that_is_not_processing(
    sm: sessionmaker[Session], switches_on: None, status: UploadStatus
) -> None:
    for run in (StudentRun(sm, status=status), TeacherRun(sm, status=status)):
        generation, token = _acquired_claim(run)
        _end(run, generation, token, "held")
        assert run.status() is status


def test_an_old_run_that_ends_cannot_fail_the_record_an_ordinary_run_took_over(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation, token = _acquired_claim(run)
    run.advance_official()  # an ordinary claim now owns the record
    with pytest.raises(life.StaleGenerationError):
        _end(run, generation, token, "failed")
    assert run.status() is UploadStatus.processing
    assert _row(sm, generation).state == "claimed"


def test_only_the_exact_owner_of_the_stamp_or_attempt_frees_the_record(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """The release's own predicate, not only the fence in front of it, names the owner."""
    with sm.begin() as session:
        locked = _lock(session, run, switches=False)
        life._fail_owned_record(
            session,
            locked,
            stamp=STAMP + timedelta(minutes=1),  # another run's stamp
            attempt=locked.official_attempt + 1,  # another run's attempt
            scope="partial",
        )
    assert run.status() is UploadStatus.processing
    with sm.begin() as session:
        locked = _lock(session, run, switches=False)
        life._fail_owned_record(
            session, locked, stamp=STAMP, attempt=locked.official_attempt, scope="partial"
        )
    assert run.status() is UploadStatus.failed


def test_the_release_itself_ignores_a_complete_scope_even_for_the_exact_owner(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """The scope rule lives in the release, not only in its callers (defence in depth)."""
    with sm.begin() as session:
        locked = _lock(session, run, switches=False)
        life._fail_owned_record(
            session, locked, stamp=STAMP, attempt=locked.official_attempt, scope="complete"
        )
    assert run.status() is UploadStatus.processing


# --- a run's own proof cannot be relabelled either (§2.2) --------------------------------------


@pytest.mark.parametrize("basis", ["known_missing", "known_missing_zero"])
def test_a_run_that_proved_pages_missing_cannot_finish_unknown(
    sm: sessionmaker[Session], switches_on: None, run: Run, basis: str
) -> None:
    """Step B commits the basis on this generation; there is no earlier run to find."""
    generation = run.claim(number=1, basis=basis, evidence="ev-1")
    with sm.begin() as session:
        locked, row = life.lock_generation(session, generation, switches=False)
        assert life.known_missing_earlier(locked, row) is False  # nothing earlier: this is its own
    with pytest.raises(repo.MissingPagesError) as caught:
        _finish_basis_check(run, generation, "unknown")
    assert caught.value.code == "missing_found_earlier"
    for allowed in ("known_missing", "known_missing_zero", None):
        _finish_basis_check(run, generation, allowed)


@pytest.mark.parametrize("basis", ["unknown", None])
def test_a_run_that_proved_nothing_may_still_finish_unknown(
    sm: sessionmaker[Session], switches_on: None, run: Run, basis: str | None
) -> None:
    _finish_basis_check(run, run.claim(number=1, basis=basis), "unknown")


def test_a_withdrawn_evidence_version_no_longer_pins_the_runs_own_proof(
    sm: sessionmaker[Session], switches_on: None, run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    generation = run.claim(number=1, basis="known_missing", evidence="ev-bad")
    with pytest.raises(repo.MissingPagesError):
        _finish_basis_check(run, generation, "unknown")
    monkeypatch.setattr(repo, "EVIDENCE_DENYLIST", frozenset({"ev-bad"}))
    _finish_basis_check(run, generation, "unknown")


# --- a missing token is not a token (a null matches ``IS NULL``) -------------------------------


@pytest.mark.parametrize("op", ["progress", "renew", "hold", "fail"])
def test_no_token_writes_nothing_on_a_claim_nobody_acquired(
    sm: sessionmaker[Session], switches_on: None, run: Run, op: str
) -> None:
    """``lease_token = NULL`` is ``IS NULL``, which every unacquired claim satisfies."""
    generation = run.claim()  # claimed, never acquired: its token is NULL
    before = _row(sm, generation)
    assert before.lease_token is None
    kwargs = _worker(generation, NO_TOKEN)
    with pytest.raises(life.StaleGenerationError) as caught, sm.begin() as session:
        if op == "progress":
            life.write_progress(session, stage="reading", **kwargs)
        elif op == "renew":
            life.renew(session, **kwargs)
        elif op == "hold":
            life.end_without_result(session, state="held", reason="gate_failed", **kwargs)
        else:
            life.end_without_result(session, state="failed", reason="grading_failed", **kwargs)
    assert caught.value.reason == "token"
    after = _row(sm, generation)
    assert (after.state, after.progress, after.lease_token, after.lease_expires_at) == (
        "claimed",
        None,
        None,
        before.lease_expires_at,
    )
    assert run.status() is UploadStatus.processing


def test_no_token_writes_nothing_on_an_acquired_claim_either(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    generation, _ = _acquired_claim(run)
    with pytest.raises(life.StaleGenerationError) as caught, sm.begin() as session:
        life.write_progress(session, stage="reading", **_worker(generation, NO_TOKEN))
    assert caught.value.reason == "token"
    assert _row(sm, generation).progress is None


def test_the_conditional_update_itself_matches_no_row_for_a_null_token(
    sm: sessionmaker[Session], switches_on: None, run: Run
) -> None:
    """The defence below the fence: the update that every fenced write ends in."""
    generation = run.claim()
    with sm.begin() as session:
        locked, row = life.lock_generation(session, generation)
        assert (
            life._extend(
                session,
                locked,
                row,
                token=NO_TOKEN,
                acquiring=False,
                policy=life.DEFAULT_POLICY,
            )
            is None
        )
    assert _row(sm, generation).lease_token is None
