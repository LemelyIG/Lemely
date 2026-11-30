"""UploadBatchRepository: creation, uploader-only access and release, visibility."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from lemely.db.models.enums import Role
from lemely.db.upload_batch_repo import (
    BatchNotFoundError,
    BatchReleasedError,
    UploadBatchRepository,
)
from tests.cover_link_fixtures import seed_world
from tests.marking_fixtures import pg_sessionmaker  # noqa: F401

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def test_create_and_get_for_upload(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = UploadBatchRepository(sm)
    bid = repo.create(uploaded_by=w.t1, scheme_storage_path="schemes/x.pdf")
    row = repo.get_for_upload(bid, actor_id=w.t1)
    assert (row.id, row.uploaded_by, row.scheme_storage_path) == (bid, w.t1, "schemes/x.pdf")
    assert row.released_at is None


def test_release_is_uploader_only_and_idempotent(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = UploadBatchRepository(sm)
    bid = repo.create(uploaded_by=w.t1, scheme_storage_path=None)
    for intruder in (w.a1, w.t2):
        with pytest.raises(BatchNotFoundError):
            repo.release(bid, actor_id=intruder)
        view = repo.get_visible(bid, w.t1, Role.teacher)
        assert view is not None
        assert view.released_at is None
    first = repo.release(bid, actor_id=w.t1)
    assert first.released_at is not None
    assert first.released_by == w.t1
    second = repo.release(bid, actor_id=w.t1)
    assert second.released_at == first.released_at


def test_get_for_upload_is_uploader_only_and_refuses_a_released_batch(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = UploadBatchRepository(sm)
    bid = repo.create(uploaded_by=w.t1, scheme_storage_path=None)
    with pytest.raises(BatchNotFoundError):
        repo.get_for_upload(bid, actor_id=w.t2)
    with pytest.raises(BatchNotFoundError):
        repo.get_for_upload(bid, actor_id=w.a1)
    repo.release(bid, actor_id=w.t1)
    with pytest.raises(BatchReleasedError):
        repo.get_for_upload(bid, actor_id=w.t1)


def test_get_visible_follows_the_paper_rule(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = UploadBatchRepository(sm)
    bid = repo.create(uploaded_by=w.t1, scheme_storage_path=None)
    assert repo.get_visible(bid, w.t1, Role.teacher) is not None
    assert repo.get_visible(bid, w.a1, Role.school_admin) is not None
    assert repo.get_visible(bid, w.t3, Role.teacher) is None
    assert repo.get_visible(bid, w.t2, Role.teacher) is None


def test_platform_admin_reads_no_batch(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = UploadBatchRepository(sm)
    bid = repo.create(uploaded_by=w.t1, scheme_storage_path=None)
    assert repo.get_visible(bid, w.t1, Role.platform_admin) is None
