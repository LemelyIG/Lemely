"""Missing pages, lane B: the photos identity and ``inputs_of`` (design v17 §§2.2, 2.3, 4.1, 6.1).

``photos_of`` names what a person consented to: tenant, record, scan key, size, crops and page
count, all read from database rows. ``current_inputs`` is the ``inputs_of`` the claim, the fence
and the worker share. Each rule has a test that goes red without it: the pure tests build rows in
memory, the database tests build them in a throwaway database and drive the real claim and fence.
"""

from __future__ import annotations

import ast
import copy
import re
import socket
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa

from lemely.db import missing_pages_claim as mpc
from lemely.db import missing_pages_inputs as inputs
from lemely.db import missing_pages_lifecycle as life
from lemely.db import missing_pages_repo as repo
from lemely.db.models.attempts import Upload
from lemely.db.models.missing_pages import UploadSchemeVersion
from lemely.db.models.teacher_papers import TeacherPaper
from tests.mp_claim_support import (
    PAPER,
    POLICY,
    STAMP,
    StudentWorld,
    TeacherWorld,
    no_reservation,
)
from tests.mp_s5_support import generation, paper_row, set_switches, throwaway_database, upload_row

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

SCHEME = {"questions": [{"id": "q1", "marks": 2}]}
CROPS = [{"page": 0, "rotation": 0}, {"page": 1, "rotation": 90}]

# Pinned, derived outside the code under test from the recipe in the module docstring. A red run
# here means the recipe changed, and every live claim identity would change with it.
GOLDEN_UPLOAD_PHOTOS = "mp1:9eb3aefe5a39d38f2aa92c190f73318c230f874b3418798f44384ba71a5b01c4"
GOLDEN_PAPER_PHOTOS = "mp1:f4f9c6ea5b41d7cbb0667fb6a15c5b90ce4a713d70738ca9e9cb5eec339c9c5f"
GOLDEN_UPLOAD_REVISION = "mr1:6261125543b5efae3421e52646240f7e25cfa796367fe1a910ce77619d649ac9"
GOLDEN_PAPER_REVISION = "mr1:c4b9941da7b342c3c292ca5671eb436496491662b0613d088c2f4681dc63fb4e"


def _uid(n: int) -> uuid.UUID:
    return uuid.UUID(int=n)


def _upload(**over: Any) -> Upload:
    """An upload row in memory (never added to a session): a fixed one, with fields to override."""
    values: dict[str, Any] = {
        "id": _uid(1),
        "user_id": _uid(2),
        "storage_path": f"uploads/{_uid(2)}/{_uid(1).hex}/scan.pdf",
        "byte_size": 123456,
        "page_crops": copy.deepcopy(CROPS),
        "page_count": 2,
    }
    values.update(over)
    return Upload(**values)


def _paper(**over: Any) -> TeacherPaper:
    values: dict[str, Any] = {
        "id": _uid(4),
        "uploaded_by": _uid(5),
        "storage_path": f"teacher/{_uid(5)}/{_uid(4).hex}/scan.pdf",
    }
    values.update(over)
    return TeacherPaper(**values)


# --- the identity: shape, golden, determinism ---------------------------------------------------


def test_the_recipe_is_frozen() -> None:
    assert inputs.photos_of(_upload()) == GOLDEN_UPLOAD_PHOTOS
    assert inputs.photos_of(_paper()) == GOLDEN_PAPER_PHOTOS
    assert (
        inputs.input_revision(
            photos=GOLDEN_UPLOAD_PHOTOS, authority_id=_uid(3), authority_sha256="a" * 64
        )
        == GOLDEN_UPLOAD_REVISION
    )
    paper = _paper(mark_scheme_json=SCHEME)
    assert inputs.revision_of(paper) == GOLDEN_PAPER_REVISION


def test_the_shape_is_fixed_and_never_holds_the_claim_separator() -> None:
    for record in (_upload(), _paper(), _upload(storage_path="uploads/a\nb/scan.pdf")):
        photos = inputs.photos_of(record)
        assert re.fullmatch(r"mp1:[0-9a-f]{64}", photos)
        assert "\n" not in photos
        life.make_claim_identity(photos, PAPER)  # joins on a newline; refuses one inside a part


def test_the_same_row_gives_the_same_value_every_time() -> None:
    assert inputs.photos_of(_upload()) == inputs.photos_of(_upload())
    twin = _upload(page_crops=[dict(reversed(list(c.items()))) for c in CROPS])
    assert inputs.photos_of(twin) == inputs.photos_of(
        _upload()
    )  # key order inside a crop is not a change


