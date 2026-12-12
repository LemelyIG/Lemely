"""Plumbing for the B8 slice S5 tests: delete, restore and purge of missing-pages records.

One throwaway database per test module, built from ``Base.metadata`` (the migration's own tests
prove the schema matches it), plus builders for the rows a deleted record can carry: a progress
row, generations in each state, a scheme version and a publication. Builders write valid rows, so
a refusal in a test comes from the code under test and not from a fixture the schema rejects.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.enums import AttemptOrigin, Role, SessionMonth, UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.missing_pages import (
    FeatureSwitch,
    MarkingGeneration,
    ResultPublication,
    UploadSchemeVersion,
)
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.session import INCLUDE_DELETED
from tests.ci_gate import require_or_fail_in_ci
from tests.marking_fixtures import seed_teacher_paper, seed_upload, seed_user

if TYPE_CHECKING:
    from collections.abc import Iterator

import_all_models()

MAIN = "missing_pages"
MCQ = "missing_pages_mcq"
REVISION = "rev"


@contextmanager
def throwaway_database() -> Iterator[sessionmaker[Session]]:
    """Create a uniquely named database, yield a sessionmaker on it, drop it afterwards."""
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
    dbname = f"lemely_s5_{uuid.uuid4().hex[:12]}"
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


def now() -> datetime:
    return datetime.now(UTC)


def set_switches(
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
        for name, enabled, epoch in ((MAIN, main, main_epoch), (MCQ, mcq, mcq_epoch)):
            if enabled is not None:
                session.add(
                    FeatureSwitch(
                        name=name,
                        enabled=enabled,
                        epoch=epoch,
                        pending_drain_epoch=pending if not enabled else None,
                    )
                )


def scheme_version(sm: sessionmaker[Session], upload: uuid.UUID) -> uuid.UUID:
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


def generation(
    sm: sessionmaker[Session],
    *,
    upload: uuid.UUID | None = None,
    paper: uuid.UUID | None = None,
    state: str = "current",
    number: int = 1,
    lane: str = "main",
    scope: str = "partial",
    basis: str | None = None,
    **extra: Any,
) -> uuid.UUID:
    """A valid generation; readable states carry an acquired lease and a stored report."""
    values: dict[str, Any] = {
        "generation": number,
        "lane": lane,
        "scope": scope,
        "state": state,
        "claim_identity": "photos+paper",
        "consent_at": now(),
        "main_epoch": 0,
        "mcq_epoch": 0,
        "lease_expires_at": now() + timedelta(minutes=15),
        "flagged_leaf_ids": [],
    }
    if upload is not None:
        values["upload_id"] = upload
        values["run_attempt"] = 0
    else:
        values["teacher_paper_id"] = paper
        values["run_stamp"] = now()
    if state in ("draft", "current", "replaced"):
        values.update(
            lease_token=uuid.uuid4(),
            lease_acquired_at=now(),
            format="theory",
            completeness_basis=basis or ("known_missing" if scope == "partial" else "unknown"),
            evidence_version="ev-1",
            report={"total": 40, "answers": ["secret"]},
            report_sha256="b" * 64,
            input_revision=REVISION,
            resolved_inputs={"pages": 3},
            scope_snapshot={"missing": ["q4"]},
            awarded_marks=24,
            supplied_marks=40,
            flagged_leaf_ids=["q1"],
            review_row_ids=["r1"],
        )
        if upload is not None:
            values["scheme_version_id"] = scheme_version(sm, upload)
    elif state == "claimed":
        values["progress"] = {"stage": "mark", "done": 2}
        if upload is not None:
            values["scheme_version_id"] = scheme_version(sm, upload)
    elif state in ("held", "failed", "superseded", "withdrawn"):
        values["hold_reason"] = "x_y"
        if basis is not None:
            values["completeness_basis"] = basis
            values["evidence_version"] = "ev-1"
    values.update(extra)
    with sm.begin() as session:
        row = MarkingGeneration(**values)
        session.add(row)
        session.flush()
        return row.id


def publication(
    sm: sessionmaker[Session],
    generation_id: uuid.UUID,
    *,
    student: uuid.UUID,
    approved_by: uuid.UUID,
    upload: uuid.UUID | None = None,
    paper: uuid.UUID | None = None,
    retired_at: datetime | None = None,
    retire_reason: str | None = None,
    retired_lease: int | None = None,
    authority: str | None = None,
) -> uuid.UUID:
    with sm.begin() as session:
        row = ResultPublication(
            generation_id=generation_id,
            scope="partial",
            upload_id=upload,
            teacher_paper_id=paper,
            kind="partial",
            student_id=student,
            approved_by=approved_by,
            authority=authority or ("owner_consent" if upload is not None else "teacher_publish"),
            idempotency_key=uuid.uuid4().hex,
            request_digest="d",
            retired_at=retired_at,
            retire_reason=retire_reason,
            retired_lease=retired_lease,
        )
        session.add(row)
        session.flush()
        return row.id


def progress(
    sm: sessionmaker[Session], record: uuid.UUID, *, attempt: int, owner_kind: str
) -> None:
    with sm.begin() as session:
        session.add(
            MarkingProgress(
                paper_id=record,
                owner_kind=owner_kind,
                stage="mark",
                questions=[{"id": "q1", "state": "done"}],
                missing_pages=[2],
                attempt=attempt,
                delivery=1,
                error="boom",
            )
        )


# --- readers (always a fresh session, deleted rows included) --------------------------------


def gen_row(sm: sessionmaker[Session], generation_id: uuid.UUID) -> MarkingGeneration:
    with sm() as session:
        return session.execute(
            sa.select(MarkingGeneration).where(MarkingGeneration.id == generation_id)
        ).scalar_one()


def pub_row(sm: sessionmaker[Session], publication_id: uuid.UUID) -> ResultPublication:
    with sm() as session:
        return session.execute(
            sa.select(ResultPublication).where(ResultPublication.id == publication_id)
        ).scalar_one()


def progress_row(sm: sessionmaker[Session], record: uuid.UUID) -> MarkingProgress | None:
    with sm() as session:
        return session.execute(
            sa.select(MarkingProgress).where(MarkingProgress.paper_id == record)
        ).scalar_one_or_none()


def upload_row(sm: sessionmaker[Session], upload: uuid.UUID) -> Upload:
    with sm() as session:
        return session.execute(
            sa.select(Upload)
            .where(Upload.id == upload)
            .execution_options(**{INCLUDE_DELETED: True})
        ).scalar_one()


def paper_row(sm: sessionmaker[Session], paper: uuid.UUID) -> TeacherPaper:
    with sm() as session:
        return session.execute(
            sa.select(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .execution_options(**{INCLUDE_DELETED: True})
        ).scalar_one()


def count_rows(sm: sessionmaker[Session], model: type, **where: Any) -> int:
    with sm() as session:
        stmt = sa.select(sa.func.count()).select_from(model)
        for column, value in where.items():
            stmt = stmt.where(getattr(model, column) == value)
        return int(session.execute(stmt.execution_options(**{INCLUDE_DELETED: True})).scalar_one())


def seed_attempt(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    upload: uuid.UUID,
    *,
    deleted_at: datetime | None = None,
) -> uuid.UUID:
    attempt_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            Attempt(
                id=attempt_id,
                user_id=owner,
                upload_id=upload,
                subject_code="0625",
                session_month=SessionMonth.may_june,
                session_year=2024,
                paper_number=4,
                paper_variant=2,
                awarded_marks=30,
                maximum_marks=40,
                percentage=75.0,
                recorded_at=now(),
                origin=AttemptOrigin.past_paper,
                deleted_at=deleted_at,
            )
        )
    return attempt_id


@dataclass
class UploadWorld:
    """A student's no-attempt upload with a published partial result and a progress row."""

    sm: sessionmaker[Session]
    owner: uuid.UUID
    upload: uuid.UUID
    generation: uuid.UUID
    publication: uuid.UUID | None


