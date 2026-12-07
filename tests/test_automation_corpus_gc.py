"""The corpus report counts old unnamed objects, keeps every referenced one, and deletes nothing."""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, NoReturn, cast

import pytest
import sqlalchemy as sa

from lemely.db.models.reference_admin import (
    CorpusFile,
    CorpusUpload,
    ReferenceChangeRow,
    ReferenceChangeset,
    ReferenceDraft,
)
from lemely.io.storage import CORPUS_LIST_PAGE, CorpusStore
from lemely.reference_admin.automations import runner
from lemely.reference_admin.automations.jobs import corpus_gc
from lemely.reference_admin.automations.staging import Fenced
from lemely.reference_admin.automations.types import JobContext
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.datasets.corpus_files import object_path
from tests.reference_admin_db import engine, sm
from tests.storage_fakes import FakeCorpusStore
from tests.test_automation_staging import PRODUCTION, STAGING, _lease, auto

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.safe_fetch import SafeFetch
    from lemely.reference_admin.automations.types import StepResult

__all__ = ["auto", "engine", "sm"]  # fixtures used by name

NOW = datetime(2026, 12, 5, 6, tzinfo=UTC)
OLD = NOW - timedelta(days=40)


class NoDeleteStore(FakeCorpusStore):
    """Fails the test on any call that could remove an object."""

    def discard(self, path: str, *, generation: int) -> NoReturn:
        raise AssertionError("discard called")

    def __getattr__(self, name: str) -> Any:
        if "delete" in name or "remove" in name:
            raise AssertionError(f"{name} called")
        raise AttributeError(name)


@pytest.fixture
def store(auto: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch) -> NoDeleteStore:
    monkeypatch.setattr(corpus_gc, "load_settings", lambda: STAGING)
    return NoDeleteStore()


def _sha() -> str:
    return hashlib.sha256(uuid.uuid4().bytes).hexdigest()


def _put(store: FakeCorpusStore, sha: str, *, size: int = 10, created: datetime = OLD) -> str:
    path = object_path(sha)
    store.objects[("corpus", path)] = (1, b"x" * size)
    store.created[path] = created
    return sha


def _run(sm: sessionmaker[Session], store: FakeCorpusStore) -> list[StepResult]:
    ctx = JobContext(
        sm=sm,
        lease=_lease(sm, "corpus_gc"),
        fetch=cast("SafeFetch", object()),
        store=cast("CorpusStore", store),
        now=NOW,
        deadline=time.monotonic() + 30,
    )
    job, cursor, results = corpus_gc.CorpusGcJob(), {}, []
    for _ in range(10):
        result = job.step(ctx, cursor)
        results.append(result)
        assert runner.save_step(sm, ctx.lease, result)
        if result.done:
            return results
        ctx = replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))
        cursor = result.cursor
    pytest.fail("corpus report did not finish")


def _unused(results: list[StepResult]) -> int:
    return sum(r.found for r in results)


def _changeset(session: Session, sha: str, *, before: bool) -> None:
    changeset = ReferenceChangeset(
        kind="publish",
        datasets=["corpus_files"],
        summary={},
        reason="test",
        request_id=uuid.uuid4(),
        request_sha256="a" * 64,
    )
    session.add(changeset)
    session.flush()
    natural = {"sha256": sha}
    snapshot = {"row": {"sha256": sha, "filename": "a.pdf"}, "owner": None}
    session.add(
        ReferenceChangeRow(
            changeset_id=changeset.id,
            seq=0,
            dataset="corpus_files",
            key_id=key_id(natural),
            # A key that does not carry the hash: only the snapshot names it.
            natural_key={"other": sha[:8]},
            before=snapshot if before else None,
            after=None if before else snapshot,
        )
    )


def test_old_unnamed_objects_are_counted_with_their_bytes(
    auto: sessionmaker[Session], store: NoDeleteStore
) -> None:
    _put(store, _sha(), size=7)
    _put(store, _sha(), size=5)
    _put(store, _sha(), created=NOW - timedelta(days=10))  # too young
    _put(store, _sha(), created=NOW - timedelta(days=30))  # exactly 30 days: not older
    store.objects[("corpus", "loose/file.pdf")] = (1, b"zz")
    store.created["loose/file.pdf"] = OLD

    (result,) = _run(auto, store)

    assert result.done and result.found == 2 and result.needs_review == 3
    assert "2 unused corpus files older than 30 days (12 bytes)" in result.log[0].message
    assert "1 objects not named by hash" in result.log[0].message
    assert result.cursor == {}