def test_it_leaves_the_row_alone() -> None:
    record = _upload()
    before = copy.deepcopy(record.page_crops)
    inputs.photos_of(record)
    assert record.page_crops == before


# --- the identity changes if and only if a listed field changes -----------------------------------

CHANGES: dict[str, dict[str, Any]] = {
    "tenant": {"user_id": _uid(99)},
    "record": {"id": _uid(98)},
    "key, same size": {"storage_path": "uploads/other/key/scan.pdf"},
    "size": {"byte_size": 123457},
    "size dropped": {"byte_size": None},
    "size zero is not unknown": {"byte_size": 0},
    "crops reordered": {"page_crops": list(reversed(CROPS))},
    "crop edited": {"page_crops": [CROPS[0], {"page": 1, "rotation": 180}]},
    "page added": {"page_crops": [*CROPS, {"page": 2, "rotation": 0}], "page_count": 3},
    "page removed": {"page_crops": CROPS[:1], "page_count": 1},
    "page added to the crops only": {"page_crops": [*CROPS, {"page": 2, "rotation": 0}]},
    "page count only": {"page_count": 3},
    "no crops": {"page_crops": None, "page_count": None},
}


@pytest.mark.parametrize("change", CHANGES, ids=list(CHANGES))
def test_an_upload_photos_identity_follows_each_listed_field(change: str) -> None:
    assert inputs.photos_of(_upload(**CHANGES[change])) != inputs.photos_of(_upload())


PAPER_CHANGES: dict[str, dict[str, Any]] = {
    "tenant": {"uploaded_by": _uid(99)},
    "record": {"id": _uid(98)},
    "key, same size": {"storage_path": "teacher/other/key/scan.pdf"},
    "size": {"byte_size": 5},
    "crops dropped": {"page_crops": None},
    "crops reordered": {"page_crops": list(reversed(CROPS))},
    "page removed": {"page_crops": CROPS[:1]},
    "page added": {"page_crops": [*CROPS, {"page": 2, "rotation": 0}]},
}


@pytest.mark.parametrize("change", PAPER_CHANGES, ids=list(PAPER_CHANGES))
def test_a_paper_photos_identity_follows_each_listed_field(change: str) -> None:
    base = _paper(page_crops=CROPS)
    assert inputs.photos_of(_paper(**{"page_crops": CROPS, **PAPER_CHANGES[change]})) != (
        inputs.photos_of(base)
    )


def test_a_field_outside_the_list_is_not_part_of_the_identity() -> None:
    base = _upload()
    other = _upload(
        original_filename="renamed.pdf", content_type="image/png", metadata_json={"a": 1}
    )
    assert inputs.photos_of(other) == inputs.photos_of(base)


def test_identical_bytes_in_another_tenants_record_never_share_an_identity() -> None:
    """Same key text, size, crops and page count: the record and the tenant keep them apart."""
    mine = _upload()
    theirs = _upload(id=_uid(11), user_id=_uid(12))
    assert inputs.photos_of(theirs) != inputs.photos_of(mine)
    twice = _upload(id=_uid(13))  # the same file uploaded again by the same student
    assert inputs.photos_of(twice) != inputs.photos_of(mine)
    assert inputs.photos_of(_upload(user_id=_uid(12))) != inputs.photos_of(mine)  # tenant alone


def test_an_upload_and_a_paper_with_the_same_fields_differ() -> None:
    upload = _upload(page_crops=None, page_count=None)
    paper = _paper(
        id=upload.id,
        uploaded_by=upload.user_id,
        storage_path=upload.storage_path,
        byte_size=upload.byte_size,
    )
    assert inputs.photos_of(paper) != inputs.photos_of(upload)


def test_a_record_that_cannot_be_identified_is_refused() -> None:
    with pytest.raises(ValueError, match="no photos identity"):
        inputs.photos_of(_upload(id=None))
    with pytest.raises(ValueError, match="no photos identity"):
        inputs.photos_of(_upload(user_id=None))
    with pytest.raises(ValueError, match="no photos identity"):
        inputs.photos_of(_upload(storage_path=""))
    with pytest.raises(TypeError):
        inputs.photos_of(object())  # type: ignore[arg-type]


def test_a_crop_that_json_cannot_hold_is_refused_not_guessed() -> None:
    with pytest.raises(ValueError, match="Out of range"):
        inputs.photos_of(_upload(page_crops=[{"page": float("nan")}]))
    with pytest.raises(TypeError):
        inputs.photos_of(_upload(page_crops=[{"page": {1, 2}}]))


