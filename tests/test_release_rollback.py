"""Releases, Task 8: roll back and restore in production (plan R13, R14, R16).

Production's history is built directly (``_release`` writes what a commit
writes); rollbacks go through :func:`preview_rollback` and :func:`rollback`
the way the production route will, in a throwaway Postgres database
(``tests.reference_admin_db``). Locks use real concurrent connections.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import TYPE_CHECKING, Any, cast

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.models.reference_admin import ReferenceChangeRow
from lemely.reference_admin import changesets, limits
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.changesets import (
    ChangesetView,
    RollbackPreview,
    change_rows,
    changeset_status,
    preview_rollback,
    rollback,
)
from lemely.reference_admin.datasets.catalogue import TopicKind
from lemely.reference_admin.datasets.corpus_files import CorpusFilesDataset
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.gate import PRODUCTION_SERVICE
from lemely.reference_admin.guards import lock_reference
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import Change
from lemely.runtime.errors import ExternalServiceError
from tests.reference_admin_db import admin, ds, engine, live, make_admin, sm  # fixtures
from tests.test_reference_changesets import _in_thread, _Pause
from tests.test_reference_corpus_rows import FakeCorpusStore, _upload
from tests.test_reference_datasets import component, exam_date, paper, subject, topic
from tests.test_reference_mark_schemes import _scheme
from tests.test_reference_mark_schemes import row as scheme_row
from tests.test_release_bundle import CORPUS_ROW, _insert_scheme, _physics
from tests.test_release_commit import _audit, _world
from tests.test_release_diff import _ingest, _set_max_mark

if TYPE_CHECKING:
    from collections.abc import Callable

    from lemely.io.storage import CorpusStore

__all__ = ["admin", "engine", "sm"]  # fixtures used by name

BOUNDARIES = "grade_boundaries"
CATALOGUE = "catalogue"
A = component()
B = component(paperNumber=2)
C = component(paperNumber=3)


@pytest.fixture(autouse=True)
def _production_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_SERVICE", PRODUCTION_SERVICE)


@pytest.fixture
def corpus(monkeypatch: pytest.MonkeyPatch, sm: sessionmaker[Session]) -> FakeCorpusStore:
    store = FakeCorpusStore()
    dataset = CorpusFilesDataset(store=lambda: cast("CorpusStore", store))
    monkeypatch.setitem(REGISTRY, "corpus_files", dataset)
    _physics(sm)
    with sm.begin() as s:
        _upload(s, CORPUS_ROW["sha256"], size=100, pages=3)
    return store


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------


def _release(
    sm: sessionmaker[Session],
    rows: dict[str, list[dict[str, Any]]],
    delete: dict[str, list[dict[str, Any]]] | None = None,
) -> uuid.UUID:
    """What Task 7's commit writes: one ``release`` changeset, its rows and change rows."""
    deletes = delete or {}
    names = sorted(set(rows) | set(deletes))
    with sm.begin() as s:
        changeset = s.execute(
            sa.text(
                "INSERT INTO reference_changesets "
                "(kind, datasets, summary, reason, request_id, request_sha256, release_no) "
                "VALUES ('release', :d, '{}'::jsonb, 'test', gen_random_uuid(), "
                "repeat('a', 64), (SELECT coalesce(max(release_no), 0) + 1 "
                "FROM reference_changesets)) RETURNING id"
            ),
            {"d": names},
        ).scalar_one()
        done = []
        for name in names:  # catalogue first, as the commit applies
            d = ds(name)
            changes = [Change(d.id, d.key(r), "upsert", r) for r in rows.get(name, [])]
            changes += [Change(d.id, d.key(r), "delete", None) for r in deletes.get(name, [])]
            done += d.apply(s, changes, owner=str(changeset))
        s.execute(
            sa.insert(ReferenceChangeRow),
            [
                {
                    "changeset_id": changeset,
                    "seq": seq,
                    "dataset": r.dataset,
                    "key_id": key_id(r.key),
                    "natural_key": r.key,
                    "before": None if r.before is None else vars(r.before),
                    "after": None if r.after is None else vars(r.after),
                }
                for seq, r in enumerate(done, start=1)
            ],
        )
    return uuid.UUID(str(changeset))


def _preview(sm: sessionmaker[Session], changeset: uuid.UUID) -> RollbackPreview:
    return preview_rollback(sm, changeset_id=changeset)


def _undo(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    changeset: uuid.UUID,
    *,
    keep: bool = False,
    preview: str | None = "fresh",
    request: uuid.UUID | None = None,
    reason: str | None = "undo",
) -> ChangesetView:
    sha = _preview(sm, changeset).preview_sha256 if preview == "fresh" else preview
    return rollback(
        sm,
        changeset_id=changeset,
        request_id=request or uuid.uuid4(),
        reason=reason,
        admin_id=admin,
        preview_sha256=sha,
        keep_blocked=keep,
    )


def _refused(code: str, call: Callable[[], object]) -> AdminError:
    with pytest.raises(AdminError) as caught:
        call()
    assert caught.value.code == code, caught.value.detail
    return caught.value


def _everything(sm: sessionmaker[Session]) -> dict[str, Any]:
    """Everything a rollback may write, catalogue included."""
    with sm() as s:

        def rows(sql: str) -> list[Any]:
            return [tuple(r) for r in s.execute(sa.text(sql))]

        return {
            **_world(sm),
            "subjects": rows("SELECT code, name, active FROM subjects ORDER BY 1"),
            "topics": rows("SELECT subject_code, code, name FROM subject_topics ORDER BY 1, 2"),
            "papers": rows("SELECT subject_code, paper_number FROM papers ORDER BY 1, 2"),
            "kept": rows("SELECT kept::text FROM reference_changesets ORDER BY position"),
        }


def _key(dataset: str, row: dict[str, Any]) -> dict[str, Any]:
    return ds(dataset).key(row)


def _blocked(preview: RollbackPreview) -> list[tuple[str, str, Any]]:
    return [(b.dataset, b.reason, b.key) for b in preview.blocked]


def _teacher(sm: sessionmaker[Session]) -> None:
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository

    SchemeCorpusRepository(sm).store(_scheme(point="teacher"), provenance="teacher")


