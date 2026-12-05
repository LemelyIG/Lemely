"""Releases, Task 7: commit a release in one transaction (plan R4-R7, R9, R11, R12, R24).

Each test receives a hand-built incoming transfer (``_transfer``) under
production settings in a throwaway Postgres database, previews it the way the
preview route will (``_preview``), and commits it. Locks are exercised with
real concurrent connections.
"""

from __future__ import annotations

import hashlib
import threading
import time
import uuid
from typing import TYPE_CHECKING, Any, cast

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from lemely.reference_admin import (
    changesets,
    limits,
    release_commit,
    release_diff,
    release_files,
    release_transfer,
)
from lemely.reference_admin import deadline as deadline_module
from lemely.reference_admin.canonical import canonical_json, content_sha256, key_id
from lemely.reference_admin.changesets import (
    ChangesetView,
    change_rows,
    preview_rollback,
    rollback,
)
from lemely.reference_admin.datasets import corpus_files as corpus_files_module
from lemely.reference_admin.datasets.corpus_files import (
    CorpusFilesDataset,
    object_path,
    stat_objects,
)
from lemely.reference_admin.deadline import Deadline
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.gate import PRODUCTION_SERVICE
from lemely.reference_admin.guards import lock_reference
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.release_bundle import manifest_sha256
from lemely.reference_admin.release_commit import Promoting, commit_release
from lemely.reference_admin.release_diff import (
    Accept,
    ReleaseDiff,
    compute_diff,
    next_release_no,
    preview_sha256,
)
from lemely.reference_admin.release_transfer import (
    abandon,
    load_rows,
    open_transfer,
    store_chunk,
)
from lemely.runtime.config import Settings
from lemely.runtime.errors import ExternalServiceError
from tests.reference_admin_db import admin, ds, engine, live, make_admin, sm  # fixtures
from tests.storage_fakes import FakeCorpusStore
from tests.test_reference_changesets import _in_thread, _Pause
from tests.test_reference_corpus_rows import _upload
from tests.test_reference_datasets import (
    _ingest_thresholds,
    _wait_for_lock_waiter,
    component,
    exam_date,
    subject,
)
from tests.test_reference_mark_schemes import _scheme
from tests.test_reference_mark_schemes import row as scheme_row
from tests.test_release_bundle import CORPUS_ROW, _insert_scheme, _physics
from tests.test_release_diff import _ingest, _release, _set_max_mark

if TYPE_CHECKING:
    from lemely.io.storage import CorpusStore

__all__ = ["admin", "engine", "sm"]  # fixtures used by name

PRODUCTION = Settings.model_validate(
    {"environment": "production", "supabase": {"jwt_secret": "a" * 48}}
)
BOUNDARIES = "grade_boundaries"
A = component()
B = component(paperNumber=2)


@pytest.fixture(autouse=True)
def _production_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_SERVICE", PRODUCTION_SERVICE)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> FakeCorpusStore:
    """Production's corpus store, also behind the registry's corpus dataset."""
    fake = FakeCorpusStore()
    dataset = CorpusFilesDataset(store=lambda: cast("CorpusStore", fake))
    monkeypatch.setitem(REGISTRY, "corpus_files", dataset)
    return fake


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------


def _transfer(
    sm: sessionmaker[Session], admin_id: uuid.UUID, rows: dict[str, list[dict[str, Any]]]
) -> uuid.UUID:
    """An incoming transfer of one chunk per dataset, every chunk stored."""
    bodies = {
        name: canonical_json({"dataset": name, "seq": 0, "rows": data})
        for name, data in rows.items()
    }
    manifest: dict[str, Any] = {
        "format": 1,
        "environment": "staging",
        "bundleId": str(uuid.uuid4()),
        "createdAt": "2026-12-01T00:00:00+00:00",
        "schemaRevision": "none",
        "referenceVersion": 7,
        "datasets": {
            name: {
                "schemaVersion": REGISTRY[name].schema_version,  # type: ignore[index]
                "count": len(data),
                "rowsSha256": hashlib.sha256(
                    "".join(content_sha256(r) for r in data).encode()
                ).hexdigest(),
                "chunks": [
                    {
                        "seq": 0,
                        "bytes": len(bodies[name]),
                        "sha256": hashlib.sha256(bodies[name]).hexdigest(),
                    }
                ],
                "excluded": {"locked": 0, "protected": 0, "pendingDrafts": 0},
            }
            for name, data in rows.items()
        },
    }
    view = open_transfer(
        sm,
        manifest=manifest,
        manifest_sha256=manifest_sha256(manifest),
        admin_id=admin_id,
        settings=PRODUCTION,
    )
    for name, body in bodies.items():
        store_chunk(
            sm,
            transfer_id=view.id,
            dataset=name,  # type: ignore[arg-type]
            seq=0,
            sha256=hashlib.sha256(body).hexdigest(),
            body=body,
            admin_id=admin_id,
            settings=PRODUCTION,
        )
    return view.id


def _diff(sm: sessionmaker[Session], transfer: uuid.UUID) -> ReleaseDiff:
    with sm() as s:
        return compute_diff(s, rows=load_rows(s, transfer), transfer_id=transfer, lock=False)


def _preview(sm: sessionmaker[Session], transfer: uuid.UUID, accept: Accept | None = None) -> str:
    """What the preview route answers as ``previewSha256``."""
    with sm() as s:
        digest = s.execute(
            sa.text("SELECT manifest_sha256 FROM release_transfers WHERE id = :t"), {"t": transfer}
        ).scalar_one()
        diff = compute_diff(s, rows=load_rows(s, transfer), transfer_id=transfer, lock=False)
        return preview_sha256(
            manifest_sha256=digest,
            next_no=next_release_no(s),
            diff=diff,
            accept=accept or Accept(),
        )


def _commit(
    sm: sessionmaker[Session],
    transfer: uuid.UUID,
    admin_id: uuid.UUID,
    preview: str,
    *,
    accept: Accept | None = None,
    reason: str | None = "test release",
    store: FakeCorpusStore | None = None,
) -> ChangesetView | Promoting:
    return commit_release(
        sm,
        cast("CorpusStore", store or FakeCorpusStore()),
        transfer_id=transfer,
        preview_sha256=preview,
        accept=accept or Accept(),
        reason=reason,
        admin_id=admin_id,
        settings=PRODUCTION,
    )


