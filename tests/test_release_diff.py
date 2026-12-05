"""Releases, Task 5: compare a release with what production holds (plan R4-R7, R12, R19, R20).

Production's history is built here directly: a "release" is a ``release``
changeset whose rows are applied with it as owner and recorded as change rows,
which is what Task 7's commit writes. Every test runs against a throwaway
Postgres database (``tests.reference_admin_db``).
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.models.reference_admin import ReferenceChangeRow
from lemely.reference_admin import limits
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.changesets import rollback
from lemely.reference_admin.datasets.corpus_files import (
    CorpusFilesDataset,
    object_path,
    stat_objects,
)
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.release_diff import (
    Accept,
    Check,
    DiffRow,
    ReleaseDiff,
    compute_diff,
    impact,
    next_release_no,
    preview_sha256,
    verdict,
)
from lemely.reference_admin.types import Change, Issue
from tests.reference_admin_db import admin, ds, engine, make_admin, sm  # fixtures
from tests.test_reference_corpus_rows import FakeCorpusStore, _upload
from tests.test_reference_datasets import component, exam_date, paper, subject, topic
from tests.test_reference_mark_schemes import row as scheme_row
from tests.test_release_bundle import CORPUS_ROW, _apply, _insert_scheme, _physics

if TYPE_CHECKING:
    from lemely.io.storage import CorpusStore

__all__ = ["admin", "engine", "sm"]  # fixtures used by name

MIRROR = "https://ciegt.pooruli.com/syllabus/0606"
SOURCE_URL = "https://www.cambridgeinternational.org/Images/9709.pdf"


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------


def _release(
    sm: sessionmaker[Session],
    dataset: str,
    *rows: dict[str, Any],
    delete: Sequence[dict[str, Any]] = (),
) -> uuid.UUID:
    """What Task 7's commit writes: a ``release`` changeset, its rows and change rows."""
    d = ds(dataset)
    with sm.begin() as s:
        changeset = s.execute(
            sa.text(
                "INSERT INTO reference_changesets "
                "(kind, datasets, summary, reason, request_id, request_sha256, release_no) "
                "VALUES ('release', ARRAY[:d], '{}'::jsonb, 'test', gen_random_uuid(), "
                "repeat('a', 64), (SELECT coalesce(max(release_no), 0) + 1 "
                "FROM reference_changesets)) RETURNING id"
            ),
            {"d": dataset},
        ).scalar_one()
        changes = [Change(dataset=d.id, key=d.key(r), op="upsert", payload=r) for r in rows]
        changes += [Change(dataset=d.id, key=d.key(r), op="delete", payload=None) for r in delete]
        done = d.apply(s, changes, owner=str(changeset))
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


def _ingest(sm: sessionmaker[Session], dataset: str, *rows: dict[str, Any]) -> None:
    """Rows loaded outside the console (ingest scripts): no owner, no change row."""
    d = ds(dataset)
    with sm.begin() as s:
        d.apply(
            s,
            [Change(dataset=d.id, key=d.key(r), op="upsert", payload=r) for r in rows],
            owner=None,
        )


def _rollback(sm: sessionmaker[Session], changeset: uuid.UUID, admin_id: uuid.UUID) -> None:
    rollback(sm, changeset_id=changeset, request_id=uuid.uuid4(), reason="test", admin_id=admin_id)


def _transfer(sm: sessionmaker[Session], admin_id: uuid.UUID, revision: str = "none") -> uuid.UUID:
    with sm.begin() as s:
        return uuid.UUID(
            str(
                s.execute(
                    sa.text(
                        "INSERT INTO release_transfers (direction, manifest, manifest_sha256, "
                        "created_by, expires_at) VALUES ('incoming', CAST(:m AS jsonb), "
                        "repeat('a', 64), :u, now() + interval '1 day') RETURNING id"
                    ),
                    {"m": json.dumps({"schemaRevision": revision}), "u": admin_id},
                ).scalar_one()
            )
        )


def _diff(
    sm: sessionmaker[Session], transfer: uuid.UUID, rows: dict[str, list[dict[str, Any]]]
) -> ReleaseDiff:
    with sm() as s:
        return compute_diff(s, rows=rows, transfer_id=transfer, lock=False)  # type: ignore[arg-type]


def _category(diff: ReleaseDiff, dataset: str, row: dict[str, Any]) -> DiffRow:
    key = ds(dataset).key(row)
    [found] = [r for r in diff.rows if r.dataset == dataset and r.key == key]
    return found


def _check(diff: ReleaseDiff, code: str) -> Check:
    [found] = [c for c in diff.checks if c.code == code]
    return found


def _categories(diff: ReleaseDiff) -> list[str]:
    return [r.category for r in diff.rows]


def _set_max_mark(sm: sessionmaker[Session], row: dict[str, Any], max_mark: int) -> None:
    """Change a live component row behind every changeset's back."""
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE component_thresholds SET max_mark = :m WHERE subject_code = :s "
                "AND paper_number = :p AND session_year = :y"
            ),
            {
                "m": max_mark,
                "s": row["subjectCode"],
                "p": row["paperNumber"],
                "y": row["sessionYear"],
            },
        )


A = component()
A2 = component(thresholds={"A": 55, "B": 40})
B = component(paperNumber=2)


# ---------------------------------------------------------------------------
# One test per category.
# ---------------------------------------------------------------------------


def test_a_row_production_lacks_is_added(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A]})
    row = _category(diff, "grade_boundaries", A)
    assert (row.category, row.live, row.target, row.note) == ("added", None, A, None)
    assert _check(diff, "rolled_back").level == "ok"


def test_a_row_rolled_back_here_is_added_with_a_note(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _rollback(sm, _release(sm, "grade_boundaries", A), admin)
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A]})
    row = _category(diff, "grade_boundaries", A)
    assert (row.category, row.note) == ("added", "was rolled back or removed here before")
    assert (_check(diff, "rolled_back").level, _check(diff, "rolled_back").count) == ("warning", 1)


