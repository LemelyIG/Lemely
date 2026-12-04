"""Releases, Task 2: the bundle staging freezes for production (plan R2, R8, "Shared contracts").

Every test runs against a throwaway Postgres database (``tests.reference_admin_db``).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import uuid
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from lemely.reference_admin import limits, release_bundle
from lemely.reference_admin.canonical import (
    canonical_json,
    content_sha256,
    key_id,
    state_sha256,
)
from lemely.reference_admin.drafts import save_draft
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.gate import PRODUCTION_SERVICE, STAGING_SERVICE
from lemely.reference_admin.release_bundle import (
    Bundle,
    create_bundle,
    manifest_sha256,
    read_chunk,
)
from lemely.reference_admin.types import Change
from lemely.runtime.config import Settings
from tests.reference_admin_db import admin, ds, engine, make_admin, sm  # fixtures
from tests.test_reference_datasets import component, exam_date, option, paper, subject, topic
from tests.test_reference_mark_schemes import row as scheme_row

__all__ = ["admin", "engine", "sm"]  # fixtures used by name

STAGING = Settings.model_validate({"environment": "staging", "supabase": {"jwt_secret": "a" * 48}})
SHA = "c" * 64
CORPUS_ROW: dict[str, Any] = {
    "sha256": SHA,
    "kind": "question_paper",
    "paper": {
        "board": "caie",
        "subjectCode": "0625",
        "sessionMonth": "may_june",
        "sessionYear": 2023,
        "paperNumber": 1,
        "paperVariant": 1,
    },
    "sourceUrl": "https://www.cambridgeinternational.org/qp.pdf",
    "filename": "0625_s23_qp_11.pdf",
    "contentType": "application/pdf",
    "bytes": 100,
    "pages": 3,
}
#: Fields that differ between environments and must never travel (R8, D17).
ENVIRONMENT_FIELDS = {
    "id",
    "createdAt",
    "created_at",
    "updatedAt",
    "updated_at",
    "uploadedBy",
    "uploaded_by",
    "origin",
    "owner",
    "provenance",
    "adminChangesetId",
    "admin_changeset_id",
}


@pytest.fixture(autouse=True)
def _staging_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("K_SERVICE", raising=False)


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------


def _changeset(session: Session) -> str:
    return str(
        session.execute(
            sa.text(
                "INSERT INTO reference_changesets "
                "(kind, datasets, summary, reason, request_id, request_sha256) "
                "VALUES ('publish', ARRAY['x'], '{}'::jsonb, 'test', gen_random_uuid(), "
                "repeat('a', 64)) RETURNING id"
            )
        ).scalar_one()
    )


def _apply(sm: sessionmaker[Session], dataset: str, *rows: dict[str, Any]) -> None:
    d = ds(dataset)
    with sm.begin() as s:
        changes = [Change(dataset=d.id, key=d.key(r), op="upsert", payload=r) for r in rows]
        d.apply(s, changes, owner=_changeset(s))


def _physics(sm: sessionmaker[Session]) -> None:
    """Subject 0625 and its May/June 2023 paper 1 variant 1 (mark schemes and corpus rows)."""
    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
        s.execute(
            sa.text(
                "INSERT INTO papers (board, subject_code, session_month, session_year, "
                "paper_number, paper_variant) VALUES ('caie', '0625', 'may_june', 2023, 1, 1)"
            )
        )


def _insert_scheme(
    s: Session, *, provenance: str | None, paper: int = 1, year: int | None = 2023
) -> None:
    value = scheme_row(paper=paper, year=year)
    paper_id = s.execute(
        sa.text(
            "SELECT id FROM papers WHERE subject_code = '0625' AND paper_number = :p "
            "AND session_year IS NOT DISTINCT FROM :y"
        ),
        {"y": year, "p": paper},
    ).scalar_one_or_none()
    if paper_id is None:
        paper_id = s.execute(
            sa.text(
                "INSERT INTO papers (board, subject_code, session_month, session_year, "
                "paper_number, paper_variant) VALUES ('caie', '0625', 'may_june', :y, :p, 1) "
                "RETURNING id"
            ),
            {"y": year, "p": paper},
        ).scalar_one()
    s.execute(
        sa.text(
            "INSERT INTO mark_schemes (paper_id, maximum_mark, parsed_payload, provenance) "
            "VALUES (:p, :m, CAST(:j AS jsonb), :v)"
        ),
        {
            "p": paper_id,
            "m": value["maximumMark"],
            "j": json.dumps(value["scheme"]),
            "v": provenance,
        },
    )


def _insert_corpus(s: Session, *, origin: str, uploaded_by: uuid.UUID | None) -> None:
    paper_id = s.execute(
        sa.text(
            "SELECT id FROM papers WHERE subject_code = '0625' AND session_year = 2023 "
            "AND paper_number = 1"
        )
    ).scalar_one()
    s.execute(
        sa.text(
            "INSERT INTO corpus_files (sha256, kind, paper_id, source_url, filename, "
            "content_type, bytes, pages, origin, uploaded_by) VALUES (:s, 'question_paper', :p, "
            ":u, :f, 'application/pdf', 100, 3, :o, :b)"
        ),
        {
            "s": SHA,
            "p": paper_id,
            "u": CORPUS_ROW["sourceUrl"],
            "f": CORPUS_ROW["filename"],
            "o": origin,
            "b": uploaded_by,
        },
    )


def _m(bundle: Bundle) -> Any:  # tests index the manifest freely
    return bundle.manifest


def _bundle(sm: sessionmaker[Session], admin_id: uuid.UUID, *datasets: str) -> Bundle:
    return create_bundle(sm, datasets=list(datasets), admin_id=admin_id, settings=STAGING)


def _read(
    sm: sessionmaker[Session], bundle: Bundle, dataset: str, seq: int, admin_id: uuid.UUID
) -> bytes:
    with sm() as s:
        return read_chunk(
            s,
            bundle_id=bundle.id,
            dataset=dataset,  # type: ignore[arg-type]
            seq=seq,
            admin_id=admin_id,
            settings=STAGING,
        )


def _chunks(
    sm: sessionmaker[Session], bundle: Bundle, admin_id: uuid.UUID
) -> dict[str, list[bytes]]:
    return {
        dataset: [_read(sm, bundle, dataset, c["seq"], admin_id) for c in entry["chunks"]]
        for dataset, entry in _m(bundle)["datasets"].items()
    }


def _rows(chunks: list[bytes]) -> list[dict[str, Any]]:
    return [row for body in chunks for row in json.loads(body)["rows"]]


def _refused(code: str, status: int, call: Any) -> AdminError:
    with pytest.raises(AdminError) as caught:
        call()
    assert (caught.value.code, caught.value.status) == (code, status)
    return caught.value


def _transfers(sm: sessionmaker[Session]) -> int:
    with sm() as s:
        return int(s.execute(sa.text("SELECT count(*) FROM release_transfers")).scalar_one())


# ---------------------------------------------------------------------------
# content_sha256 (R8).
# ---------------------------------------------------------------------------


def test_content_sha256_hashes_the_row_alone() -> None:
    row = {"b": 1, "a": [2.0, "x"]}
    assert content_sha256(row) == hashlib.sha256(canonical_json(row)).hexdigest()
    assert content_sha256({"a": [2, "x"], "b": 1}) == content_sha256(row)
    assert content_sha256(row) != content_sha256({**row, "b": 2})


# ---------------------------------------------------------------------------
# The manifest and its chunks.
# ---------------------------------------------------------------------------


def test_manifest_describes_every_chunk(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _apply(sm, "grade_boundaries", component(), component(paperNumber=2), option())
    _apply(sm, "exam_dates", exam_date())
    bundle = _bundle(sm, admin, "grade_boundaries", "exam_dates")
    manifest = _m(bundle)
    assert manifest_sha256(manifest) == bundle.manifest_sha256
    assert bundle.manifest_sha256 == hashlib.sha256(canonical_json(manifest)).hexdigest()
    assert manifest["format"] == 1
    assert manifest["environment"] == "staging"
    assert manifest["bundleId"] == str(bundle.id)
    assert isinstance(manifest["schemaRevision"], str)
    with sm() as s:
        version = s.execute(sa.text("SELECT version FROM reference_version")).scalar_one()
    assert manifest["referenceVersion"] == version
    assert set(manifest["datasets"]) == {"grade_boundaries", "exam_dates"}
    chunks = _chunks(sm, bundle, admin)
    for dataset, entry in manifest["datasets"].items():
        bodies = chunks[dataset]
        assert entry["schemaVersion"] == ds(dataset).schema_version
        assert [c["seq"] for c in entry["chunks"]] == list(range(len(bodies)))
        for c, body in zip(entry["chunks"], bodies, strict=True):
            assert c["bytes"] == len(body)
            assert c["sha256"] == hashlib.sha256(body).hexdigest()
            parsed = json.loads(body)
            assert canonical_json(parsed) == body
            assert (parsed["dataset"], parsed["seq"]) == (dataset, c["seq"])
        rows = _rows(bodies)
        ids = [key_id(ds(dataset).key(r)) for r in rows]
        assert ids == sorted(ids)
        assert entry["count"] == len(rows) == {"grade_boundaries": 3, "exam_dates": 1}[dataset]
        digest = hashlib.sha256("".join(content_sha256(r) for r in rows).encode()).hexdigest()
        assert entry["rowsSha256"] == digest
        assert entry["excluded"] == {"locked": 0, "protected": 0, "pendingDrafts": 0}
    with sm() as s:
        stored = s.execute(
            sa.text(
                "SELECT direction, status, created_by, manifest_sha256, "
                "expires_at - created_at AS life FROM release_transfers"
            )
        ).one()
    assert stored.direction == "outgoing"
    assert stored.status == "open"
    assert stored.created_by == admin
    assert stored.manifest_sha256 == bundle.manifest_sha256
    assert stored.life.total_seconds() == limits.TRANSFER_SECONDS


def test_bundle_is_one_snapshot(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write committed during the export, or between two chunk reads, changes nothing."""
    _apply(sm, "grade_boundaries", component())
    _apply(sm, "exam_dates", exam_date())
    export = release_bundle.export_dataset
    calls: list[str] = []

    def write_between(session: Session, dataset: Any, **kwargs: Any) -> Any:
        calls.append(dataset.id)
        if len(calls) == 2:  # the first dataset is read; another writer commits now
            _apply(sm, "exam_dates", exam_date(examDate="2025-05-09"))
            _apply(sm, "grade_boundaries", component(maxMark=99))
        return export(session, dataset, **kwargs)

    monkeypatch.setattr(release_bundle, "export_dataset", write_between)
    bundle = _bundle(sm, admin, "exam_dates", "grade_boundaries")
    assert len(calls) == 2
    first = _read(sm, bundle, "exam_dates", 0, admin)
    _apply(sm, "exam_dates", exam_date(examDate="2025-05-10"))  # a publish between two reads
    second = _read(sm, bundle, "grade_boundaries", 0, admin)
    assert _rows([first]) == [exam_date()]
    assert _rows([second]) == [component()]
    for dataset, body in (("exam_dates", first), ("grade_boundaries", second)):
        expected = _m(bundle)["datasets"][dataset]["chunks"][0]["sha256"]
        assert hashlib.sha256(body).hexdigest() == expected
    assert _read(sm, bundle, "exam_dates", 0, admin) == first


