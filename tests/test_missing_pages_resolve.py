"""Missing pages, lane C: the writer that binds a run's inputs and scheme (design v17 §§2.3, 6.1).

``bind_inputs_in`` is the first write of a claimed generation behind ``life.begin_fenced``: it
installs or reuses the upload's private scheme copy, points the generation at it and stores the
``input_revision`` every later fenced write is compared with. A mistake here marks a paper against a
stale or erased scheme, so each rule has a test that goes red without it.

The database tests run on a migrated database (the 0079 trigger is under test, so a ``create_all``
schema would not do): the pytest session's own ambient database, or the one ``LEMELY_DATABASE__URL``
names. The shared dev ``postgres`` is refused.
"""

from __future__ import annotations

import ast
import dataclasses
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker

from lemely.db import missing_pages_inputs as inputs
from lemely.db import missing_pages_lifecycle as life
from lemely.db import missing_pages_resolve as resolve
from lemely.db import scheme_retention as retention
from lemely.db.models.attempts import Upload
from lemely.db.models.missing_pages import MarkingGeneration, UploadSchemeVersion
from lemely.db.models.teacher_papers import TeacherPaper
from tests.ci_gate import require_or_fail_in_ci
from tests.marking_fixtures import wait_for_lock_waiters
from tests.mp_claim_support import (
    PAPER,
    POLICY,
    STAMP,
    StudentWorld,
    TeacherWorld,
    in_thread,
    join,
    progress,
)
from tests.mp_s5_support import gen_row, paper_row, set_switches, upload_row

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.orm import Session

SCHEME: dict[str, Any] = {"questions": [{"id": "q1", "marks": 2}, {"id": "q2", "marks": 3}]}
SCHEME_SHA = "ec6b8b9aff44b06ce0545933ec2059dc8b9097a24d36cbf2bc2c160ff9dde45f"
CROPS = [{"page": 0, "rotation": 0}, {"page": 1, "rotation": 90}]
SOURCE = "pdf-sha256:" + "c" * 64
GOLDEN_SOURCE_REVISION = "sr1:5639740ba9e641a228306b38a5f893d6f7735e0a1b2ab01af8c3a0fe2d258461"
LONG_AGO = timedelta(days=31)


# --- the database ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def sm() -> Iterator[sessionmaker[Session]]:
    """A sessionmaker on the migrated ambient database (never the shared dev ``postgres``)."""
    from lemely.runtime.config import load_settings
    from tests.ambient_database import is_shared_dev_database

    url = load_settings().database.url
    if is_shared_dev_database(url):
        pytest.fail("refusing the shared dev database: point LEMELY_DATABASE__URL at a lane DB")
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            guarded = conn.execute(
                sa.text(
                    "SELECT count(*) FROM pg_trigger "
                    "WHERE tgname = 'trg_marking_generations_refuse_erased_scheme'"
                )
            ).scalar_one()
    except OperationalError:
        engine.dispose()
        require_or_fail_in_ci(False, "local Postgres not reachable")
        return
    assert guarded == 1, "the database is not migrated to 0079 (the erased-scheme trigger)"
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def _clean(sm: sessionmaker[Session]) -> None:
    """Empty the feature tables (the erase job sweeps every copy) and open both switches."""
    with sm.begin() as session:
        session.execute(
            sa.text(
                "TRUNCATE publish_receipts, result_publications, marking_generations, "
                "upload_scheme_versions, feature_switches"
            )
        )
    set_switches(sm)


# --- builders -------------------------------------------------------------------------------------


def _resolved(**over: Any) -> resolve.ResolvedScheme:
    values: dict[str, Any] = {
        "source_kind": "model_parse",
        "source_digest": SOURCE,
        "reader_version": "reader-3",
        "scheme": SCHEME,
        "scheme_format": "theory",
        "leaf_digest": "d" * 64,
        "map_hash": "e" * 64,
    }
    values.update(over)
    return resolve.ResolvedScheme(**values)


def _student(sm: sessionmaker[Session]) -> StudentWorld:
    world = StudentWorld(sm)
    with sm.begin() as session:
        session.execute(
            sa.update(Upload)
            .where(Upload.id == world.upload)
            .values(byte_size=1234, page_crops=CROPS, page_count=2)
        )
    return world


def _teacher(sm: sessionmaker[Session], **fields: Any) -> TeacherWorld:
    world = TeacherWorld(sm, stamp=STAMP)
    if fields:
        with sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper).where(TeacherPaper.id == world.paper).values(**fields)
            )
    return world


def _record(sm: sessionmaker[Session], world: StudentWorld | TeacherWorld) -> Upload | TeacherPaper:
    if isinstance(world, StudentWorld):
        return upload_row(sm, world.upload)
    return paper_row(sm, world.paper)


def _claim_identity(
    sm: sessionmaker[Session], world: StudentWorld | TeacherWorld, paper: str | None = PAPER
) -> str:
    return life.make_claim_identity(inputs.photos_of(_record(sm, world)), paper)