def _released(sm: sessionmaker[Session], transfer: uuid.UUID, admin_id: uuid.UUID) -> ChangesetView:
    view = _commit(sm, transfer, admin_id, _preview(sm, transfer))
    assert isinstance(view, ChangesetView), view
    return view


def _refused(code: str, call: Any) -> AdminError:
    with pytest.raises(AdminError) as caught:
        call()
    assert caught.value.code == code, caught.value.detail
    return caught.value


def _world(sm: sessionmaker[Session]) -> dict[str, Any]:
    """Everything a commit may write, to compare before and after a refusal."""
    with sm() as s:

        def rows(sql: str) -> list[Any]:
            return [tuple(r) for r in s.execute(sa.text(sql))]

        return {
            "thresholds": rows(
                "SELECT subject_code, paper_number, max_mark, thresholds::text, "
                "admin_changeset_id FROM component_thresholds ORDER BY 1, 2"
            ),
            "dates": rows("SELECT subject_code, exam_date FROM exam_dates ORDER BY 1, 2"),
            "schemes": rows("SELECT paper_id, provenance FROM mark_schemes ORDER BY 1"),
            "corpus": rows("SELECT sha256, origin FROM corpus_files ORDER BY 1"),
            "changesets": rows("SELECT id, release_no FROM reference_changesets ORDER BY position"),
            "change_rows": rows("SELECT count(*) FROM reference_change_rows"),
            "audit": rows("SELECT count(*) FROM admin_audit_log"),
            "version": rows("SELECT version FROM reference_version"),
            "max_release": rows("SELECT max(release_no) FROM reference_changesets"),
            "transfers": rows("SELECT id, status, changeset_id FROM release_transfers ORDER BY id"),
            "chunks": rows("SELECT count(*) FROM release_chunks"),
        }


def _live_states(sm: sessionmaker[Session], dataset: str) -> dict[str, Any]:
    d = ds(dataset)
    with sm() as s:
        found: dict[str, Any] = {}
        for kind in d.kinds:  # type: ignore[attr-defined]
            for raw in s.execute(kind.select()).mappings():
                state = kind.live_from(raw).state
                found[key_id(kind.key_of(state.row))] = (state.row, state.owner)
        return found


def _audit(sm: sessionmaker[Session], action: str) -> list[dict[str, Any]]:
    with sm() as s:
        return [
            dict(r)
            for r in s.execute(
                sa.text(
                    "SELECT target_id, reason, after FROM admin_audit_log WHERE action = :a "
                    "ORDER BY created_at"
                ),
                {"a": action},
            ).mappings()
        ]


# ---------------------------------------------------------------------------
# A commit.
# ---------------------------------------------------------------------------


def test_a_commit_writes_one_numbered_release(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _ingest(sm, BOUNDARIES, B)  # production's own row, not in the bundle: kept
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)

    view = _commit(sm, transfer, admin, preview)

    assert isinstance(view, ChangesetView)
    assert (view.kind, view.release_no, view.datasets) == ("release", 1, [BOUNDARIES])
    assert view.request_id == transfer
    assert view.reason == "test release"
    assert view.summary == {BOUNDARIES: {"added": 1, "changed": 0, "removed": 0, "adopted": 0}}
    with sm() as s:
        assert getattr(live(s, BOUNDARIES, A), "row", None) == A
        [row] = change_rows(s, view.id)
        assert (row.before, row.after is not None) == (None, True)
        assert row.after is not None
        assert row.after.owner == str(view.id)
        source = s.execute(
            sa.text("SELECT source FROM reference_changesets WHERE id = :i"), {"i": view.id}
        ).scalar_one()
        transfer_row = s.execute(
            sa.text("SELECT status, changeset_id, manifest FROM release_transfers WHERE id = :t"),
            {"t": transfer},
        ).one()
        chunks = s.execute(
            sa.text("SELECT count(*) FROM release_chunks WHERE transfer_id = :t"), {"t": transfer}
        ).scalar_one()
    assert source == {
        "manifestSha256": manifest_sha256(transfer_row.manifest),
        "bundleId": transfer_row.manifest["bundleId"],
        "referenceVersion": 7,
        "previewSha256": preview,
    }
    assert (transfer_row.status, transfer_row.changeset_id, chunks) == ("committed", view.id, 0)
    [audit] = _audit(sm, "reference.release")
    assert audit["target_id"] == view.id
    facts = audit["after"]
    assert facts["releaseNo"] == 1
    assert facts["previewSha256"] == preview
    assert facts["counts"] == {"added": 1, "changed": 0, "removed": 0, "adopted": 0, "drift": 0}
    assert (facts["kept"], facts["drift"]) == (1, 0)
    assert [r["keyId"] for r in facts["rows"]] == [key_id(ds(BOUNDARIES).key(A))]


def test_an_empty_reason_becomes_a_sentence(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A, B]})
    view = _commit(sm, transfer, admin, _preview(sm, transfer), reason="  ")
    assert isinstance(view, ChangesetView)
    assert view.reason == "Released R-0001: 2 rows of grade boundaries."


def test_a_reason_postgres_cannot_store_is_invalid(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    _refused("invalid", lambda: _commit(sm, transfer, admin, preview, reason="a\x00b"))


def test_adopted_rows_get_an_owner_and_nothing_else(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(sm, BOUNDARIES, A)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    view = _released(sm, transfer, admin)
    with sm() as s:
        [row] = change_rows(s, view.id)
    assert row.before is not None
    assert row.after is not None
    assert (row.before.row, row.before.owner) == (A, None)
    assert (row.after.row, row.after.owner) == (A, str(view.id))
    assert view.summary[BOUNDARIES]["adopted"] == 1


def test_an_only_adopted_release_commits(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _ingest(sm, BOUNDARIES, A, B)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A, B]})
    assert _released(sm, transfer, admin).release_no == 1


