"""Corpus-file rows of the reference admin console.

A row describes an immutable object in the corpus bucket: only its catalogue
fields are editable, its content facts must equal a verified upload, the object
must be there before a publish, and deleting a row never deletes the object.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.io.storage import CorpusArea, ObjectStat
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.datasets.corpus_files import CorpusFilesDataset, object_path
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import Change, ReferenceConflict, ReferenceInvalid, RowState
from lemely.runtime.config import DatabaseSettings

import_all_models()

SHA = "ab" + "0" * 62
OTHER_SHA = "cd" + "1" * 62
PAPER = {
    "board": "caie",
    "subjectCode": "0625",
    "sessionMonth": "may_june",
    "sessionYear": 2023,
    "paperNumber": 1,
    "paperVariant": 1,
}


class FakeCorpusStore:
    """Only what a dataset may call: ``stat``. Any other call fails the test."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], ObjectStat] = {}
        self.calls: list[tuple[str, str]] = []

    def put(self, sha256: str, size: int) -> None:
        self.objects[("corpus", object_path(sha256))] = ObjectStat(
            generation=1, size=size, crc32c="x"
        )

    def stat(self, path: str, *, area: CorpusArea = "uploads") -> ObjectStat | None:
        self.calls.append((area, path))
        return self.objects.get((area, path))

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a dataset must not call CorpusStore.{name}")


def _server_reachable(url: str) -> bool:
    try:
        probe = create_engine(make_url(url).set(database="postgres"))
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        return False
    return True


@pytest.fixture(scope="module")
def engine() -> Iterator[sa.Engine]:
    base_url = DatabaseSettings().url
    if not _server_reachable(base_url):
        pytest.skip("local Postgres not reachable")
    admin = create_engine(make_url(base_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    dbname = f"lemely_refcf_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    eng = create_engine(make_url(base_url).set(database=dbname), pool_size=4)
    Base.metadata.create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def store() -> FakeCorpusStore:
    fake = FakeCorpusStore()
    fake.put(SHA, 100)
    fake.put(OTHER_SHA, 200)
    return fake


@pytest.fixture
def ds(store: FakeCorpusStore) -> CorpusFilesDataset:
    return CorpusFilesDataset(store=lambda: store)


@pytest.fixture
def sm(engine: sa.Engine) -> sessionmaker[Session]:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "TRUNCATE subjects, papers, corpus_files, corpus_uploads, reference_changesets, "
                "users CASCADE"
            )
        )
        conn.execute(
            sa.text("INSERT INTO subjects (code, name, board) VALUES ('0625', 'Physics', 'caie')")
        )
        conn.execute(
            sa.text(
                "INSERT INTO papers (board, subject_code, session_month, session_year, "
                "paper_number, paper_variant) VALUES ('caie', '0625', 'may_june', 2023, 1, 1)"
            )
        )
        for sha, size in ((SHA, 100), (OTHER_SHA, 200)):
            _upload(conn, sha, size=size)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _upload(
    conn: sa.Connection | Session,
    sha: str,
    *,
    size: int = 100,
    content_type: str = "application/pdf",
    pages: int | None = 3,
    status: str = "verified",
) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO corpus_uploads (sha256, bytes, filename, content_type, object_path, "
            "status, facts, expires_at) VALUES (:s, :b, 'x.pdf', :c, :p, :st, "
            "CAST(:f AS jsonb), now() + interval '1 day')"
        ),
        {
            "s": sha,
            "b": size,
            "c": content_type,
            "p": f"uploads/{uuid.uuid4()}",
            "st": status,
            "f": '{"pages": %s}' % ("null" if pages is None else pages),
        },
    )


def _changeset(session: Session) -> str:
    return str(
        session.execute(
            sa.text(
                "INSERT INTO reference_changesets "
                "(kind, datasets, summary, reason, request_id, request_sha256) "
                "VALUES ('publish', ARRAY['corpus_files'], '{}'::jsonb, 'test', "
                "gen_random_uuid(), repeat('a', 64)) RETURNING id"
            )
        ).scalar_one()
    )


def row(sha: str = SHA, **over: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "sha256": sha,
        "kind": "question_paper",
        "paper": dict(PAPER),
        "sourceUrl": "https://www.cambridgeinternational.org/qp.pdf",
        "filename": "0625_s23_qp_11.pdf",
        "contentType": "application/pdf",
        "bytes": 100 if sha == SHA else 200,
        "pages": 3,
    }
    value.update(over)
    return value


