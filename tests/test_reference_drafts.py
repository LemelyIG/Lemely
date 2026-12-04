# ruff: noqa: F401, F811 -- pytest fixtures are imported by name
"""Staged edits (drafts) of the reference admin console (D4).

A draft remembers the live row it started from (``base_sha256``) and carries a
revision, so neither a second admin nor a stale editor can overwrite an edit
silently.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from lemely.reference_admin.canonical import canonical_json
from lemely.reference_admin.drafts import DraftView, discard_draft, save_draft
from lemely.reference_admin.errors import AdminError
from tests.reference_admin_db import (  # fixtures
    admin,
    audit_rows,
    ds,
    engine,
    live_sha,
    make_admin,
    sm,
)
from tests.test_reference_datasets import component

BOUNDARIES = "grade_boundaries"


def _save(
    s: Session,
    admin_id: uuid.UUID,
    row: dict[str, Any],
    *,
    base: str | None = None,
    revision: int | None = None,
    op: str = "upsert",
) -> DraftView:
    return save_draft(
        s,
        dataset=BOUNDARIES,
        op=op,  # type: ignore[arg-type]
        key=ds(BOUNDARIES).key(row),
        payload=row if op == "upsert" else None,
        base_sha256=base,
        draft_revision=revision,
        origin="admin",
        admin_id=admin_id,
    )


def _insert_live(sm: sessionmaker[Session], **over: Any) -> None:
    values = {"thresholds": '{"A": 53, "B": 38}'} | over
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO component_thresholds (board, subject_code, session_month, "
                "session_year, paper_number, paper_variant, max_mark, thresholds, verified, "
                "source_url) VALUES ('caie', '0606', 'may_june', 2024, 1, 1, 80, "
                "CAST(:t AS jsonb), true, "
                "'https://www.cambridgeinternational.org/Images/0606_s24_gt.pdf')"
            ),
            {"t": values["thresholds"]},
        )


def _drafts(sm: sessionmaker[Session]) -> list[dict[str, Any]]:
    with sm() as s:
        return [
            dict(r)
            for r in s.execute(
                sa.text("SELECT status, revision, base_sha256, payload FROM reference_drafts")
            ).mappings()
        ]


def test_first_save_of_a_new_row_carries_a_null_base(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    with sm.begin() as s:
        view = _save(s, admin, component())
    assert (view.status, view.revision, view.base_sha256, view.op) == ("pending", 1, None, "upsert")
    assert view.payload == component()
    assert view.key == ds(BOUNDARIES).key(component())
    with sm() as s:
        [audit] = audit_rows(s)
    assert (audit["action"], audit["target_kind"], audit["target_id"]) == (
        "reference.draft",
        "reference_draft",
        view.id,
    )
    assert audit["admin_user_id"] == admin
    assert audit["after"]["keyId"] == view.key_id
    # Keys and hashes only: never the payload.
    assert b"thresholds" not in canonical_json(audit["after"])


def test_first_save_must_carry_the_live_hash(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _insert_live(sm)
    current = live_sha(sm, BOUNDARIES, component())
    edited = component(thresholds={"A": 60, "B": 40})
    for wrong in (None, "0" * 64):
        with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
            _save(s, admin, edited, base=wrong)
        assert caught.value.code == "row_changed"
        assert caught.value.status == 409
        assert caught.value.detail["current"]["rowSha256"] == current
    # A new key with a non-null base is refused the same way.
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        _save(s, admin, component(paperNumber=2), base="0" * 64)
    assert caught.value.code == "row_changed"
    assert caught.value.detail["current"] is None
    with sm.begin() as s:
        view = _save(s, admin, edited, base=current)
    assert view.base_sha256 == current
    assert _drafts(sm)[0]["status"] == "pending"


def test_later_save_needs_the_draft_revision(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    with sm.begin() as s:
        first = _save(s, admin, component())
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        _save(s, admin, component(maxMark=90))
    assert caught.value.code == "draft_exists"
    assert caught.value.detail["draft"]["id"] == str(first.id)
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        _save(s, admin, component(maxMark=90), revision=7)
    assert caught.value.code == "draft_changed"
    assert caught.value.detail["draft"]["revision"] == 1
    with sm.begin() as s:
        second = _save(s, admin, component(maxMark=90), revision=1)
    assert (second.id, second.revision, second.payload["maxMark"]) == (first.id, 2, 90)
    # Each refused save wrote nothing; each accepted one wrote one audit row.
    with sm() as s:
        assert [a["action"] for a in audit_rows(s)] == ["reference.draft", "reference.draft"]


def test_saving_never_moves_the_base(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _insert_live(sm)
    base = live_sha(sm, BOUNDARIES, component())
    with sm.begin() as s:
        _save(s, admin, component(maxMark=90), base=base)
    with sm.begin() as s:  # an ingest changes the row under the draft
        s.execute(sa.text("UPDATE component_thresholds SET max_mark = 85"))
    now = live_sha(sm, BOUNDARIES, component(maxMark=85))
    assert now != base
    # The draft still records where it started; it is now stale.
    with sm.begin() as s:
        view = _save(s, admin, component(maxMark=95), base=base, revision=1)
    assert view.base_sha256 == base
    # Re-basing by saving with the current hash is refused: discard and redo instead.
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        _save(s, admin, component(maxMark=96), base=now, revision=2)
    assert caught.value.code == "draft_changed"
    assert _drafts(sm)[0]["base_sha256"] == base


def test_payload_equal_to_live_is_refused(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _insert_live(sm)
    base = live_sha(sm, BOUNDARIES, component())
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        _save(s, admin, component(), base=base)
    assert (caught.value.code, caught.value.status) == ("invalid", 422)
    assert _drafts(sm) == []


def test_invalid_payload_is_refused_with_its_issues(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        _save(s, admin, component(thresholds={"A": 90}))
    assert (caught.value.code, caught.value.status) == ("invalid", 422)
    assert [i["field"] for i in caught.value.detail["issues"]] == ["thresholds"]
    with sm() as s:
        assert audit_rows(s) == []


def test_delete_draft(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _insert_live(sm)
    base = live_sha(sm, BOUNDARIES, component())
    with sm.begin() as s:
        view = _save(s, admin, component(), base=base, op="delete")
    assert (view.op, view.payload) == ("delete", None)


def test_revision_without_a_pending_draft_is_refused(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        _save(s, admin, component(), revision=1)
    assert caught.value.code == "draft_changed"
    assert caught.value.detail["draft"] is None


def test_discard(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    with sm.begin() as s:
        view = _save(s, admin, component())
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        discard_draft(s, draft_id=view.id, revision=2, admin_id=admin)
    assert caught.value.code == "draft_changed"
    with sm.begin() as s:
        discard_draft(s, draft_id=view.id, revision=1, admin_id=admin)
    assert _drafts(sm)[0]["status"] == "discarded"
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        discard_draft(s, draft_id=view.id, revision=1, admin_id=admin)
    assert caught.value.code == "draft_changed"
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        discard_draft(s, draft_id=uuid.uuid4(), revision=1, admin_id=admin)
    assert (caught.value.code, caught.value.status) == ("not_found", 404)
    with sm() as s:
        actions = [(a["action"], a["target_id"]) for a in audit_rows(s)]
    assert actions == [("reference.draft", view.id), ("reference.draft_discard", view.id)]
    # Once discarded, the key takes a fresh first save.
    with sm.begin() as s:
        fresh = _save(s, admin, component(maxMark=70))
    assert fresh.id != view.id


@pytest.mark.parametrize("first", ["a", "b"])
def test_two_admins_draft_the_same_key_at_once(
    sm: sessionmaker[Session], admin: uuid.UUID, first: str
) -> None:
    """Both saves are first saves; the slower one gets ``draft_exists``, never a second draft."""
    other = make_admin(sm, "other@example.com")
    admins = {"a": admin, "b": other}
    second = "b" if first == "a" else "a"
    results: dict[str, object] = {}
    inserted = threading.Event()

    def slow() -> None:
        try:
            inserted.wait(30)
            with sm.begin() as s:
                results[second] = _save(s, admins[second], component(maxMark=70))
        except AdminError as exc:
            results[second] = exc

    worker = threading.Thread(target=slow)
    worker.start()
    with sm.begin() as s:
        results[first] = _save(s, admins[first], component())
        inserted.set()
        # The other save is blocked on the pending-draft unique index until this commits.
        from tests.test_reference_datasets import _wait_for_lock_waiter

        _wait_for_lock_waiter(s.get_bind())  # type: ignore[arg-type]
    worker.join(60)
    assert isinstance(results[first], DraftView)
    refused = results[second]
    assert isinstance(refused, AdminError)
    assert refused.code == "draft_exists"
    assert refused.detail["draft"]["id"] == str(results[first].id)  # type: ignore[attr-defined]
    assert len(_drafts(sm)) == 1


def test_stale_editor_is_told_the_row_moved_before_its_content_is_judged(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _insert_live(sm)
    base = live_sha(sm, BOUNDARIES, component())
    with sm.begin() as s:
        s.execute(sa.text("DELETE FROM component_thresholds"))
    for op, row in (("delete", component()), ("upsert", component(maxMark=0))):
        with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
            _save(s, admin, row, base=base, op=op)
        assert caught.value.code == "row_changed"
        assert caught.value.detail["current"] is None


def test_unusable_key_is_refused_before_any_lookup(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    key = ds(BOUNDARIES).key(component())
    for bad in ({**key, "kind": "nope"}, {**key, "subjectCode": "a\x00"}, {"kind": "component"}):
        with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
            save_draft(
                s,
                dataset=BOUNDARIES,
                op="delete",
                key=bad,
                payload=None,
                base_sha256="0" * 64,
                draft_revision=None,
                origin="admin",
                admin_id=admin,
            )
        assert (caught.value.code, caught.value.status) == ("invalid", 422)


def test_teacher_row_takes_no_draft(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme
    from tests.test_reference_mark_schemes import row as scheme_row

    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
    SchemeCorpusRepository(sm).store(_scheme(), provenance="teacher_upload:deterministic")
    row = scheme_row(point="admin")
    base = live_sha(sm, "mark_schemes", row)
    for op in ("upsert", "delete"):
        with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
            save_draft(
                s,
                dataset="mark_schemes",
                op=op,  # type: ignore[arg-type]
                key=ds("mark_schemes").key(row),
                payload=row if op == "upsert" else None,
                base_sha256=base,
                draft_revision=None,
                origin="admin",
                admin_id=admin,
            )
        assert caught.value.code == "protected_row"
        assert caught.value.detail["reason"] == "teacher"
    assert _drafts(sm) == []


def test_oversized_draft_is_refused(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.reference_admin import drafts

    monkeypatch.setattr(drafts, "DRAFT_BODY_MAX_BYTES", 10)
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        _save(s, admin, component())
    assert (caught.value.code, caught.value.status) == ("too_large", 413)


def test_draft_of_a_row_not_live_yet_is_listed(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    from lemely.reference_admin.types import RowQuery

    _insert_live(sm)
    new = component(paperVariant=2)
    with sm.begin() as s:
        _save(s, admin, new)
    with sm() as s:
        drafted = ds(BOUNDARIES).list(s, RowQuery(status="draft")).rows
        assert [r.key for r in drafted] == [ds(BOUNDARIES).key(new)]
        [row] = drafted
        assert (row.row, row.row_sha256, row.owner, row.locked_reason) == (None, None, None, None)
        assert row.draft is not None and row.draft["payload"] == new
        assert ds(BOUNDARIES).list(s, RowQuery()).total == 2
        assert ds(BOUNDARIES).list(s, RowQuery(status="live")).total == 1
        assert ds(BOUNDARIES).list(s, RowQuery(status="locked")).total == 0
        assert ds(BOUNDARIES).list(s, RowQuery(session_year=2024, q="0606")).total == 2
        assert ds(BOUNDARIES).list(s, RowQuery(session_year=2023)).total == 0