def test_commit_bumps_reference_version_once(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    before = _world(sm)["version"][0][0]
    transfer = _transfer(sm, admin, {BOUNDARIES: [A, B], "exam_dates": [exam_date()]})
    _released(sm, transfer, admin)
    assert _world(sm)["version"][0][0] == before + 1


def test_corpus_rows_are_released_with_origin_release(
    sm: sessionmaker[Session], admin: uuid.UUID, store: FakeCorpusStore
) -> None:
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    store._put("corpus", object_path(sha), b"x" * 100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    view = _commit(sm, transfer, admin, _preview(sm, transfer), store=store)
    assert isinstance(view, ChangesetView), view
    assert _world(sm)["corpus"] == [(sha, "release")]


def test_staged_files_are_promoted_first_and_commit_waits(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    store: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A call that promotes anything answers 202; only a call with nothing to promote commits."""
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO release_files (transfer_id, sha256, status) VALUES (:t, :s, 'staged')"
            ),
            {"t": transfer, "s": sha},
        )
    preview = _preview(sm, transfer)
    calls: list[float] = []

    def promote(sm_: Any, store_: Any, *, transfer_id: uuid.UUID, deadline: float) -> int:
        calls.append(deadline - time.monotonic())
        with sm_.begin() as s:
            s.execute(
                sa.text("UPDATE release_files SET status = 'promoted' WHERE transfer_id = :t"),
                {"t": transfer_id},
            )
        store_._put("corpus", object_path(sha), b"x" * 100)
        return 0

    monkeypatch.setattr(release_commit, "promote_files", promote)

    first = _commit(sm, transfer, admin, preview, store=store)
    assert first == Promoting(remaining=0)
    assert _world(sm)["corpus"] == []
    assert 44 < calls[0] <= limits.RELEASE_PROMOTE_SECONDS

    second = _commit(sm, transfer, admin, preview, store=store)
    assert isinstance(second, ChangesetView), second
    assert _world(sm)["corpus"] == [(sha, "release")]


def test_files_left_to_promote_answer_promoting(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    store: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO release_files (transfer_id, sha256, status) VALUES (:t, :s, 'staged')"
            ),
            {"t": transfer, "s": sha},
        )
    monkeypatch.setattr(release_commit, "promote_files", lambda *_a, **_k: 3)
    assert _commit(sm, transfer, admin, _preview(sm, transfer), store=store) == Promoting(3)


def test_a_file_staged_meanwhile_answers_promoting(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    store: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing was staged when the call looked; another call staged a file before promoting."""
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    store._put("corpus", object_path(sha), b"x" * 100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    monkeypatch.setattr(release_commit, "promote_files", lambda *_a, **_k: 2)
    before = _world(sm)
    assert _commit(sm, transfer, admin, _preview(sm, transfer), store=store) == Promoting(2)
    assert _world(sm) == before


def test_an_adopted_corpus_row_needs_its_object(
    sm: sessionmaker[Session], admin: uuid.UUID, store: FakeCorpusStore
) -> None:
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    _ingest(sm, "corpus_files", CORPUS_ROW)  # production lists the file; its object is gone
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    assert [r.category for r in _diff(sm, transfer).rows] == ["adopted"]
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO release_files (transfer_id, sha256, status) "
                "VALUES (:t, :s, 'promoted')"
            ),
            {"t": transfer, "s": sha},
        )
        # As planning leaves it: the transfer's files are planned once.
        s.execute(
            sa.text("UPDATE release_transfers SET files_planned_at = now() WHERE id = :t"),
            {"t": transfer},
        )
    preview = _preview(sm, transfer)
    before = _world(sm)
    error = _refused("files_unstaged", lambda: _commit(sm, transfer, admin, preview, store=store))
    assert error.detail["files"] == [sha]
    assert _world(sm) == before


def test_a_missing_corpus_object_is_files_unstaged(
    sm: sessionmaker[Session], admin: uuid.UUID, store: FakeCorpusStore
) -> None:
    """The promoted object has gone from the bucket: nothing is written."""
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO release_files (transfer_id, sha256, status) "
                "VALUES (:t, :s, 'promoted')"
            ),
            {"t": transfer, "s": sha},
        )
        # As planning leaves it: the transfer's files are planned once.
        s.execute(
            sa.text("UPDATE release_transfers SET files_planned_at = now() WHERE id = :t"),
            {"t": transfer},
        )
    preview = _preview(sm, transfer)
    before = _world(sm)
    error = _refused("files_unstaged", lambda: _commit(sm, transfer, admin, preview, store=store))
    assert error.detail["files"] == [sha]
    assert _world(sm) == before


def test_a_corpus_object_of_another_size_is_files_unstaged(
    sm: sessionmaker[Session], admin: uuid.UUID, store: FakeCorpusStore
) -> None:
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO release_files (transfer_id, sha256, status) "
                "VALUES (:t, :s, 'promoted')"
            ),
            {"t": transfer, "s": sha},
        )
        # As planning leaves it: the transfer's files are planned once.
        s.execute(
            sa.text("UPDATE release_transfers SET files_planned_at = now() WHERE id = :t"),
            {"t": transfer},
        )
    store._put("corpus", object_path(sha), b"x" * 99)
    preview = _preview(sm, transfer)
    before = _world(sm)
    error = _refused("files_unstaged", lambda: _commit(sm, transfer, admin, preview, store=store))
    assert error.detail["files"] == [sha]
    assert _world(sm) == before


# ---------------------------------------------------------------------------
# Refusals: nothing is written.
# ---------------------------------------------------------------------------


def test_a_release_that_changes_nothing_is_invalid(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _release(sm, BOUNDARIES, A)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    assert [r.category for r in _diff(sm, transfer).rows] == ["unchanged"]
    preview = _preview(sm, transfer)
    before = _world(sm)
    error = _refused("invalid", lambda: _commit(sm, transfer, admin, preview))
    assert [i["field"] for i in error.detail["issues"]] == ["release"]
    assert _world(sm) == before


def test_staging_refuses_before_any_query(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("K_SERVICE")

    def no_session() -> None:
        raise AssertionError("queried")

    error = _refused(
        "release_in_production",
        lambda: commit_release(
            cast("Any", no_session),
            cast("CorpusStore", FakeCorpusStore()),
            transfer_id=uuid.uuid4(),
            preview_sha256="a" * 64,
            accept=Accept(),
            reason=None,
            admin_id=admin,
            settings=PRODUCTION,
        ),
    )
    assert error.status == 409


def test_other_admin_cannot_commit(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    other = make_admin(sm, "other@example.com")
    error = _refused("not_found", lambda: _commit(sm, transfer, other, preview))
    assert error.status == 404


def test_an_expired_transfer_is_bundle_expired(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE release_transfers SET expires_at = now() - interval '1 s' WHERE id = :t"
            ),
            {"t": transfer},
        )
    _refused("bundle_expired", lambda: _commit(sm, transfer, admin, preview))


def test_an_abandoned_transfer_is_closed(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    with sm.begin() as s:
        s.execute(
            sa.text("UPDATE release_transfers SET status = 'abandoned' WHERE id = :t"),
            {"t": transfer},
        )
    _refused("transfer_closed", lambda: _commit(sm, transfer, admin, preview))


def test_row_changed_after_preview_is_preview_stale_and_promotes_nothing(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    store: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A], "corpus_files": [CORPUS_ROW]})
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO release_files (transfer_id, sha256, status) VALUES (:t, :s, 'staged')"
            ),
            {"t": transfer, "s": sha},
        )
    preview = _preview(sm, transfer)
    promoted: list[object] = []
    monkeypatch.setattr(release_commit, "promote_files", lambda *a, **k: promoted.append(a) or 0)
    _ingest(sm, BOUNDARIES, component(maxMark=90))
    before = _world(sm)

    _refused("preview_stale", lambda: _commit(sm, transfer, admin, preview, store=store))

    assert promoted == []
    assert _world(sm) == before