# --- the revision ----------------------------------------------------------------------------


def test_the_revision_builder_binds_all_three_parts() -> None:
    base = {"photos": GOLDEN_UPLOAD_PHOTOS, "authority_id": _uid(3), "authority_sha256": "a" * 64}
    reference = inputs.input_revision(**base)
    assert reference == inputs.input_revision(**{**base, "authority_id": str(_uid(3))})
    for part, other in (
        ("photos", GOLDEN_PAPER_PHOTOS),
        ("authority_id", _uid(4)),
        ("authority_sha256", "b" * 64),
    ):
        assert inputs.input_revision(**{**base, part: other}) != reference, part
    assert re.fullmatch(r"mr1:[0-9a-f]{64}", reference)


@pytest.mark.parametrize(
    "bad",
    [
        {"photos": "scan.pdf"},
        {"photos": "mp1:" + "A" * 64},
        {"authority_id": ""},
        {"authority_sha256": ""},
    ],
    ids=["unshaped photos", "uppercase photos", "no authority", "no digest"],
)
def test_the_revision_builder_refuses_junk(bad: dict[str, Any]) -> None:
    base = {"photos": GOLDEN_UPLOAD_PHOTOS, "authority_id": _uid(3), "authority_sha256": "a" * 64}
    with pytest.raises(ValueError):
        inputs.input_revision(**{**base, **bad})


def test_a_teacher_paper_with_no_scheme_has_no_revision_and_a_changed_scheme_changes_it() -> None:
    assert inputs.revision_of(_paper()) is None
    first = inputs.revision_of(_paper(mark_scheme_json=SCHEME))
    second = inputs.revision_of(_paper(mark_scheme_json={"questions": [{"id": "q1", "marks": 3}]}))
    assert first is not None and second is not None and first != second
    reordered_keys = inputs.revision_of(
        _paper(mark_scheme_json={"questions": [{"marks": 2, "id": "q1"}]})
    )
    assert reordered_keys == first  # the same scheme, however its keys were stored
    moved = _paper(mark_scheme_json=SCHEME, page_crops=CROPS)
    assert inputs.revision_of(moved) != first  # photos are part of the revision


# --- no I/O -----------------------------------------------------------------------------------


def test_the_module_imports_no_storage_network_or_model_code() -> None:
    tree = ast.parse(Path(inputs.__file__).read_text())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module)
    forbidden = (
        "lemely.io",
        "lemely.web",
        "lemely.core.llm",
        "google",
        "httpx",
        "requests",
        "urllib",
    )
    leaked = {m for m in imported if m.startswith(forbidden)}
    assert not leaked, leaked