def test_a_row_a_release_removed_is_added_with_a_note(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _release(sm, "grade_boundaries", A)
    _release(sm, "grade_boundaries", delete=[A])
    row = _category(
        _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A]}), "grade_boundaries", A
    )
    assert (row.category, row.note) == ("added", "was rolled back or removed here before")


def test_a_row_deleted_behind_every_changesets_back_is_plainly_added(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _release(sm, "grade_boundaries", A)
    d = ds("grade_boundaries")
    with sm.begin() as s:  # no change row: the newest one is still the release that wrote it
        d.apply(s, [Change(dataset=d.id, key=d.key(A), op="delete", payload=None)], owner=None)
    row = _category(
        _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A]}), "grade_boundaries", A
    )
    assert (row.category, row.note) == ("added", None)


def test_validation_warnings_do_not_block(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    shared = component(thresholds={"A": 53, "B": 53})  # a warning: A and B share 53 marks
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [shared]})
    assert [(c.code, c.level) for c in diff.checks if c.level == "error"] == []
    assert diff.issues == []
    assert verdict(diff, Accept()).committable


def test_a_row_a_publish_removed_is_plainly_added(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _release(sm, "grade_boundaries", A)
    d = ds("grade_boundaries")
    with sm.begin() as s:  # a publish that deleted the row: only the kind differs
        publish = s.execute(
            sa.text(
                "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
                "request_sha256) VALUES ('publish', ARRAY['grade_boundaries'], '{}'::jsonb, "
                "'test', gen_random_uuid(), repeat('a', 64)) RETURNING id"
            )
        ).scalar_one()
        [done] = d.apply(
            s, [Change(dataset=d.id, key=d.key(A), op="delete", payload=None)], owner=None
        )
        s.execute(
            sa.insert(ReferenceChangeRow).values(
                changeset_id=publish,
                seq=1,
                dataset=done.dataset,
                key_id=key_id(done.key),
                natural_key=done.key,
                before=None if done.before is None else vars(done.before),
                after=None,
            )
        )
    row = _category(
        _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A]}), "grade_boundaries", A
    )
    assert (row.category, row.note) == ("added", None)


def test_a_row_a_release_wrote_and_staging_still_has_is_unchanged(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _release(sm, "grade_boundaries", A)
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A]})
    assert _categories(diff) == ["unchanged"]
    assert not verdict(diff, Accept()).committable  # nothing to write


def test_a_row_a_release_wrote_and_staging_changed_is_changed(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _release(sm, "grade_boundaries", A)
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A2]})
    row = _category(diff, "grade_boundaries", A)
    assert (row.category, row.target) == ("changed", A2)
    assert row.live is not None and row.live.row == A
    assert verdict(diff, Accept()).committable


@pytest.mark.parametrize(
    ("dataset", "row"),
    [("grade_boundaries", A), ("catalogue", topic())],
    ids=["component", "topic-without-owner"],
)
def test_a_seeded_equal_row_is_adopted_then_unchanged(
    sm: sessionmaker[Session], admin: uuid.UUID, dataset: str, row: dict[str, Any]
) -> None:
    _ingest(sm, dataset, row)
    diff = _diff(sm, _transfer(sm, admin), {dataset: [row]})
    # The seeded subject 0606 is live and not bundled: kept, never removed.
    written = [r.category for r in diff.rows if r.category != "kept"]
    assert written == ["adopted"]
    assert _category(diff, dataset, row).category == "adopted"
    assert verdict(diff, Accept()).committable  # a release of only adopted rows is allowed
    _release(sm, dataset, row)  # the adoption: a change row (and an owner where there is one)
    again = _diff(sm, _transfer(sm, admin), {dataset: [row]})
    assert _category(again, dataset, row).category == "unchanged"


def test_a_differing_row_no_release_wrote_is_drift(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _release(sm, "grade_boundaries", B)
    _ingest(sm, "grade_boundaries", A)  # loaded by ingest_thresholds after a release
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A2, B]})
    assert _category(diff, "grade_boundaries", A).category == "drift"
    assert _check(diff, "drift").level == "error"
    assert diff.drift_sha256 is not None
    assert not verdict(diff, Accept()).committable
    accepted = verdict(diff, Accept(drift_sha256=diff.drift_sha256))
    assert accepted.committable
    assert next(c for c in accepted.checks if c.code == "drift").level == "ok"


def test_a_released_row_changed_since_is_drift(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _release(sm, "grade_boundaries", A)
    _set_max_mark(sm, A, 81)
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A]})
    assert _categories(diff) == ["drift"]


def test_a_row_rolled_back_to_an_earlier_release_is_not_drift(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _release(sm, "grade_boundaries", A)
    _rollback(sm, _release(sm, "grade_boundaries", A2), admin)
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A2]})
    assert _categories(diff) == ["changed"]
    assert _categories(_diff(sm, _transfer(sm, admin), {"grade_boundaries": [A]})) == ["unchanged"]


def test_drift_accepted_rolled_back_and_released_again_is_drift_again(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(sm, "grade_boundaries", A)
    assert _categories(_diff(sm, _transfer(sm, admin), {"grade_boundaries": [A2]})) == ["drift"]
    _rollback(sm, _release(sm, "grade_boundaries", A2), admin)  # replaced, then rolled back
    assert _categories(_diff(sm, _transfer(sm, admin), {"grade_boundaries": [A2]})) == ["drift"]


def test_a_released_row_staging_no_longer_has_is_removed(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _release(sm, "grade_boundaries", A, B)
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [B]})
    row = _category(diff, "grade_boundaries", A)
    assert (row.category, row.target) == ("removed", None)
    assert _check(diff, "removals").level == "error"
    assert not verdict(diff, Accept()).committable
    assert not verdict(diff, Accept(removals_sha256="0" * 64)).committable
    assert verdict(diff, Accept(removals_sha256=diff.removals_sha256)).committable


