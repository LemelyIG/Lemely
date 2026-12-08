"""Plumbing for the B8 slice S7 tests: claim admission of the missing-pages feature.

Two worlds (a student's upload and a teacher's paper) that share one interface, a request builder
that writes a valid :class:`ClaimRequest`, a seed for the generations a record may already carry,
and the two-connection helpers. Seeds write valid rows, so a refusal in a test comes from the code
under test and not from a fixture the schema rejects. The database is one throwaway per test module
(:func:`tests.mp_s5_support.throwaway_database`); every read-back uses a fresh session.
"""

from __future__ import annotations

import contextlib
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from lemely.db import missing_pages_claim as mpc
from lemely.db import missing_pages_lifecycle as life
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import MembershipRole, Role, UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.missing_pages import MarkingGeneration
from lemely.db.models.orgs import School, SchoolMembership
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.session import INCLUDE_DELETED
from tests.marking_fixtures import seed_teacher_paper, seed_upload, seed_user
from tests.mp_s5_support import (  # noqa: F401  (re-exported for the test module)
    gen_row,
    paper_row,
    progress,
    progress_row,
    seed_attempt,
    set_switches,
    throwaway_database,
    upload_row,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

DT = sa.DateTime(timezone=True)
PHOTOS = "scan.pdf"  # what the seeded records report as their photos (original_filename)
PAPER = "0580/42/MJ24"
MISSING = ("q4", "q5")
EVIDENCE = "ev-1"
STAMP = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
POLICY = life.DEFAULT_POLICY


def clock(offset: timedelta = timedelta(0)) -> Any:
    """The database clock plus ``offset``, as an expression a seed can store."""
    return sa.func.clock_timestamp(type_=DT) + offset


def inputs_of(record: Upload | TeacherPaper) -> life.CurrentInputs:
    """The record's photos as seen now: its file name, which the seeds fix at ``scan.pdf``."""
    return life.CurrentInputs(photos=record.original_filename or "")


def no_reservation(session: Session, admitted: mpc.Admitted) -> None:
    """The billing hook of tests that are not about billing: reserve nothing."""


def known_early(
    missing: tuple[str, ...] = MISSING, evidence_version: str = EVIDENCE
) -> mpc.KnownEarly:
    return mpc.KnownEarly(missing=mpc.canonical_list(missing), evidence_version=evidence_version)


# --- the worlds ----------------------------------------------------------------------------


class World:
    """One record a claim can target; the two kinds share this interface."""

    kind: str
    sm: sessionmaker[Session]
    actor: uuid.UUID
    role: Role
    ids: dict[str, uuid.UUID]
    record_id: uuid.UUID

    def request(
        self,
        *,
        admission: mpc.KnownEarly | mpc.Unproven | None = None,
        confirmed_paper: str | None = PAPER,
        format: str | None = "theory",
        photos: str = PHOTOS,
        digest: str | None = None,
        actor_id: uuid.UUID | None = None,
        venue: str | None = None,
        **over: Any,
    ) -> mpc.ClaimRequest:
        """A valid request for this record (``digest`` and ``venue`` default to consistent ones)."""
        admission = admission if admission is not None else mpc.Unproven()
        if digest is None:
            digest = (
                mpc.list_digest(admission.missing)
                if isinstance(admission, mpc.KnownEarly)
                else mpc.UNPROVEN_DIGEST
            )
        values: dict[str, Any] = {
            "actor_id": actor_id or self.actor,
            "upload_id": self.ids.get("upload_id"),
            "paper_id": self.ids.get("paper_id"),
            "photos": photos,
            "confirmed_paper": confirmed_paper,
            "format": format if confirmed_paper is not None else None,
            "admission": admission,
            "consent": mpc.Consent(
                list_digest=digest,
                venue=venue or ("student_web" if self.kind == "student" else "teacher_web"),  # type: ignore[arg-type]
            ),
        }
        values.update(over)
        return mpc.ClaimRequest(**values)

    def claim_row(self, **kw: Any) -> uuid.UUID:
        raise NotImplementedError

    def generations(self) -> list[MarkingGeneration]:
        """Every generation of the record, oldest first (a fresh session)."""
        column = (
            MarkingGeneration.upload_id
            if self.kind == "student"
            else MarkingGeneration.teacher_paper_id
        )
        with self.sm() as session:
            return list(
                session.scalars(
                    sa.select(MarkingGeneration)
                    .where(column == self.record_id)
                    .order_by(MarkingGeneration.generation)
                )
            )

    def status(self) -> UploadStatus:
        raise NotImplementedError

    def updated_at(self) -> datetime:
        raise NotImplementedError

    def set_updated_at(self, offset: timedelta) -> None:
        raise NotImplementedError

    def set_status(self, status: UploadStatus) -> None:
        raise NotImplementedError

    def delete(self) -> None:
        raise NotImplementedError

    def go_official(self) -> None:
        """Give the record an official result: a live attempt, or a stored report."""
        raise NotImplementedError

    def lock_row(self, session: Session, *, nowait: bool = False) -> None:
        raise NotImplementedError

    def make_official(self, session: Session) -> None:
        """Write an official result inside ``session`` (a result that lands during a lock wait)."""
        raise NotImplementedError

    def official_state(self) -> tuple[Any, ...]:
        """What an ordinary run owns: a side claim and a rolled-back claim leave it as it was."""
        raise NotImplementedError


class _SessionAsMaker:
    """Lets a seed that takes a sessionmaker write inside a transaction the test already holds."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def begin(self) -> contextlib.AbstractContextManager[Session]:
        return contextlib.nullcontext(self._session)


class StudentWorld(World):
    """A student's upload, optionally with a progress row at ``attempt`` and a live attempt."""

    kind = "student"

    def __init__(
        self,
        sm: sessionmaker[Session],
        *,
        status: UploadStatus = UploadStatus.pending,
        attempt: int | None = None,
        live_attempt: bool = False,
    ) -> None:
        self.sm = sm
        self.role = Role.student
        self.actor = seed_user(sm, Role.student)
        self.owner = self.actor
        self.upload = seed_upload(sm, self.actor, status=status)
        self.ids = {"upload_id": self.upload}
        self.record_id = self.upload
        if attempt is not None:
            progress(sm, self.upload, attempt=attempt, owner_kind="student")
        if live_attempt:
            self.go_official()

    def go_official(self) -> None:
        seed_attempt(self.sm, self.owner, self.upload)

    def claim_row(self, **kw: Any) -> uuid.UUID:
        kw.setdefault("run_attempt", progress_attempt(self.sm, self.upload))
        return seed_claim(self.sm, upload=self.upload, **kw)

    def status(self) -> UploadStatus:
        return upload_row(self.sm, self.upload).status

    def updated_at(self) -> datetime:
        return upload_row(self.sm, self.upload).updated_at

    def set_updated_at(self, offset: timedelta) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(Upload).where(Upload.id == self.upload).values(updated_at=clock(offset))
            )

    def set_status(self, status: UploadStatus) -> None:
        with self.sm.begin() as session:
            session.execute(sa.update(Upload).where(Upload.id == self.upload).values(status=status))

    def delete(self) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(Upload).where(Upload.id == self.upload).values(deleted_at=clock())
            )

    def rename_photos(self, name: str) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(Upload).where(Upload.id == self.upload).values(original_filename=name)
            )

    def lock_row(self, session: Session, *, nowait: bool = False) -> None:
        session.execute(
            sa.select(Upload.id).where(Upload.id == self.upload).with_for_update(nowait=nowait)
        )

    def make_official(self, session: Session) -> None:
        self.lock_row(session)  # every attempt write takes the upload lock first
        seed_attempt(_SessionAsMaker(session), self.owner, self.upload)  # type: ignore[arg-type]
        session.flush()

    def official_state(self) -> tuple[Any, ...]:
        return (self.status(), self.updated_at(), progress_attempt(self.sm, self.upload))