def test_row_changed_under_the_lock_is_preview_stale(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check before promoting passes; a write lands before the lock; the locked diff refuses."""
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    real = release_commit.lock_reference

    def interleave(session: Session, *, shared: bool) -> None:
        _ingest(sm, BOUNDARIES, component(maxMark=90))
        real(session, shared=shared)

    monkeypatch.setattr(release_commit, "lock_reference", interleave)
    before_changesets = _world(sm)["changesets"]
    _refused("preview_stale", lambda: _commit(sm, transfer, admin, preview))
    assert _world(sm)["changesets"] == before_changesets


@pytest.mark.parametrize("order", ["teacher_first", "during_commit", "commit_first"])
def test_teacher_upload_between_preview_and_commit(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    order: str,
) -> None:
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository

    _physics(sm)
    target = scheme_row(paper=1, year=2023)
    if order == "during_commit":  # the row exists, so the commit's diff locks it
        _release(sm, "mark_schemes", scheme_row(paper=1, year=2023, point="earlier"))
    transfer = _transfer(sm, admin, {"mark_schemes": [target]})
    preview = _preview(sm, transfer)

    def teacher() -> None:
        SchemeCorpusRepository(sm).store(_scheme(point="teacher"), provenance="teacher")

    if order == "teacher_first":
        teacher()
        _refused("preview_stale", lambda: _commit(sm, transfer, admin, preview))
    else:
        pause = _Pause("audit" if order == "commit_first" else "changeset")
        monkeypatch.setattr(changesets, "_checkpoint", pause)
        worker, out = _in_thread(lambda: _commit(sm, transfer, admin, preview))
        assert pause.reached.wait(30)
        upload, upload_out = _in_thread(teacher)
        _wait_for_lock_waiter(engine)
        pause.release.set()
        worker.join(60)
        upload.join(60)
        assert isinstance(out.get("result"), ChangesetView), out
        assert "error" not in upload_out, upload_out
    assert [p for _, p in _world(sm)["schemes"]] == ["teacher"]


def test_unaccepted_drift_blocks(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _ingest(sm, BOUNDARIES, component(maxMark=90))
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    before = _world(sm)
    _refused("drift_unaccepted", lambda: _commit(sm, transfer, admin, preview))
    assert _world(sm) == before


def test_unaccepted_removals_block(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _release(sm, BOUNDARIES, B)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    before = _world(sm)
    _refused("removals_unaccepted", lambda: _commit(sm, transfer, admin, preview))
    assert _world(sm) == before


def test_accepted_removals_remove(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _release(sm, BOUNDARIES, B)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    accept = Accept(removals_sha256=_diff(sm, transfer).removals_sha256)
    view = _commit(sm, transfer, admin, _preview(sm, transfer, accept), accept=accept)
    assert isinstance(view, ChangesetView), view
    with sm() as s:
        assert live(s, BOUNDARIES, B) is None
        assert getattr(live(s, BOUNDARIES, A), "row", None) == A


def test_a_failing_check_is_invalid(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    transfer = _transfer(sm, admin, {"catalogue": [subject()]})  # a subject citing no source
    preview = _preview(sm, transfer)
    before = _world(sm)
    error = _refused("invalid", lambda: _commit(sm, transfer, admin, preview))
    assert error.status == 422
    assert [i["field"] for i in error.detail["issues"]] == ["sources"]
    assert _world(sm) == before


def test_accepted_drift_is_snapshotted_and_restored_by_rollback(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    drifted = component(maxMark=90)
    _ingest(sm, BOUNDARIES, drifted)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    accept = Accept(drift_sha256=_diff(sm, transfer).drift_sha256)
    view = _commit(sm, transfer, admin, _preview(sm, transfer, accept), accept=accept)
    assert isinstance(view, ChangesetView), view
    assert view.summary == {BOUNDARIES: {"added": 0, "changed": 1, "removed": 0, "adopted": 0}}
    [audit] = _audit(sm, "reference.release")
    assert (audit["after"]["drift"], audit["after"]["counts"]["drift"]) == (1, 1)
    with sm() as s:
        [row] = change_rows(s, view.id)
        assert row.before is not None
        assert (row.before.row, row.before.owner) == (drifted, None)
        assert getattr(live(s, BOUNDARIES, A), "row", None) == A
    rollback(
        sm,
        changeset_id=view.id,
        request_id=uuid.uuid4(),
        reason="undo",
        admin_id=admin,
        preview_sha256=preview_rollback(sm, changeset_id=view.id).preview_sha256,
    )
    key = key_id(ds(BOUNDARIES).key(A))
    assert _live_states(sm, BOUNDARIES)[key] == (drifted, None)


def test_accept_hash_from_an_older_preview_is_refused(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(sm, BOUNDARIES, component(maxMark=90))
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    accept = Accept(drift_sha256=_diff(sm, transfer).drift_sha256)
    preview = _preview(sm, transfer, accept)
    _set_max_mark(sm, A, 95)  # the drift row changes after it was accepted
    before = _world(sm)
    _refused("preview_stale", lambda: _commit(sm, transfer, admin, preview, accept=accept))
    assert _world(sm) == before
    newer = Accept(drift_sha256=_diff(sm, transfer).drift_sha256)
    assert newer != accept
    stale_tick = _preview(sm, transfer, accept)  # the old tick, read on a new preview
    _refused("drift_unaccepted", lambda: _commit(sm, transfer, admin, stale_tick, accept=accept))


def test_release_then_rollback_returns_exact_prior_state(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    adopted, drifted, removed = A, component(paperNumber=3), component(paperNumber=4)
    _ingest(sm, BOUNDARIES, adopted, component(paperNumber=3, maxMark=90))
    _release(sm, BOUNDARIES, removed)
    prior = _live_states(sm, BOUNDARIES)
    transfer = _transfer(sm, admin, {BOUNDARIES: [adopted, B, drifted]})
    diff = _diff(sm, transfer)
    assert sorted(r.category for r in diff.rows) == ["added", "adopted", "drift", "removed"]
    accept = Accept(drift_sha256=diff.drift_sha256, removals_sha256=diff.removals_sha256)
    view = _commit(sm, transfer, admin, _preview(sm, transfer, accept), accept=accept)
    assert isinstance(view, ChangesetView), view
    assert _live_states(sm, BOUNDARIES) != prior

    rollback(
        sm,
        changeset_id=view.id,
        request_id=uuid.uuid4(),
        reason="undo",
        admin_id=admin,
        preview_sha256=preview_rollback(sm, changeset_id=view.id).preview_sha256,
    )

    assert _live_states(sm, BOUNDARIES) == prior


# ---------------------------------------------------------------------------
# Faults, retries and concurrency.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("step", ["changeset", "apply", "change_rows", "transfer", "audit"])
def test_fault_after_each_step_changes_no_row(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    _ingest(sm, BOUNDARIES, A)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A, B], "exam_dates": [exam_date()]})
    preview = _preview(sm, transfer)
    before = _world(sm)
    seen: list[str] = []

    def fault(at: str) -> None:
        seen.append(at)
        if at == step:
            raise RuntimeError(f"fault after {at}")

    monkeypatch.setattr(changesets, "_checkpoint", fault)
    with pytest.raises(RuntimeError, match=f"fault after {step}"):
        _commit(sm, transfer, admin, preview)
    assert _world(sm) == before

    monkeypatch.setattr(changesets, "_checkpoint", lambda _at: None)
    view = _commit(sm, transfer, admin, preview)
    assert isinstance(view, ChangesetView)
    assert view.release_no == 1


def test_abandon_waits_for_the_commit_and_is_then_refused(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The commit locks the transfer row first: an abandon cannot slip in under it."""
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    pause = _Pause("changeset")  # before the commit updates the transfer row
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    worker, out = _in_thread(lambda: _commit(sm, transfer, admin, preview))
    assert pause.reached.wait(30)
    quitter, quit_out = _in_thread(
        lambda: abandon(sm, transfer_id=transfer, admin_id=admin, settings=PRODUCTION)
    )
    _wait_for_lock_waiter(engine)
    pause.release.set()
    worker.join(60)
    quitter.join(60)
    assert isinstance(out.get("result"), ChangesetView), out
    error = quit_out.get("error")
    assert isinstance(error, AdminError), quit_out
    assert error.code == "transfer_closed"
    assert _world(sm)["transfers"][0][1] == "committed"


def test_lost_response_retry_returns_the_same_release(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    first = _commit(sm, transfer, admin, preview)
    after_first = _world(sm)

    again = _commit(sm, transfer, admin, preview)

    assert isinstance(first, ChangesetView)
    assert again == first
    assert _world(sm) == after_first
    _refused("transfer_closed", lambda: _commit(sm, transfer, admin, "b" * 64))


def test_two_commits_of_one_transfer_apply_once(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    first, first_out = _in_thread(lambda: _commit(sm, transfer, admin, preview))
    assert pause.reached.wait(30)
    second, second_out = _in_thread(lambda: _commit(sm, transfer, admin, preview))
    _wait_for_lock_waiter(engine)
    pause.release.set()
    first.join(60)
    second.join(60)
    assert isinstance(first_out.get("result"), ChangesetView), first_out
    assert second_out.get("result") == first_out["result"], second_out
    assert len(_world(sm)["changesets"]) == 1


def test_two_admins_release_at_once(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = make_admin(sm, "other@example.com")
    mine = _transfer(sm, admin, {BOUNDARIES: [A]})
    theirs = _transfer(sm, other, {"exam_dates": [exam_date()]})
    my_preview, their_preview = _preview(sm, mine), _preview(sm, theirs)
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    first, first_out = _in_thread(lambda: _commit(sm, mine, admin, my_preview))
    assert pause.reached.wait(30)
    second, second_out = _in_thread(lambda: _commit(sm, theirs, other, their_preview))
    _wait_for_lock_waiter(engine)
    pause.release.set()
    first.join(60)
    second.join(60)
    assert isinstance(first_out.get("result"), ChangesetView), first_out
    error = second_out.get("error")
    assert isinstance(error, AdminError), second_out
    assert error.code == "preview_stale"

    monkeypatch.setattr(changesets, "_checkpoint", lambda _at: None)
    again = _commit(sm, theirs, other, _preview(sm, theirs))
    assert isinstance(again, ChangesetView)
    assert [no for _, no in _world(sm)["changesets"]] == [1, 2]


def test_position_follows_lock_order(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    with sm() as holder, holder.begin():
        lock_reference(holder, shared=False)  # another changeset is mid-way
        worker, out = _in_thread(lambda: _commit(sm, transfer, admin, preview))
        _wait_for_lock_waiter(engine)
        held = holder.execute(
            sa.text(
                "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
                "request_sha256) VALUES ('publish', ARRAY['x'], '{}'::jsonb, 'held', "
                "gen_random_uuid(), repeat('a', 64)) RETURNING position"
            )
        ).scalar_one()
    worker.join(60)
    view = out.get("result")
    assert isinstance(view, ChangesetView), out
    assert view.position > held
    with sm() as s:
        newest = s.execute(
            sa.text("SELECT id FROM reference_changesets ORDER BY position DESC LIMIT 1")
        ).scalar_one()
    assert newest == view.id


def test_concurrent_ingest_waits_for_the_commit(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_ingest = _ingest_thresholds(sm, monkeypatch)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    worker, out = _in_thread(lambda: _commit(sm, transfer, admin, preview))
    assert pause.reached.wait(30)
    ingest, ingest_out = _in_thread(run_ingest)
    _wait_for_lock_waiter(engine)
    pause.release.set()
    worker.join(60)
    ingest.join(60)
    view = out.get("result")
    assert isinstance(view, ChangesetView), out
    assert "error" not in ingest_out, ingest_out
    key = key_id(ds(BOUNDARIES).key(A))
    assert _live_states(sm, BOUNDARIES)[key] == (A, str(view.id))  # the release's row stands


def test_a_held_reference_lock_is_busy_retry(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "RELEASE_LOCK_TIMEOUT_SECONDS", 1)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    before = _world(sm)
    with sm() as holder, holder.begin():
        lock_reference(holder, shared=True)  # an ingest is running
        started = time.monotonic()
        error = _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview))
        assert time.monotonic() - started < 4
    assert error.status == 503
    assert _world(sm) == before


@pytest.mark.parametrize("step", ["changeset", "apply"])
def test_past_the_time_budget_rolls_back(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A], "exam_dates": [exam_date()]})
    preview = _preview(sm, transfer)
    before = _world(sm)
    monkeypatch.setattr(limits, "RELEASE_COMMIT_SECONDS", 0.5)
    monkeypatch.setattr(
        changesets, "_checkpoint", lambda at: time.sleep(0.6) if at == step else None
    )
    _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview))
    assert _world(sm) == before