def test_rows_and_uploads_protect_their_objects(
    auto: sessionmaker[Session], store: NoDeleteStore
) -> None:
    filed, uploaded = _put(store, _sha()), _put(store, _sha())
    with auto.begin() as session:
        session.add(
            CorpusFile(
                sha256=filed,
                kind="other",
                filename="a.pdf",
                content_type="application/pdf",
                bytes=10,
                origin="test",
            )
        )
        session.add(
            CorpusUpload(
                sha256=uploaded,
                bytes=10,
                filename="a.pdf",
                content_type="application/pdf",
                object_path=str(uuid.uuid4()),
                status="rejected",
                expires_at=NOW,
            )
        )
    assert _unused(_run(auto, store)) == 0


def test_rolled_back_row_still_protects_its_object(
    auto: sessionmaker[Session], store: NoDeleteStore
) -> None:
    rolled_back, deleted = _put(store, _sha()), _put(store, _sha())
    with auto.begin() as session:
        _changeset(session, rolled_back, before=False)  # the publish a rollback undid
        _changeset(session, deleted, before=True)  # a row a publish deleted
    assert _unused(_run(auto, store)) == 0


def test_pending_draft_protects_its_object(
    auto: sessionmaker[Session], store: NoDeleteStore
) -> None:
    pending, discarded = _put(store, _sha()), _put(store, _sha())
    with auto.begin() as session:
        for sha, status in ((pending, "pending"), (discarded, "discarded")):
            natural = {"sha256": sha}
            session.add(
                ReferenceDraft(
                    dataset="corpus_files",
                    key_id=key_id(natural),
                    natural_key=natural,
                    op="upsert",
                    payload={"sha256": sha, "filename": "a.pdf"},
                    origin="admin",
                    status=status,
                )
            )
    (result,) = _run(auto, store)
    assert result.found == 1  # only the discarded draft's object


def test_pages_are_followed_and_totals_carried(
    auto: sessionmaker[Session], store: NoDeleteStore
) -> None:
    for _ in range(CORPUS_LIST_PAGE + 3):
        _put(store, _sha(), size=2)
    results = _run(auto, store)
    assert [r.found for r in results] == [CORPUS_LIST_PAGE, 3]
    assert store.list_calls == 2
    assert f"{CORPUS_LIST_PAGE + 3} unused" in results[-1].log[0].message
    assert f"({2 * (CORPUS_LIST_PAGE + 3)} bytes)" in results[-1].log[0].message


def test_no_delete_method_is_called(auto: sessionmaker[Session], store: NoDeleteStore) -> None:
    sha = _put(store, _sha())
    _run(auto, store)
    assert ("corpus", object_path(sha)) in store.objects
    public = {n for n in dir(CorpusStore) if not n.startswith("_")}
    assert not {n for n in public if "delete" in n or "remove" in n}