class TeacherWorld(World):
    """A teacher's paper, optionally with a stored report (an official result) and a stamp."""

    kind = "teacher"

    def __init__(
        self,
        sm: sessionmaker[Session],
        *,
        status: UploadStatus = UploadStatus.pending,
        report: bool = False,
        stamp: datetime | None = None,
    ) -> None:
        self.sm = sm
        self.role = Role.teacher
        self.actor = seed_user(sm, Role.teacher)
        self.teacher = self.actor
        fields: dict[str, Any] = {"status": status, "run_started_at": stamp}
        if report:
            fields["report_json"] = {"total": 40}
        self.paper = seed_teacher_paper(sm, self.actor, **fields)
        self.ids = {"paper_id": self.paper}
        self.record_id = self.paper

    def go_official(self) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == self.paper)
                .values(report_json={"total": 40})
            )

    def claim_row(self, **kw: Any) -> uuid.UUID:
        return seed_claim(self.sm, paper=self.paper, **kw)

    def status(self) -> UploadStatus:
        return paper_row(self.sm, self.paper).status

    def updated_at(self) -> datetime:
        return paper_row(self.sm, self.paper).updated_at

    def set_updated_at(self, offset: timedelta) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == self.paper)
                .values(updated_at=clock(offset))
            )

    def set_status(self, status: UploadStatus) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper).where(TeacherPaper.id == self.paper).values(status=status)
            )

    def stamp(self) -> datetime | None:
        return paper_row(self.sm, self.paper).run_started_at

    def delete(self) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == self.paper)
                .values(deleted_at=clock())
            )

    def rename_photos(self, name: str) -> None:
        with self.sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == self.paper)
                .values(original_filename=name)
            )

    def lock_row(self, session: Session, *, nowait: bool = False) -> None:
        session.execute(
            sa.select(TeacherPaper.id)
            .where(TeacherPaper.id == self.paper)
            .with_for_update(nowait=nowait)
        )

    def make_official(self, session: Session) -> None:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == self.paper)
            .values(report_json={"total": 40})
        )

    def official_state(self) -> tuple[Any, ...]:
        row = paper_row(self.sm, self.paper)
        return (row.status, row.updated_at, row.run_started_at, row.stage)