def _upsert(ds: CorpusFilesDataset, value: dict[str, Any]) -> Change:
    return Change(dataset="corpus_files", key=ds.key(value), op="upsert", payload=value)


def _delete(ds: CorpusFilesDataset, value: dict[str, Any]) -> Change:
    return Change(dataset="corpus_files", key=ds.key(value), op="delete", payload=None)


def _state(session: Session, ds: CorpusFilesDataset, value: dict[str, Any]) -> RowState | None:
    key = ds.key(value)
    return ds.state(session, [key], lock=False).get(key_id(key))


def _errors(session: Session, ds: CorpusFilesDataset, changes: list[Change]) -> list[str | None]:
    return [i.field for i in ds.validate(session, changes) if i.level == "error"]


def _insert_live(session: Session, sha: str = SHA, **over: Any) -> None:
    values = {
        "s": sha,
        "k": "question_paper",
        "f": "0625_s23_qp_11.pdf",
        "c": "application/pdf",
        "b": 100 if sha == SHA else 200,
        "p": 3,
        "o": "pipeline",
    }
    values.update(over)
    session.execute(
        sa.text(
            "INSERT INTO corpus_files (sha256, kind, filename, content_type, bytes, pages, origin) "
            "VALUES (:s, :k, :f, :c, :b, :p, :o)"
        ),
        values,
    )


def test_registry_has_corpus_files() -> None:
    assert isinstance(REGISTRY["corpus_files"], CorpusFilesDataset)


def test_object_path_is_content_addressed() -> None:
    assert object_path(SHA) == f"sha256/ab/{SHA}"


@pytest.mark.parametrize("op", ["add", "change", "delete"])
def test_apply_then_restore_returns_the_exact_state(
    sm: sessionmaker[Session], ds: CorpusFilesDataset, store: FakeCorpusStore, op: str
) -> None:
    if op != "add":
        with sm.begin() as s:
            _insert_live(s)
    with sm() as s:
        before = _state(s, ds, row())
    change = (
        _delete(ds, row())
        if op == "delete"
        else _upsert(ds, row(kind="mark_scheme" if op == "change" else "question_paper"))
    )
    with sm.begin() as s:
        assert _errors(s, ds, [change]) == []
        cs = _changeset(s)
        ds.state(s, [change.key], lock=True)
        done = ds.apply(s, [change], owner=cs)
    assert done[0].before == before
    with sm() as s:
        live = _state(s, ds, row())
    assert done[0].after == live
    if op == "delete":
        assert live is None
    else:
        assert live is not None
        assert live.owner == cs
        assert live.row == change.payload
    with sm.begin() as s:
        ds.restore(s, done)
    with sm() as s:
        assert _state(s, ds, row()) == before
    # Only stat: a delete, a rollback or a publish never removes an object.
    assert {area for area, _ in store.calls} <= {"corpus"}
    assert ("corpus", object_path(SHA)) in store.objects


def test_paper_must_exist(sm: sessionmaker[Session], ds: CorpusFilesDataset) -> None:
    with sm() as s:
        assert _errors(s, ds, [_upsert(ds, row(paper={**PAPER, "paperVariant": 2}))]) == ["paper"]
        assert _errors(s, ds, [_upsert(ds, row(paper=None))]) == []