def upload_world(
    sm: sessionmaker[Session],
    *,
    progress_attempt: int | None = 3,
    publish: bool = True,
    byte_size: int | None = 1234,
    status: UploadStatus = UploadStatus.pending,
) -> UploadWorld:
    owner = seed_user(sm, Role.student)
    upload = seed_upload(sm, owner, status=status)
    with sm.begin() as session:
        session.execute(
            sa.update(Upload)
            .where(Upload.id == upload)
            .values(byte_size=byte_size, idempotency_key=f"scan-{upload}")
        )
    if progress_attempt is not None:
        progress(sm, upload, attempt=progress_attempt, owner_kind="student")
    gen = generation(sm, upload=upload, state="current", run_attempt=progress_attempt or 0)
    pub = publication(sm, gen, student=owner, approved_by=owner, upload=upload) if publish else None
    return UploadWorld(sm, owner, upload, gen, pub)


@dataclass
class PaperWorld:
    """A teacher's paper linked to a student, with a published partial result."""

    sm: sessionmaker[Session]
    teacher: uuid.UUID
    student: uuid.UUID
    paper: uuid.UUID
    generation: uuid.UUID
    publication: uuid.UUID


def paper_world(
    sm: sessionmaker[Session], *, status: UploadStatus = UploadStatus.pending
) -> PaperWorld:
    teacher = seed_user(sm, Role.teacher)
    student = seed_user(sm, Role.student)
    paper = seed_teacher_paper(sm, teacher, student_id=student, status=status)
    gen = generation(sm, paper=paper, state="current")
    pub = publication(sm, gen, student=student, approved_by=teacher, paper=paper)
    return PaperWorld(sm, teacher, student, paper, gen, pub)