def _scheme_9709() -> dict[str, Any]:
    """A mark scheme for subject 9709: writing it creates its paper (kept, D17)."""
    value = scheme_row(paper=1, year=2023)
    value["subjectCode"] = "9709"
    value["scheme"]["metadata"]["subject_code"] = "9709"
    return value


def _enrol(sm: sessionmaker[Session], code: str) -> None:
    student = make_admin(sm, f"student-{uuid.uuid4().hex[:8]}@example.com")
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO student_subject_enrolments (user_id, subject_code) VALUES (:u, :c)"
            ),
            {"u": student, "c": code},
        )


# ---------------------------------------------------------------------------
# The preview.
# ---------------------------------------------------------------------------


def test_preview_lists_nothing_blocked_for_an_untouched_release(
    sm: sessionmaker[Session],
) -> None:
    release = _release(sm, {BOUNDARIES: [A, B]})
    preview = _preview(sm, release)
    assert (preview.undoable, preview.blocked) == (2, ())
    assert len(preview.preview_sha256) == 64


def test_preview_changes_nothing(sm: sessionmaker[Session]) -> None:
    """Rows, version, audit and changesets, even when the preview tries a delete."""
    release = _release(sm, {CATALOGUE: [subject(), topic(subjectCode="9709")], BOUNDARIES: [A]})
    _enrol(sm, "9709")
    _set_max_mark(sm, A, 70)
    before = _everything(sm)
    preview = _preview(sm, release)
    assert sorted(b.reason for b in preview.blocked) == ["changed", "in_use"]
    assert _everything(sm) == before


