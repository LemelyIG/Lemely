"""Missing pages B8: the feature's storage rules (design v17 §§5.1, 6.1, 6.2).

``lemely.db.missing_pages_repo`` carries what the schema deliberately does not: the owner match
(B7 review M4: a publication's student is the record's student), the scoped switches and their
epochs, and ``publish_in``, the one writer of a publication. Each rule has a test that goes red
without it; the owner-match tests also run the mismatch against a control with the right student,
so a refusal cannot come from a bad fixture.

The database is one throwaway per module, built from ``Base.metadata`` (the migration's own tests
prove the schema matches it). Tests that change a switch put it back.
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db import missing_pages_repo as repo
from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.enums import AttemptOrigin, Role, SessionMonth
from lemely.db.models.missing_pages import (
    FeatureSwitch,
    MarkingGeneration,
    PublishReceipt,
    ResultPublication,
    UploadSchemeVersion,
)
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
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
    dbname = f"lemely_b8_{uuid.uuid4().hex[:12]}"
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


def _now() -> datetime:
    return datetime.now(UTC)


def _set_switches(
    sm: sessionmaker[Session],
    *,
    main: bool | None = True,
    mcq: bool | None = True,
    main_epoch: int = 0,
    mcq_epoch: int = 0,
    pending: int | None = None,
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
                        pending_drain_epoch=pending if not enabled else None,
                    )
                )


@pytest.fixture
def switches_on(sm: sessionmaker[Session]) -> Iterator[None]:
    _set_switches(sm)
    yield
    _set_switches(sm, main=False, mcq=False)


def _student(sm: sessionmaker[Session]) -> uuid.UUID:
    return seed_user(sm, Role.student)


def _teacher(sm: sessionmaker[Session]) -> uuid.UUID:
    return seed_user(sm, Role.teacher)


def _scheme_version(sm: sessionmaker[Session], upload: uuid.UUID) -> uuid.UUID:
    """The upload's one live scheme version (made on first use)."""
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
    basis: str | None = None,
    flagged: list[str] | None = None,
    **extra: Any,
) -> uuid.UUID:
    """A valid generation (readable states carry an acquired lease and a stored report)."""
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
        "flagged_leaf_ids": flagged or [],
    }
    if upload is not None:
        values["upload_id"] = upload
        values["run_attempt"] = 0
    else:
        values["teacher_paper_id"] = paper
        values["run_stamp"] = _now()
    if state in ("draft", "current", "replaced"):
        values.update(
            lease_token=uuid.uuid4(),
            lease_acquired_at=_now(),
            format="theory",
            completeness_basis=basis or ("known_missing" if scope == "partial" else "unknown"),
            evidence_version="ev-1",
            report={"total": 40},
            report_sha256="b" * 64,
            input_revision="rev",
            resolved_inputs={"pages": 3},
            scope_snapshot={"missing": ["q4"]},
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


def _revision(value: str) -> Callable[[Upload | TeacherPaper], str]:
    """An input revision that does not depend on the record (most tests are not about pages)."""
    return lambda _record: value


class Student:
    """A student's own upload with a draft partial, the writer's usual input."""

    def __init__(self, sm: sessionmaker[Session], **gen: Any) -> None:
        self.sm = sm
        self.owner = _student(sm)
        self.upload = seed_upload(sm, self.owner)
        self.generation = _generation(sm, upload=self.upload, **gen)

    def publish(self, session: Session, **over: Any) -> repo.Published | repo.Replayed:
        args: dict[str, Any] = {
            "generation_id": self.generation,
            "scope": "partial",
            "student_id": self.owner,
            "actor_id": self.owner,
            "authority": "owner_consent",
            "acknowledged_leaf_ids": frozenset(),
            "idempotency_key": uuid.uuid4().hex,
            "input_revision_of": _revision("rev"),
        }
        args.update(over)
        return repo.publish_in(session, **args)


class Teacher:
    """A teacher's paper, optionally linked to a student, with a draft partial."""

    def __init__(
        self, sm: sessionmaker[Session], *, linked: bool = True, paper: dict[str, Any] | None = None
    ) -> None:
        self.sm = sm
        self.teacher = _teacher(sm)
        self.student = _student(sm) if linked else None
        self.paper = seed_teacher_paper(sm, self.teacher, student_id=self.student, **(paper or {}))

    def draft(self, **gen: Any) -> uuid.UUID:
        return _generation(self.sm, paper=self.paper, **gen)

    def publish(
        self, session: Session, generation: uuid.UUID, **over: Any
    ) -> repo.Published | repo.Replayed:
        args: dict[str, Any] = {
            "generation_id": generation,
            "scope": "partial",
            "student_id": None,
            "actor_id": self.teacher,
            "authority": "teacher_publish",
            "acknowledged_leaf_ids": frozenset(),
            "idempotency_key": uuid.uuid4().hex,
            "input_revision_of": _revision("rev"),
        }
        args.update(over)
        return repo.publish_in(session, **args)


def _publications(sm: sessionmaker[Session], **where: Any) -> list[ResultPublication]:
    with sm() as session:
        stmt = sa.select(ResultPublication)
        for column, value in where.items():
            stmt = stmt.where(getattr(ResultPublication, column) == value)
        return list(session.scalars(stmt))


def _state(sm: sessionmaker[Session], generation: uuid.UUID) -> str:
    with sm() as session:
        return session.execute(
            sa.select(MarkingGeneration.state).where(MarkingGeneration.id == generation)
        ).scalar_one()


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


# --- owner match (B7 review M4) -------------------------------------------------


def test_an_upload_names_its_owner_and_nobody_else() -> None:
    owner, other = uuid.uuid4(), uuid.uuid4()
    upload = Upload(id=uuid.uuid4(), user_id=owner, storage_path="u")
    repo.check_owner_match(upload, owner)  # the control: the owner passes
    for wrong in (other, None):
        with pytest.raises(repo.TargetMismatchError) as caught:
            repo.check_owner_match(upload, wrong)
        assert caught.value.code == "target_mismatch"
        assert caught.value.status == 409


def test_a_teacher_paper_names_its_student_or_nobody() -> None:
    student, other = uuid.uuid4(), uuid.uuid4()
    paper = TeacherPaper(id=uuid.uuid4(), uploaded_by=uuid.uuid4(), student_id=student)
    repo.check_owner_match(paper, student)  # the control: its own student passes
    repo.check_owner_match(paper, None)  # uploader-only names nobody
    with pytest.raises(repo.TargetMismatchError):
        repo.check_owner_match(paper, other)


def test_a_teacher_paper_with_no_student_cannot_name_one() -> None:
    paper = TeacherPaper(id=uuid.uuid4(), uploaded_by=uuid.uuid4(), student_id=None)
    repo.check_owner_match(paper, None)
    with pytest.raises(repo.TargetMismatchError):
        repo.check_owner_match(paper, uuid.uuid4())


def test_the_audit_finds_a_publication_naming_the_wrong_student(
    sm: sessionmaker[Session],
) -> None:
    """The oracle the other tests lean on: the schema alone accepts a wrong-student row."""
    good = Student(sm)
    bad = Student(sm)
    with sm.begin() as session:
        for student in (good, bad):
            session.execute(
                sa.update(MarkingGeneration)
                .where(MarkingGeneration.id == student.generation)
                .values(state="current")
            )
        session.add_all(
            [
                ResultPublication(
                    generation_id=good.generation,
                    scope="partial",
                    upload_id=good.upload,
                    kind="partial",
                    student_id=good.owner,
                    approved_by=good.owner,
                    authority="owner_consent",
                    idempotency_key="g",
                    request_digest="d",
                ),
                # The schema cannot tell this student from the upload's owner (v17 §6.1).
                ResultPublication(
                    generation_id=bad.generation,
                    scope="partial",
                    upload_id=bad.upload,
                    kind="partial",
                    student_id=good.owner,
                    approved_by=bad.owner,
                    authority="owner_consent",
                    idempotency_key="b",
                    request_digest="d",
                ),
            ]
        )
    with sm() as session:
        found = repo.owner_mismatched_publications(session)
    wrong = {p.id for p in _publications(sm, upload_id=bad.upload)}
    right = {p.id for p in _publications(sm, upload_id=good.upload)}
    assert wrong <= set(found)
    assert not right & set(found)


def test_the_audit_reports_a_live_mismatch_and_not_a_retired_one(sm: sessionmaker[Session]) -> None:
    """M3: a teacher relink leaves the old student's publication retired, naming a student who is
    no longer the record's. That is history, not a breach; only a live row can show a result."""
    live = Student(sm)
    retired = Student(sm)
    other = _student(sm)
    with sm.begin() as session:
        for student in (live, retired):
            session.execute(
                sa.update(MarkingGeneration)
                .where(MarkingGeneration.id == student.generation)
                .values(state="current")
            )
        for student, key, extra in (
            (live, "m3-live", {}),
            (retired, "m3-retired", {"retired_at": _now(), "retire_reason": "relink"}),
        ):
            session.add(
                ResultPublication(
                    generation_id=student.generation,
                    scope="partial",
                    upload_id=student.upload,
                    kind="partial",
                    student_id=other,
                    approved_by=student.owner,
                    authority="owner_consent",
                    idempotency_key=key,
                    request_digest="d",
                    **extra,
                )
            )
    with sm() as session:
        found = set(repo.owner_mismatched_publications(session))
    assert {p.id for p in _publications(sm, upload_id=live.upload)} <= found
    assert not {p.id for p in _publications(sm, upload_id=retired.upload)} & found


# --- switches and epochs (v17 §6.2) -----------------------------------------------


def _switch(sm: sessionmaker[Session], name: str) -> FeatureSwitch:
    with sm() as session:
        return session.execute(
            sa.select(FeatureSwitch).where(FeatureSwitch.name == name)
        ).scalar_one()


def test_a_missing_switch_row_fails_closed(sm: sessionmaker[Session]) -> None:
    # An absent MCQ row stops what needs MCQ (an MCQ or undetermined format), not theory.
    for main, mcq, format_ in (
        (None, True, "theory"),
        (True, None, "mcq"),
        (True, None, None),
        (None, None, "theory"),
    ):
        _set_switches(sm, main=main, mcq=mcq)
        with sm.begin() as session:
            switches = repo.lock_switches(session)
        with pytest.raises(repo.FeatureOffError) as caught:
            repo.require_feature_on(switches, format=format_)
        assert caught.value.code == "feature_off"
    _set_switches(sm, main=True, mcq=None)
    with sm.begin() as session:
        repo.require_feature_on(repo.lock_switches(session), format="theory")
    _set_switches(sm, main=False, mcq=False)


def test_main_off_stops_every_format(sm: sessionmaker[Session]) -> None:
    _set_switches(sm, main=False, mcq=True)
    with sm.begin() as session:
        switches = repo.lock_switches(session)
    for format_ in ("theory", "mcq", None):
        with pytest.raises(repo.FeatureOffError):
            repo.require_feature_on(switches, format=format_)
    _set_switches(sm, main=False, mcq=False)


def test_mcq_off_stops_mcq_and_unknown_format_but_never_theory(sm: sessionmaker[Session]) -> None:
    _set_switches(sm, main=True, mcq=False)
    with sm.begin() as session:
        switches = repo.lock_switches(session)
    repo.require_feature_on(switches, format="theory")
    for format_ in ("mcq", None):
        with pytest.raises(repo.FeatureOffError):
            repo.require_feature_on(switches, format=format_)
    _set_switches(sm, main=False, mcq=False)


def test_both_on_lets_every_format_through(sm: sessionmaker[Session], switches_on: None) -> None:
    with sm.begin() as session:
        switches = repo.lock_switches(session)
    for format_ in ("theory", "mcq", None):
        repo.require_feature_on(switches, format=format_)


def test_a_pending_drain_blocks_even_a_switch_that_reads_enabled() -> None:
    """The schema forbids enabled with a drain pending; the reader still refuses it."""
    switches = repo.Switches(
        main=repo.Switch(repo.MAIN_SWITCH, enabled=True, epoch=3, pending_drain_epoch=3),
        mcq=repo.Switch(repo.MCQ_SWITCH, enabled=True, epoch=0, pending_drain_epoch=None),
    )
    with pytest.raises(repo.FeatureOffError):
        repo.require_feature_on(switches, format="theory")


def test_switching_off_disables_raises_the_epoch_and_marks_a_drain(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    admin = _student(sm)
    with sm.begin() as session:
        repo.switch_off(session, repo.MAIN_SWITCH, actor_id=admin, reason="incident")
    row = _switch(sm, repo.MAIN_SWITCH)
    assert (row.enabled, row.epoch, row.pending_drain_epoch) == (False, 1, 1)
    assert (row.changed_by, row.reason) == (admin, "incident")
    assert _switch(sm, repo.MCQ_SWITCH).epoch == 0  # the other switch is untouched


def test_switching_off_twice_does_not_inflate_the_epoch(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    admin = _student(sm)
    for _ in range(2):
        with sm.begin() as session:
            repo.switch_off(session, repo.MCQ_SWITCH, actor_id=admin, reason="r")
    assert _switch(sm, repo.MCQ_SWITCH).epoch == 1


def test_switching_on_is_refused_while_a_drain_is_pending(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    admin = _student(sm)
    with sm.begin() as session:
        repo.switch_off(session, repo.MAIN_SWITCH, actor_id=admin, reason="r")
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        repo.switch_on(session, repo.MAIN_SWITCH, actor_id=admin, reason="again")
    assert caught.value.code == "drain_pending"
    assert _switch(sm, repo.MAIN_SWITCH).enabled is False


def test_switching_on_after_the_drain_keeps_the_epoch(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    admin = _student(sm)
    with sm.begin() as session:
        repo.switch_off(session, repo.MAIN_SWITCH, actor_id=admin, reason="r")
    with sm.begin() as session:  # the drain, which clears the marker (a later slice writes it)
        session.execute(
            sa.update(FeatureSwitch)
            .where(FeatureSwitch.name == repo.MAIN_SWITCH)
            .values(pending_drain_epoch=None)
        )
    with sm.begin() as session:
        repo.switch_on(session, repo.MAIN_SWITCH, actor_id=admin, reason="fixed")
    row = _switch(sm, repo.MAIN_SWITCH)
    assert (row.enabled, row.epoch, row.pending_drain_epoch) == (True, 1, None)
    assert (row.changed_by, row.reason) == (admin, "fixed")


def test_switching_an_unknown_or_absent_switch_is_not_found(sm: sessionmaker[Session]) -> None:
    _set_switches(sm, main=None, mcq=True)
    admin = _student(sm)
    for name in (repo.MAIN_SWITCH, "nonsense"):
        with pytest.raises(repo.NotFoundError), sm.begin() as session:
            repo.switch_off(session, name, actor_id=admin, reason="r")
        with pytest.raises(repo.NotFoundError), sm.begin() as session:
            repo.switch_on(session, name, actor_id=admin, reason="r")
    _set_switches(sm, main=False, mcq=False)


def test_a_feature_operation_holds_the_switches_until_it_commits(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """Switch-off serializes after an in-flight write, and a later write sees it off (§6.2.1)."""
    admin = _student(sm)
    done = threading.Event()

    def turn_off() -> None:
        with sm.begin() as session:
            repo.switch_off(session, repo.MAIN_SWITCH, actor_id=admin, reason="r")
        done.set()

    with sm.begin() as feature:
        repo.lock_switches(feature)
        thread = threading.Thread(target=turn_off)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        assert not done.is_set()  # blocked behind the feature operation's share lock
    thread.join(timeout=10)
    assert done.is_set()
    with sm.begin() as later:
        switches = repo.lock_switches(later)
    with pytest.raises(repo.FeatureOffError):
        repo.require_feature_on(switches, format="theory")


def test_a_feature_operation_waits_for_a_switch_off_in_progress(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    admin = _student(sm)
    seen: list[repo.Switches] = []

    def feature_write() -> None:
        with sm.begin() as session:
            seen.append(repo.lock_switches(session))

    with sm.begin() as off:
        repo.switch_off(off, repo.MAIN_SWITCH, actor_id=admin, reason="r")
        thread = threading.Thread(target=feature_write)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        assert not seen
    thread.join(timeout=10)
    assert seen
    with pytest.raises(repo.FeatureOffError):
        repo.require_feature_on(seen[0], format="theory")


# --- publish_in: the owner match (B7 review M4) -------------------------------------------


def _mismatched_for(sm: sessionmaker[Session], **record: uuid.UUID) -> list[uuid.UUID]:
    """Wrong-student publications among one record's (the module database holds a planted one)."""
    with sm() as session:
        found = set(repo.owner_mismatched_publications(session))
    return [p.id for p in _publications(sm, **record) if p.id in found]


def test_a_student_cannot_publish_a_result_to_another_student(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    other = _student(sm)
    with pytest.raises(repo.TargetMismatchError) as caught, sm.begin() as session:
        student.publish(session, student_id=other)
    assert caught.value.code == "target_mismatch"
    assert _publications(sm, upload_id=student.upload) == []
    assert _state(sm, student.generation) == "draft"  # nothing half-written


def test_an_upload_publication_must_name_someone(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    with pytest.raises(repo.TargetMismatchError), sm.begin() as session:
        student.publish(session, student_id=None)
    assert _publications(sm, upload_id=student.upload) == []


def test_the_same_upload_publishes_when_the_owner_is_named(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The control for the two refusals above: only the student differs."""
    student = Student(sm)
    with sm.begin() as session:
        outcome = student.publish(session)
    assert isinstance(outcome, repo.Published)
    assert outcome.publication is not None
    assert outcome.publication.student_id == student.owner
    assert _mismatched_for(sm, upload_id=student.upload) == []


def test_a_teacher_cannot_publish_a_paper_to_a_student_it_is_not_linked_to(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    teacher = Teacher(sm, linked=True)
    generation = teacher.draft()
    other = _student(sm)
    with pytest.raises(repo.TargetMismatchError) as caught, sm.begin() as session:
        teacher.publish(session, generation, student_id=other)
    assert caught.value.code == "target_mismatch"
    assert _publications(sm, teacher_paper_id=teacher.paper) == []
    assert _state(sm, generation) == "draft"


def test_a_paper_with_no_linked_student_cannot_be_published_to_one(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    teacher = Teacher(sm, linked=False)
    generation = teacher.draft()
    with pytest.raises(repo.TargetMismatchError), sm.begin() as session:
        teacher.publish(session, generation, student_id=_student(sm))
    assert _publications(sm, teacher_paper_id=teacher.paper) == []


def test_the_mismatch_is_refused_before_the_delivery_rules(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """Delivery to a student waits for D4. A wrong student is still named a mismatch, not
    "not available", so the owner match holds when that later build lifts the delivery rule."""
    teacher = Teacher(sm, linked=True)
    generation = teacher.draft()
    with pytest.raises(repo.MissingPagesError) as wrong, sm.begin() as session:
        teacher.publish(session, generation, student_id=_student(sm))
    assert wrong.value.code == "target_mismatch"
    with pytest.raises(repo.MissingPagesError) as own, sm.begin() as session:
        teacher.publish(session, generation, student_id=teacher.student)
    assert own.value.code == "delivery_not_available"
    assert _publications(sm, teacher_paper_id=teacher.paper) == []
    assert _mismatched_for(sm, teacher_paper_id=teacher.paper) == []


# --- publish_in: authority (v5 §5.3 step 1; 404 never says why) --------------------------


def _not_found(session: Session, call: Any) -> None:
    with pytest.raises(repo.NotFoundError) as caught:
        call(session)
    assert caught.value.status == 404
    assert caught.value.code == "not_found"


def test_a_stranger_cannot_publish_someone_elses_upload(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    stranger = _student(sm)
    with sm.begin() as session:
        _not_found(session, lambda s: student.publish(s, actor_id=stranger, student_id=stranger))
        _not_found(session, lambda s: student.publish(s, actor_id=None))
    assert _publications(sm, upload_id=student.upload) == []


def test_only_the_uploader_publishes_a_paper(sm: sessionmaker[Session], switches_on: None) -> None:
    teacher = Teacher(sm, linked=False)
    generation = teacher.draft()
    with sm.begin() as session:
        _not_found(session, lambda s: teacher.publish(s, generation, actor_id=_teacher(sm)))
        _not_found(session, lambda s: teacher.publish(s, generation, actor_id=None))
    assert _state(sm, generation) == "draft"


def test_an_authority_must_fit_the_record(sm: sessionmaker[Session], switches_on: None) -> None:
    student = Student(sm)
    teacher = Teacher(sm, linked=False)
    generation = teacher.draft()
    with sm.begin() as session:
        _not_found(session, lambda s: student.publish(s, authority="teacher_publish"))
        _not_found(session, lambda s: student.publish(s, authority="automatic"))
        _not_found(
            session,
            lambda s: teacher.publish(s, generation, authority="owner_consent"),
        )
        _not_found(session, lambda s: teacher.publish(s, generation, authority="automatic"))
    assert _state(sm, student.generation) == "draft"
    assert _state(sm, generation) == "draft"


def test_an_unknown_generation_and_a_side_generation_are_not_found(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    side = _generation(sm, upload=student.upload, number=2, lane="side")
    with sm.begin() as session:
        _not_found(session, lambda s: student.publish(s, generation_id=uuid.uuid4()))
        _not_found(session, lambda s: student.publish(s, generation_id=side))
    assert _state(sm, side) == "draft"  # a side draft stays private and untouched


def test_a_deleted_record_cannot_be_published(sm: sessionmaker[Session], switches_on: None) -> None:
    student = Student(sm)
    teacher = Teacher(sm, linked=False)
    generation = teacher.draft()
    with sm.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == student.upload).values(deleted_at=_now())
        )
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == teacher.paper)
            .values(deleted_at=_now())
        )
    with sm.begin() as session:
        _not_found(session, lambda s: student.publish(s))
        _not_found(session, lambda s: teacher.publish(s, generation))


# --- publish_in: the switches and epochs (v17 §6.2) ---------------------------------------


def test_nothing_publishes_while_the_feature_is_off(sm: sessionmaker[Session]) -> None:
    student = Student(sm)
    teacher = Teacher(sm, linked=False)
    generation = teacher.draft()
    for main, mcq in ((False, False), (False, True), (None, None)):
        _set_switches(sm, main=main, mcq=mcq)
        for call in (
            lambda s: student.publish(s),
            lambda s: teacher.publish(s, generation),
        ):
            with pytest.raises(repo.FeatureOffError) as caught, sm.begin() as session:
                call(session)
            assert caught.value.code == "feature_off"
    assert _state(sm, student.generation) == "draft"
    _set_switches(sm, main=False, mcq=False)


def test_a_result_claimed_before_a_switch_off_cannot_publish_after_re_enable(
    sm: sessionmaker[Session],
) -> None:
    """The claim holds epoch 0; the switch went off (1) and back on. The epoch moved."""
    student = Student(sm)
    _set_switches(sm, main_epoch=1)
    with pytest.raises(repo.FeatureOffError), sm.begin() as session:
        student.publish(session)
    assert _state(sm, student.generation) == "draft"
    _set_switches(sm, main_epoch=0)  # control: the claim's own epoch publishes
    with sm.begin() as session:
        assert isinstance(student.publish(session), repo.Published)
    _set_switches(sm, main=False, mcq=False)


def test_the_mcq_epoch_and_switch_matter_only_to_mcq_or_unknown_formats(
    sm: sessionmaker[Session],
) -> None:
    theory = Student(sm)
    mcq = Student(sm, format="mcq")
    _set_switches(sm, main=True, mcq=False, mcq_epoch=1)
    with sm.begin() as session:
        assert isinstance(theory.publish(session), repo.Published)  # no MCQ switch read
    with pytest.raises(repo.FeatureOffError), sm.begin() as session:
        mcq.publish(session)
    _set_switches(sm, main=True, mcq=True, mcq_epoch=1)  # on again, but not the claim's epoch
    with pytest.raises(repo.FeatureOffError), sm.begin() as session:
        mcq.publish(session)
    _set_switches(sm, main=True, mcq=True, mcq_epoch=0)
    with sm.begin() as session:
        assert isinstance(mcq.publish(session), repo.Published)
    _set_switches(sm, main=False, mcq=False)


def test_publishing_holds_the_switch_rows_until_it_commits(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """A concurrent switch-off must wait for the write, so none lands after the off."""
    student = Student(sm)
    with sm.begin() as session:
        student.publish(session)
        with sm() as other, pytest.raises(OperationalError) as caught:
            other.execute(
                sa.text("SELECT 1 FROM feature_switches WHERE name = :n FOR UPDATE NOWAIT"),
                {"n": repo.MAIN_SWITCH},
            )
        assert "could not obtain lock" in str(caught.value)


# --- publish_in: the generation's state (v5 §5.3 step 4) ---------------------------------


@pytest.mark.parametrize("state", ["claimed", "held", "failed", "superseded", "withdrawn"])
def test_only_a_draft_or_current_generation_publishes(
    sm: sessionmaker[Session], switches_on: None, state: str
) -> None:
    student = Student(sm, state=state)
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        student.publish(session)
    assert caught.value.code == "stale_generation"
    assert _publications(sm, upload_id=student.upload) == []


def test_a_replaced_generation_cannot_come_back(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm, state="replaced")
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        student.publish(session)
    assert caught.value.code == "stale_generation"


def test_the_scope_must_be_partial_and_equal_the_stored_one(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    for scope in ("complete", "unverified_completeness", "nonsense"):
        with pytest.raises(repo.ShapeError) as caught, sm.begin() as session:
            student.publish(session, scope=scope)
        assert caught.value.status == 422
    assert _state(sm, student.generation) == "draft"


@pytest.mark.parametrize("newer_state", ["claimed", "draft", "current"])
def test_a_newer_claim_makes_an_older_generation_stale(
    sm: sessionmaker[Session], switches_on: None, newer_state: str
) -> None:
    student = Student(sm)
    _generation(sm, upload=student.upload, number=2, state=newer_state)
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        student.publish(session)
    assert caught.value.code == "stale_generation"


@pytest.mark.parametrize("newer_state", ["superseded", "failed", "held", "withdrawn"])
def test_a_newer_generation_that_ended_without_a_result_does_not_block(
    sm: sessionmaker[Session], switches_on: None, newer_state: str
) -> None:
    student = Student(sm)
    _generation(sm, upload=student.upload, number=2, state=newer_state)
    with sm.begin() as session:
        assert isinstance(student.publish(session), repo.Published)


#: A generation that ended without a result keeps the basis it proved (v17 §6.1 clears the
#: content, not the classification), so it can still say "the pages are missing".
_PROVED: dict[str, Any] = {"completeness_basis": "known_missing_zero", "evidence_version": "ev-1"}


#: The older draft that must not publish: an unproven (``unknown``) one, and a proven partial.
_OLDER_DRAFTS = pytest.mark.parametrize(
    "older", [("unverified_completeness", "unknown"), ("partial", None)]
)
_ENDED_STATES = pytest.mark.parametrize("newer_state", ["held", "failed"])


@_OLDER_DRAFTS
@_ENDED_STATES
def test_a_student_draft_is_stale_behind_a_newer_run_that_proved_absence(
    sm: sessionmaker[Session],
    switches_on: None,
    newer_state: str,
    older: tuple[str, str | None],
) -> None:
    """D3 A (I1): the newer run proved the pages missing and ended in a hold or a failure. The
    older run, which never proved it, must not publish what that run was withdrawn to prevent.

    A classification never goes back to unknown by trying again (v17 §2.2), so the older
    generation is stale whichever way the newer one ended.
    """
    scope, basis = older
    student = Student(sm, scope=scope, basis=basis)
    _generation(sm, upload=student.upload, number=2, state=newer_state, **_PROVED)
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        student.publish(session, scope=scope)
    assert caught.value.code == "stale_generation"
    assert _publications(sm, upload_id=student.upload) == []


@_OLDER_DRAFTS
@_ENDED_STATES
def test_a_teacher_draft_is_stale_behind_a_newer_run_that_proved_absence(
    sm: sessionmaker[Session],
    switches_on: None,
    newer_state: str,
    older: tuple[str, str | None],
) -> None:
    """The same rule on a teacher paper, which skips the teacher's mandatory acknowledgement of
    a proven-missing set if it publishes the older draft instead."""
    scope, basis = older
    teacher = Teacher(sm, linked=False)
    first = teacher.draft(scope=scope, basis=basis)
    _generation(sm, paper=teacher.paper, number=2, state=newer_state, **_PROVED)
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        teacher.publish(session, first, scope=scope)
    assert caught.value.code == "stale_generation"
    assert _state(sm, first) == "draft"


@pytest.mark.parametrize("newer_state", ["held", "failed"])
@pytest.mark.parametrize("basis", ["unknown", None])
def test_a_newer_held_or_failed_generation_that_proved_nothing_does_not_block(
    sm: sessionmaker[Session], switches_on: None, newer_state: str, basis: str | None
) -> None:
    """The control for the test above: only the proved basis blocks, not the end state."""
    student = Student(sm)
    extra: dict[str, Any] = (
        {} if basis is None else {"completeness_basis": basis, "evidence_version": "ev-1"}
    )
    _generation(sm, upload=student.upload, number=2, state=newer_state, **extra)
    with sm.begin() as session:
        assert isinstance(student.publish(session), repo.Published)


@pytest.mark.parametrize("newer_state", ["superseded", "withdrawn"])
def test_a_newer_generation_that_was_overtaken_or_withdrawn_does_not_block_even_if_proved(
    sm: sessionmaker[Session], switches_on: None, newer_state: str
) -> None:
    student = Student(sm)
    _generation(sm, upload=student.upload, number=2, state=newer_state, **_PROVED)
    with sm.begin() as session:
        assert isinstance(student.publish(session), repo.Published)


def test_a_newer_side_claim_does_not_block_a_main_publish(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    _generation(sm, upload=student.upload, number=2, lane="side", state="claimed")
    with sm.begin() as session:
        assert isinstance(student.publish(session), repo.Published)


def test_the_pages_must_be_the_ones_the_generation_read(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        student.publish(session, input_revision_of=_revision("changed"))
    assert caught.value.code == "pages_changed"
    assert _state(sm, student.generation) == "draft"


def test_a_withdrawn_evidence_version_cannot_publish(
    sm: sessionmaker[Session], switches_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    student = Student(sm)
    monkeypatch.setattr(repo, "EVIDENCE_DENYLIST", frozenset({"ev-1"}))
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        student.publish(session)
    assert caught.value.code == "evidence_withdrawn"
    monkeypatch.setattr(repo, "EVIDENCE_DENYLIST", frozenset({"ev-2"}))  # control: another one
    with sm.begin() as session:
        assert isinstance(student.publish(session), repo.Published)


# --- publish_in: flags and acknowledgements (v17 §5.1 table) -------------------------------


def test_a_student_gets_no_known_missing_result_with_a_flagged_leaf(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """D3 A: any flagged leaf, no result for the student, whatever the basis names."""
    partial = Student(sm, flagged=["q1"])
    zero = Student(sm, scope="unverified_completeness", basis="known_missing_zero", flagged=["q1"])
    for student, scope in ((partial, "partial"), (zero, "unverified_completeness")):
        with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
            student.publish(session, scope=scope)
        assert caught.value.code == "unresolved_leaves"
        assert _publications(sm, upload_id=student.upload) == []


def test_a_student_without_flags_publishes_a_known_missing_result(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    zero = Student(sm, scope="unverified_completeness", basis="known_missing_zero")
    with sm.begin() as session:
        assert isinstance(zero.publish(session, scope="unverified_completeness"), repo.Published)


def test_a_student_unknown_result_publishes_with_flags_and_no_acknowledgement(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The carve-out: still-unknown evidence shows with its flags; the list stays empty."""
    student = Student(sm, scope="unverified_completeness", basis="unknown", flagged=["q1", "q2"])
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        student.publish(session, scope="unverified_completeness", acknowledged_leaf_ids={"q1"})
    assert caught.value.code == "unacknowledged"  # an acknowledgement here claims a review
    with sm.begin() as session:
        outcome = student.publish(session, scope="unverified_completeness")
    assert isinstance(outcome, repo.Published)
    assert outcome.publication is not None
    assert outcome.publication.acknowledged_leaf_ids == []


def test_a_teacher_acknowledges_exactly_the_flagged_set(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    teacher = Teacher(sm, linked=False)
    generation = teacher.draft(flagged=["q1", "q2"])
    for acknowledged in (set(), {"q1"}, {"q1", "q2", "q3"}, {"q3"}):
        with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
            teacher.publish(session, generation, acknowledged_leaf_ids=frozenset(acknowledged))
        assert caught.value.code == "unacknowledged"
    assert _state(sm, generation) == "draft"
    with sm.begin() as session:  # control: the exact set
        teacher.publish(session, generation, acknowledged_leaf_ids=frozenset({"q2", "q1"}))
    assert _state(sm, generation) == "current"


def test_unacknowledged_carries_the_set_the_teacher_must_acknowledge(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """M6 (v5 §5.3 step 5): the route answers 409 with the list, so the error holds it."""
    teacher = Teacher(sm, linked=False)
    generation = teacher.draft(flagged=["q2", "q1"])
    with pytest.raises(repo.UnacknowledgedError) as caught, sm.begin() as session:
        teacher.publish(session, generation, acknowledged_leaf_ids=frozenset({"q3"}))
    assert caught.value.code == "unacknowledged"
    assert caught.value.status == 409
    assert caught.value.leaf_ids == ("q1", "q2")  # the required set, sorted, not what was sent


def test_unacknowledged_names_nothing_for_still_unknown_evidence(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm, scope="unverified_completeness", basis="unknown", flagged=["q1"])
    with pytest.raises(repo.UnacknowledgedError) as caught, sm.begin() as session:
        student.publish(session, scope="unverified_completeness", acknowledged_leaf_ids={"q1"})
    assert caught.value.leaf_ids == ()  # nothing may be acknowledged here


def test_a_teacher_unknown_result_needs_no_acknowledgement(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    teacher = Teacher(sm, linked=False)
    generation = teacher.draft(scope="unverified_completeness", basis="unknown", flagged=["q1"])
    with sm.begin() as session:
        teacher.publish(session, generation, scope="unverified_completeness")
    assert _state(sm, generation) == "current"


# --- publish_in: an official result beats a partial (v5 §5.3 step 6) -----------------------


def test_a_student_partial_is_refused_while_a_live_attempt_exists(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    with sm.begin() as session:
        session.add(
            Attempt(
                user_id=student.owner,
                upload_id=student.upload,
                subject_code="0625",
                session_month=SessionMonth.may_june,
                session_year=2024,
                paper_number=4,
                paper_variant=2,
                awarded_marks=30,
                maximum_marks=40,
                percentage=75.0,
                recorded_at=_now(),
                origin=AttemptOrigin.past_paper,
            )
        )
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        student.publish(session)
    assert caught.value.code == "official_result_live"
    with sm.begin() as session:  # a deleted attempt is not a live result
        session.execute(
            sa.update(Attempt).where(Attempt.upload_id == student.upload).values(deleted_at=_now())
        )
    with sm.begin() as session:
        assert isinstance(student.publish(session), repo.Published)


def test_a_teacher_partial_is_refused_while_the_paper_has_a_report(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    teacher = Teacher(sm, linked=False, paper={"report_json": {"total": 1}})
    generation = teacher.draft()
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        teacher.publish(session, generation)
    assert caught.value.code == "official_result_live"
    assert _state(sm, generation) == "draft"


# --- publish_in: the write (v5 §5.3 step 7) ----------------------------------------------


def test_publishing_writes_the_publication_the_caller_asked_for(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    with sm.begin() as session:
        published = student.publish(session, idempotency_key="key-1")
    (row,) = _publications(sm, upload_id=student.upload)
    assert isinstance(published, repo.Published)
    assert published.publication is not None
    assert row.id == published.publication.id
    assert (row.kind, row.scope, row.lane, row.authority) == (
        "partial",
        "partial",
        "main",
        "owner_consent",
    )
    assert (row.student_id, row.approved_by, row.teacher_paper_id) == (
        student.owner,
        student.owner,
        None,
    )
    assert (row.generation_id, row.attempt_id) == (student.generation, None)
    assert (row.idempotency_key, row.retired_at, row.retire_reason) == ("key-1", None, None)
    assert row.acknowledged_leaf_ids == []
    assert len(row.request_digest) == 64
    assert _state(sm, student.generation) == "current"


def test_a_newer_publication_replaces_the_live_one(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    first = Student(sm)
    with sm.begin() as session:
        first.publish(session)
    second = _generation(sm, upload=first.upload, number=2)  # drafted after the first went out
    with sm.begin() as session:
        first.publish(session, generation_id=second)
    assert _state(sm, first.generation) == "replaced"
    assert _state(sm, second) == "current"
    rows = _publications(sm, upload_id=first.upload)
    live = [r for r in rows if r.retired_at is None]
    retired = [r for r in rows if r.retired_at is not None]
    assert [r.generation_id for r in live] == [second]
    assert [(r.generation_id, r.retire_reason) for r in retired] == [
        (first.generation, "superseded")
    ]


def test_a_teacher_uploader_only_publish_writes_no_publication_row(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    teacher = Teacher(sm, linked=True)  # linked, but the uploader-only view names nobody
    first = teacher.draft()
    with sm.begin() as session:
        assert teacher.publish(session, first) == repo.Published(first, None)
    assert _state(sm, first) == "current"
    second = teacher.draft(number=2)
    with sm.begin() as session:
        assert teacher.publish(session, second) == repo.Published(second, None)
    assert (_state(sm, first), _state(sm, second)) == ("replaced", "current")
    assert _publications(sm, teacher_paper_id=teacher.paper) == []


def test_a_teacher_republishing_a_current_generation_is_a_no_op(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    teacher = Teacher(sm, linked=False)
    generation = teacher.draft()
    for _ in range(2):
        with sm.begin() as session:
            teacher.publish(session, generation)
    assert _state(sm, generation) == "current"


# --- publish_in: idempotency (v5 §5.3 step 2) --------------------------------------------


def _receipts(sm: sessionmaker[Session], **where: Any) -> list[PublishReceipt]:
    with sm() as session:
        stmt = sa.select(PublishReceipt)
        for column, value in where.items():
            stmt = stmt.where(getattr(PublishReceipt, column) == value)
        return list(session.scalars(stmt))


def test_the_same_key_and_request_replays_the_first_publication(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    with sm.begin() as session:
        first = student.publish(session, idempotency_key="same")
    with sm.begin() as session:
        again = student.publish(session, idempotency_key="same")
    assert isinstance(first, repo.Published)
    assert first.publication is not None
    assert isinstance(again, repo.Replayed)
    assert again.generation_id == student.generation
    assert again.publication_id == first.publication.id
    assert again.live  # the publication is unretired and its generation is still current
    assert again.publication is not None
    assert again.publication.id == first.publication.id
    assert len(_publications(sm, upload_id=student.upload)) == 1


def test_a_replay_never_hands_back_a_retired_publication_to_render(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """I3 (v17 §5.1): a replay may return the status, "not the body of a retired or no-longer-
    authorized result". Gen 1 is published with key K1, then gen 2 replaces it. A late retry of
    K1 is answered with the original success as a status, and no row: a route that rendered the
    row would show a superseded result as current."""
    student = Student(sm)
    with sm.begin() as session:
        first = student.publish(session, idempotency_key="k1")
    second = _generation(sm, upload=student.upload, number=2)
    with sm.begin() as session:
        student.publish(session, generation_id=second, idempotency_key="k2")
    with sm.begin() as session:
        again = student.publish(session, idempotency_key="k1")
    assert isinstance(first, repo.Published)
    assert first.publication is not None
    assert isinstance(again, repo.Replayed)
    assert again.publication_id == first.publication.id  # it says what happened
    assert not again.live
    assert again.publication is None  # and gives nothing to render
    assert again.generation_state == "replaced"
    assert [
        (r.generation_id, r.retire_reason)
        for r in _publications(sm, upload_id=student.upload)
        if r.retired_at is not None
    ] == [(student.generation, "superseded")]
    assert _state(sm, second) == "current"  # the replay changed nothing


def test_a_replay_is_not_live_when_its_generation_is_no_longer_current(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The two halves of "live" are separate: an unretired row whose generation was demoted
    (a half-finished retirement is the case this guards) is still not to be rendered."""
    student = Student(sm)
    with sm.begin() as session:
        student.publish(session, idempotency_key="k")
    with sm.begin() as session:
        session.execute(
            sa.update(MarkingGeneration)
            .where(MarkingGeneration.id == student.generation)
            .values(state="replaced")
        )
    with sm.begin() as session:
        again = student.publish(session, idempotency_key="k")
    assert isinstance(again, repo.Replayed)
    assert not again.live
    assert again.publication is None


def test_a_replay_is_not_live_when_its_publication_was_retired_though_the_generation_is_current(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The other half of "live": the same generation published again under a new key retires its
    own first publication, so the first key's row is retired while the generation is current."""
    student = Student(sm)
    with sm.begin() as session:
        first = student.publish(session, idempotency_key="k1")
    with sm.begin() as session:
        second = student.publish(session, idempotency_key="k2")
    assert isinstance(first, repo.Published)
    assert isinstance(second, repo.Published)
    assert first.publication is not None
    assert second.publication is not None
    assert first.publication.id != second.publication.id
    with sm.begin() as session:
        old = student.publish(session, idempotency_key="k1")
        new = student.publish(session, idempotency_key="k2")
    assert isinstance(old, repo.Replayed)
    assert (old.publication_id, old.live, old.publication) == (first.publication.id, False, None)
    assert isinstance(new, repo.Replayed)
    assert new.live
    assert new.publication is not None
    assert new.publication.id == second.publication.id
    assert _state(sm, student.generation) == "current"


def test_a_teacher_uploader_only_publish_leaves_a_receipt_and_no_publication(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """I4 (v17 §5.1): the uploader-only response needs a replay receipt without synthesizing a
    student publication. The receipt holds the actor, key, digest and generation."""
    teacher = Teacher(sm, linked=True)
    generation = teacher.draft()
    with sm.begin() as session:
        outcome = teacher.publish(session, generation, idempotency_key="up-1")
    assert outcome == repo.Published(generation, None)
    assert _publications(sm, teacher_paper_id=teacher.paper) == []
    (receipt,) = _receipts(sm, actor_id=teacher.teacher)
    assert (receipt.generation_id, receipt.publication_id) == (generation, None)
    assert receipt.idempotency_key == "up-1"
    assert len(receipt.request_digest) == 64


def test_an_uploader_only_key_reused_for_another_request_is_refused(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """I4: gen 1 with K, then gen 2 with K, is ``key_reused``, not a second publish."""
    teacher = Teacher(sm, linked=False)
    first = teacher.draft()
    with sm.begin() as session:
        teacher.publish(session, first, idempotency_key="K")
    second = teacher.draft(number=2)
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        teacher.publish(session, second, idempotency_key="K")
    assert caught.value.code == "key_reused"
    assert (_state(sm, first), _state(sm, second)) == ("current", "draft")


def test_an_uploader_only_retry_after_a_newer_publish_returns_the_original_success(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """I4: the response to K1 was lost. Gen 2 was published meanwhile. The retry of K1 is not
    ``stale_generation``: it is the success the first call already had, as a status."""
    teacher = Teacher(sm, linked=False)
    first = teacher.draft()
    with sm.begin() as session:
        teacher.publish(session, first, idempotency_key="K1")
    second = teacher.draft(number=2)
    with sm.begin() as session:
        teacher.publish(session, second, idempotency_key="K2")
    assert (_state(sm, first), _state(sm, second)) == ("replaced", "current")
    with sm.begin() as session:
        again = teacher.publish(session, first, idempotency_key="K1")
    assert isinstance(again, repo.Replayed)
    assert (again.generation_id, again.publication_id) == (first, None)
    assert not again.live  # gen 1 is no longer the current result
    assert again.publication is None
    assert (_state(sm, first), _state(sm, second)) == ("replaced", "current")  # unchanged
    assert len(_receipts(sm, actor_id=teacher.teacher)) == 2  # the retry wrote no third


def test_an_uploader_only_replay_of_the_current_generation_is_live(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    teacher = Teacher(sm, linked=False)
    generation = teacher.draft()
    with sm.begin() as session:
        teacher.publish(session, generation, idempotency_key="K")
    with sm.begin() as session:
        again = teacher.publish(session, generation, idempotency_key="K")
    assert again == repo.Replayed(generation, None, live=True, generation_state="current")


def test_the_same_key_with_another_request_is_refused(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    with sm.begin() as session:
        student.publish(session, idempotency_key="reused")
    other = _generation(sm, upload=student.upload, number=2)
    with pytest.raises(repo.MissingPagesError) as caught, sm.begin() as session:
        student.publish(session, generation_id=other, idempotency_key="reused")
    assert caught.value.code == "key_reused"
    assert len(_publications(sm, upload_id=student.upload)) == 1


def test_a_replay_is_checked_against_the_record_and_authority_first(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """M2: a replay never outranks authority and visibility (v17 §5.1). The owner who sent the
    key replays it after the upload was deleted, or under an authority that is not theirs: 404,
    and no publication, not the first answer.

    Each case is red if the key lookup moves ahead of the record lock: the first, because the
    lookup does not see a soft delete; the second, because the lookup would answer
    ``key_reused`` and so confirm the key exists.
    """
    student = Student(sm)
    with sm.begin() as session:
        student.publish(session, idempotency_key="secret")
    with sm.begin() as session:  # control: nothing is refused yet, the replay answers
        assert isinstance(student.publish(session, idempotency_key="secret"), repo.Replayed)
    with sm.begin() as session:
        _not_found(
            session,
            lambda s: student.publish(s, authority="teacher_publish", idempotency_key="secret"),
        )
    with sm.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == student.upload).values(deleted_at=_now())
        )
    with sm.begin() as session:
        _not_found(session, lambda s: student.publish(s, idempotency_key="secret"))


def test_another_person_who_guesses_the_key_learns_nothing(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student = Student(sm)
    with sm.begin() as session:
        student.publish(session, idempotency_key="secret")
    stranger = _student(sm)
    with sm.begin() as session:
        _not_found(
            session,
            lambda s: student.publish(
                s, actor_id=stranger, student_id=stranger, idempotency_key="secret"
            ),
        )


def test_a_replay_while_the_feature_is_off_is_refused(sm: sessionmaker[Session]) -> None:
    student = Student(sm)
    _set_switches(sm)
    with sm.begin() as session:
        student.publish(session, idempotency_key="k")
    _set_switches(sm, main=False, mcq=False)
    with pytest.raises(repo.FeatureOffError), sm.begin() as session:
        student.publish(session, idempotency_key="k")


# --- publish_in: concurrency --------------------------------------------------------------


def test_two_publishers_of_one_record_leave_one_live_result(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    first = Student(sm)
    second = _generation(sm, upload=first.upload, number=2)
    outcomes: list[object] = []
    barrier = threading.Barrier(2)

    def run(generation: uuid.UUID) -> None:
        barrier.wait()
        try:
            with sm.begin() as session:
                first.publish(session, generation_id=generation)
            outcomes.append("published")
        except repo.MissingPagesError as err:
            outcomes.append(err.code)
        except Exception as err:  # a unique-index error would be a missed lock
            outcomes.append(f"crash:{err!r}")

    threads = [threading.Thread(target=run, args=(g,)) for g in (first.generation, second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert not any(str(o).startswith("crash") for o in outcomes), outcomes
    assert len(outcomes) == 2
    with sm() as session:
        states = (
            session.execute(
                sa.select(MarkingGeneration.state).where(
                    MarkingGeneration.upload_id == first.upload
                )
            )
            .scalars()
            .all()
        )
    assert states.count("current") == 1
    live = [r for r in _publications(sm, upload_id=first.upload) if r.retired_at is None]
    assert len(live) == 1
    assert _mismatched_for(sm, upload_id=first.upload) == []


def test_a_page_replacement_that_commits_while_publish_waits_is_seen(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """I2: the inputs are read under the record lock, so a replacement that commits first counts.

    The writer holds the upload row and changes its page count. The publish queues behind it.
    When the writer commits, the publish must compare the generation with the NEW pages. A
    revision worked out before the lock would still read the old ones and publish a result
    marked on pages that are gone.
    """
    student = Student(sm, input_revision="3")
    with sm.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == student.upload).values(page_count=3))
    seen: list[str] = []
    outcome: list[object] = []

    def revision_of(record: Upload | TeacherPaper) -> str:
        assert isinstance(record, Upload)
        seen.append(str(record.page_count))
        return str(record.page_count)

    def publish() -> None:
        try:
            with sm.begin() as session:
                student.publish(session, input_revision_of=revision_of)
            outcome.append("published")
        except repo.MissingPagesError as err:
            outcome.append(err.code)

    with sm.begin() as replacer:
        replacer.execute(sa.select(Upload.id).where(Upload.id == student.upload).with_for_update())
        thread = threading.Thread(target=publish)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)
        assert not outcome  # queued behind the replacement
        replacer.execute(sa.update(Upload).where(Upload.id == student.upload).values(page_count=4))
    thread.join(timeout=10)
    assert outcome == ["pages_changed"]
    assert seen == ["4"]  # read once, after the lock, from the committed row
    assert _state(sm, student.generation) == "draft"


def test_the_same_key_on_two_records_at_once_is_key_reused_not_a_crash(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """M1: one actor and one key on two records. The record locks differ, so neither request sees
    the other's key until it commits. The loser must read as ``key_reused`` (409), not as a
    unique-index error (500)."""
    owner = _student(sm)
    uploads = [seed_upload(sm, owner) for _ in range(2)]
    generations = [_generation(sm, upload=u) for u in uploads]
    outcome: list[str] = []

    def publish(session: Session, generation: uuid.UUID) -> None:
        repo.publish_in(
            session,
            generation_id=generation,
            scope="partial",
            student_id=owner,
            actor_id=owner,
            authority="owner_consent",
            acknowledged_leaf_ids=frozenset(),
            idempotency_key="shared-key",
            input_revision_of=lambda _record: "rev",
        )

    def second() -> None:
        try:
            with sm.begin() as session:
                publish(session, generations[1])
            outcome.append("published")
        except repo.MissingPagesError as err:
            outcome.append(err.code)
        except Exception as err:  # the unique-index error this test exists to refuse
            outcome.append(f"crash:{type(err).__name__}")

    with sm.begin() as first:
        publish(first, generations[0])  # written, not yet committed
        thread = threading.Thread(target=second)
        thread.start()
        assert wait_for_lock_waiters(sm, 1)  # queued on the first's unique key entry
        assert not outcome
    thread.join(timeout=10)
    assert outcome == ["key_reused"]
    assert _state(sm, generations[0]) == "current"
    assert _state(sm, generations[1]) == "draft"


def test_a_paper_publish_locks_its_batch_before_the_paper(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """M4 (v17 §4.1): batch, then paper, as every other paper path does. Holding the batch row
    makes a publish of one of its papers wait; a publish that locks the paper alone would not."""
    teacher = _teacher(sm)
    batch = uuid.uuid4()
    with sm.begin() as session:
        session.add(TeacherUploadBatch(id=batch, uploaded_by=teacher))
    paper = seed_teacher_paper(sm, teacher, batch_id=batch)
    generation = _generation(sm, paper=paper)
    done = threading.Event()

    def publish() -> None:
        with sm.begin() as session:
            repo.publish_in(
                session,
                generation_id=generation,
                scope="partial",
                student_id=None,
                actor_id=teacher,
                authority="teacher_publish",
                acknowledged_leaf_ids=frozenset(),
                idempotency_key=uuid.uuid4().hex,
                input_revision_of=lambda _record: "rev",
            )
        done.set()

    with sm.begin() as holder:
        holder.execute(
            sa.select(TeacherUploadBatch.id).where(TeacherUploadBatch.id == batch).with_for_update()
        )
        thread = threading.Thread(target=publish)
        thread.start()
        assert wait_for_lock_waiters(sm, 1, timeout=3.0)  # waiting on the batch row
        assert not done.is_set()
    thread.join(timeout=10)
    assert done.is_set()
    assert _state(sm, generation) == "current"
