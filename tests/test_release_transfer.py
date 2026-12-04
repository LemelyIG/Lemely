"""Receiving a release in production: manifest checks, hash-checked chunks, strict load (Task 3).

A real staging bundle is made in the same throwaway database (as ``outgoing``) and received under
production settings as an ``incoming`` transfer; edge cases rewrite its manifest and re-hash it.
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import uuid
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from lemely.reference_admin import limits
from lemely.reference_admin.canonical import canonical_json, content_sha256
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.gate import PRODUCTION_SERVICE, STAGING_SERVICE
from lemely.reference_admin.release_bundle import Bundle, manifest_sha256
from lemely.reference_admin.release_transfer import (
    TransferView,
    abandon,
    get_transfer,
    load_rows,
    open_transfer,
    store_chunk,
)
from lemely.runtime.config import Settings
from tests.reference_admin_db import admin, engine, make_admin, sm  # fixtures
from tests.test_reference_datasets import component, exam_date, option
from tests.test_release_bundle import _apply, _bundle, _chunks, _m

__all__ = ["admin", "engine", "sm"]  # fixtures used by name

PRODUCTION = Settings.model_validate(
    {"environment": "production", "supabase": {"jwt_secret": "a" * 48}}
)


@pytest.fixture(autouse=True)
def _production_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_SERVICE", PRODUCTION_SERVICE)


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------


def _staged(
    sm: sessionmaker[Session], admin_id: uuid.UUID
) -> tuple[Bundle, dict[str, list[bytes]]]:
    """A staging bundle of two datasets (exam dates and grade boundaries) and its chunk bytes."""
    _apply(sm, "grade_boundaries", component(), component(paperNumber=2), option())
    _apply(sm, "exam_dates", exam_date())
    import os

    service = os.environ.pop("K_SERVICE")
    try:
        bundle = _bundle(sm, admin_id, "grade_boundaries", "exam_dates")
        chunks = _chunks(sm, bundle, admin_id)
    finally:
        os.environ["K_SERVICE"] = service
    return bundle, chunks


def _open(
    sm: sessionmaker[Session],
    admin_id: uuid.UUID,
    manifest: dict[str, Any],
    digest: str | None = None,
) -> TransferView:
    return open_transfer(
        sm,
        manifest=manifest,
        manifest_sha256=manifest_sha256(manifest) if digest is None else digest,
        admin_id=admin_id,
        settings=PRODUCTION,
    )


def _put(
    sm: sessionmaker[Session],
    view: TransferView,
    dataset: str,
    seq: int,
    body: bytes,
    admin_id: uuid.UUID,
    sha256: str | None = None,
) -> None:
    store_chunk(
        sm,
        transfer_id=view.id,
        dataset=dataset,  # type: ignore[arg-type]
        seq=seq,
        sha256=hashlib.sha256(body).hexdigest() if sha256 is None else sha256,
        body=body,
        admin_id=admin_id,
        settings=PRODUCTION,
    )


def _put_all(
    sm: sessionmaker[Session],
    view: TransferView,
    chunks: dict[str, list[bytes]],
    admin_id: uuid.UUID,
) -> None:
    for dataset, bodies in chunks.items():
        for seq, body in enumerate(bodies):
            _put(sm, view, dataset, seq, body, admin_id)


def _view(sm: sessionmaker[Session], view: TransferView, admin_id: uuid.UUID) -> TransferView:
    with sm() as s:
        return get_transfer(s, transfer_id=view.id, admin_id=admin_id, settings=PRODUCTION)


def _load(sm: sessionmaker[Session], view: TransferView) -> dict[str, list[dict[str, Any]]]:
    with sm() as s:
        return {str(k): [dict(r) for r in v] for k, v in load_rows(s, view.id).items()}


def _refused(code: str, status: int, call: Any) -> AdminError:
    with pytest.raises(AdminError) as caught:
        call()
    assert (caught.value.code, caught.value.status) == (code, status)
    return caught.value


def _detail(error: AdminError) -> dict[str, Any]:
    return {k: v for k, v in error.detail.items() if k != "code"}


def _incoming(sm: sessionmaker[Session]) -> int:
    with sm() as s:
        return int(
            s.execute(
                sa.text("SELECT count(*) FROM release_transfers WHERE direction = 'incoming'")
            ).scalar_one()
        )


def _crafted(
    sm: sessionmaker[Session],
    admin_id: uuid.UUID,
    body: bytes,
    *,
    count: int,
    rows_sha256: str,
    dataset: str = "exam_dates",
) -> TransferView:
    """A one-chunk manifest describing ``body`` exactly, opened and with the chunk stored."""
    manifest: dict[str, Any] = {
        "format": 1,
        "environment": "staging",
        "bundleId": str(uuid.uuid4()),
        "createdAt": "2026-12-01T00:00:00+00:00",
        "schemaRevision": "0065_reference_release",
        "referenceVersion": 3,
        "datasets": {
            dataset: {
                "schemaVersion": 1,
                "count": count,
                "rowsSha256": rows_sha256,
                "chunks": [
                    {"seq": 0, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
                ],
                "excluded": {"locked": 0, "protected": 0, "pendingDrafts": 0},
            }
        },
    }
    view = _open(sm, admin_id, manifest)
    _put(sm, view, dataset, 0, body, admin_id)
    return view


def _rows_sha(rows: list[dict[str, Any]]) -> str:
    return hashlib.sha256("".join(content_sha256(r) for r in rows).encode()).hexdigest()


def _body(rows: list[Any], *, dataset: str = "exam_dates", seq: int = 0) -> bytes:
    return canonical_json({"dataset": dataset, "seq": seq, "rows": rows})


def _changed(manifest: dict[str, Any], edit: Any) -> dict[str, Any]:
    changed = copy.deepcopy(manifest)
    edit(changed)
    return changed


# ---------------------------------------------------------------------------
# The whole round trip.
# ---------------------------------------------------------------------------


def test_a_bundle_round_trips(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle), bundle.manifest_sha256)
    assert view.status == "open"
    assert view.changeset_id is None
    assert view.release_no is None
    assert view.files == []
    _put_all(sm, view, chunks, admin)
    assert _view(sm, view, admin).missing_chunks == []
    loaded = _load(sm, view)
    expected = {
        d: [r for b in bodies for r in json.loads(b)["rows"]] for d, bodies in chunks.items()
    }
    assert loaded == expected
    assert len(loaded["grade_boundaries"]) == 3


def test_resume_lists_missing_chunks(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    sha = {d: e["chunks"][0]["sha256"] for d, e in _m(bundle)["datasets"].items()}
    # The hash travels with each missing chunk: a resumed browser has no manifest to check against.
    assert view.missing_chunks == [
        {"dataset": "exam_dates", "seq": 0, "sha256": sha["exam_dates"]},
        {"dataset": "grade_boundaries", "seq": 0, "sha256": sha["grade_boundaries"]},
    ]
    _put(sm, view, "grade_boundaries", 0, chunks["grade_boundaries"][0], admin)
    left = [{"dataset": "exam_dates", "seq": 0, "sha256": sha["exam_dates"]}]
    assert _view(sm, view, admin).missing_chunks == left
    error = _refused("transfer_incomplete", 409, lambda: _load(sm, view))
    assert _detail(error) == {"missing": left}


def test_reopening_the_same_manifest_returns_the_open_transfer(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """``POST /transfers`` whose answer was lost: sending it again finds the same transfer."""
    bundle, chunks = _staged(sm, admin)
    first = _open(sm, admin, _m(bundle))
    _put(sm, first, "exam_dates", 0, chunks["exam_dates"][0], admin)
    again = _open(sm, admin, _m(bundle))
    assert again.id == first.id
    assert [c["dataset"] for c in again.missing_chunks] == ["grade_boundaries"]
    assert _incoming(sm) == 1
    abandon(sm, transfer_id=first.id, admin_id=admin, settings=PRODUCTION)
    assert _open(sm, admin, _m(bundle)).id != first.id  # a closed transfer is not reused


def test_another_admin_opening_the_same_manifest_gets_their_own(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, _ = _staged(sm, admin)
    mine = _open(sm, admin, _m(bundle))
    theirs = _open(sm, make_admin(sm, "other@example.com"), _m(bundle))
    assert theirs.id != mine.id


def test_a_different_manifest_gets_its_own_transfer(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, _ = _staged(sm, admin)
    both = _open(sm, admin, _m(bundle))
    one = {**_m(bundle), "datasets": {"exam_dates": _m(bundle)["datasets"]["exam_dates"]}}
    assert _open(sm, admin, one).id != both.id


def test_same_chunk_twice_is_idempotent(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    body = chunks["exam_dates"][0]
    _put(sm, view, "exam_dates", 0, body, admin)
    _put(sm, view, "exam_dates", 0, body, admin)
    with sm() as s:
        assert (
            s.execute(
                sa.text(
                    "SELECT count(*) FROM release_chunks c JOIN release_transfers t "
                    "ON t.id = c.transfer_id WHERE t.direction = 'incoming'"
                )
            ).scalar_one()
            == 1
        )


def test_other_admin_is_404(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    other = make_admin(sm, "other@example.com")
    body = chunks["exam_dates"][0]
    _refused("not_found", 404, lambda: _put(sm, view, "exam_dates", 0, body, other))
    _refused("not_found", 404, lambda: _view(sm, view, other))
    _refused(
        "not_found",
        404,
        lambda: abandon(sm, transfer_id=view.id, admin_id=other, settings=PRODUCTION),
    )
    assert _view(sm, view, admin).status == "open"


def test_an_outgoing_bundle_is_not_a_transfer(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bundle, chunks = _staged(sm, admin)
    outgoing = TransferView(
        id=bundle.id,
        status="open",
        missing_chunks=[],
        files=[],
        changeset_id=None,
        release_no=None,
        expires_at=bundle.expires_at,
    )
    _refused("not_found", 404, lambda: _view(sm, outgoing, admin))
    body = chunks["exam_dates"][0]
    _refused("not_found", 404, lambda: _put(sm, outgoing, "exam_dates", 0, body, admin))
    _refused("not_found", 404, lambda: _load(sm, outgoing))


# ---------------------------------------------------------------------------
# open_transfer: one test per manifest rule.
# ---------------------------------------------------------------------------


def test_manifest_hash_is_recomputed(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bundle, _ = _staged(sm, admin)
    error = _refused("invalid", 422, lambda: _open(sm, admin, _m(bundle), "0" * 64))
    assert error.detail["issues"][0]["field"] == "manifestSha256"
    tampered = _changed(_m(bundle), lambda m: m.update(referenceVersion=99))
    _refused("invalid", 422, lambda: _open(sm, admin, tampered, bundle.manifest_sha256))
    assert _incoming(sm) == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("format", 2),
        ("format", True),
        ("format", "1"),
        ("environment", "production"),
        ("environment", "dev"),
        ("bundleId", "not-a-uuid"),
        ("referenceVersion", "3"),
        ("schemaRevision", 65),
        ("createdAt", None),
        ("datasets", {}),
        ("datasets", []),
    ],
)
def test_manifest_fields_must_be_exact(
    sm: sessionmaker[Session], admin: uuid.UUID, field: str, value: Any
) -> None:
    bundle, _ = _staged(sm, admin)
    changed = _changed(_m(bundle), lambda m: m.update({field: value}))
    error = _refused("invalid", 422, lambda: _open(sm, admin, changed))
    assert error.detail["issues"][0]["field"] == field
    assert _incoming(sm) == 0


def test_unexpected_or_missing_manifest_fields_are_invalid(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, _ = _staged(sm, admin)
    extra = _changed(_m(bundle), lambda m: m.update(extra=1))
    _refused("invalid", 422, lambda: _open(sm, admin, extra))
    missing = _changed(_m(bundle), lambda m: m.pop("schemaRevision"))
    _refused("invalid", 422, lambda: _open(sm, admin, missing))
    entry = _changed(_m(bundle), lambda m: m["datasets"]["exam_dates"].pop("excluded"))
    _refused("invalid", 422, lambda: _open(sm, admin, entry))
    assert _incoming(sm) == 0


@pytest.mark.parametrize("dataset", ["question_papers", "users", "nope"])
def test_unknown_datasets_are_refused(
    sm: sessionmaker[Session], admin: uuid.UUID, dataset: str
) -> None:
    bundle, _ = _staged(sm, admin)
    changed = _changed(
        _m(bundle), lambda m: m["datasets"].update({dataset: m["datasets"]["exam_dates"]})
    )
    _refused("dataset_unavailable", 404, lambda: _open(sm, admin, changed))
    assert _incoming(sm) == 0


def test_schema_version_must_match_the_registry(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, _ = _staged(sm, admin)
    changed = _changed(_m(bundle), lambda m: m["datasets"]["exam_dates"].update(schemaVersion=2))
    error = _refused("schema_version", 409, lambda: _open(sm, admin, changed))
    assert _detail(error) == {"dataset": "exam_dates", "bundle": 2, "here": 1}
    assert _incoming(sm) == 0


def test_an_empty_dataset_is_refused(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bundle, _ = _staged(sm, admin)
    changed = _changed(_m(bundle), lambda m: m["datasets"]["exam_dates"].update(count=0))
    error = _refused("empty_dataset", 422, lambda: _open(sm, admin, changed))
    assert _detail(error) == {"dataset": "exam_dates"}


@pytest.mark.parametrize(
    "seqs",
    [[1], [0, 2], [0, 0], [1, 0], [-1], []],
    ids=["from1", "gap", "dup", "order", "neg", "none"],
)
def test_chunk_seqs_must_run_from_zero(
    sm: sessionmaker[Session], admin: uuid.UUID, seqs: list[int]
) -> None:
    bundle, _ = _staged(sm, admin)
    chunk = _m(bundle)["datasets"]["exam_dates"]["chunks"][0]

    def edit(m: dict[str, Any]) -> None:
        m["datasets"]["exam_dates"]["chunks"] = [{**chunk, "seq": s} for s in seqs]

    _refused("invalid", 422, lambda: _open(sm, admin, _changed(_m(bundle), edit)))
    assert _incoming(sm) == 0


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("bytes", 0),
        ("bytes", limits.CHUNK_MAX_BYTES + 1),
        ("bytes", 1.5),
        ("sha256", "ABC"),
        ("sha256", "g" * 64),
    ],
)
def test_chunk_entries_must_be_well_formed(
    sm: sessionmaker[Session], admin: uuid.UUID, key: str, value: Any
) -> None:
    bundle, _ = _staged(sm, admin)
    changed = _changed(
        _m(bundle), lambda m: m["datasets"]["exam_dates"]["chunks"][0].update({key: value})
    )
    _refused("invalid", 422, lambda: _open(sm, admin, changed))


def test_totals_must_be_inside_the_limits(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, _ = _staged(sm, admin)
    monkeypatch.setattr(limits, "BUNDLE_MAX_ROWS", 3)  # the bundle holds four rows
    _refused("too_large", 413, lambda: _open(sm, admin, _m(bundle)))
    monkeypatch.setattr(limits, "BUNDLE_MAX_ROWS", 4)
    total = sum(c["bytes"] for e in _m(bundle)["datasets"].values() for c in e["chunks"])
    monkeypatch.setattr(limits, "BUNDLE_MAX_BYTES", total - 1)
    _refused("too_large", 413, lambda: _open(sm, admin, _m(bundle)))
    monkeypatch.setattr(limits, "BUNDLE_MAX_BYTES", total)
    assert _open(sm, admin, _m(bundle)).status == "open"


def test_chunk_count_is_capped(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, _ = _staged(sm, admin)  # one chunk per dataset, two datasets
    monkeypatch.setattr(limits, "BUNDLE_MAX_CHUNKS", 1)
    _refused("too_large", 413, lambda: _open(sm, admin, _m(bundle)))
    monkeypatch.setattr(limits, "BUNDLE_MAX_CHUNKS", 2)
    assert _open(sm, admin, _m(bundle)).status == "open"


def test_a_huge_chunk_list_is_refused_before_it_is_walked(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, _ = _staged(sm, admin)
    entry = {"seq": "not checked", "bytes": 0, "sha256": ""}
    changed = _changed(
        _m(bundle),
        lambda m: m["datasets"]["exam_dates"].update(
            {"chunks": [entry] * (limits.BUNDLE_MAX_CHUNKS + 1)}
        ),
    )
    _refused("too_large", 413, lambda: _open(sm, admin, changed))


def test_bundle_max_chunks_holds_every_bundle_staging_can_build() -> None:
    # Within a dataset, two neighbouring chunks hold more than one chunk limit
    # together (the first closed because the second's first row did not fit).
    datasets = 5
    most = 2 * limits.BUNDLE_MAX_BYTES // limits.CHUNK_MAX_BYTES + 2 * datasets
    assert most <= limits.BUNDLE_MAX_CHUNKS


@pytest.mark.parametrize("field", ["createdAt", "schemaRevision"])
@pytest.mark.parametrize("text", ["a\x00b", "a\ud800b"], ids=["nul", "surrogate"])
def test_manifest_text_postgres_cannot_store_is_invalid(
    sm: sessionmaker[Session], admin: uuid.UUID, field: str, text: str
) -> None:
    bundle, _ = _staged(sm, admin)
    changed = _changed(_m(bundle), lambda m: m.update({field: text}))
    digest = "0" * 64 if "\ud800" in text else manifest_sha256(changed)
    error = _refused("invalid", 422, lambda: _open(sm, admin, changed, digest))
    assert error.detail["issues"][0]["field"] in {field, "manifest"}
    assert _incoming(sm) == 0


def test_simultaneous_opens_of_one_manifest_make_one_transfer(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, _ = _staged(sm, admin)
    callers = 6
    barrier = threading.Barrier(callers, timeout=30)
    ids: list[uuid.UUID] = []
    errors: list[BaseException] = []

    def open_one() -> None:
        try:
            barrier.wait()
            ids.append(_open(sm, admin, _m(bundle)).id)
        except BaseException as exc:  # reported by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=open_one) for _ in range(callers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert len(set(ids)) == 1
    assert _incoming(sm) == 1


# ---------------------------------------------------------------------------
# store_chunk.
# ---------------------------------------------------------------------------


def test_a_seq_the_manifest_does_not_name_is_404(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    body = chunks["exam_dates"][0]
    _refused("not_found", 404, lambda: _put(sm, view, "exam_dates", 1, body, admin))
    _refused("not_found", 404, lambda: _put(sm, view, "catalogue", 0, body, admin))


def test_a_chunk_must_match_its_manifest_entry(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    body = chunks["exam_dates"][0]
    other = chunks["grade_boundaries"][0]
    # The declared hash must be the body's.
    _refused(
        "chunk_mismatch", 422, lambda: _put(sm, view, "exam_dates", 0, body, admin, sha256="a" * 64)
    )
    # A body that hashes to what it declares but is not the manifest's chunk.
    _refused("chunk_mismatch", 422, lambda: _put(sm, view, "exam_dates", 0, other, admin))
    # Same length, one byte changed.
    flipped = body[:-2] + (b"0" if body[-2:-1] != b"0" else b"1") + body[-1:]
    assert len(flipped) == len(body)
    _refused("chunk_mismatch", 422, lambda: _put(sm, view, "exam_dates", 0, flipped, admin))
    assert _view(sm, view, admin).missing_chunks[0]["dataset"] == "exam_dates"


def test_a_manifest_whose_length_disagrees_with_its_hash_takes_no_chunk(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, chunks = _staged(sm, admin)
    body = chunks["exam_dates"][0]
    lying = _changed(
        _m(bundle),
        lambda m: m["datasets"]["exam_dates"]["chunks"][0].update(bytes=len(body) + 1),
    )
    view = _open(sm, admin, lying)
    _refused("chunk_mismatch", 422, lambda: _put(sm, view, "exam_dates", 0, body, admin))


def test_a_different_body_for_a_stored_seq_is_a_mismatch(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    body = chunks["exam_dates"][0]
    _put(sm, view, "exam_dates", 0, body, admin)
    with sm.begin() as s:  # the stored row differs from what the manifest names
        s.execute(
            sa.text("UPDATE release_chunks SET sha256 = :h WHERE transfer_id = :t"),
            {"h": "d" * 64, "t": view.id},
        )
    _refused("chunk_mismatch", 422, lambda: _put(sm, view, "exam_dates", 0, body, admin))


def test_chunk_put_over_limit_is_413_before_parsing(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """At the service: an oversized body is refused before any query (the HTTP cap, declared
    and chunked, is ``tests/test_body_limit_pattern.py``)."""
    del sm, admin
    no_db: Any = _NoDatabase()
    body = b"x" * (limits.CHUNK_MAX_BYTES + 1)
    view = TransferView(
        id=uuid.uuid4(),
        status="open",
        missing_chunks=[],
        files=[],
        changeset_id=None,
        release_no=None,
        expires_at=None,  # type: ignore[arg-type]
    )
    _refused("too_large", 413, lambda: _put(no_db, view, "exam_dates", 0, body, uuid.uuid4()))


def test_an_expired_transfer_refuses_chunks(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE release_transfers SET expires_at = now() - interval '1 second' "
                "WHERE id = :t"
            ),
            {"t": view.id},
        )
    body = chunks["exam_dates"][0]
    _refused("bundle_expired", 409, lambda: _put(sm, view, "exam_dates", 0, body, admin))


def test_opening_deletes_expired_open_transfers_and_keeps_committed(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, _ = _staged(sm, admin)
    stale = _open(sm, admin, _m(bundle))
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE release_transfers SET expires_at = now() - interval '1 second' "
                "WHERE id = :t"
            ),
            {"t": stale.id},
        )
    _open(sm, admin, _m(bundle))
    with sm() as s:
        ids = set(s.execute(sa.text("SELECT id FROM release_transfers")).scalars())
    assert stale.id not in ids


@pytest.mark.parametrize("status", ["abandoned", "committed"])
def test_a_closed_transfer_refuses_chunks(
    sm: sessionmaker[Session], admin: uuid.UUID, status: str
) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    with sm.begin() as s:
        changeset = None
        if status == "committed":
            changeset = s.execute(
                sa.text(
                    "INSERT INTO reference_changesets (kind, datasets, summary, reason, "
                    "request_id, request_sha256) VALUES ('publish', ARRAY['x'], '{}'::jsonb, "
                    "'t', gen_random_uuid(), repeat('a', 64)) RETURNING id"
                )
            ).scalar_one()
        s.execute(
            sa.text("UPDATE release_transfers SET status = :s, changeset_id = :c WHERE id = :t"),
            {"s": status, "c": changeset, "t": view.id},
        )
    body = chunks["exam_dates"][0]
    _refused("transfer_closed", 409, lambda: _put(sm, view, "exam_dates", 0, body, admin))
    seen = _view(sm, view, admin)
    assert seen.status == status
    assert seen.changeset_id == changeset
    assert seen.missing_chunks == []
    if status == "committed":
        _refused(
            "transfer_closed",
            409,
            lambda: abandon(sm, transfer_id=view.id, admin_id=admin, settings=PRODUCTION),
        )
        assert _view(sm, view, admin).status == "committed"


# ---------------------------------------------------------------------------
# abandon.
# ---------------------------------------------------------------------------


def test_abandon_closes_and_drops_chunks(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    _put_all(sm, view, chunks, admin)
    abandon(sm, transfer_id=view.id, admin_id=admin, settings=PRODUCTION)
    abandon(sm, transfer_id=view.id, admin_id=admin, settings=PRODUCTION)  # repeat is fine
    assert _view(sm, view, admin).status == "abandoned"
    with sm() as s:
        held = s.execute(
            sa.text("SELECT count(*) FROM release_chunks WHERE transfer_id = :t"), {"t": view.id}
        ).scalar_one()
    assert held == 0
    body = chunks["exam_dates"][0]
    _refused("transfer_closed", 409, lambda: _put(sm, view, "exam_dates", 0, body, admin))


# ---------------------------------------------------------------------------
# load_rows.
# ---------------------------------------------------------------------------


def test_tampered_stored_body_is_refused_at_load(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    _put_all(sm, view, chunks, admin)
    body = chunks["exam_dates"][0]
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE release_chunks SET body = :b "
                "WHERE transfer_id = :t AND dataset = 'exam_dates'"
            ),
            {"b": body.replace(b'"seq":0', b'"seq":1'), "t": view.id},
        )
    error = _refused("chunk_mismatch", 422, lambda: _load(sm, view))
    assert _detail(error) == {"dataset": "exam_dates", "seq": 0}


def test_a_tampered_stored_manifest_is_refused_at_load(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    bundle, chunks = _staged(sm, admin)
    view = _open(sm, admin, _m(bundle))
    _put_all(sm, view, chunks, admin)
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE release_transfers SET manifest = jsonb_set(manifest, "
                "'{referenceVersion}', '99') WHERE id = :t"
            ),
            {"t": view.id},
        )
    _refused("invalid", 422, lambda: _load(sm, view))


def test_duplicate_json_keys_are_refused(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    row = exam_date()
    good = _body([row])
    body = good.replace(b'{"dataset":', b'{"dataset":"exam_dates","dataset":', 1)
    view = _crafted(sm, admin, body, count=1, rows_sha256=_rows_sha([row]))
    error = _refused("invalid", 422, lambda: _load(sm, view))
    assert "duplicate" in error.detail["issues"][0]["message"]


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
def test_nan_is_refused(sm: sessionmaker[Session], admin: uuid.UUID, constant: bytes) -> None:
    body = b'{"dataset":"exam_dates","rows":[{"x":' + constant + b'}],"seq":0}'
    view = _crafted(sm, admin, body, count=1, rows_sha256="0" * 64)
    _refused("invalid", 422, lambda: _load(sm, view))


@pytest.mark.parametrize(
    "body",
    [
        b'{"dataset":"exam_dates","rows":[{"x":1e400}],"seq":0}',  # parses to inf
        b'{"dataset":"exam_dates","rows":[{"x":' + b"[" * 100_000 + b"]" * 100_000 + b'}],"seq":0}',
    ],
    ids=["overflowing-number", "deep-nesting"],
)
def test_a_chunk_json_cannot_handle_is_invalid_not_a_crash(
    sm: sessionmaker[Session], admin: uuid.UUID, body: bytes
) -> None:
    view = _crafted(sm, admin, body, count=1, rows_sha256="0" * 64)
    _refused("invalid", 422, lambda: _load(sm, view))


@pytest.mark.parametrize(
    "body",
    [b"[]", b"not json", b'{"dataset":"exam_dates","rows":{},"seq":0}', b'{"rows":[1]}'],
    ids=["array", "text", "rows-object", "row-scalar"],
)
def test_a_chunk_must_be_a_chunk(sm: sessionmaker[Session], admin: uuid.UUID, body: bytes) -> None:
    view = _crafted(sm, admin, body, count=1, rows_sha256="0" * 64)
    _refused("invalid", 422, lambda: _load(sm, view))


_ROW = exam_date()


@pytest.mark.parametrize(
    "body",
    [
        _body([_ROW], dataset="catalogue"),
        _body([_ROW], seq=1),
        canonical_json({"dataset": "exam_dates", "rows": [_ROW]}),
        canonical_json({"dataset": "exam_dates", "rows": [_ROW], "seq": 0, "x": 1}),
        json.dumps({"dataset": "exam_dates", "rows": [_ROW], "seq": 0}, sort_keys=True).encode(),
        json.dumps(
            {"seq": 0, "dataset": "exam_dates", "rows": [_ROW]}, separators=(",", ":")
        ).encode(),
    ],
    ids=["other-dataset", "other-seq", "no-seq", "extra-field", "spaces", "unsorted"],
)
def test_a_chunk_must_be_the_canonical_chunk_it_names(
    sm: sessionmaker[Session], admin: uuid.UUID, body: bytes
) -> None:
    """Each body holds the right row with the right count and hash; only its framing is off."""
    view = _crafted(sm, admin, body, count=1, rows_sha256=_rows_sha([_ROW]))
    error = _refused("invalid", 422, lambda: _load(sm, view))
    assert error.detail["issues"][0]["field"] == "exam_dates.0"


def test_counts_are_recomputed(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    rows = [exam_date()]
    view = _crafted(sm, admin, _body(rows), count=2, rows_sha256=_rows_sha(rows))
    error = _refused("invalid", 422, lambda: _load(sm, view))
    assert error.detail["issues"][0]["field"] == "exam_dates.count"


def test_rows_sha256_is_recomputed(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    rows = [exam_date()]
    view = _crafted(sm, admin, _body(rows), count=1, rows_sha256=_rows_sha([exam_date(zone="9")]))
    error = _refused("invalid", 422, lambda: _load(sm, view))
    assert error.detail["issues"][0]["field"] == "exam_dates.rowsSha256"


def test_duplicate_key_ids_are_refused(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    rows = [exam_date(), exam_date()]
    view = _crafted(sm, admin, _body(rows), count=2, rows_sha256=_rows_sha(rows))
    error = _refused("invalid", 422, lambda: _load(sm, view))
    assert "twice" in error.detail["issues"][0]["message"]


@pytest.mark.parametrize(
    "row",
    [{"title": "no key fields"}, {"kind": "nope", "paperNumber": 1}],
    ids=["exam_dates-no-key", "grade_boundaries-no-kind"],
)
def test_every_row_must_have_a_key(
    sm: sessionmaker[Session], admin: uuid.UUID, row: dict[str, Any]
) -> None:
    dataset = "exam_dates" if "title" in row else "grade_boundaries"
    view = _crafted(
        sm,
        admin,
        _body([row], dataset=dataset),
        count=1,
        rows_sha256=_rows_sha([row]),
        dataset=dataset,
    )
    error = _refused("invalid", 422, lambda: _load(sm, view))
    assert error.detail["issues"][0]["field"] == f"{dataset}.0.0"


# ---------------------------------------------------------------------------
# The production gate.
# ---------------------------------------------------------------------------


class _NoDatabase:
    def __call__(self, *_: object, **__: object) -> Any:
        raise AssertionError("the gate must refuse before any query")

    begin = __call__
    execute = __call__
    get = __call__


@pytest.mark.parametrize(
    ("environment", "k_service"),
    [
        ("staging", STAGING_SERVICE),
        ("staging", None),
        ("production", None),
        ("production", STAGING_SERVICE),
        (None, PRODUCTION_SERVICE),
        ("staging", PRODUCTION_SERVICE),
    ],
)
def test_staging_refuses_before_any_query(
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
    tid = uuid.uuid4()
    calls = [
        lambda: open_transfer(
            no_db, manifest={}, manifest_sha256="0" * 64, admin_id=tid, settings=settings
        ),
        lambda: store_chunk(
            no_db,
            transfer_id=tid,
            dataset="exam_dates",
            seq=0,
            sha256="0" * 64,
            body=b"x" * (limits.CHUNK_MAX_BYTES + 1),
            admin_id=tid,
            settings=settings,
        ),
        lambda: get_transfer(no_db, transfer_id=tid, admin_id=tid, settings=settings),
        lambda: abandon(no_db, transfer_id=tid, admin_id=tid, settings=settings),
    ]
    for call in calls:
        _refused("release_in_production", 409, call)