def _claimed(
    sm: sessionmaker[Session],
    world: StudentWorld | TeacherWorld,
    *,
    number: int = 1,
    lane: str = "main",
    paper: str | None = PAPER,
    **extra: Any,
) -> tuple[uuid.UUID, uuid.UUID]:
    """An acquired ``claimed`` generation on the record's current photos: (id, lease token)."""
    token = uuid.uuid4()
    extra.setdefault("acquired_ago", timedelta(seconds=1))
    gid = world.claim_row(
        number=number,
        lane=lane,
        claim=_claim_identity(sm, world, paper),
        lease_token=token,
        **extra,
    )
    return gid, token


def _bind(
    sm: sessionmaker[Session],
    gid: uuid.UUID,
    token: uuid.UUID | None,
    resolved: resolve.ResolvedScheme | None = None,
    *,
    inputs_of: Callable[[Upload | TeacherPaper], life.CurrentInputs] = inputs.current_inputs,
) -> resolve.Bound | resolve.Ended:
    with sm.begin() as session:
        return resolve.bind_inputs_in(
            session,
            generation_id=gid,
            lease_token=token,  # type: ignore[arg-type]
            resolved=resolved or _resolved(),
            inputs_of=inputs_of,
            policy=POLICY,
        )


def _bound(out: resolve.Bound | resolve.Ended) -> resolve.Bound:
    assert isinstance(out, resolve.Bound), out
    return out


def _versions(sm: sessionmaker[Session], upload: uuid.UUID) -> list[UploadSchemeVersion]:
    with sm() as session:
        return list(
            session.scalars(
                sa.select(UploadSchemeVersion)
                .where(UploadSchemeVersion.upload_id == upload)
                .order_by(UploadSchemeVersion.version)
            )
        )


def _install(
    sm: sessionmaker[Session],
    world: StudentWorld,
    resolved: resolve.ResolvedScheme,
    *,
    number: int = 1,
    paper: str | None = PAPER,
    unused_since: datetime | None = None,
    scheme: dict[str, Any] | None = SCHEME,
    retired_at: datetime | None = None,
    sha: str = SCHEME_SHA,
    kind: str | None = None,
    identity: str | None = None,
) -> uuid.UUID:
    """A stored copy that matches ``resolved`` for the record's photos, unless overridden."""
    with sm.begin() as session:
        row = UploadSchemeVersion(
            upload_id=world.upload,
            version=number,
            source_kind=kind or resolved.source_kind,
            source_revision=resolved.source_revision,
            input_identity=identity or _claim_identity(sm, world, paper),
            scheme_sha256=sha,
            scheme=sa.null() if scheme is None else scheme,
            retired_at=retired_at,
            unused_since=unused_since,
            created_at=datetime.now(UTC) - 2 * LONG_AGO,
        )
        session.add(row)
        session.flush()
        return row.id


def _columns(row: Any) -> dict[str, Any]:
    return {attr.key: getattr(row, attr.key) for attr in sa.inspect(type(row)).column_attrs}


def _end(sm: sessionmaker[Session], gid: uuid.UUID, *, mark_unused: bool = True) -> None:
    """End a generation the way a drain does: clear it, then start its copy's clock."""
    with sm.begin() as session:
        pointer = session.execute(
            sa.select(MarkingGeneration.scheme_version_id).where(MarkingGeneration.id == gid)
        ).scalar_one()
        life.clear_generation(session, gid, state="failed", reason="worker_lost")
        if mark_unused and pointer is not None:
            retention.mark_unused(session, [pointer])


def _snapshot(sm: sessionmaker[Session], world: StudentWorld | TeacherWorld, gid: uuid.UUID) -> Any:
    """Every row the writer may touch, whole: equal before and after means nothing was written."""
    with sm() as session:
        versions = [
            _columns(v)
            for v in session.scalars(
                sa.select(UploadSchemeVersion).order_by(UploadSchemeVersion.created_at)
            )
        ]
    return (_columns(gen_row(sm, gid)), versions, _columns(_record(sm, world)))


def _reconciled(sm: sessionmaker[Session]) -> retention.ClockRepairs:
    with sm.begin() as session:
        return retention.reconcile_clocks(session)


# --- the pure parts: the source revision and the resolved scheme ----------------------------------


def test_the_source_revision_recipe_is_frozen() -> None:
    assert resolve.make_source_revision(SOURCE, "reader-3") == GOLDEN_SOURCE_REVISION
    assert _resolved().source_revision == GOLDEN_SOURCE_REVISION
    assert _resolved().scheme_sha256 == SCHEME_SHA == inputs.canonical_digest(SCHEME)


def test_a_reader_upgrade_changes_the_source_revision() -> None:
    """Owner decision E: a copy read by an older reader is read again, so it is never a match."""
    assert resolve.make_source_revision(SOURCE, "reader-4") != resolve.make_source_revision(
        SOURCE, "reader-3"
    )
    assert resolve.make_source_revision(SOURCE + "x", "reader-3") != GOLDEN_SOURCE_REVISION


def test_the_reader_version_is_built_from_the_real_prompt_version_and_the_model() -> None:
    from lemely.io.prompts import mark_scheme_parsing

    reader = resolve.scheme_reader_version("model-a")
    assert reader == f"mark_scheme_parsing:{mark_scheme_parsing.VERSION}:model-a"
    assert resolve.scheme_reader_version("model-b") != reader
    with pytest.raises(ValueError):
        resolve.scheme_reader_version("")


