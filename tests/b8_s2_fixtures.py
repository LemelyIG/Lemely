"""Builders for the B8 slice 2 tests: valid generation and publication rows, and an SQL recorder.

Slice 2 touches only rows the schema already carries (``marking_generations``,
``result_publications``), so every row here is one the database accepts as it stands. The
generation builder follows the table's constraints: a feature claim has epochs and an expiry,
a readable row has a lease, a stored report and (for an upload) a scheme version, and a row that
ended without a result holds no content.
"""

from __future__ import annotations

import re
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.engine import Engine

from lemely.db.models.missing_pages import (
    MarkingGeneration,
    ResultPublication,
    UploadSchemeVersion,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

READABLE = ("draft", "current", "replaced")


def _now() -> datetime:
    return datetime.now(UTC)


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


def make_generation(
    sm: sessionmaker[Session],
    *,
    upload: uuid.UUID | None = None,
    paper: uuid.UUID | None = None,
    state: str,
    number: int,
    lane: str = "main",
    scope: str = "partial",
    lease: str = "acquired",
    **extra: Any,
) -> uuid.UUID:
    """One valid generation. ``lease`` is ``acquired``, ``expired`` or ``queued`` (claimed rows)."""
    feature = scope != "complete"
    values: dict[str, Any] = {
        "generation": number,
        "lane": lane,
        "scope": scope,
        "state": state,
        "claim_identity": "photos+paper",
        "flagged_leaf_ids": [],
    }
    if upload is not None:
        values["upload_id"] = upload
        values["run_attempt"] = 0
    else:
        values["teacher_paper_id"] = paper
        values["run_stamp"] = _now()
    if feature:
        values.update(
            consent_at=_now(),
            main_epoch=0,
            mcq_epoch=0,
            lease_expires_at=_now()
            + (timedelta(minutes=-5) if lease == "expired" else timedelta(minutes=15)),
        )
    if state == "claimed" and lease != "queued":
        values.update(lease_token=uuid.uuid4(), lease_acquired_at=_now())
        values.update(
            progress={"stage": "reading"}, resolved_inputs={"pages": 3}, mark_scheme={"q": 1}
        )
        values.update(metadata_={"subject": "0625"}, page_crops=[{"page": 1}])
    if state in READABLE:
        values.update(
            report={"total": 40},
            report_sha256="b" * 64,
            input_revision="rev",
            resolved_inputs={"pages": 3},
            scope_snapshot={"missing": ["q4"]},
            awarded_marks=24,
            supplied_marks=40,
        )
        if feature:
            values.update(
                lease_token=uuid.uuid4(),
                lease_acquired_at=_now(),
                format="theory",
                completeness_basis=(
                    "known_missing" if scope == "partial" else "known_missing_zero"
                ),
                evidence_version="ev-1",
            )
        if upload is not None:
            values["scheme_version_id"] = scheme_version(sm, upload)
        if not feature:
            values.update(completeness_basis=None, awarded_marks=None, supplied_marks=None)
    if state == "held":
        values["hold_reason"] = "pages_unclear"
    values.update(extra)
    with sm.begin() as session:
        row = MarkingGeneration(**values)
        session.add(row)
        session.flush()
        return row.id


def make_publication(
    sm: sessionmaker[Session],
    generation: uuid.UUID,
    *,
    student: uuid.UUID,
    approver: uuid.UUID,
    authority: str = "teacher_publish",
    kind: str | None = None,
    **extra: Any,
) -> uuid.UUID:
    """A publication of ``generation`` (its record and scope are read from the row)."""
    with sm.begin() as session:
        gen = session.get(MarkingGeneration, generation)
        assert gen is not None
        values: dict[str, Any] = {
            "generation_id": gen.id,
            "lane": "main",
            "scope": gen.scope,
            "teacher_paper_id": gen.teacher_paper_id,
            "upload_id": gen.upload_id,
            "kind": kind or ("official" if gen.scope == "complete" else "partial"),
            "student_id": student,
            "approved_by": approver,
            "authority": authority,
            "idempotency_key": uuid.uuid4().hex,
            "request_digest": "d" * 64,
        }
        values.update(extra)
        row = ResultPublication(**values)
        session.add(row)
        session.flush()
        return row.id


def generation(sm: sessionmaker[Session], generation_id: uuid.UUID) -> MarkingGeneration:
    with sm() as session:
        row = session.get(MarkingGeneration, generation_id)
        assert row is not None
        return row


def publication(sm: sessionmaker[Session], publication_id: uuid.UUID) -> ResultPublication:
    with sm() as session:
        row = session.get(ResultPublication, publication_id)
        assert row is not None
        return row


def assert_cleared(row: MarkingGeneration) -> None:
    """A row that ended without a result holds none of the content the table clears."""
    assert row.report is None
    assert row.report_sha256 is None
    assert row.resolved_inputs is None
    assert row.scope_snapshot is None
    assert row.mark_scheme is None
    assert row.metadata_ is None
    assert row.page_crops is None
    assert row.progress is None
    assert row.awarded_marks is None
    assert row.supplied_marks is None
    assert row.flagged_leaf_ids == []
    assert row.review_row_ids == []


@contextmanager
def recorded_sql(sm: sessionmaker[Session]) -> Iterator[list[str]]:
    """Every statement the database receives while the block runs, whitespace-normalised."""
    engine = cast("Engine", sm.kw["bind"])
    statements: list[str] = []

    def before(
        conn: object, cursor: object, statement: str, params: object, context: object, many: bool
    ) -> None:
        statements.append(re.sub(r"\s+", " ", statement).strip().lower())

    event.listen(engine, "before_cursor_execute", before)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", before)


def index_of(statements: list[str], *needles: str) -> int:
    """The position of the one statement that contains every needle (fails on zero or many)."""
    hits = [i for i, s in enumerate(statements) if all(n in s for n in needles)]
    assert len(hits) == 1, f"{needles!r} matched {len(hits)} statements"
    return hits[0]


FEATURE_TABLES = ("marking_generations", "result_publications")


def without_feature_statements(statements: list[str]) -> list[str]:
    """The official path's statements: what is left once the two feature tables are set aside."""
    return [s for s in statements if not any(t in s for t in FEATURE_TABLES)]