def test_statement_timeout_is_what_is_left_of_the_budget(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row lock held elsewhere outlasts the budget: the statement is cancelled, busy_retry."""
    _ingest(sm, BOUNDARIES, A)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    monkeypatch.setattr(limits, "RELEASE_LOCK_TIMEOUT_SECONDS", 30)
    monkeypatch.setattr(limits, "RELEASE_COMMIT_SECONDS", 1.5)
    before = _world(sm)
    with engine.connect() as other, other.begin():
        other.execute(sa.text("SELECT 1 FROM component_thresholds FOR UPDATE"))
        started = time.monotonic()
        _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview))
        assert time.monotonic() - started < 5
    assert _world(sm) == before


def test_each_dataset_gets_only_what_is_left_of_the_budget(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow first dataset shortens the statement timeout of the next one."""
    _ingest(sm, BOUNDARIES, A)
    transfer = _transfer(sm, admin, {BOUNDARIES: [A], "exam_dates": [exam_date()]})
    preview = _preview(sm, transfer)
    real = release_diff._rows

    def slow(session: Session, dataset: str, *args: Any, lock: bool) -> Any:
        if lock and dataset == "exam_dates":
            time.sleep(2)
        return real(session, dataset, *args, lock=lock)  # type: ignore[arg-type]

    monkeypatch.setattr(release_diff, "_rows", slow)
    monkeypatch.setattr(limits, "RELEASE_LOCK_TIMEOUT_SECONDS", 30)
    monkeypatch.setattr(limits, "RELEASE_COMMIT_SECONDS", 3)
    with engine.connect() as other, other.begin():
        other.execute(sa.text("SELECT 1 FROM component_thresholds FOR UPDATE"))
        started = time.monotonic()
        _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview))
        assert time.monotonic() - started < 4.2  # not 2 s of sleep plus a fresh 3 s