def test_a_bumped_prompt_version_changes_the_source_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lemely.io.prompts import mark_scheme_parsing

    before = resolve.make_source_revision(SOURCE, resolve.scheme_reader_version("model-a"))
    monkeypatch.setattr(mark_scheme_parsing, "VERSION", mark_scheme_parsing.VERSION + ".1")
    after = resolve.make_source_revision(SOURCE, resolve.scheme_reader_version("model-a"))
    assert after != before


def test_the_parts_of_a_source_revision_cannot_shift_into_each_other() -> None:
    assert resolve.make_source_revision("ab", "c") != resolve.make_source_revision("a", "bc")


@pytest.mark.parametrize(
    "bad",
    [
        {"source_kind": "guess"},
        {"source_kind": ""},
        {"source_digest": ""},
        {"reader_version": ""},
        {"scheme_format": "essay"},
        {"scheme": {}},
        {"scheme": {"questions": float("nan")}},
        {"leaf_digest": ""},
        {"map_hash": ""},
    ],
    ids=["kind", "no-kind", "no-source", "no-reader", "format", "empty", "nan", "leaf", "map"],
)
def test_a_resolved_scheme_refuses_a_value_the_database_could_not_hold(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _resolved(**bad)


def test_a_resolved_scheme_is_frozen() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        _resolved().reader_version = "other"  # type: ignore[misc]


# --- a student's first bind -----------------------------------------------------------------------


def test_a_fresh_upload_installs_version_one_and_binds_the_generation(
    sm: sessionmaker[Session],
) -> None:
    world = _student(sm)
    gid, token = _claimed(sm, world)
    resolved = _resolved()
    out = _bound(_bind(sm, gid, token, resolved))

    (version,) = _versions(sm, world.upload)
    assert (version.version, version.retired_at, version.unused_since) == (1, None, None)
    assert version.source_kind == "model_parse"
    assert version.source_revision == resolved.source_revision
    assert version.input_identity == _claim_identity(sm, world)
    assert version.scheme_sha256 == SCHEME_SHA
    assert version.scheme == SCHEME

    row = gen_row(sm, gid)
    photos = inputs.photos_of(upload_row(sm, world.upload))
    expected = inputs.input_revision(
        photos=photos, authority_id=version.id, authority_sha256=SCHEME_SHA
    )
    assert (out.generation_id, out.scheme_version_id, out.reused) == (gid, version.id, False)
    assert row.scheme_version_id == version.id
    assert row.input_revision == expected == out.input_revision
    assert row.state == "claimed"
    assert row.resolved_inputs == {
        "photos": photos,
        "confirmed_paper": PAPER,
        "authority": str(version.id),
        "scheme_version_id": str(version.id),
        "source_kind": "model_parse",
        "source_digest": SOURCE,
        "source_revision": resolved.source_revision,
        "reader_version": "reader-3",
        "scheme_sha256": SCHEME_SHA,
        "scheme_format": "theory",
        "leaf_digest": "d" * 64,
        "map_hash": "e" * 64,
        "reused": False,
    }
    assert _reconciled(sm) == retention.ClockRepairs(0, 0)


def test_the_stored_revision_is_the_one_inputs_of_reports(sm: sessionmaker[Session]) -> None:
    """Invariant 5: after the bind, every fenced write compares equal to what was stored."""
    world = _student(sm)
    gid, token = _claimed(sm, world)
    _bind(sm, gid, token)
    with sm() as session:
        record = session.get(Upload, world.upload)
        assert record is not None
        assert inputs.current_inputs(record).revision == gen_row(sm, gid).input_revision
    with sm.begin() as session:  # and the fence now judges the bound generation on it
        life.begin_fenced(
            session,
            generation_id=gid,
            lease_token=token,
            inputs_of=inputs.current_inputs,
            policy=POLICY,
        )


def test_a_student_bind_writes_nothing_to_the_upload(sm: sessionmaker[Session]) -> None:
    world = _student(sm)
    gid, token = _claimed(sm, world)
    before = _columns(upload_row(sm, world.upload))
    _bind(sm, gid, token)
    assert _columns(upload_row(sm, world.upload)) == before


def test_a_second_bind_of_a_bound_generation_is_refused_and_writes_nothing(
    sm: sessionmaker[Session],
) -> None:
    world = _student(sm)
    gid, token = _claimed(sm, world)
    _bind(sm, gid, token)
    before = _snapshot(sm, world, gid)
    with pytest.raises(resolve.AlreadyBoundError):
        _bind(sm, gid, token)
    with pytest.raises(resolve.AlreadyBoundError):
        _bind(sm, gid, token, _resolved(reader_version="reader-4"))
    assert _snapshot(sm, world, gid) == before  # the refused calls rolled back whole


# --- reuse ----------------------------------------------------------------------------------------


def _rerun(
    sm: sessionmaker[Session],
    world: StudentWorld,
    first: uuid.UUID,
    resolved: resolve.ResolvedScheme | None = None,
    *,
    paper: str | None = PAPER,
    number: int = 2,
) -> tuple[uuid.UUID, resolve.Bound | resolve.Ended]:
    """End generation ``first`` (clock started) and bind the next one on the same photos."""
    _end(sm, first)
    gid, token = _claimed(sm, world, number=number, paper=paper)
    return gid, _bind(sm, gid, token, resolved)


def test_a_rerun_with_the_same_source_reuses_the_copy_and_clears_its_clock(
    sm: sessionmaker[Session],
) -> None:
    world = _student(sm)
    first, token = _claimed(sm, world)
    one = _bound(_bind(sm, first, token))
    gid, out = _rerun(sm, world, first)
    out = _bound(out)

    (version,) = _versions(sm, world.upload)  # no new row
    assert version.id == one.scheme_version_id
    assert out.scheme_version_id == version.id and out.reused is True
    assert version.unused_since is None  # the clock the first run's end started is cleared
    assert out.input_revision == one.input_revision  # the same authority, so the same revision
    assert gen_row(sm, gid).scheme_version_id == version.id
    assert gen_row(sm, gid).resolved_inputs["reused"] is True  # type: ignore[index]
    assert _reconciled(sm) == retention.ClockRepairs(0, 0)


def test_the_first_runs_end_did_start_the_clock_this_proves_the_reuse_cleared_it(
    sm: sessionmaker[Session],
) -> None:
    world = _student(sm)
    first, token = _claimed(sm, world)
    _bind(sm, first, token)
    _end(sm, first)
    (version,) = _versions(sm, world.upload)
    assert version.unused_since is not None


def test_a_reader_upgrade_does_not_reuse_the_saved_copy(sm: sessionmaker[Session]) -> None:
    """Owner decision E: new reader, same source bytes: the copy is read again, never reused."""
    world = _student(sm)
    first, token = _claimed(sm, world)
    one = _bound(_bind(sm, first, token, _resolved(reader_version="reader-3")))
    gid, out = _rerun(sm, world, first, _resolved(reader_version="reader-4"))
    two = _bound(out)

    v1, v2 = _versions(sm, world.upload)
    assert two.reused is False
    assert (v1.id, v1.version) == (one.scheme_version_id, 1)
    assert (v2.id, v2.version) == (two.scheme_version_id, 2)
    assert v1.retired_at is not None and v2.retired_at is None  # one live copy, the old retired
    assert v1.unused_since is not None  # nothing uses the old copy: its thirty days run
    assert v2.source_revision != v1.source_revision
    assert gen_row(sm, gid).scheme_version_id == v2.id
    assert two.input_revision != one.input_revision  # a draft of the old reading cannot publish
    assert _reconciled(sm) == retention.ClockRepairs(0, 0)


def test_a_prompt_version_bump_is_not_a_reuse_but_an_unchanged_one_is(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader id is the real constant: bump it and the saved copy is read again; leave it and
    the copy is reused. Both on the same source bytes."""
    from lemely.io.prompts import mark_scheme_parsing

    def resolved() -> resolve.ResolvedScheme:
        return _resolved(reader_version=resolve.scheme_reader_version("model-a"))

    world = _student(sm)
    first, token = _claimed(sm, world)
    one = _bound(_bind(sm, first, token, resolved()))
    second, out = _rerun(sm, world, first, resolved())  # nothing changed: reused
    assert _bound(out).reused is True
    monkeypatch.setattr(mark_scheme_parsing, "VERSION", mark_scheme_parsing.VERSION + ".1")
    _, out = _rerun(sm, world, second, resolved(), number=3)  # the reader was improved: read again
    three = _bound(out)
    assert three.reused is False and three.scheme_version_id != one.scheme_version_id
    assert len(_versions(sm, world.upload)) == 2


def test_new_source_bytes_retire_the_old_copy_and_install_the_next_version(
    sm: sessionmaker[Session],
) -> None:
    world = _student(sm)
    first, token = _claimed(sm, world)
    one = _bound(_bind(sm, first, token))
    other = _resolved(source_digest="pdf-sha256:" + "f" * 64, scheme={"questions": [{"id": "x"}]})
    _, out = _rerun(sm, world, first, other)
    two = _bound(out)
    v1, v2 = _versions(sm, world.upload)
    assert (v1.id, v2.id) == (one.scheme_version_id, two.scheme_version_id)
    assert v1.retired_at is not None and v2.retired_at is None
    assert v2.scheme == {"questions": [{"id": "x"}]}
    live = [v for v in _versions(sm, world.upload) if v.retired_at is None]
    assert len(live) == 1


def test_another_confirmed_paper_is_not_a_match(sm: sessionmaker[Session]) -> None:
    """The copy is stored with the claim's identity (photos and confirmed paper); it must match."""
    world = _student(sm)
    first, token = _claimed(sm, world, paper=PAPER)
    _bind(sm, first, token)
    _, out = _rerun(sm, world, first, paper="caie:0580:4:2:s:2024")
    assert _bound(out).reused is False
    assert len(_versions(sm, world.upload)) == 2


def test_the_same_bytes_from_another_kind_of_source_are_not_a_match(
    sm: sessionmaker[Session],
) -> None:
    world = _student(sm)
    resolved = _resolved()
    _install(sm, world, resolved, kind="corpus")  # same revision and identity, other kind
    gid, token = _claimed(sm, world)
    out = _bound(_bind(sm, gid, token, resolved))
    assert out.reused is False
    assert [v.source_kind for v in _versions(sm, world.upload)] == ["corpus", "model_parse"]


def test_a_copy_whose_stored_digest_differs_is_not_reused(sm: sessionmaker[Session]) -> None:
    """Same source revision, kind and identity, but not the scheme in hand: never trusted."""
    world = _student(sm)
    resolved = _resolved()
    stale = _install(sm, world, resolved, sha="f" * 64, scheme={"questions": []})
    gid, token = _claimed(sm, world)
    out = _bound(_bind(sm, gid, token, resolved))
    assert out.reused is False and out.scheme_version_id != stale
    old, new = _versions(sm, world.upload)
    assert old.retired_at is not None and new.scheme == SCHEME
    assert old.unused_since is not None  # retiring a copy nothing uses starts its thirty days
    assert gen_row(sm, gid).scheme_version_id == new.id


def test_a_copy_of_another_student_is_never_reused(sm: sessionmaker[Session]) -> None:
    """Even a copy of another upload stored with this very identity (forged: the real ones differ
    by record and tenant) is out of reach: the find is scoped to the upload."""
    resolved = _resolved()
    mine, theirs = _student(sm), _student(sm)
    foreign = _install(
        sm,
        theirs,
        resolved,
        identity=_claim_identity(sm, mine),
        unused_since=datetime.now(UTC) - timedelta(days=3),
    )
    gid, token = _claimed(sm, mine)
    out = _bound(_bind(sm, gid, token, resolved))
    assert out.reused is False and out.scheme_version_id != foreign
    (their_version,) = _versions(sm, theirs.upload)
    (my_version,) = _versions(sm, mine.upload)
    assert (their_version.id, my_version.id) == (foreign, out.scheme_version_id)
    assert their_version.retired_at is None and their_version.unused_since is not None  # untouched
    assert my_version.upload_id == mine.upload


def test_two_students_with_the_same_scheme_each_get_their_own_copy(
    sm: sessionmaker[Session],
) -> None:
    resolved = _resolved()
    first, second = _student(sm), _student(sm)
    gid_one, token_one = _claimed(sm, first)
    gid_two, token_two = _claimed(sm, second)
    one = _bound(_bind(sm, gid_one, token_one, resolved))
    two = _bound(_bind(sm, gid_two, token_two, resolved))
    assert one.reused is two.reused is False
    assert one.scheme_version_id != two.scheme_version_id
    assert one.input_revision != two.input_revision


@pytest.mark.parametrize(
    "state",
    ["erased", "retired"],
)
def test_an_erased_or_retired_copy_is_never_reused(sm: sessionmaker[Session], state: str) -> None:
    world = _student(sm)
    resolved = _resolved()
    gone = datetime.now(UTC) - timedelta(days=1)
    old = _install(
        sm,
        world,
        resolved,
        scheme=None if state == "erased" else SCHEME,
        retired_at=gone,
    )
    gid, token = _claimed(sm, world)
    out = _bound(_bind(sm, gid, token, resolved))
    assert out.reused is False and out.scheme_version_id != old
    assert gen_row(sm, gid).scheme_version_id == out.scheme_version_id
    old_row, new_row = _versions(sm, world.upload)
    assert (old_row.id, new_row.version) == (old, 2)
    assert (old_row.scheme is None) == (state == "erased")  # the old copy is left as it was


# --- the erase race -------------------------------------------------------------------------------


def test_a_copy_erased_between_the_find_and_the_write_goes_to_a_fresh_copy(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window the trigger of migration 0079 closes: the find returned a copy, then it was
    emptied. The write is refused, the savepoint rolls it back, and a fresh copy is stored."""
    world = _student(sm)
    resolved = _resolved()
    old = _install(sm, world, resolved, unused_since=datetime.now(UTC) - LONG_AGO)
    real_find = resolve.find_reusable_scheme

    def find_then_erase(session: Session, *args: Any, **kwargs: Any) -> Any:
        found = real_find(session, *args, **kwargs)
        assert found is not None and found.id == old  # the copy was a valid hit when found
        session.execute(
            sa.text(
                "UPDATE upload_scheme_versions SET scheme = NULL, retired_at = now() WHERE id = :v"
            ),
            {"v": old},
        )
        return found

    monkeypatch.setattr(resolve, "find_reusable_scheme", find_then_erase)
    gid, token = _claimed(sm, world)
    out = _bound(_bind(sm, gid, token, resolved))

    assert out.reused is False and out.scheme_version_id != old
    erased, fresh = _versions(sm, world.upload)
    assert erased.id == old and erased.scheme is None
    assert (fresh.version, fresh.scheme, fresh.retired_at) == (2, SCHEME, None)
    row = gen_row(sm, gid)
    assert row.scheme_version_id == fresh.id  # never the erased copy
    assert row.input_revision == out.input_revision
    with sm() as session:
        assert (
            session.execute(
                sa.text(
                    "SELECT count(*) FROM marking_generations g JOIN upload_scheme_versions v "
                    "ON v.id = g.scheme_version_id WHERE v.scheme IS NULL"
                )
            ).scalar_one()
            == 0
        )


def test_the_guard_trigger_refusal_is_translated_and_leaves_the_session_usable(
    sm: sessionmaker[Session],
) -> None:
    world = _student(sm)
    gid, _ = _claimed(sm, world)
    erased = _install(sm, world, _resolved(), scheme=None, retired_at=datetime.now(UTC))
    with sm.begin() as session:
        with pytest.raises(retention.SchemeErasedError):
            resolve._point_generation_at(session, gid, erased)
        # The savepoint absorbed the refusal: the transaction can go on.
        assert session.execute(sa.text("SELECT 1")).scalar_one() == 1
    assert gen_row(sm, gid).scheme_version_id is None


def test_a_refusal_that_is_not_the_erased_guard_passes_through_untranslated(
    sm: sessionmaker[Session],
) -> None:
    """A copy of another upload breaks the composite foreign key, which is a bug, not a race."""
    world, other = _student(sm), _student(sm)
    gid, _ = _claimed(sm, world)
    foreign = _install(sm, other, _resolved())
    with sm.begin() as session, pytest.raises(IntegrityError):  # as itself, not translated
        resolve._point_generation_at(session, gid, foreign)


def test_a_reuse_holds_its_copy_against_a_racing_erase(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The find takes the copy's lock: the erase job, run in the window before the generation is
    written, skips it. Without the lock it would erase a copy the writer is about to use."""
    world = _student(sm)
    resolved = _resolved()
    old = _install(sm, world, resolved, unused_since=datetime.now(UTC) - LONG_AGO)
    seen: list[int] = []
    real_point = resolve._point_generation_at

    def erase_first(session: Session, generation_id: uuid.UUID, version_id: uuid.UUID) -> None:
        with sm.begin() as other:  # the job, on its own connection, in the window
            seen.append(retention.erase_unused_schemes(other))
        real_point(session, generation_id, version_id)

    monkeypatch.setattr(resolve, "_point_generation_at", erase_first)
    gid, token = _claimed(sm, world)
    out = _bound(_bind(sm, gid, token, resolved))

    assert seen == [0]  # the job found the copy held and skipped it
    assert out.reused is True and out.scheme_version_id == old
    (version,) = _versions(sm, world.upload)
    assert version.scheme == SCHEME and version.unused_since is None
    assert gen_row(sm, gid).scheme_version_id == old


def test_an_erase_that_commits_first_is_not_reused_and_a_fresh_copy_is_stored(
    sm: sessionmaker[Session],
) -> None:
    """Two connections: the job holds the copy while it erases it; the writer waits, then misses."""
    world = _student(sm)
    resolved = _resolved()
    old = _install(sm, world, resolved, unused_since=datetime.now(UTC) - LONG_AGO)
    gid, token = _claimed(sm, world)
    job = sm()
    try:
        assert retention.erase_unused_schemes(job) == 1  # erased, not yet committed
        thread, box = in_thread(lambda: _bind(sm, gid, token, resolved))
        assert wait_for_lock_waiters(sm, 1)  # the writer is queued on the copy
        job.commit()
    finally:
        job.close()
    join(thread)
    out = _bound(box["value"])
    assert out.reused is False and out.scheme_version_id != old
    erased, fresh = _versions(sm, world.upload)
    assert erased.scheme is None and fresh.scheme == SCHEME
    assert gen_row(sm, gid).scheme_version_id == fresh.id


# --- a stale generation is never written ----------------------------------------------------------


def _stale_cases() -> dict[str, tuple[str, Callable[[sessionmaker[Session], Any, Any], None]]]:
    def wrong_token(sm: Any, world: Any, ctx: Any) -> None:
        ctx["token"] = uuid.uuid4()

    def no_token(sm: Any, world: Any, ctx: Any) -> None:
        ctx["token"] = None

    def photos_changed(sm: Any, world: Any, ctx: Any) -> None:
        with sm.begin() as session:
            session.execute(
                sa.update(Upload)
                .where(Upload.id == world.upload)
                .values(page_crops=list(reversed(CROPS)))
            )

    def scheme_ended(sm: Any, world: Any, ctx: Any) -> None:
        _end(sm, ctx["gid"], mark_unused=False)

    def switch_off(sm: Any, world: Any, ctx: Any) -> None:
        set_switches(sm, main=False, mcq=False, main_epoch=1, mcq_epoch=1)

    def epoch_moved(sm: Any, world: Any, ctx: Any) -> None:
        set_switches(sm, main_epoch=1)

    def lease_over(sm: Any, world: Any, ctx: Any) -> None:
        with sm.begin() as session:
            session.execute(
                sa.update(MarkingGeneration)
                .where(MarkingGeneration.id == ctx["gid"])
                .values(lease_expires_at=sa.func.clock_timestamp() - timedelta(seconds=1))
            )

    def attempt_moved(sm: Any, world: Any, ctx: Any) -> None:
        progress(sm, world.upload, attempt=1, owner_kind="student")

    def record_gone(sm: Any, world: Any, ctx: Any) -> None:
        world.delete()

    return {
        "token": ("token", wrong_token),
        "no-token": ("token", no_token),
        "inputs": ("inputs", photos_changed),
        "state": ("state", scheme_ended),
        "epoch-off": ("epoch", switch_off),
        "epoch": ("epoch", epoch_moved),
        "lease": ("lease", lease_over),
        "attempt": ("attempt", attempt_moved),
        "gone": ("gone", record_gone),
    }


@pytest.mark.parametrize("case", list(_stale_cases()))
def test_a_stale_generation_is_refused_and_nothing_is_written(
    sm: sessionmaker[Session], case: str
) -> None:
    reason, make_stale = _stale_cases()[case]
    world = _student(sm)
    gid, token = _claimed(sm, world)
    ctx: dict[str, Any] = {"gid": gid, "token": token}
    make_stale(sm, world, ctx)
    before = _snapshot(sm, world, gid)
    with pytest.raises(life.StaleGenerationError) as raised:
        _bind(sm, gid, ctx["token"], _resolved())
    assert raised.value.reason == reason
    assert _snapshot(sm, world, gid) == before
    assert _versions(sm, world.upload) == []  # no copy was installed for a refused run
    assert gen_row(sm, gid).scheme_version_id is None
    assert gen_row(sm, gid).input_revision is None


def test_a_stale_generation_does_not_retire_the_live_copy(sm: sessionmaker[Session]) -> None:
    world = _student(sm)
    live = _install(sm, world, _resolved(reader_version="reader-2"))
    gid, token = _claimed(sm, world)
    with sm.begin() as session:
        session.execute(
            sa.update(Upload)
            .where(Upload.id == world.upload)
            .values(page_crops=list(reversed(CROPS)))
        )
    with pytest.raises(life.StaleGenerationError):
        _bind(sm, gid, token, _resolved(reader_version="reader-4"))
    (version,) = _versions(sm, world.upload)
    assert version.id == live and version.retired_at is None and version.unused_since is None


def test_a_writer_whose_revision_disagrees_with_inputs_of_stores_nothing(
    sm: sessionmaker[Session],
) -> None:
    """Invariant 5: a bound generation must be judged on the revision it was stored with."""
    world = _student(sm)
    gid, token = _claimed(sm, world)

    def drifted(record: Upload | TeacherPaper) -> life.CurrentInputs:
        real = inputs.current_inputs(record)
        return life.CurrentInputs(photos=real.photos, revision=(real.revision or "") + "x")

    before = _snapshot(sm, world, gid)
    with pytest.raises(life.StaleGenerationError) as raised:
        _bind(sm, gid, token, inputs_of=drifted)
    assert raised.value.reason == "inputs"
    assert _snapshot(sm, world, gid) == before  # rolled back whole, the install included
    assert _versions(sm, world.upload) == []


# --- the format -----------------------------------------------------------------------------------


def test_an_unset_format_is_set_from_the_scheme(sm: sessionmaker[Session]) -> None:
    world = _student(sm)
    gid, token = _claimed(sm, world, format=None)
    _bind(sm, gid, token, _resolved(scheme_format="mcq"))
    assert gen_row(sm, gid).format == "mcq"


def test_a_scheme_of_another_format_ends_the_run_before_anything_is_stored(
    sm: sessionmaker[Session],
) -> None:
    world = _student(sm)
    gid, token = _claimed(sm, world, format="theory")
    out = _bind(sm, gid, token, _resolved(scheme_format="mcq"))
    assert out == resolve.Ended("format_mismatch")
    row = gen_row(sm, gid)
    assert (row.state, row.hold_reason) == ("failed", "format_mismatch")
    assert row.scheme_version_id is None and row.input_revision is None
    assert row.resolved_inputs is None
    assert _versions(sm, world.upload) == []


# --- teachers -------------------------------------------------------------------------------------


def test_a_teacher_main_run_sets_the_papers_scheme_once(sm: sessionmaker[Session]) -> None:
    world = _teacher(sm)
    gid, token = _claimed(sm, world)
    out = _bound(_bind(sm, gid, token))

    paper = paper_row(sm, world.paper)
    assert paper.mark_scheme_json == SCHEME
    row = gen_row(sm, gid)
    photos = inputs.photos_of(paper)
    expected = inputs.input_revision(
        photos=photos, authority_id=inputs.PAPER_AUTHORITY, authority_sha256=SCHEME_SHA
    )
    assert row.input_revision == expected == out.input_revision
    assert row.scheme_version_id is None and out.scheme_version_id is None
    assert row.resolved_inputs["authority"] == "paper"  # type: ignore[index]
    with sm() as session:  # the fence compares what inputs_of reports now
        record = session.get(TeacherPaper, world.paper)
        assert record is not None
        assert inputs.current_inputs(record).revision == expected


def test_a_teacher_main_write_does_not_move_the_papers_liveness_clock(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``updated_at`` is the main run's clock; the fence just set it, and a scheme write must not
    move it (the column's ``onupdate`` would, to the transaction's start)."""
    world = _teacher(sm)
    gid, token = _claimed(sm, world)
    fenced_at: list[datetime] = []
    real = life.begin_fenced

    def spy(session: Session, **kwargs: Any) -> Any:
        fenced = real(session, **kwargs)
        fenced_at.append(
            session.execute(
                sa.select(TeacherPaper.updated_at).where(TeacherPaper.id == world.paper)
            ).scalar_one()
        )
        return fenced

    monkeypatch.setattr(life, "begin_fenced", spy)
    _bind(sm, gid, token)
    assert paper_row(sm, world.paper).updated_at == fenced_at[0]


def test_a_teacher_main_run_with_the_same_scheme_leaves_it_alone(sm: sessionmaker[Session]) -> None:
    world = _teacher(sm, mark_scheme_json=SCHEME)
    gid, token = _claimed(sm, world)
    before = paper_row(sm, world.paper).mark_scheme_json
    _bound(_bind(sm, gid, token))
    assert paper_row(sm, world.paper).mark_scheme_json == before == SCHEME


def test_a_teacher_main_run_never_replaces_a_different_scheme(sm: sessionmaker[Session]) -> None:
    world = _teacher(sm, mark_scheme_json={"questions": [{"id": "other"}]})
    gid, token = _claimed(sm, world)
    out = _bind(sm, gid, token)
    assert out == resolve.Ended("scheme_changed")
    assert paper_row(sm, world.paper).mark_scheme_json == {"questions": [{"id": "other"}]}
    row = gen_row(sm, gid)
    assert (row.state, row.hold_reason) == ("failed", "scheme_changed")


def test_a_teacher_side_run_reads_the_stored_scheme_and_writes_nothing(
    sm: sessionmaker[Session],
) -> None:
    world = _teacher(sm, mark_scheme_json=SCHEME)
    gid, token = _claimed(sm, world, lane="side")
    before = _columns(paper_row(sm, world.paper))
    out = _bound(_bind(sm, gid, token))
    assert _columns(paper_row(sm, world.paper)) == before  # byte-identical, updated_at included
    assert out.scheme_version_id is None
    assert gen_row(sm, gid).input_revision == out.input_revision


def test_a_teacher_side_run_with_no_stored_scheme_ends_and_never_sets_one(
    sm: sessionmaker[Session],
) -> None:
    world = _teacher(sm)
    gid, token = _claimed(sm, world, lane="side")
    before = _columns(paper_row(sm, world.paper))
    out = _bind(sm, gid, token)
    assert out == resolve.Ended("scheme_unavailable")
    assert _columns(paper_row(sm, world.paper)) == before
    assert paper_row(sm, world.paper).mark_scheme_json is None
    row = gen_row(sm, gid)
    assert (row.state, row.hold_reason) == ("failed", "scheme_unavailable")


def test_a_teacher_side_run_never_replaces_a_scheme_that_changed(sm: sessionmaker[Session]) -> None:
    world = _teacher(sm, mark_scheme_json={"questions": [{"id": "regraded"}]})
    gid, token = _claimed(sm, world, lane="side")
    before = _columns(paper_row(sm, world.paper))
    assert _bind(sm, gid, token) == resolve.Ended("scheme_changed")
    assert _columns(paper_row(sm, world.paper)) == before


def test_a_teacher_stale_stamp_is_refused_and_the_scheme_is_not_set(
    sm: sessionmaker[Session],
) -> None:
    world = _teacher(sm)
    gid, token = _claimed(sm, world)
    with sm.begin() as session:  # an ordinary run took the paper over
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == world.paper)
            .values(run_started_at=STAMP + timedelta(seconds=5))
        )
    before = _columns(paper_row(sm, world.paper))
    with pytest.raises(life.StaleGenerationError) as raised:
        _bind(sm, gid, token)
    assert raised.value.reason == "stamp"
    assert _columns(paper_row(sm, world.paper)) == before
    assert paper_row(sm, world.paper).mark_scheme_json is None


# --- no other writer ------------------------------------------------------------------------------


def test_only_this_module_installs_a_scheme_copy_or_points_a_generation_at_one() -> None:
    """Invariant 1: every ``UploadSchemeVersion`` insert and ``scheme_version_id`` write goes
    through ``bind_inputs_in``, behind the fence. A planted writer anywhere else is red."""
    root = Path(resolve.__file__).resolve().parents[1]  # the lemely package
    allowed = {Path(resolve.__file__).resolve()}
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path in allowed or "migrations" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = _writes_scheme(node)
            if name:
                offenders.append(f"{path.relative_to(root)}:{node.lineno}: {name}")  # type: ignore[attr-defined]
    assert offenders == []


_RAW_WRITE = re.compile(
    r"INSERT\s+INTO\s+upload_scheme_versions|\bSET\b[^;]*\bscheme_version_id\s*=", re.IGNORECASE
)


def _writes_scheme(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        func = node.func
        called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if called == "UploadSchemeVersion":
            return "UploadSchemeVersion(...)"
        if any(k.arg == "scheme_version_id" for k in node.keywords):
            return "scheme_version_id=..."
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Attribute) and target.attr == "scheme_version_id":
                return ".scheme_version_id = ..."
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _RAW_WRITE.search(node.value)
    ):
        return "raw SQL write"
    return None


def test_the_source_scan_sees_a_planted_writer() -> None:
    planted = ast.parse(
        "def f(session, gid):\n"
        "    session.add(UploadSchemeVersion(upload_id=1))\n"
        "    session.execute(update(G).values(scheme_version_id=2))\n"
        "    generation.scheme_version_id = 3\n"
        "    session.execute(text('UPDATE marking_generations SET scheme_version_id = :v'))\n"
    )
    found = [n for n in ast.walk(planted) if _writes_scheme(n)]
    assert len(found) == 4