def test_staging_gate_runs_before_listing(
    auto: sessionmaker[Session], store: NoDeleteStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put(store, _sha())
    monkeypatch.setattr(corpus_gc, "load_settings", lambda: PRODUCTION)
    with pytest.raises(Fenced, match="edit_in_staging"):
        _run(auto, store)
    assert store.list_calls == 0


def test_hash_in_the_wrong_folder_is_not_a_hash_name(
    auto: sessionmaker[Session], store: NoDeleteStore
) -> None:
    sha = _sha()
    folder = "00" if sha[:2] != "00" else "11"
    store.objects[("corpus", f"sha256/{folder}/{sha}")] = (1, b"abc")
    store.created[f"sha256/{folder}/{sha}"] = OLD
    (result,) = _run(auto, store)
    assert (result.found, result.needs_review) == (0, 1)
    assert "0 unused" in result.log[0].message and "1 objects not named" in result.log[0].message


def test_staged_payload_of_a_pending_draft_protects_its_object(
    auto: sessionmaker[Session], store: NoDeleteStore
) -> None:
    staged, other = _put(store, _sha()), _put(store, _sha())
    with auto.begin() as session:
        natural = {"other": staged[:8]}
        session.add(
            ReferenceDraft(
                dataset="corpus_files",
                key_id=key_id(natural),
                natural_key=natural,
                op="delete",
                payload=None,
                staged_payload={"sha256": staged, "filename": "a.pdf"},
                origin="automation:mark_schemes",
                status="pending",
            )
        )
    (result,) = _run(auto, store)
    assert result.found == 1 and other  # only the unreferenced object


def test_hash_only_in_a_pending_drafts_payload_protects_its_object(
    auto: sessionmaker[Session], store: NoDeleteStore
) -> None:
    """Nothing in the database ties a draft's payload hash to its key, so both are read."""
    in_payload, other = _put(store, _sha()), _put(store, _sha())
    with auto.begin() as session:
        natural = {"other": in_payload[:8]}
        session.add(
            ReferenceDraft(
                dataset="corpus_files",
                key_id=key_id(natural),
                natural_key=natural,
                op="upsert",
                payload={"sha256": in_payload, "filename": "a.pdf"},
                origin="admin",
                status="pending",
            )
        )
    (result,) = _run(auto, store)
    assert result.found == 1 and other  # only the unreferenced object


# What the report asked before the set-based rewrite: one lookup per hash. Kept here only to
# prove the rewrite names the same hashes.
_PER_HASH = sa.text(
    """
    SELECT h FROM unnest(CAST(:hashes AS text[])) AS h
    WHERE EXISTS (SELECT 1 FROM corpus_files f WHERE f.sha256 = h)
       OR EXISTS (SELECT 1 FROM corpus_uploads u WHERE u.sha256 = h)
       OR EXISTS (SELECT 1 FROM release_files r WHERE r.sha256 = h)
       OR EXISTS (
            SELECT 1 FROM reference_drafts d
            WHERE d.status = 'pending'
              AND (d.natural_key ->> 'sha256' = h OR d.payload ->> 'sha256' = h
                   OR d.staged_payload ->> 'sha256' = h))
       OR EXISTS (
            SELECT 1 FROM reference_change_rows c
            WHERE c.natural_key ->> 'sha256' = h
               OR c.before -> 'row' ->> 'sha256' = h
               OR c.after -> 'row' ->> 'sha256' = h)
    """
)


def _seed_change_rows(session: Session, rows: int) -> list[str]:
    """``rows`` corpus change rows naming hashes by key, before or after snapshot."""
    changeset = ReferenceChangeset(
        kind="publish",
        datasets=["corpus_files"],
        summary={},
        reason="load",
        request_id=uuid.uuid4(),
        request_sha256="b" * 64,
    )
    session.add(changeset)
    session.flush()
    session.execute(
        sa.text(
            """
            INSERT INTO reference_change_rows
                (changeset_id, seq, dataset, key_id, natural_key, before, after)
            SELECT :cs, i, 'corpus_files', encode(sha256(convert_to('k' || i, 'UTF8')), 'hex'),
                   CASE WHEN i % 3 = 0 THEN jsonb_build_object('sha256', h)
                        ELSE jsonb_build_object('other', i) END,
                   CASE WHEN i % 3 = 1 THEN jsonb_build_object('row',
                        jsonb_build_object('sha256', h), 'owner', NULL) END,
                   CASE WHEN i % 3 = 2 THEN jsonb_build_object('row',
                        jsonb_build_object('sha256', h), 'owner', NULL) END
            FROM (SELECT i, encode(sha256(convert_to('h' || i, 'UTF8')), 'hex') AS h
                  FROM generate_series(0, :n - 1) AS i) AS s
            """
        ),
        {"cs": changeset.id, "n": rows},
    )
    return list(
        session.execute(
            sa.text(
                "SELECT encode(sha256(convert_to('h' || i, 'UTF8')), 'hex') "
                "FROM generate_series(0, 299) AS i"
            )
        ).scalars()
    )


def test_set_based_query_names_the_same_hashes_as_per_hash_lookups(
    auto: sessionmaker[Session], store: NoDeleteStore
) -> None:
    with auto.begin() as session:
        referenced = _seed_change_rows(session, 300)
        _changeset(session, _sha(), before=True)
    pending, discarded = _sha(), _sha()
    with auto.begin() as session:
        for sha, status in ((pending, "pending"), (discarded, "discarded")):
            natural = {"sha256": sha}
            session.add(
                ReferenceDraft(
                    dataset="corpus_files",
                    key_id=key_id(natural),
                    natural_key=natural,
                    op="upsert",
                    payload={"sha256": sha},
                    origin="admin",
                    status=status,
                )
            )
    hashes = sorted([*referenced, pending, discarded, *(_sha() for _ in range(50))])
    with auto() as session:
        new = set(session.execute(corpus_gc._NAMED, {"hashes": hashes}).scalars())
        old = set(session.execute(_PER_HASH, {"hashes": hashes}).scalars())
    assert new == old and len(new) == 301


def test_a_page_costs_about_one_lookup_not_one_per_hash(auto: sessionmaker[Session]) -> None:
    """At 20k change rows, 500 hashes may take at most a few times what one hash takes.

    Per-hash lookups scan the change rows once per hash (about 500 times one hash's cost).
    """
    with auto.begin() as session:
        _seed_change_rows(session, 20_000)
        session.execute(sa.text("ANALYZE reference_change_rows"))
    page = sorted(_sha() for _ in range(CORPUS_LIST_PAGE))

    def best(hashes: list[str]) -> float:
        times = []
        with auto() as session:
            for _ in range(3):
                started = time.perf_counter()
                session.execute(corpus_gc._NAMED, {"hashes": hashes}).all()
                times.append(time.perf_counter() - started)
                if times[-1] > 5:  # clearly per-hash: no need to wait for more
                    break
        return min(times)

    one = best(page[:1])
    assert best(page) < 10 * one


def test_query_names_every_protecting_table() -> None:
    sql = str(corpus_gc._NAMED)
    for table in (
        "corpus_files",
        "corpus_uploads",
        "release_files",
        "reference_drafts",
        "reference_change_rows",
    ):
        assert table in sql
    assert sa is not None