def test_the_transaction_settings_are_local(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        _commit(sm, transfer, admin, preview)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    joined = "\n".join(statements)
    assert "SET LOCAL lock_timeout = '5s'" in joined
    assert "SET LOCAL idle_in_transaction_session_timeout = '60s'" in joined
    assert "SET LOCAL statement_timeout" in joined
    assert "ISOLATION LEVEL READ COMMITTED" in joined
    lock_at = next(i for i, s in enumerate(statements) if "pg_advisory_xact_lock" in s)
    insert_at = next(i for i, s in enumerate(statements) if "INSERT INTO reference_changesets" in s)
    assert lock_at < insert_at


def test_threads_do_not_leak(sm: sessionmaker[Session]) -> None:
    """Guard for the concurrency tests above: every worker has finished."""
    assert all(not t.name.startswith("Thread-") or not t.is_alive() for t in threading.enumerate())


# ---------------------------------------------------------------------------
# Review fixes: a retry racing its own commit, one deadline for the request.
# ---------------------------------------------------------------------------


def test_a_retry_gets_the_release_its_commit_landed_during_the_diff(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The release number moves under the retry's unlocked diff: not preview_stale."""
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    real = release_commit.compute_diff
    landed: list[Any] = []

    def diff(session: Session, **kwargs: Any) -> ReleaseDiff:
        found = real(session, **kwargs)
        if not kwargs["lock"] and not landed:
            landed.append(None)
            landed.append(_commit(sm, transfer, admin, preview))  # the first call lands now
        return found

    monkeypatch.setattr(release_commit, "compute_diff", diff)
    retry = _commit(sm, transfer, admin, preview)

    assert isinstance(landed[1], ChangesetView)
    assert retry == landed[1]
    assert [no for _, no in _world(sm)["changesets"]] == [1]


def test_a_retry_gets_the_release_its_commit_landed_before_promotion(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    store: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """promote_files finds the transfer committed (transfer_closed): the release is the answer."""
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    store._put("corpus", object_path(sha), b"x" * 100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    preview = _preview(sm, transfer)
    real = release_commit.promote_files
    landed: list[Any] = []

    def promote(*args: Any, **kwargs: Any) -> int:
        if not landed:
            landed.append(None)
            landed.append(_commit(sm, transfer, admin, preview, store=store))
        return real(*args, **kwargs)

    monkeypatch.setattr(release_commit, "promote_files", promote)
    retry = _commit(sm, transfer, admin, preview, store=store)

    assert isinstance(landed[1], ChangesetView)
    assert retry == landed[1]
    assert [no for _, no in _world(sm)["changesets"]] == [1]


def test_a_racing_commit_of_another_preview_still_refuses(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    real = release_commit.compute_diff
    landed: list[Any] = []

    def diff(session: Session, **kwargs: Any) -> ReleaseDiff:
        found = real(session, **kwargs)
        if not kwargs["lock"] and not landed:
            landed.append(None)
            with sm.begin() as s:  # what another preview's commit leaves behind
                s.execute(
                    sa.text(
                        "INSERT INTO reference_changesets (kind, datasets, summary, reason, "
                        "request_id, request_sha256, release_no, source) VALUES ('release', "
                        "ARRAY['x'], '{}'::jsonb, 'other', :t, repeat('b', 64), 1, "
                        "jsonb_build_object('previewSha256', repeat('b', 64)))"
                    ),
                    {"t": transfer},
                )
                s.execute(
                    sa.text(
                        "UPDATE release_transfers SET status = 'committed', changeset_id = "
                        "(SELECT id FROM reference_changesets WHERE release_no = 1) WHERE id = :t"
                    ),
                    {"t": transfer},
                )
        return found

    monkeypatch.setattr(release_commit, "compute_diff", diff)
    _refused("preview_stale", lambda: _commit(sm, transfer, admin, preview))


class _Clock:
    """deadline.now, moved by hand."""

    def __init__(self) -> None:
        self.at = 1000.0

    def __call__(self) -> float:
        return self.at


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(deadline_module, "now", fake)
    return fake


def _slow_unlocked_diff(monkeypatch: pytest.MonkeyPatch, clock: _Clock, seconds: float) -> None:
    real = release_commit.compute_diff

    def diff(session: Session, **kwargs: Any) -> ReleaseDiff:
        found = real(session, **kwargs)
        if not kwargs["lock"]:
            clock.at += seconds
        return found

    monkeypatch.setattr(release_commit, "compute_diff", diff)


def _statements(engine: sa.Engine, call: Any) -> list[str]:
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        call()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return statements


def test_the_transaction_gets_only_what_the_request_has_left(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """30 s of checks leave 110 - 5 - 30 = 75 s: less than the 90 s commit budget."""
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    _slow_unlocked_diff(monkeypatch, clock, 30)
    statements = _statements(engine, lambda: _commit(sm, transfer, admin, preview))
    start = statements.index("SET LOCAL transaction_timeout = '75000ms'")
    timeouts = [
        int(s.split("'")[1].removesuffix("ms"))
        for s in statements[start:]
        if "statement_timeout" in s
    ]
    assert timeouts
    assert max(timeouts) <= 75000


def test_the_commit_budget_still_caps_the_transaction(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine, clock: _Clock
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    statements = _statements(engine, lambda: _commit(sm, transfer, admin, preview))
    assert "SET LOCAL transaction_timeout = '90000ms'" in statements


def test_too_little_left_is_busy_before_any_lock(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    before = _world(sm)
    _slow_unlocked_diff(monkeypatch, clock, 96)  # 9 s left: under RELEASE_MIN_COMMIT_SECONDS
    locked: list[bool] = []
    monkeypatch.setattr(
        release_commit, "lock_reference", lambda _s, *, shared: locked.append(shared)
    )
    error = _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview))
    assert error.status == 503
    assert locked == []
    assert _world(sm) == before


def test_the_transaction_ends_at_the_budget_whatever_runs(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Postgres ends the transaction itself: no statement timeout is set after the last check."""
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    before = _world(sm)
    monkeypatch.setattr(limits, "RELEASE_COMMIT_SECONDS", 1.0)
    monkeypatch.setattr(limits, "RELEASE_MIN_COMMIT_SECONDS", 0)
    monkeypatch.setattr(deadline_module.Deadline, "bound", lambda self, session: None)

    holder: list[Session] = []

    def checkpoint(at: str) -> None:
        if at == "changeset":
            holder[0].execute(sa.text("SELECT pg_sleep(3)"))

    real_write = release_commit._write

    def write(session: Session, **kwargs: Any) -> ChangesetView:
        holder.append(session)
        return real_write(session, **kwargs)

    monkeypatch.setattr(release_commit, "_write", write)
    monkeypatch.setattr(changesets, "_checkpoint", checkpoint)
    started = time.monotonic()
    error = _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview))
    assert error.status == 503
    assert time.monotonic() - started < 2.5
    assert _world(sm) == before


def test_the_unlocked_diff_stops_at_the_deadline(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A], "exam_dates": [exam_date()]})
    preview = _preview(sm, transfer)
    real = release_diff._history
    seen: list[str] = []

    def history(session: Session, dataset: Any) -> Any:
        seen.append(dataset)
        clock.at += 200
        return real(session, dataset)

    monkeypatch.setattr(release_diff, "_history", history)
    error = _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview))
    assert error.status == 503
    assert seen == ["exam_dates"]


def test_validation_stops_at_the_deadline(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A], "exam_dates": [exam_date()]})
    preview = _preview(sm, transfer)
    seen: list[str] = []
    for name in ("exam_dates", BOUNDARIES):
        dataset = REGISTRY[name]  # type: ignore[index]
        real = dataset.validate

        def validate(*args: Any, _real: Any = real, _name: str = name, **kwargs: Any) -> Any:
            seen.append(_name)
            clock.at += 200
            return _real(*args, **kwargs)

        monkeypatch.setattr(dataset, "validate", validate)
    error = _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview))
    assert error.status == 503
    assert seen == ["exam_dates"]


def test_loading_rows_stops_at_the_deadline(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A], "exam_dates": [exam_date()]})
    real = release_transfer._parse_chunk
    parsed: list[str] = []

    def parse(name: str, *args: Any) -> Any:
        parsed.append(name)
        clock.at += 200
        return real(name, *args)

    monkeypatch.setattr(release_transfer, "_parse_chunk", parse)
    with sm() as s:
        error = _refused("busy_retry", lambda: load_rows(s, transfer, deadline=Deadline.after(100)))
    assert error.status == 503
    assert parsed == ["exam_dates"]


class _StuckStore(FakeCorpusStore):
    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def stat(self, path: str, *, area: Any = "uploads") -> Any:
        self.release.wait(10)
        return super().stat(path, area=area)


def test_storage_lookups_stop_at_the_deadline(clock: _Clock) -> None:
    store = _StuckStore()
    started = time.monotonic()
    try:
        with pytest.raises(AdminError) as caught:
            stat_objects(cast("CorpusStore", store), ["a" * 64], deadline=Deadline.after(0.2))
        assert (caught.value.code, caught.value.status) == ("busy_retry", 503)
        assert time.monotonic() - started < 2
    finally:
        store.release.set()


def test_a_storage_failure_is_busy_retry(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    store: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    store._put("corpus", object_path(sha), b"x" * 100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    preview = _preview(sm, transfer)
    before = _world(sm)

    def fail(*_a: Any, **_k: Any) -> Any:
        raise ExternalServiceError("storage is down")

    monkeypatch.setattr(store, "stat", fail)
    error = _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview, store=store))
    assert error.status == 503
    assert _world(sm) == before


def test_a_transfer_expiring_before_the_lock_is_refused_under_it(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    before = _world(sm)
    real = release_commit._objects

    def objects(*args: Any) -> Any:
        found = real(*args)
        with sm.begin() as s:
            s.execute(
                sa.text(
                    "UPDATE release_transfers SET expires_at = now() - interval '1 second' "
                    "WHERE id = :t"
                ),
                {"t": transfer},
            )
        return found

    monkeypatch.setattr(release_commit, "_objects", objects)
    _refused("bundle_expired", lambda: _commit(sm, transfer, admin, preview))
    after = _world(sm)
    assert {k: v for k, v in after.items() if k != "transfers"} == {
        k: v for k, v in before.items() if k != "transfers"
    }


def test_a_commit_never_locks_a_teacher_row(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A teacher's scheme on a bundled key stays free while the commit holds its locks."""
    _physics(sm)
    with sm.begin() as s:
        _insert_scheme(s, provenance="teacher")
    transfer = _transfer(
        sm, admin, {"mark_schemes": [scheme_row(paper=1, year=2023)], BOUNDARIES: [A]}
    )
    preview = _preview(sm, transfer)
    probed: list[bool] = []

    def checkpoint(at: str) -> None:
        if at != "changeset":
            return
        with engine.connect() as other, other.begin():
            other.execute(sa.text("SET LOCAL lock_timeout = '200ms'"))
            updated = other.execute(
                sa.text(
                    "UPDATE mark_schemes SET maximum_mark = maximum_mark "
                    "WHERE provenance = 'teacher'"
                )
            )
            probed.append(updated.rowcount == 1)

    monkeypatch.setattr(changesets, "_checkpoint", checkpoint)
    view = _commit(sm, transfer, admin, preview)
    assert isinstance(view, ChangesetView), view
    assert probed == [True]


def test_dependents_checks_stop_at_the_deadline(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[Any] = []

    class _Stub:
        def can_have_dependents(self, _session: Any, key: Any) -> bool:
            checked.append(key)
            clock.at += 200
            return False

    monkeypatch.setattr(release_diff, "_table", lambda _dataset: _Stub())
    removed = [
        release_diff.DiffRow("catalogue", {"n": n}, "removed", None, None, None) for n in (1, 2)
    ]
    with pytest.raises(AdminError) as caught:
        release_diff._in_use(
            cast("Session", None), removed, skip=set(), deadline=Deadline.after(100)
        )
    assert (caught.value.code, caught.value.status) == ("busy_retry", 503)
    assert checked == [{"n": 1}]


def test_promotion_gets_only_what_the_request_has_left(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    store: FakeCorpusStore,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO release_files (transfer_id, sha256, status) VALUES (:t, :s, 'staged')"
            ),
            {"t": transfer, "s": sha},
        )
    preview = _preview(sm, transfer)
    _slow_unlocked_diff(monkeypatch, clock, 80)  # 110 - 5 - 80 = 25 s left
    windows: list[float] = []

    def promote(*_a: Any, deadline: float, **_k: Any) -> int:
        windows.append(deadline - time.monotonic())
        return 1

    monkeypatch.setattr(release_commit, "promote_files", promote)
    assert _commit(sm, transfer, admin, preview, store=store) == Promoting(remaining=1)
    assert 24 < windows[0] <= 25


def test_a_commit_stops_loading_rows_at_the_deadline(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transfer = _transfer(sm, admin, {BOUNDARIES: [A], "exam_dates": [exam_date()]})
    preview = _preview(sm, transfer)
    real = release_transfer._parse_chunk
    parsed: list[str] = []

    def parse(name: str, *args: Any) -> Any:
        parsed.append(name)
        clock.at += 200
        return real(name, *args)

    monkeypatch.setattr(release_transfer, "_parse_chunk", parse)
    error = _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview))
    assert error.status == 503
    assert parsed == ["exam_dates"]


# ---------------------------------------------------------------------------
# Review fixes (m01515): the unlocked checks, promotion and lookups keep the deadline.
# ---------------------------------------------------------------------------


def test_the_unlocked_checks_get_a_statement_timeout(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow query before the transaction is cancelled at the deadline: 503, not a hang."""
    transfer = _transfer(sm, admin, {BOUNDARIES: [A]})
    preview = _preview(sm, transfer)
    before = _world(sm)
    monkeypatch.setattr(limits, "RELEASE_REQUEST_SECONDS", limits.RELEASE_ANSWER_MARGIN_SECONDS + 1)
    real = release_commit.load_rows

    def slow(session: Session, *args: Any, **kwargs: Any) -> Any:
        session.execute(sa.text("SELECT pg_sleep(3)"))
        return real(session, *args, **kwargs)

    monkeypatch.setattr(release_commit, "load_rows", slow)
    started = time.monotonic()
    error = _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview))
    assert error.status == 503
    assert time.monotonic() - started < 2.5
    assert _world(sm) == before


def test_no_time_left_before_promotion_is_busy_not_promoting(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    store: FakeCorpusStore,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO release_files (transfer_id, sha256, status) VALUES (:t, :s, 'staged')"
            ),
            {"t": transfer, "s": sha},
        )
    preview = _preview(sm, transfer)
    _slow_unlocked_diff(monkeypatch, clock, 200)
    called: list[float] = []

    def promote(*_a: Any, deadline: float, **_k: Any) -> int:
        called.append(deadline)
        return 0

    monkeypatch.setattr(release_commit, "promote_files", promote)
    error = _refused("busy_retry", lambda: _commit(sm, transfer, admin, preview, store=store))
    assert error.status == 503
    assert called == []


def test_the_first_promotion_plans_within_its_deadline(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """Planning looks the transfer's objects up: stuck storage stops at the deadline."""
    _physics(sm)
    sha = CORPUS_ROW["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=100)
    transfer = _transfer(sm, admin, {"corpus_files": [CORPUS_ROW]})
    store = _StuckStore()
    started = time.monotonic()
    try:
        with pytest.raises(AdminError) as caught:
            release_files.promote_files(
                sm,
                cast("CorpusStore", store),
                transfer_id=transfer,
                deadline=time.monotonic() + 0.3,
            )
        assert (caught.value.code, caught.value.status) == ("busy_retry", 503)
        assert time.monotonic() - started < 2
    finally:
        store.release.set()


def test_timed_out_lookups_never_grow_the_pool_past_its_cap() -> None:
    """A retry queues behind lookups a timed-out call left stuck instead of adding threads."""
    store = _StuckStore()
    before = threading.active_count()
    try:
        for n in range(2):
            with pytest.raises(AdminError):
                stat_objects(
                    cast("CorpusStore", store),
                    [f"{n}{i:063x}" for i in range(20)],
                    deadline=Deadline.after(0.2),
                )
        assert threading.active_count() - before <= corpus_files_module._STAT_WORKERS
    finally:
        store.release.set()