def test_the_pure_part_works_with_every_network_call_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise AssertionError("the photos identity touched the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    assert inputs.photos_of(_upload()) == GOLDEN_UPLOAD_PHOTOS
    assert inputs.current_inputs(_paper(mark_scheme_json=SCHEME)).revision == GOLDEN_PAPER_REVISION


# --- the database: what the claim and the fence see ---------------------------------------------


@pytest.fixture(scope="module")
def sm() -> Iterator[sessionmaker[Session]]:
    with throwaway_database() as maker:
        yield maker


@pytest.fixture
def switches_on(sm: sessionmaker[Session]) -> Iterator[None]:
    set_switches(sm)
    yield
    set_switches(sm, main=False, mcq=False)


def _set_scan(sm: sessionmaker[Session], world: StudentWorld | TeacherWorld, **values: Any) -> None:
    model: Any = Upload if isinstance(world, StudentWorld) else TeacherPaper
    with sm.begin() as session:
        session.execute(sa.update(model).where(model.id == world.record_id).values(**values))


def _record(sm: sessionmaker[Session], world: StudentWorld | TeacherWorld) -> Upload | TeacherPaper:
    return (
        upload_row(sm, world.record_id)
        if isinstance(world, StudentWorld)
        else paper_row(sm, world.record_id)
    )


def _consent_photos(sm: sessionmaker[Session], world: StudentWorld | TeacherWorld) -> str:
    with sm() as session:
        record = session.get(
            Upload if isinstance(world, StudentWorld) else TeacherPaper, world.record_id
        )
        assert record is not None
        return inputs.consent_read(record, ()).photos


def _install_scheme(sm: sessionmaker[Session], upload: uuid.UUID, sha: str) -> uuid.UUID:
    """Retire the upload's live scheme version (if any) and install a new live one."""
    with sm.begin() as session:
        live = session.execute(
            sa.select(UploadSchemeVersion).where(
                UploadSchemeVersion.upload_id == upload, UploadSchemeVersion.retired_at.is_(None)
            )
        ).scalar_one_or_none()
        number = 1
        if live is not None:
            number = live.version + 1
            live.retired_at = datetime.now(UTC)
            live.scheme = None
            session.flush()
        row = UploadSchemeVersion(
            upload_id=upload,
            version=number,
            source_kind="corpus",
            source_revision="rev",
            input_identity="x",
            scheme_sha256=sha,
            scheme=SCHEME,
        )
        session.add(row)
        session.flush()
        return row.id


def _revision_now(sm: sessionmaker[Session], world: StudentWorld | TeacherWorld) -> str | None:
    with sm() as session:
        model: Any = Upload if isinstance(world, StudentWorld) else TeacherPaper
        return inputs.current_inputs(session.get(model, world.record_id)).revision


def test_a_row_gives_one_value_in_any_session_locked_or_not(sm: sessionmaker[Session]) -> None:
    world = StudentWorld(sm)
    _set_scan(sm, world, page_crops=CROPS, page_count=2, byte_size=77)
    _install_scheme(sm, world.upload, "a" * 64)
    with sm() as plain:
        a = inputs.current_inputs(plain.get(Upload, world.upload))  # type: ignore[arg-type]
    with sm.begin() as locking:
        record = locking.execute(
            sa.select(Upload).where(Upload.id == world.upload).with_for_update()
        ).scalar_one()
        b = inputs.current_inputs(record)
    assert a == b
    assert a.photos == inputs.photos_of(upload_row(sm, world.upload))
    assert a.revision is not None


def test_a_record_loaded_before_the_lock_reports_the_photos_current_after_it(
    sm: sessionmaker[Session],
) -> None:
    """The claim reads ``inputs_of`` on the locked record, so a scan that changed while the
    session already held the row must not be read from the stale copy (a changed scan let through).
    """
    world = StudentWorld(sm)
    _set_scan(sm, world, page_crops=CROPS, page_count=2, byte_size=10)
    with sm() as session:
        early = session.get(Upload, world.upload)
        assert early is not None
        stale = inputs.photos_of(early)
        _set_scan(sm, world, page_crops=list(reversed(CROPS)))  # changes after the early read
        locked = life.lock(session, upload_id=world.upload, paper_id=None, switches=False)
        now = inputs.current_inputs(locked.record).photos
        session.rollback()
    assert now != stale
    assert now == inputs.photos_of(upload_row(sm, world.upload))


def test_a_student_revision_follows_the_live_scheme_version(sm: sessionmaker[Session]) -> None:
    world = StudentWorld(sm)
    assert _revision_now(sm, world) is None  # nothing installed: no authority yet
    first = _install_scheme(sm, world.upload, "a" * 64)
    revision = _revision_now(sm, world)
    photos = inputs.photos_of(upload_row(sm, world.upload))
    assert revision == inputs.input_revision(
        photos=photos, authority_id=first, authority_sha256="a" * 64
    )
    second = _install_scheme(sm, world.upload, "a" * 64)  # same digest, a new version
    assert second != first
    assert _revision_now(sm, world) == inputs.input_revision(
        photos=photos, authority_id=second, authority_sha256="a" * 64
    )
    assert _revision_now(sm, world) != revision
    third = _install_scheme(sm, world.upload, "b" * 64)  # same id is impossible; the digest differs
    assert _revision_now(sm, world) == inputs.input_revision(
        photos=photos, authority_id=third, authority_sha256="b" * 64
    )
    with sm.begin() as session:  # the live version is erased and nothing replaces it
        session.execute(
            sa.update(UploadSchemeVersion)
            .where(UploadSchemeVersion.id == third)
            .values(retired_at=sa.func.now(), scheme=None)
        )
    assert _revision_now(sm, world) is None


def test_a_student_revision_ignores_another_uploads_scheme(sm: sessionmaker[Session]) -> None:
    mine, other = StudentWorld(sm), StudentWorld(sm)
    _install_scheme(sm, other.upload, "a" * 64)
    assert _revision_now(sm, mine) is None


def test_changing_the_photos_changes_the_revision_too(sm: sessionmaker[Session]) -> None:
    world = StudentWorld(sm)
    _set_scan(sm, world, page_crops=CROPS, page_count=2)
    _install_scheme(sm, world.upload, "a" * 64)
    before = _revision_now(sm, world)
    _set_scan(sm, world, page_crops=list(reversed(CROPS)))
    assert _revision_now(sm, world) != before


def test_a_detached_student_row_cannot_report_a_revision() -> None:
    with pytest.raises(RuntimeError):
        inputs.revision_of(_upload())


# --- the claim: the person's photos are the photos the consent read returned ---------------


@pytest.fixture(params=["student", "teacher"])
def world(sm: sessionmaker[Session], request: pytest.FixtureRequest) -> StudentWorld | TeacherWorld:
    if request.param == "student":
        return StudentWorld(sm)
    return TeacherWorld(sm, stamp=STAMP)


def _claim(
    sm: sessionmaker[Session], world: StudentWorld | TeacherWorld, photos: str
) -> mpc.Admitted:
    return mpc.claim(
        sm,
        world.request(photos=photos),
        inputs_of=inputs.current_inputs,
        policy=POLICY,
        on_admitted=no_reservation,
    )


def test_a_claim_on_the_photos_the_consent_read_returned_is_admitted(
    sm: sessionmaker[Session], switches_on: None, world: StudentWorld | TeacherWorld
) -> None:
    _set_scan(sm, world, page_crops=CROPS, byte_size=10)
    seen = _consent_photos(sm, world)
    assert _claim(sm, world, seen).generation == 1
    row = world.generations()[0]
    assert life.split_claim_identity(row.claim_identity) == (seen, PAPER)


def _refused_with(
    sm: sessionmaker[Session], world: StudentWorld | TeacherWorld, photos: str
) -> None:
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world, photos)
    assert raised.value.code == "pages_changed"
    assert world.generations() == []  # a refusal leaves no generation behind