def seed_school_admin(sm: sessionmaker[Session], teacher: uuid.UUID | None) -> uuid.UUID:
    """A ``school_admin`` of a school; ``teacher`` (if given) teaches there, so is theirs to see."""
    admin = seed_user(sm, Role.school_admin)
    with sm.begin() as session:
        school = School(name=f"school-{admin}")
        session.add(school)
        session.flush()
        session.add(
            SchoolMembership(
                school_id=school.id, user_id=admin, membership_role=MembershipRole.school_admin
            )
        )
        if teacher is not None:
            session.add(
                SchoolMembership(
                    school_id=school.id, user_id=teacher, membership_role=MembershipRole.teacher
                )
            )
    return admin


def progress_attempt(sm: sessionmaker[Session], upload: uuid.UUID) -> int:
    """The upload's official attempt (0 while it has no progress row)."""
    row = progress_row(sm, upload)
    return 0 if row is None else row.attempt


def upload_progress(sm: sessionmaker[Session], upload: uuid.UUID) -> MarkingProgress | None:
    return progress_row(sm, upload)


# --- generations a record may already carry -------------------------------------------------


def seed_claim(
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
    claim: str | None = None,
    **extra: Any,
) -> uuid.UUID:
    """A generation that has not produced a result: ``claimed`` or ended without one."""
    values: dict[str, Any] = {
        "generation": number,
        "lane": lane,
        "scope": "partial",
        "state": state,
        "claim_identity": claim or life.make_claim_identity(PHOTOS, PAPER),
        "consent_at": clock(),
        "main_epoch": 0,
        "mcq_epoch": 0,
        "format": "theory",
        "lease_expires_at": clock(expires),
        "completeness_basis": basis,
        "evidence_version": evidence,
    }
    if upload is not None:
        values.update(upload_id=upload, run_attempt=run_attempt)
    else:
        values.update(teacher_paper_id=paper, run_stamp=run_stamp)
    if acquired_ago is not None:
        values.update(lease_token=uuid.uuid4(), lease_acquired_at=clock(-acquired_ago))
    if state in ("held", "failed", "superseded", "withdrawn"):
        values["hold_reason"] = "worker_lost"
    elif stage is not None:
        values["progress"] = {"stage": stage}
    values.update(extra)
    with sm.begin() as session:
        row = MarkingGeneration(**values)
        session.add(row)
        session.flush()
        return row.id


def generation_state(sm: sessionmaker[Session], generation_id: uuid.UUID) -> MarkingGeneration:
    return gen_row(sm, generation_id)


def rows_of(sm: sessionmaker[Session], world: World) -> list[MarkingGeneration]:
    return world.generations()


def uploads_including_deleted(sm: sessionmaker[Session], upload: uuid.UUID) -> Upload | None:
    with sm() as session:
        return session.execute(
            sa.select(Upload)
            .where(Upload.id == upload)
            .execution_options(**{INCLUDE_DELETED: True})
        ).scalar_one_or_none()


def db_now(sm: sessionmaker[Session]) -> datetime:
    with sm() as session:
        return session.execute(sa.select(sa.func.clock_timestamp(type_=DT))).scalar_one()


# --- two connections ------------------------------------------------------------------------


def in_thread(fn: Callable[[], Any]) -> tuple[threading.Thread, dict[str, Any]]:
    """Run ``fn`` on its own thread; the result or the exception lands in the returned box."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:
            box["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    return thread, box


def join(thread: threading.Thread) -> None:
    thread.join(timeout=15)
    assert not thread.is_alive(), "the thread is still blocked"