def test_a_teacher_row_on_a_bundled_key_is_kept(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _physics(sm)
    with sm.begin() as s:
        _insert_scheme(s, provenance="teacher")
    bundled = scheme_row(paper=1, year=2023)
    diff = _diff(sm, _transfer(sm, admin), {"mark_schemes": [bundled]})
    row = _category(diff, "mark_schemes", bundled)
    assert row.category == "kept"
    assert row.note is not None
    assert row.target == bundled
    assert not verdict(diff, Accept()).committable  # never blocking, never replaceable


def test_half_empty_staging_removes_nothing_production_owns(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(sm, "grade_boundaries", A, B, component(paperNumber=3))
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [component(paperNumber=4)]})
    assert sorted(_categories(diff)) == ["added", "kept", "kept", "kept"]
    assert diff.removals_sha256 is None
    assert _check(diff, "removals").level == "ok"


def test_removals_only_from_releases(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _apply(sm, "grade_boundaries", A)  # a staging-style publish in production
    _release(sm, "grade_boundaries", B)
    keep = component(paperNumber=3)
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [keep]})
    assert _category(diff, "grade_boundaries", A).category == "kept"
    assert _category(diff, "grade_boundaries", B).category == "removed"


def test_subject_is_never_removed(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    released = subject(sourceUrl=SOURCE_URL)
    _release(sm, "catalogue", released, topic())
    diff = _diff(sm, _transfer(sm, admin), {"catalogue": [paper()]})
    assert _category(diff, "catalogue", released).category == "kept"
    assert _category(diff, "catalogue", topic()).category == "removed"


def test_accept_hash_changes_when_a_drift_row_changes(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(sm, "grade_boundaries", A)
    transfer = _transfer(sm, admin)
    before = _diff(sm, transfer, {"grade_boundaries": [A2]})
    _set_max_mark(sm, A, 81)
    after = _diff(sm, transfer, {"grade_boundaries": [A2]})
    assert before.drift_sha256 is not None and after.drift_sha256 is not None
    assert before.drift_sha256 != after.drift_sha256
    assert not verdict(after, Accept(drift_sha256=before.drift_sha256)).committable
    other_target = _diff(sm, transfer, {"grade_boundaries": [component(maxMark=79)]})
    assert other_target.drift_sha256 not in {None, after.drift_sha256}


def test_removals_hash_names_exactly_the_removed_rows(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    c = component(paperNumber=3)
    _release(sm, "grade_boundaries", A, B, c)
    transfer = _transfer(sm, admin)
    one = _diff(sm, transfer, {"grade_boundaries": [B, c]})
    two = _diff(sm, transfer, {"grade_boundaries": [c]})
    assert None not in {one.removals_sha256, two.removals_sha256}
    assert one.removals_sha256 != two.removals_sha256
    assert one.drift_sha256 is None


def test_paper_without_its_subject_is_an_error_and_passes_with_catalogue(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    transfer = _transfer(sm, admin)
    orphan = paper(subjectCode="9709")
    alone = _diff(sm, transfer, {"catalogue": [orphan]})
    assert _check(alone, "validation").level == "error"
    assert alone.issues and alone.issues[0].field == "subjectCode"
    assert not verdict(alone, Accept()).committable
    together = _diff(sm, transfer, {"catalogue": [subject(sourceUrl=SOURCE_URL), orphan]})
    assert _check(together, "validation").level == "ok"
    dates = exam_date(subjectCode="9709")
    assert _check(_diff(sm, transfer, {"exam_dates": [dates]}), "validation").level == "error"
    both = _diff(
        sm, transfer, {"catalogue": [subject(sourceUrl=SOURCE_URL)], "exam_dates": [dates]}
    )
    assert _check(both, "validation").level == "ok"
    assert verdict(both, Accept()).committable


def test_validation_lists_at_most_100_issues(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    rows = [paper(subjectCode="9709", paperNumber=n) for n in range(1, 10)]
    rows += [topic(subjectCode="9709", code=str(n)) for n in range(1, 120)]
    diff = _diff(sm, _transfer(sm, admin), {"catalogue": rows})
    assert _check(diff, "validation").count == 128
    assert len(diff.issues) == 100


def test_boundary_order_and_maxima_are_errors(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    bad = component(thresholds={"A": 38, "B": 53})
    over = component(paperNumber=2, thresholds={"A": 90, "B": 38})
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [bad, over]})
    assert (_check(diff, "boundaries").level, _check(diff, "boundaries").count) == ("error", 2)
    assert _check(diff, "validation").level == "ok"


def test_every_row_cites_a_source_and_mirrors_are_counted(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    transfer = _transfer(sm, admin)
    good = _diff(sm, transfer, {"grade_boundaries": [A]})
    assert (_check(good, "sources").level, _check(good, "sources").message) == (
        "ok",
        "Every row cites a source",
    )
    assert _check(good, "mirror").level == "ok"
    mirrored = component(paperNumber=2, sourceUrl=MIRROR, verified=False)
    diff = _diff(sm, transfer, {"grade_boundaries": [A, mirrored]})
    assert (_check(diff, "mirror").level, _check(diff, "mirror").count) == ("warning", 1)
    assert verdict(diff, Accept()).committable
    bare = _diff(sm, transfer, {"catalogue": [subject()]})  # sourceUrl None
    assert (_check(bare, "sources").level, _check(bare, "sources").count) == ("error", 1)
    assert topic()["kind"] == "topic"  # topics carry no source and are not counted
    assert _check(_diff(sm, transfer, {"catalogue": [topic()]}), "sources").level == "ok"


def test_schema_revision_differing_is_a_warning(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    same = _diff(sm, _transfer(sm, admin, "none"), {"grade_boundaries": [A]})
    assert _check(same, "schema_revision").level == "ok"
    other = _diff(sm, _transfer(sm, admin, "0068_reference_release"), {"grade_boundaries": [A]})
    assert _check(other, "schema_revision").level == "warning"
    assert verdict(other, Accept()).committable


def test_more_changed_rows_than_the_limit_is_an_error(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    _release(sm, "grade_boundaries", A)
    transfer = _transfer(sm, admin)
    monkeypatch.setattr(limits, "RELEASE_MAX_CHANGED_ROWS", 2)
    within = _diff(sm, transfer, {"grade_boundaries": [A, B, component(paperNumber=3)]})
    assert _check(within, "changed_rows").level == "ok"  # the unchanged row does not count
    over = _diff(sm, transfer, {"grade_boundaries": [A2, B, component(paperNumber=3)]})
    assert _check(over, "changed_rows").level == "error"
    assert not verdict(over, Accept()).committable


def test_unknown_transfer_is_404(sm: sessionmaker[Session]) -> None:
    from lemely.reference_admin.errors import AdminError

    with pytest.raises(AdminError) as caught:
        _diff(sm, uuid.uuid4(), {"grade_boundaries": [A]})
    assert (caught.value.code, caught.value.status) == ("not_found", 404)


# ---------------------------------------------------------------------------
# Corpus rows: verified here, or staged in this transfer.
# ---------------------------------------------------------------------------


@pytest.fixture
def corpus(monkeypatch: pytest.MonkeyPatch, sm: sessionmaker[Session]) -> FakeCorpusStore:
    store = FakeCorpusStore()
    dataset = CorpusFilesDataset(store=lambda: cast("CorpusStore", store))
    monkeypatch.setitem(REGISTRY, "corpus_files", dataset)
    _physics(sm)
    with sm.begin() as s:
        _upload(s, CORPUS_ROW["sha256"], size=100, pages=3)
    return store


def _stage(
    sm: sessionmaker[Session], transfer: uuid.UUID, sha: str, status: str = "staged"
) -> None:
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO release_files (transfer_id, sha256, upload_id, status) VALUES "
                "(:t, :s, (SELECT id FROM corpus_uploads WHERE sha256 = :s LIMIT 1), :st)"
            ),
            {"t": transfer, "s": sha, "st": status},
        )


def test_a_corpus_row_whose_object_is_missing_is_an_error(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    diff = _diff(sm, _transfer(sm, admin), {"corpus_files": [CORPUS_ROW]})
    assert (_check(diff, "corpus_files").level, _check(diff, "corpus_files").count) == ("error", 1)
    assert _check(diff, "validation").level == "ok"
    assert not verdict(diff, Accept()).committable


def test_a_corpus_row_with_its_object_in_the_corpus_bucket_passes(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    corpus.put(CORPUS_ROW["sha256"], 100)
    assert object_path(CORPUS_ROW["sha256"])  # the path the fake answers for
    diff = _diff(sm, _transfer(sm, admin), {"corpus_files": [CORPUS_ROW]})
    assert _check(diff, "corpus_files").level == "ok"
    assert verdict(diff, Accept()).committable


@pytest.mark.parametrize("status", ["staged", "promoted"])
def test_a_corpus_row_staged_in_this_transfer_passes(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore, status: str
) -> None:
    transfer = _transfer(sm, admin)
    _stage(sm, transfer, CORPUS_ROW["sha256"], status)
    diff = _diff(sm, transfer, {"corpus_files": [CORPUS_ROW]})
    assert _check(diff, "corpus_files").level == "ok"
    assert verdict(diff, Accept()).committable


def test_a_corpus_row_staged_elsewhere_or_still_needed_is_an_error(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    mine, other = _transfer(sm, admin), _transfer(sm, admin)
    _stage(sm, other, CORPUS_ROW["sha256"])
    assert _check(_diff(sm, mine, {"corpus_files": [CORPUS_ROW]}), "corpus_files").level == "error"
    _stage(sm, mine, CORPUS_ROW["sha256"], "needed")
    assert _check(_diff(sm, mine, {"corpus_files": [CORPUS_ROW]}), "corpus_files").level == "error"


def test_staged_hashes_do_not_outlive_the_diff(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    transfer = _transfer(sm, admin)
    _stage(sm, transfer, CORPUS_ROW["sha256"])
    with sm() as s:
        compute_diff(s, rows={"corpus_files": [CORPUS_ROW]}, transfer_id=transfer, lock=False)
        d = REGISTRY["corpus_files"]
        change = Change(
            dataset="corpus_files", key=d.key(CORPUS_ROW), op="upsert", payload=CORPUS_ROW
        )
        assert [i.field for i in d.validate(s, [change]) if i.level == "error"] == ["sha256"]


# ---------------------------------------------------------------------------
# Scope, impact, the preview hash, locking and speed.
# ---------------------------------------------------------------------------


def test_uncompared_dataset_is_untouched(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _release(sm, "exam_dates", exam_date())
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A]})
    assert {r.dataset for r in diff.rows} == {"grade_boundaries"}
    assert diff.removals_sha256 is None


def test_impact_counts_distinct_students(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _physics(sm)
    users = [make_admin(sm, f"s{n}@example.com") for n in range(3)]
    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('9709', 'Maths')"))
        for user, code in [
            (users[0], "0606"),
            (users[0], "0625"),
            (users[1], "0606"),
            (users[2], "9709"),
        ]:
            s.execute(
                sa.text(
                    "INSERT INTO student_subject_enrolments (user_id, subject_code) VALUES (:u, :c)"
                ),
                {"u": user, "c": code},
            )
    _release(sm, "exam_dates", exam_date(subjectCode="0625"))
    _ingest(sm, "grade_boundaries", component(subjectCode="9709"))  # equal: adopted, no impact
    diff = _diff(
        sm,
        _transfer(sm, admin),
        {
            "grade_boundaries": [A, component(subjectCode="9709")],
            "exam_dates": [exam_date(subjectCode="0606")],  # 0625's row is removed
        },
    )
    with sm() as s:
        found = impact(s, diff)
    assert (found.students, found.subjects) == (2, ("0606", "0625"))


def test_preview_hash_binds_what_the_admin_reads(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(sm, "grade_boundaries", A)
    transfer = _transfer(sm, admin)
    diff = _diff(sm, transfer, {"grade_boundaries": [A2]})
    m = "b" * 64

    def digest(
        d: ReleaseDiff = diff, *, manifest: str = m, no: int = 1, accept: Accept | None = None
    ) -> str:
        return preview_sha256(
            manifest_sha256=manifest, next_no=no, diff=d, accept=accept or Accept()
        )

    assert digest() == digest(_diff(sm, transfer, {"grade_boundaries": [A2]}))
    variants = {
        digest(manifest="c" * 64),
        digest(no=2),
        digest(accept=Accept(drift_sha256=diff.drift_sha256)),
        digest(_diff(sm, transfer, {"grade_boundaries": [component(maxMark=79)]})),
    }
    _set_max_mark(sm, A, 81)
    variants.add(digest(_diff(sm, transfer, {"grade_boundaries": [A2]})))
    assert digest() not in variants
    assert len(variants) == 5


def test_next_release_number_is_max_plus_one(sm: sessionmaker[Session]) -> None:
    with sm() as s:
        assert next_release_no(s) == 1
    _release(sm, "grade_boundaries", A)
    _release(sm, "grade_boundaries", B)
    with sm() as s:
        assert next_release_no(s) == 3


def test_lock_holds_every_compared_live_row(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    _release(sm, "grade_boundaries", A, B)
    transfer = _transfer(sm, admin)
    with sm.begin() as s:
        diff = compute_diff(s, rows={"grade_boundaries": [A2]}, transfer_id=transfer, lock=True)
        assert sorted(_categories(diff)) == ["changed", "removed"]
        with engine.connect() as other:
            other.execute(sa.text("SET lock_timeout = '200ms'"))
            for paper_number in (1, 2):
                with pytest.raises(DBAPIError):
                    other.execute(
                        sa.text(
                            "UPDATE component_thresholds SET max_mark = 70 WHERE paper_number = :p"
                        ),
                        {"p": paper_number},
                    )
                other.rollback()
                other.execute(sa.text("SET lock_timeout = '200ms'"))


def test_5000_row_diff_under_10s(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    keys = [
        (month, year, number, variant)
        for month in ("may_june", "oct_nov", "feb_mar")
        for year in range(2000, 2025)
        for number in range(1, 9)
        for variant in range(1, 10)
    ][:5000]
    rows = [
        component(sessionMonth=m, sessionYear=y, paperNumber=n, paperVariant=v)
        for m, y, n, v in keys
    ]
    _release(sm, "grade_boundaries", *rows[:2500])
    transfer = _transfer(sm, admin)
    started = time.monotonic()
    diff = _diff(sm, transfer, {"grade_boundaries": rows})
    elapsed = time.monotonic() - started
    assert sorted(set(_categories(diff))) == ["added", "unchanged"]
    assert len(diff.rows) == 5000
    assert elapsed < 10, elapsed


# ---------------------------------------------------------------------------
# Review fixes (Task 5 critical review).
# ---------------------------------------------------------------------------


def test_a_releasable_scheme_is_committable(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _physics(sm)
    bundled = scheme_row(paper=1, year=2023)
    diff = _diff(sm, _transfer(sm, admin), {"mark_schemes": [bundled]})
    assert _category(diff, "mark_schemes", bundled).category == "added"
    assert _check(diff, "sources").level == "ok"
    assert verdict(diff, Accept()).committable


def test_an_ownerless_row_an_older_release_wrote_is_drift_when_production_brings_it_back(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    first, second = topic(), topic(name="Functions and graphs")
    _release(sm, "catalogue", first)
    _release(sm, "catalogue", second)
    _ingest(sm, "catalogue", first)  # production's own edit, back to R1's content
    target = topic(name="Functions, graphs and inverses")
    diff = _diff(sm, _transfer(sm, admin), {"catalogue": [target]})
    assert _category(diff, "catalogue", target).category == "drift"
    gone = _diff(sm, _transfer(sm, admin), {"catalogue": [paper()]})
    assert _category(gone, "catalogue", first).category == "kept"


def test_a_removal_with_dependents_is_an_error(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    parent = topic()
    _release(sm, "catalogue", parent)
    _ingest(sm, "catalogue", topic(code="1.1", name="Domain", parentCode="1"))
    diff = _diff(sm, _transfer(sm, admin), {"catalogue": [paper()]})
    assert _category(diff, "catalogue", parent).category == "removed"
    assert _check(diff, "validation").level == "error"
    assert [i.key for i in diff.issues] == [ds("catalogue").key(parent)]
    assert not verdict(diff, Accept(removals_sha256=diff.removals_sha256)).committable


def test_removing_a_topic_with_its_children_passes(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    child = topic(code="1.1", name="Domain", parentCode="1")
    _release(sm, "catalogue", topic(), child)
    diff = _diff(sm, _transfer(sm, admin), {"catalogue": [paper()]})
    # The seeded subject 0606 is kept (never removed); both topics go.
    assert sorted(r.category for r in diff.rows if r.target is None) == [
        "kept",
        "removed",
        "removed",
    ]
    assert _check(diff, "validation").level == "ok"
    assert verdict(diff, Accept(removals_sha256=diff.removals_sha256)).committable


def test_a_locking_diff_waits_at_most_the_lock_timeout(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    transfer = _transfer(sm, admin)
    with sm.begin() as s:
        compute_diff(s, rows={"grade_boundaries": [A]}, transfer_id=transfer, lock=True)
        assert s.execute(sa.text("SHOW lock_timeout")).scalar_one() == "5s"


def test_a_locking_diff_never_calls_storage(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    corpus.put(CORPUS_ROW["sha256"], 100)
    transfer = _transfer(sm, admin)
    rows: Any = {"corpus_files": [CORPUS_ROW]}
    with sm.begin() as s:
        unchecked = compute_diff(s, rows=rows, transfer_id=transfer, lock=True)
    assert corpus.calls == []
    assert _check(unchecked, "corpus_files").level == "error"  # fails closed
    objects = stat_objects(cast("CorpusStore", corpus), [CORPUS_ROW["sha256"]])
    calls = len(corpus.calls)
    with sm.begin() as s:
        checked = compute_diff(s, rows=rows, transfer_id=transfer, lock=True, objects=objects)
    assert len(corpus.calls) == calls
    assert _check(checked, "corpus_files").level == "ok"


def test_checked_objects_do_not_outlive_the_diff(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    corpus.put(CORPUS_ROW["sha256"], 100)
    transfer = _transfer(sm, admin)
    with sm() as s:
        compute_diff(s, rows={"corpus_files": [CORPUS_ROW]}, transfer_id=transfer, lock=False)
        assert not [k for k in s.info if str(k).startswith("lemely.reference_admin.corpus")]


def test_a_dataset_wide_validation_error_blocks(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        REGISTRY["grade_boundaries"],
        "validate",
        lambda *_a, **_k: [Issue(row=None, field=None, message="the set is broken")],
    )
    diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [A]})
    assert (_check(diff, "validation").level, _check(diff, "validation").count) == ("error", 1)
    assert [(i.key, i.message) for i in diff.issues] == [({}, "the set is broken")]
    assert not verdict(diff, Accept()).committable


@pytest.mark.parametrize(
    "rows",
    [[A, A2], [{"kind": "nonsense"}], [{"kind": "component"}]],
    ids=["duplicate-key", "unknown-kind", "missing-key-field"],
)
def test_a_bundle_row_without_one_clear_key_is_invalid(
    sm: sessionmaker[Session], admin: uuid.UUID, rows: list[dict[str, Any]]
) -> None:
    transfer = _transfer(sm, admin)
    with sm() as s, pytest.raises(AdminError) as raised:
        compute_diff(s, rows={"grade_boundaries": rows}, transfer_id=transfer, lock=False)
    assert (raised.value.code, raised.value.status) == ("invalid", 422)


def test_a_locking_diff_never_holds_a_teacher_row_or_a_kept_row(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    _physics(sm)
    with sm.begin() as s:
        _insert_scheme(s, provenance="teacher")  # on the bundled key
        _insert_scheme(s, provenance="teacher", paper=2)  # not bundled
    transfer = _transfer(sm, admin)
    with sm.begin() as s:
        diff = compute_diff(
            s,
            rows={"mark_schemes": [scheme_row(paper=1, year=2023)]},
            transfer_id=transfer,
            lock=True,
        )
        assert _categories(diff) == ["kept", "kept"]
        with engine.connect() as other:
            other.execute(sa.text("SET lock_timeout = '200ms'"))
            updated = other.execute(
                sa.text(
                    "UPDATE mark_schemes SET maximum_mark = maximum_mark "
                    "WHERE provenance = 'teacher'"
                )
            )
            assert updated.rowcount == 2
            other.rollback()
    _ingest(sm, "grade_boundaries", B)  # kept: no release wrote it
    with sm.begin() as s:
        compute_diff(s, rows={"grade_boundaries": [A]}, transfer_id=transfer, lock=True)
        with engine.connect() as other:
            other.execute(sa.text("SET lock_timeout = '200ms'"))
            updated = other.execute(
                sa.text("UPDATE component_thresholds SET max_mark = 70 WHERE paper_number = 2")
            )
            assert updated.rowcount == 1
            other.rollback()


def test_corpus_bytes_without_a_verified_upload_or_of_the_wrong_size_say_so(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    transfer = _transfer(sm, admin)
    corpus.put(CORPUS_ROW["sha256"], 99)
    wrong = _check(_diff(sm, transfer, {"corpus_files": [CORPUS_ROW]}), "corpus_files")
    assert (wrong.level, wrong.count) == ("error", 1)
    assert wrong.message == "1 corpus files do not match their verified upload"
    unverified = {**CORPUS_ROW, "sha256": "d" * 64}
    nothing = _check(_diff(sm, transfer, {"corpus_files": [unverified]}), "corpus_files")
    assert nothing.level == "error"
    assert nothing.message == "1 corpus files do not match their verified upload"
    corpus.objects.clear()
    missing = _check(_diff(sm, transfer, {"corpus_files": [CORPUS_ROW]}), "corpus_files")
    assert missing.message == "1 corpus files are missing"


def test_a_removal_something_else_references_is_an_error(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("lemely.reference_admin.datasets._table._REFERENCERS", {})
    _release(sm, "grade_boundaries", A, B)
    with sm.begin() as s:
        s.execute(
            sa.text(
                "CREATE TABLE release_diff_users (threshold_id uuid "
                "REFERENCES component_thresholds (id) ON DELETE CASCADE)"
            )
        )
        s.execute(
            sa.text(
                "INSERT INTO release_diff_users SELECT id FROM component_thresholds "
                "WHERE paper_number = 1"
            )
        )
    try:
        diff = _diff(sm, _transfer(sm, admin), {"grade_boundaries": [B]})
        assert _category(diff, "grade_boundaries", A).category == "removed"
        assert _check(diff, "validation").level == "error"
        assert [i.key for i in diff.issues] == [ds("grade_boundaries").key(A)]
        assert not verdict(diff, Accept(removals_sha256=diff.removals_sha256)).committable
    finally:
        with sm.begin() as s:
            s.execute(sa.text("DROP TABLE release_diff_users"))


# ---------------------------------------------------------------------------
# Re-review: guards no earlier test pinned.
# ---------------------------------------------------------------------------


def test_a_parent_whose_child_stays_is_blocked_even_when_another_child_leaves(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    parent = topic()
    _release(sm, "catalogue", parent, topic(code="1.1", name="Domain", parentCode="1"))
    _ingest(sm, "catalogue", topic(code="1.2", name="Range", parentCode="1"))  # kept
    diff = _diff(sm, _transfer(sm, admin), {"catalogue": [paper()]})
    assert _check(diff, "validation").level == "error"
    assert [i.key for i in diff.issues] == [ds("catalogue").key(parent)]
    # Validation refuses it first; ``_in_use`` must too, for any other user of the row.
    from lemely.reference_admin.release_diff import _in_use

    removed = [r for r in diff.rows if r.category == "removed"]
    with sm() as s:
        errors = _in_use(s, removed, skip=set(), deadline=None)
    assert [(row.key if row else None, i.message) for _, row, i in errors] == [
        (ds("catalogue").key(parent), "the topic still has child topics")
    ]


def test_a_locking_diff_does_not_excuse_a_staged_file_objects_lacks(
    sm: sessionmaker[Session], admin: uuid.UUID, corpus: FakeCorpusStore
) -> None:
    transfer = _transfer(sm, admin)
    _stage(sm, transfer, CORPUS_ROW["sha256"])
    rows: Any = {"corpus_files": [CORPUS_ROW]}
    assert _check(_diff(sm, transfer, rows), "corpus_files").level == "ok"  # unlocked: excused
    with sm.begin() as s:
        locked = compute_diff(s, rows=rows, transfer_id=transfer, lock=True, objects={})
    assert _check(locked, "corpus_files").level == "error"


def test_a_row_changed_before_its_lock_is_judged_as_locked(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    _release(sm, "grade_boundaries", A)
    dataset = REGISTRY["grade_boundaries"]
    state = dataset.state

    def changed_first(session: Session, keys: Any, *, lock: bool) -> Any:
        if lock:
            _set_max_mark(sm, A, 70)  # lands between the unlocked read and the lock
        return state(session, keys, lock=lock)

    monkeypatch.setattr(dataset, "state", changed_first)
    transfer = _transfer(sm, admin)
    with sm.begin() as s:
        diff = compute_diff(s, rows={"grade_boundaries": [A]}, transfer_id=transfer, lock=True)
    found = _category(diff, "grade_boundaries", A)
    assert found.category == "drift"
    assert found.live is not None and found.live.row["maxMark"] == 70


def _pinned() -> ReleaseDiff:
    row = DiffRow("grade_boundaries", {"k": 1}, "added", None, {"k": 1}, None)
    return ReleaseDiff(rows=[row], checks=[], drift_sha256=None, removals_sha256=None)


@pytest.mark.parametrize(
    "change", [{"note": "was rolled back or removed here before"}, {"category": "adopted"}]
)
def test_the_preview_hash_binds_each_rows_note_and_category(change: dict[str, Any]) -> None:
    import dataclasses

    base = _pinned()
    other = dataclasses.replace(base, rows=[dataclasses.replace(base.rows[0], **change)])

    def hashed(diff: ReleaseDiff) -> str:
        return preview_sha256(manifest_sha256="a" * 64, next_no=1, diff=diff, accept=Accept())

    assert hashed(base) != hashed(other)


def test_the_diff_stops_between_datasets_once_the_deadline_passes(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.reference_admin import deadline as deadline_module
    from lemely.reference_admin import release_diff

    clock = [0.0]
    monkeypatch.setattr(deadline_module, "now", lambda: clock[0])
    rows_of = release_diff._rows
    read: list[str] = []

    def slow(session: Session, dataset: Any, bundle: Any, *, lock: bool) -> list[DiffRow]:
        read.append(dataset)
        clock[0] += 10  # each dataset takes 10 s
        return rows_of(session, dataset, bundle, lock=lock)

    monkeypatch.setattr(release_diff, "_rows", slow)
    transfer = _transfer(sm, admin)
    bundle: Any = {"exam_dates": [exam_date()], "grade_boundaries": [A]}
    with sm() as s, pytest.raises(AdminError) as raised:
        compute_diff(
            s,
            rows=bundle,
            transfer_id=transfer,
            lock=False,
            deadline=deadline_module.Deadline.after(5),
        )
    assert (raised.value.code, raised.value.status) == ("busy_retry", 503)
    assert read == ["exam_dates"]


def _in_use_row_by_row(session: Session, removed: Sequence[DiffRow]) -> list[Any]:
    """The pre-batching ``_in_use``, kept to prove the batched one answers the same."""
    going = {(row.dataset, key_id(row.key)) for row in removed}
    errors: list[Any] = []
    for row in removed:
        d = cast("Any", REGISTRY[row.dataset])
        if not d.can_have_dependents(session, row.key):
            continue
        kind = d._kind(row.key)
        live = kind.fetch(session, row.key, lock=False)
        conflict = None if live is None else kind.dependents(session, live, row.key)
        if conflict is None:
            continue
        users = [key_id(r) for r in conflict.rows if key_id(r) != key_id(row.key)]
        if users and all((row.dataset, kid) in going for kid in users):
            continue
        errors.append((row.dataset, row.key, conflict.reason))
    return errors


def _batched(session: Session, removed: Sequence[DiffRow]) -> list[Any]:
    from lemely.reference_admin.release_diff import _in_use

    found = _in_use(session, removed, skip=set(), deadline=None)
    return [(dataset, row.key if row else None, i.message) for dataset, row, i in found]


def _removed(dataset: str, *rows: dict[str, Any]) -> list[DiffRow]:
    d = ds(dataset)
    return [DiffRow(d.id, d.key(r), "removed", None, None, None) for r in rows]


def test_batched_in_use_answers_what_row_by_row_did(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.reference_admin.datasets import _table, catalogue

    monkeypatch.setattr(_table, "_REFERENCERS", {})
    monkeypatch.setattr(_table, "_FETCH_CHUNK", 1)  # every chunk boundary is crossed
    monkeypatch.setattr(catalogue, "_CHILD_CHUNK", 1)
    labels = {
        "release_diff_more": "More records",
        "release_diff_users": "Users",
        "release_diff_topic_users": "Topic users",
    }
    monkeypatch.setattr(_table, "_DEPENDENT_LABELS", labels)
    p1, c1 = topic(), topic(code="1.1", name="Domain", parentCode="1")
    p2, c2 = topic(code="2", name="Sets"), topic(code="2.1", name="Union", parentCode="2")
    c2b = topic(code="2.2", name="Meet", parentCode="2")
    p3, c3 = topic(code="3", name="Lines"), topic(code="3.1", name="Slope", parentCode="3")
    lone, used = topic(code="4", name="Vectors"), topic(code="5", name="Matrices")
    c = component(paperNumber=3)
    _release(sm, "catalogue", p1, c1, p2, c2, c2b, p3, lone, used)
    _ingest(sm, "catalogue", c3)  # stays under p3
    _release(sm, "grade_boundaries", A, B, c)
    statements = [
        # A, B and C have users; A also has an earlier (alphabetically) user.
        "CREATE TABLE release_diff_users (threshold_id uuid "
        "REFERENCES component_thresholds (id) ON DELETE CASCADE)",
        "INSERT INTO release_diff_users SELECT id FROM component_thresholds",
        "CREATE TABLE release_diff_more (threshold_id uuid "
        "REFERENCES component_thresholds (id) ON DELETE CASCADE)",
        "INSERT INTO release_diff_more SELECT id FROM component_thresholds WHERE paper_number = 1",
        "CREATE TABLE release_diff_topic_users (topic_id uuid "
        "REFERENCES subject_topics (id) ON DELETE CASCADE)",
        "INSERT INTO release_diff_topic_users SELECT id FROM subject_topics WHERE code = '5'",
    ]
    with sm.begin() as s:
        for statement in statements:
            s.execute(sa.text(statement))
    try:
        removed = [
            *_removed("catalogue", p1, c1, p2, p3, lone, used, topic(code="9", name="Gone")),
            *_removed("grade_boundaries", A, B, c),
        ]
        with sm() as s:
            expected = _in_use_row_by_row(s, removed)
            assert _batched(s, removed) == expected
            # The conflicts themselves, child rows in order, match row by row.
            for dataset, rows in (
                ("catalogue", [p1, p2, p3, lone, used]),
                ("grade_boundaries", [A, B, c]),
            ):
                d = cast("Any", ds(dataset))
                kind = d._kind(rows[0])
                found = {}
                for row in rows:
                    live = kind.fetch(s, d.key(row), lock=False)
                    found[key_id(d.key(row))] = (live, d.key(row))
                one_by_one = {
                    kid: kind.dependents(s, live, key) for kid, (live, key) in found.items()
                }
                batched = kind.dependents_many(s, found)

                def facts(conflicts: Any) -> dict[str, Any]:
                    return {
                        kid: (f.code, f.rows, f.reason)
                        for kid, f in conflicts.items()
                        if f is not None
                    }

                assert facts(batched) == facts(one_by_one)
        named = [(d, k["code"] if d == "catalogue" else k["paperNumber"]) for d, k, _ in expected]
        assert named == [
            ("catalogue", "2"),
            ("catalogue", "3"),
            ("catalogue", "5"),
            ("grade_boundaries", 1),
            ("grade_boundaries", 2),
            ("grade_boundaries", 3),
        ]
        assert [reason for *_, reason in expected[2:4]] == [
            "Topic users still use this topic.",
            "More records still use this component.",
        ]
    finally:
        with sm.begin() as s:
            s.execute(
                sa.text(
                    "DROP TABLE release_diff_users, release_diff_more, release_diff_topic_users"
                )
            )


def test_batched_in_use_takes_few_statements_for_2000_rows(
    sm: sessionmaker[Session], engine: sa.Engine
) -> None:
    parents = [topic(code=str(n), name=f"T{n}") for n in range(1, 1001)]
    children = [topic(code=f"{n}.1", name=f"C{n}", parentCode=str(n)) for n in range(1, 1001)]
    lone = [topic(code=str(n), name=f"L{n}") for n in range(1001, 1501)]
    _release(sm, "catalogue", *parents, *children, *lone)
    # Parents 501-1000 keep their child: 500 errors, all in the second chunk.
    removed = _removed("catalogue", *lone, *children[:500], *parents)
    assert len(removed) == 2000
    statements: list[str] = []

    def count(*args: Any) -> None:
        statements.append(args[2])

    measured: dict[str, tuple[int, float]] = {}
    measured_answers: dict[str, list[Any]] = {}
    with sm() as s:
        for name, call in (("row_by_row", _in_use_row_by_row), ("batched", _batched)):
            statements.clear()
            event.listen(engine, "before_cursor_execute", count)
            started = time.perf_counter()
            answers = call(s, removed)
            measured[name] = (len(statements), time.perf_counter() - started)
            event.remove(engine, "before_cursor_execute", count)
            assert len(answers) == 500, name
            measured_answers[name] = answers
    assert measured_answers["batched"] == measured_answers["row_by_row"]
    print(f"\n_in_use 2000 removed rows: {measured}")  # noqa: T201 -- the measurement
    assert measured["batched"][0] <= 10


def test_dependents_lookups_stop_between_kinds_once_the_deadline_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lemely.reference_admin import deadline as deadline_module
    from lemely.reference_admin import release_diff

    clock = [0.0]
    monkeypatch.setattr(deadline_module, "now", lambda: clock[0])
    looked: list[str] = []

    class _Kind:
        def __init__(self, name: str) -> None:
            self.name = name

        def fetch_many(self, _session: Any, _keys: Any, *, lock: bool) -> dict[str, Any]:
            looked.append(self.name)
            clock[0] += 200
            return {}

        def dependents_many(self, _session: Any, _found: Any) -> dict[str, Any]:
            return {}

    kinds = {"catalogue": _Kind("catalogue"), "exam_dates": _Kind("exam_dates")}

    class _Table:
        def __init__(self, dataset: str) -> None:
            self.dataset = dataset

        def can_have_dependents(self, _session: Any, _key: Any) -> bool:
            return True

        def _kind(self, _key: Any) -> _Kind:
            return kinds[self.dataset]

    monkeypatch.setattr(release_diff, "_table", _Table)
    removed = [DiffRow(d, {"n": 1}, "removed", None, None, None) for d in kinds]  # type: ignore[arg-type]
    with pytest.raises(AdminError) as caught:
        release_diff._in_use(
            cast("Session", None),
            removed,
            skip=set(),
            deadline=deadline_module.Deadline.after(100),
        )
    assert (caught.value.code, caught.value.status) == ("busy_retry", 503)
    assert looked == ["catalogue"]