@pytest.mark.parametrize(
    "change",
    [
        {"page_crops": list(reversed(CROPS))},
        {"page_crops": [CROPS[0], {"page": 1, "rotation": 270}]},
        {"page_crops": [*CROPS, {"page": 2, "rotation": 0}]},
        {"page_crops": CROPS[:1]},
        {"page_crops": None},
        {"byte_size": 11},
        {"storage_path": "uploads/other/key/scan.pdf"},
    ],
    ids=["reordered", "edited", "added", "removed", "dropped", "size", "key-same-size"],
)
def test_photos_changed_after_consent_refuse_the_claim(
    sm: sessionmaker[Session],
    switches_on: None,
    world: StudentWorld | TeacherWorld,
    change: dict[str, Any],
) -> None:
    _set_scan(sm, world, page_crops=CROPS, byte_size=10)
    seen = _consent_photos(sm, world)
    if isinstance(world, StudentWorld) and "page_crops" in change:
        change = {**change, "page_count": len(change["page_crops"] or []) or None}
    _set_scan(sm, world, **change)
    _refused_with(sm, world, seen)


def test_a_page_count_changed_after_consent_refuses_the_claim(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm)
    _set_scan(sm, world, page_crops=CROPS, page_count=2)
    seen = _consent_photos(sm, world)
    _set_scan(sm, world, page_count=3)
    _refused_with(sm, world, seen)


def test_another_tenants_photos_do_not_admit_the_claim(
    sm: sessionmaker[Session], switches_on: None, world: StudentWorld | TeacherWorld
) -> None:
    """A second record with the same key text, size and crops is a different identity."""
    twin: StudentWorld | TeacherWorld = (
        StudentWorld(sm) if isinstance(world, StudentWorld) else TeacherWorld(sm, stamp=STAMP)
    )
    for each in (world, twin):
        _set_scan(sm, each, storage_path="shared/key/scan.pdf", byte_size=10, page_crops=CROPS)
    assert _consent_photos(sm, twin) != _consent_photos(sm, world)
    _refused_with(sm, world, _consent_photos(sm, twin))
    assert _claim(sm, world, _consent_photos(sm, world)).generation == 1  # its own passes


def test_the_consent_read_pairs_the_photos_with_the_claims_own_list_digest(
    sm: sessionmaker[Session],
) -> None:
    world = StudentWorld(sm)
    with sm() as session:
        record = session.get(Upload, world.upload)
        assert record is not None
        read = inputs.consent_read(record, ["q5", "q4", "q5"])
        assert read.photos == inputs.photos_of(record)
        assert read.list_digest == mpc.list_digest(("q4", "q5"))
        assert inputs.consent_read(record, ()).list_digest == mpc.UNPROVEN_DIGEST


# --- the fence: what a bound generation compares ---------------------------------------