def test_corpus_row_without_verified_upload_is_refused(
    sm: sessionmaker[Session], ds: CorpusFilesDataset, store: FakeCorpusStore
) -> None:
    sha = "ef" + "2" * 62  # row(sha) says 200 bytes
    store.put(sha, 200)
    with sm() as s:
        assert _errors(s, ds, [_upsert(ds, row(sha))]) == ["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=200, status="open")
    with sm() as s:
        assert _errors(s, ds, [_upsert(ds, row(sha))]) == ["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=200, status="rejected")
        _upload(s, sha, size=200, status="expired")
    with sm() as s:
        assert _errors(s, ds, [_upsert(ds, row(sha))]) == ["sha256"]
    with sm.begin() as s:
        _upload(s, sha, size=200)
    with sm() as s:
        assert _errors(s, ds, [_upsert(ds, row(sha))]) == []
        assert _errors(s, ds, [_upsert(ds, row(sha, bytes=201))]) == ["bytes"]
        assert _errors(s, ds, [_upsert(ds, row(sha, contentType="image/png"))]) == ["contentType"]
        assert _errors(s, ds, [_upsert(ds, row(sha, pages=4))]) == ["pages"]
        assert _errors(s, ds, [_upsert(ds, row(sha, pages=None))]) == ["pages"]


@pytest.mark.parametrize(
    ("field", "value"),
    [("bytes", 101), ("contentType", "image/png"), ("pages", 4)],
)
def test_corpus_immutable_fields(
    sm: sessionmaker[Session], ds: CorpusFilesDataset, field: str, value: object
) -> None:
    with sm.begin() as s:
        _insert_live(s)
        _upload(s, SHA, size=101, content_type="image/png", pages=4)
    with sm() as s:
        assert _errors(s, ds, [_upsert(ds, row(**{field: value}))]) == [field]


@pytest.mark.parametrize(
    ("field", "value"),
    [("bytes", 101), ("contentType", "image/png"), ("pages", 4)],
)
def test_apply_never_rewrites_content_facts(
    sm: sessionmaker[Session], ds: CorpusFilesDataset, field: str, value: object
) -> None:
    with sm.begin() as s:
        _insert_live(s)
    with sm() as s:
        before = _state(s, ds, row())
    with sm() as s, s.begin(), pytest.raises(ValueError, match="fixed by the bytes"):
        ds.apply(s, [_upsert(ds, row(**{field: value}))], owner=_changeset(s))
    with sm() as s:
        assert _state(s, ds, row()) == before


def test_corpus_editable_fields(sm: sessionmaker[Session], ds: CorpusFilesDataset) -> None:
    with sm.begin() as s:
        _insert_live(s)
    edited = row(kind="insert", paper=None, sourceUrl=None, filename="renamed.pdf")
    with sm() as s:
        assert _errors(s, ds, [_upsert(ds, edited)]) == []


def test_missing_object_blocks_publish(
    sm: sessionmaker[Session], ds: CorpusFilesDataset, store: FakeCorpusStore
) -> None:
    del store.objects[("corpus", object_path(SHA))]
    with sm() as s:
        assert _errors(s, ds, [_upsert(ds, row())]) == ["sha256"]
    store.put(SHA, 99)
    with sm() as s:
        assert _errors(s, ds, [_upsert(ds, row())]) == ["sha256"]
    store.put(SHA, 100)
    with sm() as s:
        assert _errors(s, ds, [_upsert(ds, row())]) == []


def test_delete_needs_no_object(
    sm: sessionmaker[Session], ds: CorpusFilesDataset, store: FakeCorpusStore
) -> None:
    with sm.begin() as s:
        _insert_live(s)
    del store.objects[("corpus", object_path(SHA))]
    with sm() as s:
        assert _errors(s, ds, [_delete(ds, row())]) == []


def test_insert_over_a_row_that_appeared_is_refused(
    sm: sessionmaker[Session], ds: CorpusFilesDataset
) -> None:
    with sm.begin() as s:
        ds.state(s, [ds.key(row())], lock=True)
        with sm.begin() as other:
            _insert_live(other)
        with pytest.raises(ReferenceConflict) as exc:
            ds.apply(s, [_upsert(ds, row())], owner=_changeset(s))
    assert exc.value.code == "rows_changed"


def test_export_has_no_owner_or_provenance(
    sm: sessionmaker[Session], ds: CorpusFilesDataset
) -> None:
    with sm.begin() as s:
        cs = _changeset(s)
        ds.apply(s, [_upsert(ds, row())], owner=cs)
    with sm() as s:
        exported = list(ds.export(s))
    assert exported == [row()]


# ---------------------------------------------------------------------------
# Review fixes.
# ---------------------------------------------------------------------------


def test_paper_without_a_year_is_refused(sm: sessionmaker[Session], ds: CorpusFilesDataset) -> None:
    """Two papers that differ only in a NULL year must not crash the lookup."""
    with sm.begin() as s:
        for _ in range(2):
            s.execute(
                sa.text(
                    "INSERT INTO papers (board, subject_code, session_month, session_year, "
                    "paper_number, paper_variant) VALUES ('caie', '0625', 'specimen', NULL, 1, 1)"
                )
            )
    value = row(paper=PAPER | {"sessionMonth": "specimen", "sessionYear": None})
    with sm() as s:
        assert "paper" in _errors(s, ds, [_upsert(ds, value)])
    with sm() as s, s.begin(), pytest.raises(ReferenceInvalid) as raised:
        cs = _changeset(s)
        ds.apply(s, [_upsert(ds, value)], owner=cs)
    assert raised.value.field == "paper"


def test_default_store_comes_from_the_storage_layer() -> None:
    import inspect

    from lemely.io import storage
    from lemely.reference_admin.datasets import corpus_files

    assert callable(storage.build_corpus_store)
    assert callable(storage.default_corpus_store)
    assert "lemely.web" not in inspect.getsource(corpus_files)


def test_publish_checks_objects_before_it_takes_the_exclusive_lock(
    sm: sessionmaker[Session],
    engine: sa.Engine,
    store: FakeCorpusStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow bucket never holds every other writer: no storage call under the publish lock."""
    from lemely.reference_admin.changesets import DraftRef, publish
    from lemely.reference_admin.drafts import save_draft
    from tests.reference_admin_db import make_admin

    held: list[bool] = []
    real_stat = store.stat

    def stat(path: str, *, area: CorpusArea = "uploads") -> ObjectStat | None:
        with engine.connect() as probe:
            held.append(
                probe.execute(
                    sa.text(
                        "SELECT count(*) > 0 FROM pg_locks WHERE locktype = 'advisory' "
                        "AND mode = 'ExclusiveLock' AND granted "
                        # Only this test's database: other test databases share the server.
                        "AND database = (SELECT oid FROM pg_database "
                        "WHERE datname = current_database())"
                    )
                ).scalar_one()
            )
        return real_stat(path, area=area)

    monkeypatch.setattr(store, "stat", stat, raising=False)
    [kind] = REGISTRY["corpus_files"].kinds  # type: ignore[attr-defined]
    monkeypatch.setattr(kind, "_store", lambda: store)
    admin_id = make_admin(sm, "admin@example.com")
    drafts = []
    for value in (row(), row(OTHER_SHA, filename="0625_s23_qp_12.pdf")):
        with sm.begin() as s:
            drafts.append(
                save_draft(
                    s,
                    dataset="corpus_files",
                    op="upsert",
                    key=REGISTRY["corpus_files"].key(value),
                    payload=value,
                    base_sha256=None,
                    draft_revision=None,
                    origin="admin",
                    admin_id=admin_id,
                )
            )
    held.clear()  # saving a draft may check the object; it holds no exclusive lock
    request_id = uuid.uuid4()
    for _ in range(2):
        publish(
            sm,
            request_id=request_id,
            drafts=[DraftRef(id=d.id, revision=d.revision) for d in drafts],
            reason="test",
            admin_id=admin_id,
        )
        assert held == [False, False]  # a replay answers before it checks objects again
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM corpus_files")).scalar_one() == 2


def test_object_gone_between_check_and_publish_is_refused(
    sm: sessionmaker[Session], store: FakeCorpusStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pre-lock check is the one the publish uses: a missing object still blocks it."""
    from lemely.reference_admin.changesets import DraftRef, publish
    from lemely.reference_admin.drafts import save_draft
    from lemely.reference_admin.errors import AdminError
    from tests.reference_admin_db import make_admin

    [kind] = REGISTRY["corpus_files"].kinds  # type: ignore[attr-defined]
    monkeypatch.setattr(kind, "_store", lambda: store)
    admin_id = make_admin(sm, "admin@example.com")
    with sm.begin() as s:
        draft = save_draft(
            s,
            dataset="corpus_files",
            op="upsert",
            key=REGISTRY["corpus_files"].key(row()),
            payload=row(),
            base_sha256=None,
            draft_revision=None,
            origin="admin",
            admin_id=admin_id,
        )
    del store.objects[("corpus", object_path(SHA))]
    with pytest.raises(AdminError) as caught:
        publish(
            sm,
            request_id=uuid.uuid4(),
            drafts=[DraftRef(id=draft.id, revision=draft.revision)],
            reason="test",
            admin_id=admin_id,
        )
    assert caught.value.code == "invalid"
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM corpus_files")).scalar_one() == 0