def test_chunks_never_exceed_the_limit(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    """Forty mark schemes near 131 KB: chunks are full, in order, and never past 4 MiB."""
    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
        point = "p" * 131_000
        for number in range(40):
            paper, year = 1 + number % 8, 2019 + number // 8
            value = scheme_row(paper=paper, year=year, point=point)
            paper_id = s.execute(
                sa.text(
                    "INSERT INTO papers (board, subject_code, session_month, session_year, "
                    "paper_number, paper_variant) VALUES ('caie', '0625', 'may_june', :y, :p, "
                    "1) RETURNING id"
                ),
                {"p": paper, "y": year},
            ).scalar_one()
            s.execute(
                sa.text(
                    "INSERT INTO mark_schemes (paper_id, maximum_mark, parsed_payload, provenance)"
                    " VALUES (:p, :m, CAST(:j AS jsonb), 'corpus:x')"
                ),
                {"p": paper_id, "m": value["maximumMark"], "j": json.dumps(value["scheme"])},
            )
    bundle = _bundle(sm, admin, "mark_schemes")
    bodies = _chunks(sm, bundle, admin)["mark_schemes"]
    assert len(bodies) >= 2
    assert all(len(body) <= limits.CHUNK_MAX_BYTES for body in bodies)
    for body, following in itertools.pairwise(bodies):
        nxt = canonical_json(json.loads(following)["rows"][0])
        assert len(body) + 1 + len(nxt) > limits.CHUNK_MAX_BYTES  # the chunk was full
    assert len(_rows(bodies)) == _m(bundle)["datasets"]["mark_schemes"]["count"] == 40


def test_a_chunk_closes_before_it_would_pass_the_limit(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [component(paperNumber=n) for n in range(1, 8)]
    _apply(sm, "grade_boundaries", *rows)
    sizes = [len(canonical_json(r)) for r in rows]
    overhead = len(b'{"dataset":"grade_boundaries","rows":[],"seq":0}')
    assert len(set(sizes)) == 1
    exact = overhead + sizes[0] + 1 + sizes[1]  # two rows fill a chunk to the byte
    monkeypatch.setattr(limits, "CHUNK_MAX_BYTES", exact)
    bundle = _bundle(sm, admin, "grade_boundaries")
    bodies = _chunks(sm, bundle, admin)["grade_boundaries"]
    assert all(len(b) <= exact for b in bodies)
    assert len(bodies[0]) == exact
    assert [len(json.loads(b)["rows"]) for b in bodies] == [2, 2, 2, 1]
    # One byte short of three rows still closes at two.
    monkeypatch.setattr(limits, "CHUNK_MAX_BYTES", exact + 1 + sizes[2] - 1)
    bundle = _bundle(sm, admin, "grade_boundaries")
    bodies = _chunks(sm, bundle, admin)["grade_boundaries"]
    assert [len(json.loads(b)["rows"]) for b in bodies] == [2, 2, 2, 1]


@pytest.mark.parametrize(
    "dataset", ["grade_boundaries", "exam_dates", "catalogue", "mark_schemes", "corpus_files"]
)
def test_rows_carry_nothing_environment_specific(
    sm: sessionmaker[Session], admin: uuid.UUID, dataset: str
) -> None:
    """Export in A, apply in B, export in B: byte-identical chunks."""
    _physics(sm)
    if dataset == "grade_boundaries":
        _apply(sm, dataset, component(), option())
    elif dataset == "exam_dates":
        _apply(sm, dataset, exam_date(), exam_date(paperVariant="12"))
    elif dataset == "catalogue":
        _apply(sm, dataset, subject(), paper(), topic(), topic(code="1.1", parentCode="1"))
    elif dataset == "mark_schemes":
        with sm.begin() as s:
            _insert_scheme(s, provenance="corpus:2023")
    else:
        with sm.begin() as s:
            _insert_corpus(s, origin="pipeline", uploaded_by=admin)
    a = _bundle(sm, admin, dataset)
    in_a = _chunks(sm, a, admin)[dataset]
    rows = _rows(in_a)
    assert rows
    for row in rows:
        assert not ENVIRONMENT_FIELDS & set(row), row

    # Environment B: the same reference rows, written by a release, with new ids and owners.
    with sm.begin() as s:
        s.execute(
            sa.text(
                "TRUNCATE subjects, papers, mark_schemes, syllabus_papers, component_thresholds, "
                "option_thresholds, exam_dates, corpus_files CASCADE"
            )
        )
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0606', 'Add Maths')"))
    _physics(sm)
    if dataset == "catalogue":
        seeded = ("0606", "0625")
        _apply(
            sm,
            dataset,
            *[r for r in rows if not (r["kind"] == "subject" and r["code"] in seeded)],
        )
    elif dataset == "corpus_files":
        with sm.begin() as s:
            _insert_corpus(s, origin="admin", uploaded_by=None)
    else:
        _apply(sm, dataset, *rows)
    b = _bundle(sm, admin, dataset)
    assert _chunks(sm, b, admin)[dataset] == in_a
    assert _m(a)["datasets"][dataset] == _m(b)["datasets"][dataset]


def test_teacher_schemes_and_null_zone_dates_are_excluded_and_counted(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _physics(sm)
    with sm.begin() as s:
        _insert_scheme(s, provenance="corpus:2023")
        _insert_scheme(s, provenance=None, paper=2)  # a teacher's (D6)
        _insert_scheme(s, provenance="teacher:x", paper=3)  # a teacher's (D6)
        _insert_scheme(s, provenance="corpus:2023", paper=4, year=None)  # no unique key (D8)
        s.execute(
            sa.text(
                "INSERT INTO exam_dates (subject_code, session_month, session_year, paper_number, "
                "paper_variant, zone, exam_date, source) VALUES ('0606', 'may_june', 2025, 2, "
                "'21', NULL, '2025-05-05', :u)"
            ),
            {"u": exam_date()["source"]},
        )
    _apply(sm, "exam_dates", exam_date())
    pending = exam_date(paperVariant="13")  # its only state is a pending draft
    for row in (pending, exam_date(examDate="2025-05-04")):  # the second drafts a live row
        with sm.begin() as s:
            d = ds("exam_dates")
            live = d.state(s, [d.key(row)], lock=False).get(key_id(d.key(row)))
            save_draft(
                s,
                dataset="exam_dates",
                op="upsert",
                key=d.key(row),
                payload=row,
                base_sha256=None if live is None else state_sha256(live),
                draft_revision=None,
                origin="admin",
                admin_id=admin,
            )
    bundle = _bundle(sm, admin, "mark_schemes", "exam_dates")
    datasets = _m(bundle)["datasets"]
    assert datasets["mark_schemes"]["excluded"] == {"locked": 1, "protected": 2, "pendingDrafts": 0}
    assert datasets["exam_dates"]["excluded"] == {"locked": 1, "protected": 0, "pendingDrafts": 1}
    chunks = _chunks(sm, bundle, admin)
    assert [r["paperNumber"] for r in _rows(chunks["mark_schemes"])] == [1]
    assert _rows(chunks["exam_dates"]) == [exam_date()]
    assert datasets["mark_schemes"]["count"] == datasets["exam_dates"]["count"] == 1


# ---------------------------------------------------------------------------
# Limits.
# ---------------------------------------------------------------------------


def test_49_mib_is_413(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the bundle size (bytes or rows) or with a row no chunk holds: 413, nothing stored."""
    rows = [component(paperNumber=n) for n in range(1, 6)]
    _apply(sm, "grade_boundaries", *rows)
    one_chunk = len(b'{"dataset":"grade_boundaries","rows":[],"seq":0}') + len(
        canonical_json(rows[0])
    )
    monkeypatch.setattr(limits, "CHUNK_MAX_BYTES", one_chunk + 4)  # one row per chunk
    total = sum(
        len(b'{"dataset":"grade_boundaries","rows":[],"seq":0}') + len(canonical_json(r))
        for r in rows
    )
    monkeypatch.setattr(limits, "BUNDLE_MAX_BYTES", total - 1)
    _refused("too_large", 413, lambda: _bundle(sm, admin, "grade_boundaries"))
    monkeypatch.setattr(limits, "BUNDLE_MAX_BYTES", total)
    assert _m(_bundle(sm, admin, "grade_boundaries"))["datasets"]["grade_boundaries"]["count"] == 5

    monkeypatch.setattr(limits, "BUNDLE_MAX_BYTES", 48 * limits.MIB)
    monkeypatch.setattr(limits, "BUNDLE_MAX_ROWS", 4)
    _refused("too_large", 413, lambda: _bundle(sm, admin, "grade_boundaries"))
    monkeypatch.setattr(limits, "BUNDLE_MAX_ROWS", 5)
    _bundle(sm, admin, "grade_boundaries")

    monkeypatch.setattr(limits, "CHUNK_MAX_BYTES", one_chunk - 1)  # no chunk holds one row
    before = _transfers(sm)
    _refused("too_large", 413, lambda: _bundle(sm, admin, "grade_boundaries"))
    assert _transfers(sm) == before


def test_the_limits_stop_the_read_before_more_rows_are_kept(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows are checked against the bundle limits as they are read, not once all are kept."""
    _apply(sm, "grade_boundaries", *(component(paperNumber=n) for n in range(1, 6)))
    read: list[object] = []
    real = release_bundle.key_id

    def counted(key: Any) -> str:
        read.append(key)
        return real(key)

    monkeypatch.setattr(release_bundle, "key_id", counted)
    for limit, value, rows_read in (
        ("BUNDLE_MAX_ROWS", 1, 2),
        ("BUNDLE_MAX_BYTES", 1, 1),
        ("CHUNK_MAX_BYTES", 60, 1),  # no chunk holds one row
    ):
        with monkeypatch.context() as m:
            m.setattr(limits, limit, value)
            read.clear()
            _refused("too_large", 413, lambda: _bundle(sm, admin, "grade_boundaries"))
            assert len(read) == rows_read, limit
    assert _transfers(sm) == 0


def test_rows_are_counted_across_datasets(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    _apply(sm, "grade_boundaries", component(), component(paperNumber=2))
    _apply(sm, "exam_dates", exam_date())
    monkeypatch.setattr(limits, "BUNDLE_MAX_ROWS", 2)
    _refused("too_large", 413, lambda: _bundle(sm, admin, "grade_boundaries", "exam_dates"))
    assert _transfers(sm) == 0


def test_an_empty_dataset_is_refused(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    """Production refuses a dataset with no rows (R4); staging says so before the transfer."""
    _apply(sm, "exam_dates", exam_date())
    error = _refused(
        "empty_dataset", 422, lambda: _bundle(sm, admin, "exam_dates", "grade_boundaries")
    )
    assert error.detail["dataset"] == "grade_boundaries"
    assert _transfers(sm) == 0


@pytest.mark.parametrize("names", [["question_papers"], ["nope"], ["exam_dates", "users"]])
def test_unknown_datasets_are_404(
    sm: sessionmaker[Session], admin: uuid.UUID, names: list[str]
) -> None:
    _apply(sm, "exam_dates", exam_date())
    _refused("dataset_unavailable", 404, lambda: _bundle(sm, admin, *names))
    assert _transfers(sm) == 0


def test_no_dataset_is_invalid(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _refused("invalid", 422, lambda: _bundle(sm, admin))


def test_a_dataset_named_twice_is_bundled_once(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _apply(sm, "exam_dates", exam_date())
    bundle = _bundle(sm, admin, "exam_dates", "exam_dates")
    assert list(_m(bundle)["datasets"]) == ["exam_dates"]


# ---------------------------------------------------------------------------
# Who reads a bundle, and for how long.
# ---------------------------------------------------------------------------


def test_other_admins_bundle_is_404(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _apply(sm, "exam_dates", exam_date())
    bundle = _bundle(sm, admin, "exam_dates")
    other = make_admin(sm, "other@example.com")
    _refused("not_found", 404, lambda: _read(sm, bundle, "exam_dates", 0, other))
    assert _read(sm, bundle, "exam_dates", 0, admin)
    for dataset, seq in (("exam_dates", 1), ("grade_boundaries", 0), ("exam_dates", -1)):
        _refused("not_found", 404, lambda d=dataset, q=seq: _read(sm, bundle, d, q, admin))
    gone = Bundle(
        id=uuid.uuid4(),
        manifest=_m(bundle),
        manifest_sha256=bundle.manifest_sha256,
        expires_at=bundle.expires_at,
    )
    _refused("not_found", 404, lambda: _read(sm, gone, "exam_dates", 0, admin))


def test_an_incoming_transfer_is_not_a_bundle(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _apply(sm, "exam_dates", exam_date())
    bundle = _bundle(sm, admin, "exam_dates")
    with sm.begin() as s:
        s.execute(sa.text("UPDATE release_transfers SET direction = 'incoming'"))
    _refused("not_found", 404, lambda: _read(sm, bundle, "exam_dates", 0, admin))


def test_expired_bundle_is_409(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _apply(sm, "exam_dates", exam_date())
    bundle = _bundle(sm, admin, "exam_dates")
    with sm.begin() as s:
        s.execute(sa.text("UPDATE release_transfers SET expires_at = now() - interval '1 second'"))
    _refused("bundle_expired", 409, lambda: _read(sm, bundle, "exam_dates", 0, admin))
    # The next bundle deletes expired transfers that never committed, chunks included.
    fresh = _bundle(sm, admin, "exam_dates")
    _refused("not_found", 404, lambda: _read(sm, bundle, "exam_dates", 0, admin))
    with sm() as s:
        left = s.execute(sa.text("SELECT DISTINCT transfer_id FROM release_chunks")).scalars()
        assert list(left) == [fresh.id]


def test_expired_committed_transfers_are_kept(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _apply(sm, "exam_dates", exam_date())
    with sm.begin() as s:
        changeset = _changeset(s)
        s.execute(
            sa.text(
                "INSERT INTO release_transfers (direction, manifest, manifest_sha256, status, "
                "changeset_id, expires_at) VALUES ('incoming', '{}', repeat('b', 64), "
                "'committed', :c, now() - interval '1 day'), ('incoming', '{}', repeat('b', 64), "
                "'abandoned', NULL, now() - interval '1 day')"
            ),
            {"c": changeset},
        )
    _bundle(sm, admin, "exam_dates")
    with sm() as s:
        kept = s.execute(sa.text("SELECT status FROM release_transfers ORDER BY 1")).scalars()
        assert list(kept) == ["committed", "open"]


# ---------------------------------------------------------------------------
# The gate (D1, R1).
# ---------------------------------------------------------------------------


class _NoDatabase:
    """A sessionmaker or session that fails the test on any use."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the database was used: {name}")

    def __call__(self, *args: object, **kwargs: object) -> Any:
        raise AssertionError("the database was used")


@pytest.mark.parametrize(
    ("environment", "k_service"),
    [
        ("production", None),
        ("production", PRODUCTION_SERVICE),
        (None, None),
        ("staging", PRODUCTION_SERVICE),
    ],
)
def test_production_refuses_before_any_query(
    monkeypatch: pytest.MonkeyPatch, environment: str | None, k_service: str | None
) -> None:
    if k_service is None:
        monkeypatch.delenv("K_SERVICE", raising=False)
    else:
        monkeypatch.setenv("K_SERVICE", k_service)
    settings = Settings.model_validate(
        {"environment": environment, "supabase": {"jwt_secret": "a" * 48}}
    )
    no_db: Any = _NoDatabase()
    _refused(
        "edit_in_staging",
        409,
        lambda: create_bundle(
            no_db, datasets=["exam_dates"], admin_id=uuid.uuid4(), settings=settings
        ),
    )
    _refused(
        "edit_in_staging",
        409,
        lambda: read_chunk(
            no_db,
            bundle_id=uuid.uuid4(),
            dataset="exam_dates",
            seq=0,
            admin_id=uuid.uuid4(),
            settings=settings,
        ),
    )


def test_the_staging_service_may_bundle(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("K_SERVICE", STAGING_SERVICE)
    _apply(sm, "exam_dates", exam_date())
    assert _m(_bundle(sm, admin, "exam_dates"))["datasets"]["exam_dates"]["count"] == 1