def _bound(
    sm: sessionmaker[Session], world: StudentWorld | TeacherWorld, revision: str | None
) -> tuple[uuid.UUID, uuid.UUID]:
    """A claimed generation holding a lease, bound to ``revision`` (``None``: not yet resolved)."""
    photos = inputs.photos_of(_record(sm, world))
    token = uuid.uuid4()
    extra: dict[str, Any] = {
        "lease_token": token,
        "lease_acquired_at": datetime.now(UTC),
        "lease_expires_at": datetime.now(UTC) + timedelta(minutes=15),
        "claim_identity": life.make_claim_identity(photos, PAPER),
        "input_revision": revision,
        "format": "theory",
    }
    if isinstance(world, StudentWorld):
        live = _live_version(sm, world.upload)
        if live is not None:
            extra["scheme_version_id"] = live
        gid = generation(sm, upload=world.upload, state="claimed", **extra)
    else:
        gid = generation(sm, paper=world.paper, state="claimed", run_stamp=STAMP, **extra)
    return gid, token


def _live_version(sm: sessionmaker[Session], upload: uuid.UUID) -> uuid.UUID | None:
    with sm() as session:
        return session.execute(
            sa.select(UploadSchemeVersion.id).where(
                UploadSchemeVersion.upload_id == upload, UploadSchemeVersion.retired_at.is_(None)
            )
        ).scalar_one_or_none()


def _fence(sm: sessionmaker[Session], gid: uuid.UUID, token: uuid.UUID) -> None:
    with sm.begin() as session:
        life.begin_fenced(
            session,
            generation_id=gid,
            lease_token=token,
            inputs_of=inputs.current_inputs,
            policy=POLICY,
        )


def test_a_resolved_student_generation_is_stale_once_a_new_scheme_installs(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm)
    _set_scan(sm, world, page_crops=CROPS, page_count=2)
    _install_scheme(sm, world.upload, "a" * 64)
    revision = _revision_now(sm, world)
    gid, token = _bound(sm, world, revision)
    _fence(sm, gid, token)  # the control: the generation's own inputs are current
    _install_scheme(sm, world.upload, "b" * 64)
    with pytest.raises(life.StaleGenerationError) as caught:
        _fence(sm, gid, token)
    assert caught.value.reason == "inputs"


def test_a_resolved_generation_is_stale_when_the_photos_change(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm)
    _set_scan(sm, world, page_crops=CROPS, page_count=2)
    _install_scheme(sm, world.upload, "a" * 64)
    gid, token = _bound(sm, world, _revision_now(sm, world))
    _set_scan(sm, world, page_crops=list(reversed(CROPS)))
    with pytest.raises(life.StaleGenerationError) as caught:
        _fence(sm, gid, token)
    assert caught.value.reason == "inputs"


def test_an_unresolved_generation_compares_the_photos_part(
    sm: sessionmaker[Session], switches_on: None, world: StudentWorld | TeacherWorld
) -> None:
    _set_scan(sm, world, page_crops=CROPS)
    gid, token = _bound(sm, world, None)
    _fence(sm, gid, token)  # no revision yet: the photos part is current
    _set_scan(sm, world, page_crops=list(reversed(CROPS)))
    with pytest.raises(life.StaleGenerationError) as caught:
        _fence(sm, gid, token)
    assert caught.value.reason == "inputs"


def test_a_resolved_teacher_generation_is_stale_once_the_scheme_changes(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = TeacherWorld(sm, stamp=STAMP)
    _set_scan(sm, world, mark_scheme_json=SCHEME)
    gid, token = _bound(sm, world, _revision_now(sm, world))
    _fence(sm, gid, token)
    _set_scan(sm, world, mark_scheme_json={"questions": [{"id": "q1", "marks": 3}]})
    with pytest.raises(life.StaleGenerationError) as caught:
        _fence(sm, gid, token)
    assert caught.value.reason == "inputs"


def test_a_resolved_generation_is_stale_when_its_authority_disappears(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm)
    _install_scheme(sm, world.upload, "a" * 64)
    gid, token = _bound(sm, world, _revision_now(sm, world))
    live = _live_version(sm, world.upload)
    with sm.begin() as session:
        session.execute(
            sa.update(UploadSchemeVersion)
            .where(UploadSchemeVersion.id == live)
            .values(retired_at=sa.func.now(), scheme=None)
        )
    with pytest.raises(life.StaleGenerationError) as caught:
        _fence(sm, gid, token)
    assert caught.value.reason == "inputs"