def test_preview_of_an_unknown_or_rolled_back_changeset_is_refused(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _refused("not_found", lambda: _preview(sm, uuid.uuid4()))
    release = _release(sm, {BOUNDARIES: [A]})
    undone = _undo(sm, admin, release)
    error = _refused("already_rolled_back", lambda: _preview(sm, release))
    assert error.detail["by"] == str(undone.id)


def test_preview_hash_binds_the_target_and_live_states(sm: sessionmaker[Session]) -> None:
    first = _release(sm, {BOUNDARIES: [A]})
    second = _release(sm, {BOUNDARIES: [B]})
    one = _preview(sm, first).preview_sha256
    assert one == _preview(sm, first).preview_sha256  # stable
    assert one != _preview(sm, second).preview_sha256
    _set_max_mark(sm, B, 70)  # another release's row: not this preview's business
    assert _preview(sm, first).preview_sha256 == one
    _set_max_mark(sm, A, 70)
    changed = _preview(sm, first).preview_sha256
    _set_max_mark(sm, A, 71)  # still blocked, as "changed", but a different live state
    assert len({one, changed, _preview(sm, first).preview_sha256}) == 3


# ---------------------------------------------------------------------------
# All or nothing, unless the admin keeps the blocked rows.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("choice", ["omitted", "false"])
def test_one_blocker_aborts_the_default_rollback(
    sm: sessionmaker[Session], admin: uuid.UUID, choice: str
) -> None:
    release = _release(sm, {BOUNDARIES: [A, B]})
    _set_max_mark(sm, A, 70)
    preview = _preview(sm, release)
    assert preview.undoable == 1
    assert _blocked(preview) == [(BOUNDARIES, "changed", _key(BOUNDARIES, A))]
    before = _everything(sm)
    extra: dict[str, Any] = {} if choice == "omitted" else {"keep_blocked": False}
    error = _refused(
        "rollback_blocked",
        lambda: rollback(
            sm,
            changeset_id=release,
            request_id=uuid.uuid4(),
            reason="undo",
            admin_id=admin,
            preview_sha256=preview.preview_sha256,
            **extra,
        ),
    )
    assert error.status == 409
    assert error.detail["rows"] == [b.as_dict() for b in preview.blocked]
    assert _everything(sm) == before


def test_keep_blocked_undoes_only_previewed_undoable_rows(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _physics(sm)
    release = _release(sm, {BOUNDARIES: [A], "mark_schemes": [scheme_row(paper=1, year=2023)]})
    _teacher(sm)
    preview = _preview(sm, release)
    assert _blocked(preview) == [
        ("mark_schemes", "teacher", _key("mark_schemes", scheme_row(paper=1, year=2023)))
    ]
    view = _undo(sm, admin, release, keep=True, preview=preview.preview_sha256)
    assert (view.kind, view.reverts_id) == ("rollback", release)
    assert view.kept == [b.as_dict() for b in preview.blocked]
    assert view.summary == {BOUNDARIES: {"added": 0, "changed": 0, "removed": 1}}
    with sm() as s:
        assert [(r.dataset, r.after) for r in change_rows(s, view.id)] == [(BOUNDARIES, None)]
        assert live(s, BOUNDARIES, A) is None
    assert _world(sm)["schemes"][0][1] == "teacher"  # untouched
    [audit] = _audit(sm, "reference.rollback")
    facts = audit["after"]
    assert (facts["keepBlocked"], facts["previewSha256"]) == (True, preview.preview_sha256)
    assert facts["kept"] == view.kept
    assert [r["dataset"] for r in facts["rows"]] == [BOUNDARIES]


def test_keep_blocked_with_nothing_blocked_is_a_full_rollback(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    release = _release(sm, {BOUNDARIES: [A, B]})
    view = _undo(sm, admin, release, keep=True)
    assert view.kept is None
    assert view.summary == {BOUNDARIES: {"added": 0, "changed": 0, "removed": 2}}


def test_keep_blocked_with_no_undoable_rows_creates_no_changeset(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    release = _release(sm, {BOUNDARIES: [A, B]})
    _set_max_mark(sm, A, 70)
    _set_max_mark(sm, B, 70)
    preview = _preview(sm, release)
    assert (preview.undoable, len(preview.blocked)) == (0, 2)
    before = _everything(sm)
    error = _refused(
        "rollback_blocked",
        lambda: _undo(sm, admin, release, keep=True, preview=preview.preview_sha256),
    )
    assert len(error.detail["rows"]) == 2
    assert _everything(sm) == before


@pytest.mark.parametrize("keep", [True, False])
def test_keep_blocked_without_preview_is_refused(
    sm: sessionmaker[Session], admin: uuid.UUID, keep: bool
) -> None:
    """In production a rollback always names the preview it confirms."""
    release = _release(sm, {BOUNDARIES: [A]})
    before = _everything(sm)
    error = _refused("invalid", lambda: _undo(sm, admin, release, keep=keep, preview=None))
    assert error.status == 422
    assert [i["field"] for i in error.detail["issues"]] == ["previewSha256"]
    assert _everything(sm) == before


def test_keep_blocked_without_preview_is_refused_in_staging_too(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("K_SERVICE")
    release = _release(sm, {BOUNDARIES: [A]})
    _refused("invalid", lambda: _undo(sm, admin, release, keep=True, preview=None))


@pytest.mark.parametrize("change", ["added_blocker", "blocker_changed", "blocker_gone"])
def test_added_or_changed_blocker_after_preview_is_stale(
    sm: sessionmaker[Session], admin: uuid.UUID, change: str
) -> None:
    release = _release(sm, {BOUNDARIES: [A, B, C]})
    _set_max_mark(sm, A, 70)
    preview = _preview(sm, release)
    if change == "added_blocker":
        _set_max_mark(sm, B, 70)
    elif change == "blocker_changed":
        _set_max_mark(sm, A, 71)
    else:
        _set_max_mark(sm, A, 80)  # back to what the release wrote
    before = _everything(sm)
    for keep in (True, False):
        _refused(
            "preview_stale",
            lambda keep=keep: _undo(sm, admin, release, keep=keep, preview=preview.preview_sha256),
        )
    assert _everything(sm) == before
    _undo(sm, admin, release, keep=True)  # a fresh preview goes through


def test_a_stale_preview_with_a_blocker_is_stale_not_blocked(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """``preview_stale`` is judged first: the admin must see the new list."""
    release = _release(sm, {BOUNDARIES: [A, B]})
    preview = _preview(sm, release)
    _set_max_mark(sm, A, 70)
    _refused("preview_stale", lambda: _undo(sm, admin, release, preview=preview.preview_sha256))


def test_rollback_retry_returns_original_result_and_rejects_changed_choice(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    release = _release(sm, {BOUNDARIES: [A, B]})
    _set_max_mark(sm, A, 70)
    preview = _preview(sm, release).preview_sha256
    request = uuid.uuid4()
    first = _undo(sm, admin, release, keep=True, preview=preview, request=request)
    _set_max_mark(sm, A, 72)  # the preview is stale now; the answer still stands
    again = _undo(sm, admin, release, keep=True, preview=preview, request=request)
    assert again == first
    for other in (
        {"keep": False, "preview": preview},
        {"keep": True, "preview": "b" * 64},
        {"keep": True, "preview": preview, "reason": "another reason"},
    ):
        _refused(
            "request_reused",
            lambda other=other: _undo(sm, admin, release, request=request, **other),
        )
    assert len(_audit(sm, "reference.rollback")) == 1


def test_two_rollbacks_of_one_release_race_and_apply_once(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = _release(sm, {BOUNDARIES: [A]})
    preview = _preview(sm, release).preview_sha256
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    worker, out = _in_thread(lambda: _undo(sm, admin, release, preview=preview))
    assert pause.reached.wait(30)
    other, second = _in_thread(lambda: _undo(sm, admin, release, preview=preview))
    time.sleep(0.3)
    assert other.is_alive()  # waits on the exclusive reference lock
    pause.release.set()
    worker.join(30)
    other.join(30)
    winner = cast("ChangesetView", out["result"])
    error = cast("AdminError", second["error"])
    assert (error.code, error.detail["by"]) == ("already_rolled_back", str(winner.id))


# ---------------------------------------------------------------------------
# Rows in use and missing objects.
# ---------------------------------------------------------------------------


def test_in_use_subject_is_kept_and_its_topics_restored(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    topics = [topic(subjectCode="9709", code="1"), topic(subjectCode="9709", code="2")]
    release = _release(sm, {CATALOGUE: [subject(), *topics]})
    _enrol(sm, "9709")
    preview = _preview(sm, release)
    assert preview.undoable == 2
    [blocker] = preview.blocked
    assert (blocker.reason, blocker.key) == ("in_use", _key(CATALOGUE, subject()))
    assert blocker.message  # admin-facing words naming what uses it
    assert "student_subject_enrolments" not in blocker.message
    _refused("rollback_blocked", lambda: _undo(sm, admin, release, preview=preview.preview_sha256))
    view = _undo(sm, admin, release, keep=True, preview=preview.preview_sha256)
    world = _everything(sm)
    assert [code for code, *_ in world["subjects"]] == ["0606", "9709"]  # kept, never deleted
    assert [t for t in world["topics"] if t[0] == "9709"] == []
    assert view.kept == [blocker.as_dict()]
    with sm() as s:
        assert {key_id(r.key) for r in change_rows(s, view.id)} == {
            key_id(_key(CATALOGUE, t)) for t in topics
        }


def test_keep_blocked_keeps_a_subject_with_dependents_and_undoes_its_scheme(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """The scheme's paper stays (D17), so the subject it hangs under is in use."""
    release = _release(sm, {CATALOGUE: [subject()], "mark_schemes": [_scheme_9709()]})
    preview = _preview(sm, release)
    assert [(b.dataset, b.reason) for b in preview.blocked] == [(CATALOGUE, "in_use")]
    assert preview.undoable == 1
    _undo(sm, admin, release, keep=True, preview=preview.preview_sha256)
    world = _everything(sm)
    assert "9709" in [code for code, *_ in world["subjects"]]
    assert world["schemes"] == []
    assert ("9709", 1) in world["papers"]


def test_object_missing_blocks_restore(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    """Undoing a removal puts the row back; its object must still be there."""
    corpus.put(CORPUS_ROW["sha256"], 100)
    _ingest(sm, "corpus_files", CORPUS_ROW)
    release = _release(sm, {BOUNDARIES: [A]}, delete={"corpus_files": [CORPUS_ROW]})
    assert _preview(sm, release).blocked == ()
    corpus.objects.clear()
    preview = _preview(sm, release)
    assert _blocked(preview) == [
        ("corpus_files", "object_missing", _key("corpus_files", CORPUS_ROW))
    ]
    _refused("rollback_blocked", lambda: _undo(sm, admin, release, preview=preview.preview_sha256))
    view = _undo(sm, admin, release, keep=True, preview=preview.preview_sha256)
    assert view.summary == {BOUNDARIES: {"added": 0, "changed": 0, "removed": 1}}
    assert _everything(sm)["corpus"] == []


def test_an_object_of_another_size_is_missing(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    corpus.put(CORPUS_ROW["sha256"], 100)
    _ingest(sm, "corpus_files", CORPUS_ROW)
    release = _release(sm, {}, delete={"corpus_files": [CORPUS_ROW]})
    corpus.put(CORPUS_ROW["sha256"], 99)
    assert [b.reason for b in _preview(sm, release).blocked] == ["object_missing"]


def test_an_object_gone_after_the_preview_makes_it_stale(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    corpus.put(CORPUS_ROW["sha256"], 100)
    _ingest(sm, "corpus_files", CORPUS_ROW)
    release = _release(sm, {BOUNDARIES: [A]}, delete={"corpus_files": [CORPUS_ROW]})
    preview = _preview(sm, release)
    assert preview.blocked == ()
    corpus.objects.clear()
    for keep in (False, True):
        _refused(
            "preview_stale",
            lambda keep=keep: _undo(sm, admin, release, keep=keep, preview=preview.preview_sha256),
        )


def test_staging_rollback_refuses_a_missing_object(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    corpus: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("K_SERVICE")
    corpus.put(CORPUS_ROW["sha256"], 100)
    _ingest(sm, "corpus_files", CORPUS_ROW)
    release = _release(sm, {}, delete={"corpus_files": [CORPUS_ROW]})
    corpus.objects.clear()
    error = _refused("rows_changed", lambda: _undo(sm, admin, release, preview=None))
    assert [row["reason"] for row in error.detail["rows"]] == ["object_missing"]


def test_a_storage_failure_is_busy_retry(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    corpus: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus.put(CORPUS_ROW["sha256"], 100)
    _ingest(sm, "corpus_files", CORPUS_ROW)
    release = _release(sm, {}, delete={"corpus_files": [CORPUS_ROW]})
    preview = _preview(sm, release).preview_sha256

    def fail(*_a: Any, **_k: Any) -> Any:
        raise ExternalServiceError("storage is down")

    monkeypatch.setattr(corpus, "stat", fail)
    error = _refused("busy_retry", lambda: _undo(sm, admin, release, preview=preview))
    assert error.status == 503
    _refused("busy_retry", lambda: _preview(sm, release))


def test_objects_are_looked_up_before_any_lock(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    corpus: FakeCorpusStore,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Storage is never called while the reference lock is held."""
    corpus.put(CORPUS_ROW["sha256"], 100)
    _ingest(sm, "corpus_files", CORPUS_ROW)
    release = _release(sm, {}, delete={"corpus_files": [CORPUS_ROW]})
    held: list[bool] = []
    real = corpus.stat

    def stat(path: str, *, area: Any = "uploads") -> Any:
        with engine.connect() as probe:
            free = probe.execute(
                sa.text(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted "
                    "AND database = (SELECT oid FROM pg_database "
                    "WHERE datname = current_database())"
                )
            ).scalar_one()
        held.append(free > 0)
        return real(path, area=area)

    monkeypatch.setattr(corpus, "stat", stat)
    _undo(sm, admin, release)
    assert held and not any(held)


# ---------------------------------------------------------------------------
# Status, superseded releases and restore.
# ---------------------------------------------------------------------------


def _status(sm: sessionmaker[Session], *ids: uuid.UUID) -> list[tuple[str, uuid.UUID]]:
    with sm() as s:
        found = changeset_status(s, list(ids))
    return [(found[i].status, found[i].revert_target_id) for i in ids]


def test_rollback_restore_rollback_restore(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    """Each step undoes the newest link of the chain (``revertTargetId``)."""
    _ingest(sm, BOUNDARIES, A)
    release = _release(sm, {BOUNDARIES: [component(maxMark=90), B]})
    released = _everything(sm)["thresholds"]
    assert _status(sm, release) == [("live", release)]
    target = release
    for step in range(4):
        view = _undo(sm, admin, target)
        expected = "rolled_back" if step % 2 == 0 else "live"
        assert _status(sm, release) == [(expected, view.id)]
        thresholds = _everything(sm)["thresholds"]
        if step % 2 == 0:  # A back to its ingested owner-less row, B gone
            assert [(r[1], r[2], r[4]) for r in thresholds] == [(1, 80, None)]
        else:
            assert thresholds == released
        target = view.id
    with sm() as s:
        assert {r.kind for r in s.execute(sa.text("SELECT kind FROM reference_changesets"))} == {
            "release",
            "rollback",
        }


def test_status_of_many_changesets_at_once(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    first = _release(sm, {BOUNDARIES: [A]})
    second = _release(sm, {BOUNDARIES: [B]})
    third = _release(sm, {BOUNDARIES: [C]})
    undone = _undo(sm, admin, third)
    assert _status(sm, first, second, third) == [
        ("superseded", first),
        ("live", second),  # the only later release is rolled back
        ("rolled_back", undone.id),
    ]
    with sm() as s:
        assert changeset_status(s, []) == {}


def test_superseded_rollback_names_the_later_release(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    first = _release(sm, {BOUNDARIES: [A, B]})
    second = _release(sm, {BOUNDARIES: [component(maxMark=90)]})
    assert _status(sm, first, second) == [("superseded", first), ("live", second)]
    preview = _preview(sm, first)
    [blocker] = preview.blocked
    assert (blocker.reason, blocker.by_release) == ("changed", 2)
    assert blocker.as_dict()["byRelease"] == 2
    _set_max_mark(sm, B, 70)  # changed by no release
    named = {(b.reason, b.by_release) for b in _preview(sm, first).blocked}
    assert named == {("changed", None), ("changed", 2)}
    _undo(sm, admin, second)
    assert _status(sm, first)[0][0] == "live"


def test_restore_after_keep_blocked_touches_only_restored_rows(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _physics(sm)
    release = _release(sm, {BOUNDARIES: [A], "mark_schemes": [scheme_row(paper=1, year=2023)]})
    _teacher(sm)
    partial = _undo(sm, admin, release, keep=True)
    teacher = _world(sm)["schemes"]
    restore = _preview(sm, partial.id)
    assert (restore.undoable, restore.blocked) == (1, ())
    view = _undo(sm, admin, partial.id, preview=restore.preview_sha256)
    with sm() as s:
        assert [r.dataset for r in change_rows(s, view.id)] == [BOUNDARIES]
        assert live(s, BOUNDARIES, A) is not None
    assert _world(sm)["schemes"] == teacher


# ---------------------------------------------------------------------------
# Staging keeps the phase 2 contract.
# ---------------------------------------------------------------------------


def test_staging_rollback_contract_unchanged(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("K_SERVICE")
    release = _release(sm, {BOUNDARIES: [A, B]})
    _set_max_mark(sm, A, 70)

    def staging(request: uuid.UUID) -> ChangesetView:
        return rollback(sm, changeset_id=release, request_id=request, reason="r", admin_id=admin)

    error = _refused("rows_changed", lambda: staging(uuid.uuid4()))
    assert [r["reason"] for r in error.detail["rows"]] == ["changed"]
    _set_max_mark(sm, A, 80)
    request = uuid.uuid4()
    view = staging(request)
    assert view.kept is None
    assert staging(request) == view  # phase 2 retry
    _refused(
        "request_reused",
        lambda: rollback(
            sm, changeset_id=release, request_id=request, reason="other", admin_id=admin
        ),
    )


def test_staging_rollback_of_an_in_use_subject_is_has_dependents(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("K_SERVICE")
    release = _release(sm, {CATALOGUE: [subject()]})
    _enrol(sm, "9709")
    error = _refused(
        "has_dependents",
        lambda: rollback(
            sm, changeset_id=release, request_id=uuid.uuid4(), reason="r", admin_id=admin
        ),
    )
    [row] = error.detail["rows"]
    assert row["reason"].endswith("still use this subject.")  # phase 2 words, not a code


def test_production_rollback_needs_elevation_and_preview(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """The service refuses a production rollback without a preview.

    Elevation is the route's ``require_release_commit`` (Task 9), whose 403 is
    tested in ``tests/test_release_gate.py``.
    """
    release = _release(sm, {BOUNDARIES: [A]})
    before = _everything(sm)
    _refused("invalid", lambda: _undo(sm, admin, release, preview=None))
    assert _everything(sm) == before


# ---------------------------------------------------------------------------
# Atomicity and waits (as a release).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("step", ["changeset", "apply", "change_rows", "audit"])
def test_fault_after_each_step_changes_no_row(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    _physics(sm)
    release = _release(sm, {BOUNDARIES: [A, B], "mark_schemes": [scheme_row(paper=1, year=2023)]})
    _teacher(sm)
    preview = _preview(sm, release).preview_sha256
    before = _everything(sm)

    def fault(at: str) -> None:
        if at == step:
            raise RuntimeError(at)

    monkeypatch.setattr(changesets, "_checkpoint", fault)
    request = uuid.uuid4()
    with pytest.raises(RuntimeError):
        _undo(sm, admin, release, keep=True, preview=preview, request=request)
    assert _everything(sm) == before
    monkeypatch.setattr(changesets, "_checkpoint", lambda _at: None)
    view = _undo(sm, admin, release, keep=True, preview=preview, request=request)
    assert view.kept is not None and len(view.kept) == 1


def test_a_held_lock_is_busy_retry_after_the_release_lock_timeout(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release(sm, {BOUNDARIES: [A]})
    preview = _preview(sm, release).preview_sha256
    monkeypatch.setattr(limits, "RELEASE_LOCK_TIMEOUT_SECONDS", 1)
    with Session(engine) as other, other.begin():
        lock_reference(other, shared=True)
        started = time.monotonic()
        error = _refused("busy_retry", lambda: _undo(sm, admin, release, preview=preview))
        assert error.status == 503
        assert 0.9 < time.monotonic() - started < 4
        _refused("busy_retry", lambda: _preview(sm, release))


def test_past_the_time_budget_rolls_back(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = _release(sm, {BOUNDARIES: [A]})
    preview = _preview(sm, release).preview_sha256
    before = _everything(sm)
    monkeypatch.setattr(limits, "RELEASE_COMMIT_SECONDS", 0.5)
    monkeypatch.setattr(
        changesets, "_checkpoint", lambda at: time.sleep(0.6) if at == "audit" else None
    )
    error = _refused("busy_retry", lambda: _undo(sm, admin, release, preview=preview))
    assert error.status == 503
    assert _everything(sm) == before


def test_a_statement_past_the_budget_is_cancelled(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = _release(sm, {BOUNDARIES: [A]})
    preview = _preview(sm, release).preview_sha256
    monkeypatch.setattr(limits, "RELEASE_LOCK_TIMEOUT_SECONDS", 30)
    monkeypatch.setattr(limits, "RELEASE_COMMIT_SECONDS", 1.5)
    with engine.connect() as other, other.begin():
        other.execute(sa.text("SELECT 1 FROM component_thresholds FOR UPDATE"))
        started = time.monotonic()
        error = _refused("busy_retry", lambda: _undo(sm, admin, release, preview=preview))
        assert (error.status, time.monotonic() - started < 5) == (503, True)


def test_the_transaction_settings_match_a_release(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    release = _release(sm, {BOUNDARIES: [A]})
    preview = _preview(sm, release).preview_sha256
    seen: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        _undo(sm, admin, release, preview=preview)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert "SET TRANSACTION ISOLATION LEVEL READ COMMITTED" in seen
    assert "SET LOCAL lock_timeout = '5s'" in seen
    assert "SET LOCAL idle_in_transaction_session_timeout = '60s'" in seen
    assert "SET LOCAL transaction_timeout = '90000ms'" in seen


def test_the_transaction_ends_at_the_budget_whatever_runs(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Postgres ends the rollback itself, statement timeout or not: busy_retry, nothing written."""
    release = _release(sm, {BOUNDARIES: [A]})
    preview = _preview(sm, release).preview_sha256
    before = _everything(sm)
    monkeypatch.setattr(limits, "RELEASE_COMMIT_SECONDS", 1.0)
    real = changesets._record

    def record(session: Session, *args: Any) -> None:
        session.execute(sa.text("SET LOCAL statement_timeout = 0"))
        session.execute(sa.text("SELECT pg_sleep(3)"))
        real(session, *args)

    monkeypatch.setattr(changesets, "_record", record)
    started = time.monotonic()
    error = _refused("busy_retry", lambda: _undo(sm, admin, release, preview=preview))
    assert error.status == 503
    assert time.monotonic() - started < 2.5
    assert _everything(sm) == before


def test_storage_lookups_stop_at_the_budget(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    corpus: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus.put(CORPUS_ROW["sha256"], 100)
    _ingest(sm, "corpus_files", CORPUS_ROW)
    release = _release(sm, {}, delete={"corpus_files": [CORPUS_ROW]})
    preview = _preview(sm, release).preview_sha256
    stuck = threading.Event()
    real = corpus.stat

    def stat(path: str, *, area: Any = "uploads") -> Any:
        stuck.wait(10)
        return real(path, area=area)

    monkeypatch.setattr(corpus, "stat", stat)
    monkeypatch.setattr(
        limits, "RELEASE_REQUEST_SECONDS", limits.RELEASE_ANSWER_MARGIN_SECONDS + 0.5
    )
    started = time.monotonic()
    try:
        error = _refused("busy_retry", lambda: _undo(sm, admin, release, preview=preview))
        assert (error.status, time.monotonic() - started < 3) == (503, True)
    finally:
        stuck.set()


def test_exam_dates_rollback_round_trip(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    """A plain release of another dataset rolls back and restores exactly."""
    before = _everything(sm)
    release = _release(sm, {"exam_dates": [exam_date()]})
    released = _everything(sm)["dates"]
    rolled = _undo(sm, admin, release)
    assert _everything(sm)["dates"] == before["dates"]
    _undo(sm, admin, rolled.id)
    assert _everything(sm)["dates"] == released


# ---------------------------------------------------------------------------
# Review fixes (m01515): what keepBlocked holds, and storage outside the transaction.
# ---------------------------------------------------------------------------


def _paper_0625(total: int) -> dict[str, Any]:
    return paper(subjectCode="0625", totalMarks=total)


def test_a_paper_whose_restored_total_disagrees_with_a_kept_scheme_is_held(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """A release takes a paper from 4 to 6 marks and adds its 6-mark scheme; a later
    release changes the scheme. Restoring 4 would contradict the scheme that stays."""
    _physics(sm)
    _ingest(sm, CATALOGUE, _paper_0625(4))
    first = _release(
        sm, {CATALOGUE: [_paper_0625(6)], "mark_schemes": [scheme_row(marks=3)], BOUNDARIES: [A]}
    )
    _release(sm, {"mark_schemes": [scheme_row(marks=3, point="changed")]})
    preview = _preview(sm, first)
    assert preview.undoable == 1
    held = {(b.dataset, b.reason, b.by_release) for b in preview.blocked}
    assert held == {(CATALOGUE, "in_use", None), ("mark_schemes", "changed", 2)}
    [paper_blocker] = [b for b in preview.blocked if b.dataset == CATALOGUE]
    assert paper_blocker.key == _key(CATALOGUE, _paper_0625(6))
    assert "6" in (paper_blocker.message or "")
    view = _undo(sm, admin, first, keep=True, preview=preview.preview_sha256)
    with sm() as s:
        total = s.execute(
            sa.text("SELECT total_marks FROM syllabus_papers WHERE subject_code = '0625'")
        ).scalar_one()
    assert total == 6  # the paper and its scheme still agree
    assert view.kept is not None
    assert {str(k["dataset"]) for k in view.kept} == {CATALOGUE, "mark_schemes"}
    assert _everything(sm)["thresholds"] == []


def test_a_scheme_restored_against_a_held_paper_is_held_too(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _physics(sm)
    _ingest(sm, CATALOGUE, _paper_0625(4))
    _release(sm, {"mark_schemes": [scheme_row(marks=2)]})  # a 4-mark scheme, variant 1
    second = _release(
        sm,
        {
            CATALOGUE: [_paper_0625(6)],
            "mark_schemes": [scheme_row(marks=3), scheme_row(marks=3, variant=2)],
            BOUNDARIES: [A],
        },
    )
    _release(sm, {"mark_schemes": [scheme_row(marks=3, variant=2, point="changed")]})
    preview = _preview(sm, second)  # restoring variant 1 to 4 marks would not fit 6 either
    reasons = sorted((b.dataset, b.reason) for b in preview.blocked)
    assert reasons == [
        (CATALOGUE, "in_use"),
        ("mark_schemes", "changed"),
        ("mark_schemes", "in_use"),
    ]
    assert preview.undoable == 1
    _undo(sm, admin, second, keep=True, preview=preview.preview_sha256)
    with sm() as s:
        marks = s.execute(sa.text("SELECT maximum_mark FROM mark_schemes ORDER BY 1")).scalars()
        assert list(marks) == [6, 6]


def test_a_paper_restored_to_a_total_its_kept_schemes_share_is_undone(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """Only a disagreement holds the paper."""
    _physics(sm)
    _ingest(sm, CATALOGUE, _paper_0625(6))
    _release(sm, {"mark_schemes": [scheme_row(marks=3)]})
    first = _release(sm, {CATALOGUE: [_paper_0625(6) | {"name": "Paper One"}]})
    assert _preview(sm, first).blocked == ()


def test_a_blocked_child_topic_holds_its_parent_and_the_preview_still_works(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    child = topic(code="1.1", parentCode="1", name="Domain")
    first = _release(sm, {CATALOGUE: [topic(), child], BOUNDARIES: [A]})
    _release(sm, {CATALOGUE: [child | {"name": "Domain and range"}]})
    preview = _preview(sm, first)
    assert preview.undoable == 1
    blocked = {(b.reason, b.key["code"], b.by_release) for b in preview.blocked}
    assert blocked == {("in_use", "1", None), ("changed", "1.1", 2)}
    [parent] = [b for b in preview.blocked if b.reason == "in_use"]
    assert parent.message == "the topic still has child topics"
    view = _undo(sm, admin, first, keep=True, preview=preview.preview_sha256)
    world = _everything(sm)
    assert [t[1] for t in world["topics"]] == ["1", "1.1"]
    assert world["thresholds"] == []
    assert view.kept is not None and len(view.kept) == 2


def test_a_topic_leaving_with_its_children_is_not_held(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    first = _release(sm, {CATALOGUE: [topic(), topic(code="1.1", parentCode="1")]})
    preview = _preview(sm, first)
    assert (preview.undoable, preview.blocked) == (2, ())
    _undo(sm, admin, first, preview=preview.preview_sha256)
    assert _everything(sm)["topics"] == []


def test_an_invalid_production_restore_is_refused_and_names_the_changeset_row(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """Topic 2 moves to the top, topic 1 then moves under it: putting 2 back under 1
    would make a loop. The issue names topic 2's place in the changeset, after a held row."""
    _release(sm, {CATALOGUE: [topic(), topic(code="2", parentCode="1")]})
    second = _release(sm, {CATALOGUE: [topic(code="3"), topic(code="2", parentCode=None)]})
    _release(sm, {CATALOGUE: [topic(parentCode="2"), topic(code="3", name="Renamed")]})
    with sm() as s:
        codes = [r.key["code"] for r in change_rows(s, second)]
    error = _refused("invalid", lambda: _preview(sm, second))
    assert error.status == 422
    rows = [issue["row"] for issue in error.detail["issues"]]
    assert rows and set(rows) == {codes.index("2")}
    assert codes.index("2") == 1


def test_a_dependent_arriving_between_the_check_and_the_delete_is_in_use(
    sm: sessionmaker[Session], engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delete runs in a savepoint: a row that came to use it is named, not a 500."""
    first = _release(sm, {CATALOGUE: [topic(code="7"), topic(code="8")], BOUNDARIES: [A]})
    with engine.begin() as c:
        c.execute(
            sa.text(
                "CREATE TABLE rollback_race_users AS SELECT id AS topic_id "
                "FROM subject_topics WITH NO DATA"
            )
        )
        c.execute(
            sa.text(
                "ALTER TABLE rollback_race_users "
                "ADD FOREIGN KEY (topic_id) REFERENCES subject_topics(id)"
            )
        )
    armed: list[bool] = []
    raced: list[str] = []
    real_restore, real_dependents = changesets._restore, TopicKind.dependents

    def restore(session: Session, rows: Any) -> Any:
        armed.append(True)
        return real_restore(session, rows)

    def dependents(self: TopicKind, session: Session, live: Any, key: Any) -> Any:
        found = real_dependents(self, session, live, key)
        if armed and len(armed) == 1:  # the first topic the restore deletes
            armed.append(True)
            raced.append(key["code"])
            with engine.begin() as c:
                c.execute(
                    sa.text(
                        "INSERT INTO rollback_race_users "
                        "SELECT id FROM subject_topics WHERE code = :code"
                    ),
                    {"code": key["code"]},
                )
        return found

    monkeypatch.setattr(changesets, "_restore", restore)
    monkeypatch.setattr(TopicKind, "dependents", dependents)
    try:
        preview = _preview(sm, first)  # the other topic is deleted after the failed one
        assert [(b.reason, b.key["code"]) for b in preview.blocked] == [("in_use", raced[0])]
        assert preview.undoable == 2
    finally:
        with engine.begin() as c:
            c.execute(sa.text("DROP TABLE rollback_race_users"))


def test_name_releases_names_only_releases(sm: sessionmaker[Session]) -> None:
    """A publish after the release that changed the row is passed over: release 2 is named."""
    first = _release(sm, {BOUNDARIES: [A]})
    _release(sm, {BOUNDARIES: [component(thresholds={"A": 60, "B": 40})]})
    later = _release(sm, {BOUNDARIES: [component(thresholds={"A": 61, "B": 40})]})
    with sm.begin() as s:  # turn the later release into a publish, as phase 2 writes it
        s.execute(sa.text("ALTER TABLE reference_changesets DISABLE TRIGGER USER"))
        s.execute(
            sa.text(
                "UPDATE reference_changesets SET kind = 'publish', release_no = NULL WHERE id = :id"
            ),
            {"id": later},
        )
        s.execute(sa.text("ALTER TABLE reference_changesets ENABLE TRIGGER USER"))
    [blocker] = _preview(sm, first).blocked
    assert (blocker.reason, blocker.by_release) == ("changed", 2)


def test_a_replayed_rollback_asks_storage_nothing(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    corpus: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus.put(CORPUS_ROW["sha256"], 100)
    _ingest(sm, "corpus_files", CORPUS_ROW)
    release = _release(sm, {}, delete={"corpus_files": [CORPUS_ROW]})
    preview = _preview(sm, release).preview_sha256
    request = uuid.uuid4()
    view = _undo(sm, admin, release, preview=preview, request=request)
    calls: list[str] = []
    monkeypatch.setattr(corpus, "stat", lambda path, **_k: calls.append(path))
    assert _undo(sm, admin, release, preview=preview, request=request) == view
    assert calls == []


def test_a_replayed_staging_rollback_asks_storage_nothing(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    corpus: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("K_SERVICE")
    corpus.put(CORPUS_ROW["sha256"], 100)
    _ingest(sm, "corpus_files", CORPUS_ROW)
    release = _release(sm, {}, delete={"corpus_files": [CORPUS_ROW]})
    request = uuid.uuid4()
    view = _undo(sm, admin, release, preview=None, request=request)
    calls: list[str] = []
    monkeypatch.setattr(corpus, "stat", lambda path, **_k: calls.append(path))
    assert _undo(sm, admin, release, preview=None, request=request) == view
    assert calls == []


@pytest.mark.parametrize("staging", [False, True], ids=["production", "staging"])
def test_objects_are_looked_up_with_no_transaction_open(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    corpus: FakeCorpusStore,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    staging: bool,
) -> None:
    """Slow storage never idles a transaction (25P03) or holds a lock."""
    corpus.put(CORPUS_ROW["sha256"], 100)
    _ingest(sm, "corpus_files", CORPUS_ROW)
    release = _release(sm, {}, delete={"corpus_files": [CORPUS_ROW]})
    preview = None if staging else _preview(sm, release).preview_sha256
    if staging:
        monkeypatch.delenv("K_SERVICE")
    open_now: list[int] = []
    real = corpus.stat

    def stat(path: str, *, area: Any = "uploads") -> Any:
        with engine.connect() as probe:
            open_now.append(
                probe.execute(
                    sa.text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                        "AND xact_start IS NOT NULL AND pid <> pg_backend_pid()"
                    )
                ).scalar_one()
            )
        return real(path, area=area)

    monkeypatch.setattr(corpus, "stat", stat)
    if not staging:
        _preview(sm, release)
    _undo(sm, admin, release, preview=preview)
    assert open_now and set(open_now) == {0}


def test_an_idle_transaction_timeout_is_busy_retry(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = _release(sm, {BOUNDARIES: [A]})
    preview = _preview(sm, release).preview_sha256

    class _Idle(Exception):
        sqlstate = "25P03"

    def idle(*_a: Any, **_k: Any) -> Any:
        raise DBAPIError("SELECT 1", {}, _Idle())

    monkeypatch.setattr(changesets, "_undo", idle)
    for call in (lambda: _preview(sm, release), lambda: _undo(sm, admin, release, preview=preview)):
        error = _refused("busy_retry", call)
        assert error.status == 503


def test_a_teachers_scheme_never_holds_a_paper(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    """Teacher rows are never written by a release or a rollback (D6), so they hold nothing."""
    _physics(sm)
    _ingest(sm, CATALOGUE, _paper_0625(9))
    first = _release(sm, {CATALOGUE: [_paper_0625(6)]})
    with sm.begin() as s:
        _insert_scheme(s, provenance="teacher")
    with sm() as s:
        teacher_max = s.execute(sa.text("SELECT maximum_mark FROM mark_schemes")).scalar_one()
    assert teacher_max != 9
    preview = _preview(sm, first)
    assert (preview.undoable, preview.blocked) == (1, ())


def _hold_in_use_row_by_row(session: Session, undoable: list[Any]) -> list[Any]:
    """The pre-batching ``_hold_in_use``, kept to prove the batched one answers the same."""
    going = {(r.dataset, key_id(r.key)) for r in undoable if r.before is None}
    held: list[Any] = []
    for row in undoable:
        d = cast("Any", REGISTRY[row.dataset])
        if row.before is not None or not d.can_have_dependents(session, row.key):
            continue
        kind = d._kind(row.key)
        found = kind.fetch(session, row.key, lock=False)
        conflict = None if found is None else kind.dependents(session, found, row.key)
        if conflict is None:
            continue
        users = [key_id(r) for r in conflict.rows if key_id(r) != key_id(row.key)]
        if users and all((row.dataset, kid) in going for kid in users):
            continue
        held.append((row.dataset, row.key, "in_use", conflict.reason))
    return held


def _undo_rows(dataset: str, *rows: dict[str, Any], before: bool = False) -> list[Any]:
    from lemely.reference_admin.types import ChangeRow, RowState

    d = ds(dataset)
    state = RowState(row={}, owner=None) if before else None
    return [ChangeRow(d.id, d.key(r), state, None) for r in rows]


def _held(session: Session, undoable: list[Any]) -> list[Any]:
    found = changesets._hold_in_use(session, undoable)
    return [(b.dataset, b.key, b.reason, b.message) for b in found]


def test_batched_hold_in_use_answers_what_row_by_row_did(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.reference_admin.datasets import _table, catalogue

    monkeypatch.setattr(_table, "_REFERENCERS", {})
    monkeypatch.setattr(_table, "_FETCH_CHUNK", 1)  # every chunk boundary is crossed
    monkeypatch.setattr(catalogue, "_CHILD_CHUNK", 1)
    p1, c1 = topic(), topic(code="1.1", name="Domain", parentCode="1")
    p2, c2 = topic(code="2", name="Sets"), topic(code="2.1", name="Union", parentCode="2")
    p3, c3 = topic(code="3", name="Lines"), topic(code="3.1", name="Slope", parentCode="3")
    used, lone = topic(code="5", name="Matrices"), topic(code="4", name="Vectors")
    _release(sm, {"catalogue": [p1, c1, p2, c2, p3, c3, used, lone]})
    statements = [
        "CREATE TABLE rollback_hold_users (topic_id uuid "
        "REFERENCES subject_topics (id) ON DELETE CASCADE)",
        "INSERT INTO rollback_hold_users SELECT id FROM subject_topics WHERE code = '5'",
    ]
    with sm.begin() as s:
        for statement in statements:
            s.execute(sa.text(statement))
    try:
        undoable = [
            *_undo_rows("catalogue", p1, c1, p2, p3, used, lone, topic(code="9", name="Gone")),
            *_undo_rows("catalogue", c3, before=True),  # restored, not deleted: c3 stays
        ]
        with sm() as s:
            expected = _hold_in_use_row_by_row(s, undoable)
            assert _held(s, undoable) == expected
        assert [k["code"] for _, k, *_ in expected] == ["2", "3", "5"]
    finally:
        with sm.begin() as s:
            s.execute(sa.text("DROP TABLE rollback_hold_users"))


def test_hold_in_use_takes_few_statements(sm: sessionmaker[Session], engine: sa.Engine) -> None:
    parents = [topic(code=str(n), name=f"T{n}") for n in range(1, 201)]
    children = [topic(code=f"{n}.1", name=f"C{n}", parentCode=str(n)) for n in range(1, 201)]
    _release(sm, {"catalogue": [*parents, *children]})
    undoable = _undo_rows("catalogue", *parents, *children[:100])  # 100 parents keep a child
    seen: list[str] = []

    def count(*args: Any) -> None:
        seen.append(args[2])

    with sm() as s:
        event.listen(engine, "before_cursor_execute", count)
        try:
            held = _held(s, undoable)
        finally:
            event.remove(engine, "before_cursor_execute", count)
    assert len(held) == 100
    assert len(seen) <= 10, len(seen)
