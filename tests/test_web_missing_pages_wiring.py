"""Missing pages: the real pieces behind the claim route, and the consent read (v17 §0.1, §6.2).

#452 (photos identity, ``inputs_of``) and #448 (format table, page check, confirmed paper) are wired
into the claim service here, and the consent read that feeds the claim is built. What this file
proves, each with a test that goes red without the rule:

* **One ``inputs_of``.** ``deps.get_missing_pages_inputs()`` is the photos-identity module's
  ``current_inputs``, and the production wiring hands that same function to the claim.
* **The flag is the server's.** The page check runs on the paper the person confirmed, never a value
  the client sends; a paper outside the table, a board other than CAIE, no confirmed paper and a
  count that cannot be known are never flagged; a bad confirmed paper is a 422 for the owner and a
  404 for everyone else.
* **The format and the page table are pinned.** An admitted claim stores the canonical paper, the
  format from the frozen table, and the digest of the page table in ``scope_snapshot``.
* **Fail closed.** With no meter and no queue wired (production today) nothing is offered and
  nothing is admitted: ``feature_off`` for the owner on both routes, 404 for anybody else.
* **The consent read** answers the owner and nobody else (the claim's own rule), writes nothing,
  and returns what the claim must send back unchanged: ``photos``, ``listDigest``, the flag and
  the missing questions.
* **The round trip.** Consent, then claim with exactly what the consent returned, is admitted; a
  change between the two is refused (``pages_changed``, ``consent_changed``).

The database is one throwaway per module, as in ``test_web_missing_pages_claim``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from lemely.core.missing_pages import ImageEvidence, OrdinalVote, PaperVote
from lemely.core.missing_pages.formats import ConfirmedPaper
from lemely.db import missing_pages_claim as mpc
from lemely.db import missing_pages_inputs as inputs
from lemely.db import missing_pages_lifecycle as life
from lemely.db.missing_pages_repo import FeatureOffError
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.web import deps
from lemely.web.app import create_app
from lemely.web.deps import get_lease_policy, get_user_mirror
from lemely.web.routers import missing_pages as routes
from lemely.web.services.missing_pages_wiring import PageEvidence, ServerClaimWiring
from tests.marking_fixtures import seed_user
from tests.mp_claim_support import (
    POLICY,
    StudentWorld,
    TeacherWorld,
    World,
    seed_school_admin,
    set_switches,
    throwaway_database,
)
from tests.tutoring_db import act_as, anonymous

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI
    from sqlalchemy.orm import Session, sessionmaker

STUDENT_CLAIM = "/api/student/uploads/{id}/missing-pages/claim"
TEACHER_CLAIM = "/api/papers/{id}/missing-pages/claim"
STUDENT_CONSENT = "/api/student/uploads/{id}/missing-pages/consent"
TEACHER_CONSENT = "/api/papers/{id}/missing-pages/consent"
NO_STORE = "private, no-store"
PAGE_TABLE = (
    Path(__file__).resolve().parent.parent / "lemely" / "data" / "question_paper_pages.json"
)

# Papers of the shipped page table (``lemely/data/question_paper_pages.json``), read off it.
THEORY = "caie:0580:1:2:m:2019"  # 12 printed pages, 1 blank: a person needs 11 photos
MCQ = "caie:0625:2:2:s:2023"  # 16 printed pages, 1 blank: 15 photos; multiple choice
PRACTICAL = "caie:0625:5:2:s:2023"  # in the page table, but not in the format table
UNKNOWN_YEAR = "caie:0580:1:2:m:2001"  # a well-formed paper the page table does not hold
NEEDED = 11
MISSING = ("q4", "q5")
EVIDENCE_VERSION = "ev-1"
PAGE_TABLE_SHA256 = hashlib.sha256(PAGE_TABLE.read_bytes()).hexdigest()


# --- the pieces a test injects -----------------------------------------------------------------


def identified(paper: str, pages: int = 2) -> tuple[ImageEvidence, ...]:
    """Every question page named by its layout and its code, no sheet: ``identified`` (B3)."""
    return tuple(
        ImageEvidence(
            image_id=f"img-{i}",
            sheet="not_sheet",
            cover=False,
            code=PaperVote("names", paper),
            layout=PaperVote("names", paper),
            position=OrdinalVote("reads", i + 1),
            printed=OrdinalVote("reads", i + 1),
            observed=OrdinalVote("abstains"),
        )
        for i in range(pages)
    )


@dataclass
class Readers:
    """The page readers: what they saw of the confirmed paper. ``None`` is "no reader wired"."""

    # In the order the readers found them, which need not be sorted. None: every page identified,
    # completeness unproven.
    known: tuple[str, ...] | None = MISSING
    sheet: bool = False
    calls: list[str] = field(default_factory=list)

    def __call__(
        self, *, upload_id: uuid.UUID | None, paper_id: uuid.UUID | None, paper: ConfirmedPaper
    ) -> PageEvidence:
        self.calls.append(paper.canonical())
        images = identified(paper.canonical())
        if self.sheet:
            images = tuple(dataclasses.replace(image, sheet="sheet") for image in images)
        known = (
            None
            if self.known is None
            else mpc.KnownEarly(missing=tuple(self.known), evidence_version=EVIDENCE_VERSION)
        )
        return PageEvidence(images=images, known_missing=known)


@dataclass
class Meter:
    """The billing hook and the queue: write the key in the claim's own session, record the job."""

    reserved: list[uuid.UUID] = field(default_factory=list)
    enqueued: list[uuid.UUID] = field(default_factory=list)

    def reserve(
        self,
        session: Session,
        admitted: mpc.Admitted,
        *,
        key: uuid.UUID,
        actor_id: uuid.UUID,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
    ) -> None:
        session.execute(
            sa.text("INSERT INTO mp_test_reservations (key, generation_id) VALUES (:k, :g)"),
            {"k": key, "g": admitted.generation_id},
        )
        self.reserved.append(key)

    def enqueue(
        self, admitted: mpc.Admitted, *, upload_id: uuid.UUID | None, paper_id: uuid.UUID | None
    ) -> None:
        self.enqueued.append(admitted.generation_id)


class _Mirror:
    def get_by_id(self, user_id: uuid.UUID) -> Any:
        return type("User", (), {"email_verified_at": datetime.now(UTC)})()


@pytest.fixture(scope="module")
def sm() -> Iterator[sessionmaker[Session]]:
    with throwaway_database() as maker:
        with maker.begin() as session:
            session.execute(
                sa.text(
                    "CREATE TABLE mp_test_reservations "
                    "(key uuid PRIMARY KEY, generation_id uuid NOT NULL)"
                )
            )
        yield maker


@pytest.fixture(autouse=True)
def _no_reservations(sm: sessionmaker[Session]) -> None:
    with sm.begin() as session:
        session.execute(sa.text("TRUNCATE mp_test_reservations"))


@pytest.fixture
def switches_on(sm: sessionmaker[Session]) -> Iterator[None]:
    set_switches(sm)
    yield
    set_switches(sm, main=False, mcq=False)


@pytest.fixture(params=["student", "teacher"])
def world(request: pytest.FixtureRequest, sm: sessionmaker[Session]) -> World:
    return StudentWorld(sm) if request.param == "student" else TeacherWorld(sm)


def wired(
    sm: sessionmaker[Session],
    meter: Meter | None = None,
    readers: Readers | None = None,
) -> ServerClaimWiring:
    """The real wiring with a meter and a queue (and, if given, readers) plugged in."""
    meter = meter or Meter()
    return ServerClaimWiring(
        sm,
        inputs_of=deps.get_missing_pages_inputs(),
        reserve=meter.reserve,
        enqueue=meter.enqueue,
        read_pages=readers,
    )


def _app(sm: sessionmaker[Session], wiring: ServerClaimWiring | None) -> FastAPI:
    app = create_app()
    app.dependency_overrides[routes.get_claim_sessionmaker] = lambda: sm
    app.dependency_overrides[get_lease_policy] = lambda: POLICY
    app.dependency_overrides[get_user_mirror] = lambda: _Mirror()
    if wiring is not None:
        app.dependency_overrides[routes.get_claim_wiring] = lambda: wiring
    return app


def _client(sm: sessionmaker[Session], wiring: ServerClaimWiring | None) -> TestClient:
    return TestClient(_app(sm, wiring))


def _url(world: World, student: str, teacher: str) -> str:
    return (student if world.kind == "student" else teacher).format(id=world.record_id)


def _as_owner(client: TestClient, world: World) -> TestClient:
    act_as(client, world.actor, world.role)
    return client


def _consent(client: TestClient, world: World, paper: str | None = THEORY, **kw: Any) -> Any:
    params = {} if paper is None else {"confirmedPaper": paper}
    return _as_owner(client, world).get(
        _url(world, STUDENT_CONSENT, TEACHER_CONSENT), params=params, **kw
    )


def _claim(client: TestClient, world: World, body: dict[str, Any], **kw: Any) -> Any:
    return _as_owner(client, world).post(_url(world, STUDENT_CLAIM, TEACHER_CLAIM), json=body, **kw)


def _echo(consent: Any, paper: str | None = THEORY) -> dict[str, Any]:
    """The claim body a client builds from the consent read: what it was shown, unchanged."""
    body: dict[str, Any] = {"photos": consent.json()["photos"]}
    if consent.json()["missing"]:
        body["listDigest"] = consent.json()["listDigest"]
    if paper is not None:
        body["confirmedPaper"] = paper
    return body


def _code(response: Any) -> str:
    return str(response.json()["detail"]["code"])


def _set_pages(world: World, count: int | None) -> None:
    """Give the record ``count`` page crops (``None``: none at all)."""
    crops = (
        None if count is None else [{"page": i, "box": [0, 0, 10 + i, 10]} for i in range(count)]
    )
    model = Upload if world.kind == "student" else TeacherPaper
    with world.sm.begin() as session:
        session.execute(
            sa.update(model).where(model.id == world.record_id).values(page_crops=crops)
        )


def _record(world: World) -> Upload | TeacherPaper:
    model = Upload if world.kind == "student" else TeacherPaper
    with world.sm() as session:
        record = session.get(model, world.record_id)
        assert record is not None
        session.expunge(record)
        return record


def _context(wiring: ServerClaimWiring, world: World, paper: str | None) -> Any:
    return wiring.context(
        upload_id=world.ids.get("upload_id"),
        paper_id=world.ids.get("paper_id"),
        confirmed_paper=None if paper is None else ConfirmedPaper.parse(paper),
    )


def _reservations(sm: sessionmaker[Session]) -> int:
    with sm() as session:
        return int(session.scalar(sa.text("SELECT count(*) FROM mp_test_reservations")) or 0)


def _rows(world: World) -> int:
    """The generation rows of this world's record (the database is shared by the module)."""
    return len(world.generations())


# --- one inputs_of -----------------------------------------------------------------------------


def test_the_inputs_provider_is_the_photos_identity_modules_current_inputs() -> None:
    assert deps.get_missing_pages_inputs() is inputs.current_inputs


def test_the_production_wiring_hands_the_claim_that_same_inputs_of(
    sm: sessionmaker[Session], world: World
) -> None:
    wiring = routes.get_claim_wiring(sm, deps.get_missing_pages_inputs())
    model = Upload if world.kind == "student" else TeacherPaper
    with sm() as session:  # a student's revision is read through the record's own session
        record = session.get(model, world.record_id)
        assert record is not None
        # Equal to the module's own answer for the same row: the claim, the fence and the worker
        # read one function, so a stored revision never disagrees with the one compared against it.
        assert wiring.inputs_of(record) == inputs.current_inputs(record)
        assert wiring.inputs_of(record).photos == inputs.photos_of(record)


# --- the server's page check ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("have", "flagged"), [(1, True), (NEEDED - 1, True), (NEEDED, False), (NEEDED + 1, False)]
)
def test_a_record_is_flagged_only_with_fewer_photos_than_non_blank_pages(
    sm: sessionmaker[Session], world: World, have: int, flagged: bool
) -> None:
    _set_pages(world, have)
    context = _context(wired(sm), world, THEORY)
    assert context.flagged is flagged
    assert context.confirmed_paper == THEORY
    assert context.format == "theory"


def test_a_count_that_cannot_be_known_is_never_flagged(
    sm: sessionmaker[Session], world: World
) -> None:
    wiring = wired(sm)
    _set_pages(world, None)  # no crops and, for an upload, no page count
    assert _context(wiring, world, THEORY).flagged is False
    _set_pages(world, 0)  # a failed count is not a paper with no pages
    assert _context(wiring, world, THEORY).flagged is False


def test_an_unknown_paper_or_no_confirmed_paper_is_never_flagged(
    sm: sessionmaker[Session], world: World
) -> None:
    wiring = wired(sm)
    _set_pages(world, 2)
    assert _context(wiring, world, UNKNOWN_YEAR).flagged is False
    none = _context(wiring, world, None)
    assert (none.flagged, none.confirmed_paper, none.format) == (False, None, None)


def test_a_board_other_than_caie_never_reads_the_caie_page_table(
    sm: sessionmaker[Session], world: World
) -> None:
    _set_pages(world, 2)
    context = _context(wired(sm), world, THEORY.replace("caie", "other"))
    assert (context.flagged, context.format) == (False, None)


def test_an_upload_with_no_crops_counts_its_stored_page_count(sm: sessionmaker[Session]) -> None:
    world = StudentWorld(sm)
    _set_pages(world, None)
    with sm.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == world.upload).values(page_count=4))
    assert _context(wired(sm), world, THEORY).flagged is True


def test_the_format_comes_from_the_frozen_table_and_a_missing_entry_is_none(
    sm: sessionmaker[Session], world: World
) -> None:
    wiring = wired(sm)
    _set_pages(world, 2)
    assert _context(wiring, world, MCQ).format == "mcq"
    practical = _context(wiring, world, PRACTICAL)
    assert (practical.confirmed_paper, practical.format) == (PRACTICAL, None)


def test_the_context_carries_the_digest_of_the_page_table(
    sm: sessionmaker[Session], world: World
) -> None:
    assert _context(wired(sm), world, THEORY).page_table_sha256 == PAGE_TABLE_SHA256


def test_the_readers_are_asked_only_about_a_flagged_record(
    sm: sessionmaker[Session], world: World
) -> None:
    readers = Readers()
    wiring = wired(sm, readers=readers)
    _set_pages(world, NEEDED)
    assert _context(wiring, world, THEORY).evidence is None
    assert readers.calls == []
    _set_pages(world, NEEDED - 1)
    context = _context(wiring, world, THEORY)
    assert readers.calls == [THEORY]
    assert context.evidence is not None
    assert context.known_missing == mpc.KnownEarly(
        missing=MISSING, evidence_version=EVIDENCE_VERSION
    )


def test_with_no_reader_wired_a_flagged_record_has_no_evidence(
    sm: sessionmaker[Session], world: World
) -> None:
    _set_pages(world, 2)
    context = _context(wired(sm), world, THEORY)
    assert (context.flagged, context.evidence, context.known_missing) == (True, None, None)


# --- fail closed: no meter, no queue -------------------------------------------------------------


def test_with_no_meter_or_no_queue_nothing_is_offered_or_admitted(
    sm: sessionmaker[Session], world: World
) -> None:
    meter = Meter()
    only_meter = ServerClaimWiring(sm, inputs_of=inputs.current_inputs, reserve=meter.reserve)
    only_queue = ServerClaimWiring(sm, inputs_of=inputs.current_inputs, enqueue=meter.enqueue)
    nothing = ServerClaimWiring(sm, inputs_of=inputs.current_inputs)
    _set_pages(world, 2)
    for wiring in (only_meter, only_queue, nothing):
        with pytest.raises(FeatureOffError):
            _context(wiring, world, THEORY)
    with pytest.raises(FeatureOffError):
        nothing.reserve_run(
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            key=uuid.uuid4(),
            actor_id=uuid.uuid4(),
            upload_id=None,
            paper_id=None,
        )
    with pytest.raises(FeatureOffError):
        nothing.enqueue(None, upload_id=None, paper_id=None)  # type: ignore[arg-type]


def test_in_production_both_routes_answer_feature_off_to_the_owner_and_404_to_others(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    client = _client(sm, None)  # the real, unreplaced wiring
    _set_pages(world, 2)
    consent = _consent(client, world)
    assert (consent.status_code, _code(consent)) == (409, "feature_off")
    claim = _claim(client, world, {"photos": "mp1:" + "0" * 64, "confirmedPaper": THEORY})
    assert (claim.status_code, _code(claim)) == (409, "feature_off")
    stranger = seed_user(sm, world.role)
    act_as(client, stranger, world.role)
    assert client.get(_url(world, STUDENT_CONSENT, TEACHER_CONSENT)).status_code == 404
    assert world.generations() == []
    assert _reservations(sm) == 0


# --- the confirmed paper in the claim -------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "0580/42/MJ24",
        THEORY + "\n",
        "CAIE:0580:1:2:m:2019",
        "caie:0580:0:2:m:2019",
        "caie:0580:1:2:x:2019",
        "caie:0580:1:2:m:1999",
        "x" * 200,
    ],
)
def test_a_confirmed_paper_that_is_not_the_one_spelling_is_a_422_before_any_read(
    sm: sessionmaker[Session], switches_on: None, world: World, bad: str
) -> None:
    _set_pages(world, 2)
    readers = Readers()
    client = _client(sm, wired(sm, readers=readers))
    claim = _claim(client, world, {"photos": "mp1:" + "0" * 64, "confirmedPaper": bad})
    assert claim.status_code == 422, bad
    consent = _consent(client, world, paper=bad)
    assert consent.status_code == 422, bad
    assert readers.calls == [] and _rows(world) == 0 and _reservations(sm) == 0


def test_a_stranger_with_a_bad_confirmed_paper_still_gets_the_404(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    client = _client(sm, wired(sm, readers=Readers()))
    stranger = seed_user(sm, world.role)
    act_as(client, stranger, world.role)
    claim = client.post(
        _url(world, STUDENT_CLAIM, TEACHER_CLAIM),
        json={"photos": "mp1:" + "0" * 64, "confirmedPaper": "nonsense"},
    )
    consent = client.get(
        _url(world, STUDENT_CONSENT, TEACHER_CONSENT), params={"confirmedPaper": "nonsense"}
    )
    assert (claim.status_code, consent.status_code) == (404, 404)


def test_a_client_cannot_say_a_record_is_flagged(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    """A complete record has nothing missing, whatever the body claims; the flag is the server's."""
    _set_pages(world, NEEDED)
    meter = Meter()
    client = _client(sm, wired(sm, meter, Readers()))
    consent = _consent(client, world)
    body = {**_echo(consent), "flagged": True}
    assert _claim(client, world, body).status_code == 422  # an unknown field is not read at all
    honest = _claim(client, world, _echo(consent))
    assert (honest.status_code, _code(honest)) == (409, "nothing_missing")
    assert _rows(world) == 0 and meter.reserved == [] and meter.enqueued == []


def test_no_confirmed_paper_means_no_flag_so_nothing_missing(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    _set_pages(world, 2)
    meter = Meter()
    client = _client(sm, wired(sm, meter, Readers()))
    consent = _consent(client, world, paper=None)
    assert consent.json()["flagged"] is False
    response = _claim(client, world, _echo(consent, paper=None))
    assert (response.status_code, _code(response)) == (409, "nothing_missing")
    assert _rows(world) == 0 and meter.reserved == []


@pytest.mark.parametrize("known", [MISSING, None])
def test_an_admitted_claim_pins_the_paper_the_format_and_the_page_table(
    sm: sessionmaker[Session], switches_on: None, world: World, known: tuple[str, ...] | None
) -> None:
    _set_pages(world, 3)
    meter = Meter()
    client = _client(sm, wired(sm, meter, Readers(known=known)))
    consent = _consent(client, world)
    response = _claim(client, world, _echo(consent))
    assert response.status_code == 202, response.text
    row = world.generations()[0]
    assert life.split_claim_identity(row.claim_identity)[1] == THEORY
    assert row.format == "theory"
    assert row.scope_snapshot is not None
    assert row.scope_snapshot["page_table_sha256"] == PAGE_TABLE_SHA256
    assert (row.scope, bool(row.scope_snapshot.get("missing"))) == (
        ("partial", True) if known else ("unverified_completeness", False)
    )


def test_a_paper_outside_the_format_table_is_pinned_with_no_format(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    _set_pages(world, 3)
    client = _client(sm, wired(sm, readers=Readers(known=None)))
    consent = _consent(client, world, paper=PRACTICAL)
    response = _claim(client, world, _echo(consent, paper=PRACTICAL))
    # No format is a claim that needs both switches on; they are, so it is admitted with none.
    assert response.status_code == 202, response.text
    row = world.generations()[0]
    assert row.format is None
    assert life.split_claim_identity(row.claim_identity)[1] == PRACTICAL


# --- the consent read -----------------------------------------------------------------------------


def test_the_owner_reads_the_photos_the_list_the_flag_and_the_missing_questions(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    _set_pages(world, 3)
    client = _client(sm, wired(sm, readers=Readers(known=("q5", "q4"))))
    response = _consent(client, world)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == NO_STORE
    body = response.json()
    assert set(body) == {"photos", "listDigest", "flagged", "missing", "refusal"}
    assert body["photos"] == inputs.photos_of(_record(world))
    assert body["missing"] == ["q4", "q5"]  # the canonical form: sorted
    assert body["listDigest"] == mpc.list_digest(["q4", "q5"])
    assert (body["flagged"], body["refusal"]) == (True, None)


def test_a_list_nobody_proved_reads_as_no_list(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    _set_pages(world, 3)
    client = _client(sm, wired(sm, readers=Readers(known=None)))
    body = _consent(client, world).json()
    assert (body["missing"], body["listDigest"]) == ([], mpc.UNPROVEN_DIGEST)
    assert (body["flagged"], body["refusal"]) == (True, None)


def test_a_complete_record_is_not_flagged_and_the_readers_are_not_asked(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    _set_pages(world, NEEDED)
    readers = Readers()
    body = _consent(_client(sm, wired(sm, readers=readers)), world).json()
    assert (body["flagged"], body["refusal"], body["missing"]) == (False, "nothing_missing", [])
    assert readers.calls == []


@pytest.mark.parametrize(
    ("readers", "refusal"),
    [(None, "clearer_photos_needed"), (Readers(sheet=True), "answer_sheet_unsupported")],
)
def test_the_consent_read_names_why_a_flagged_record_cannot_go_ahead(
    sm: sessionmaker[Session],
    switches_on: None,
    world: World,
    readers: Readers | None,
    refusal: str,
) -> None:
    _set_pages(world, 3)
    body = _consent(_client(sm, wired(sm, readers=readers)), world).json()
    assert (body["flagged"], body["refusal"], body["missing"]) == (True, refusal, [])


def test_the_consent_read_writes_nothing(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    _set_pages(world, 3)
    before = _record(world)
    meter = Meter()
    client = _client(sm, wired(sm, meter, Readers()))
    for _ in range(2):
        assert _consent(client, world).status_code == 200
    after = _record(world)
    assert (before.updated_at, before.status) == (after.updated_at, after.status)
    assert _rows(world) == 0 and meter.reserved == [] and meter.enqueued == []


def test_everyone_but_the_owner_gets_the_404_and_nothing_is_read(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    readers = Readers()
    client = _client(sm, wired(sm, readers=readers))
    _set_pages(world, 3)
    others: list[tuple[uuid.UUID, Role]] = [(seed_user(sm, Role.student), Role.student)]
    if world.kind == "teacher":
        others = [
            (seed_user(sm, Role.teacher), Role.teacher),
            (seed_school_admin(sm, world.actor), Role.school_admin),
            (seed_user(sm, Role.platform_admin), Role.platform_admin),
        ]
    for actor, role in others:
        act_as(client, actor, role)
        response = client.get(
            _url(world, STUDENT_CONSENT, TEACHER_CONSENT), params={"confirmedPaper": THEORY}
        )
        assert response.status_code == 404, role
        assert response.json()["detail"].startswith("Unknown paper: ")
    assert readers.calls == []


def test_an_assistant_acting_for_the_uploader_may_not_read_the_consent(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = TeacherWorld(sm)
    _set_pages(world, 3)
    client = _client(sm, wired(sm, readers=Readers()))
    act_as(client, seed_user(sm, Role.teacher), Role.teacher)
    response = client.get(
        _url(world, STUDENT_CONSENT, TEACHER_CONSENT),
        params={"confirmedPaper": THEORY},
        headers={"X-Lemely-Acting-Teacher": str(world.actor)},
    )
    assert response.status_code == 404


def test_an_unknown_deleted_and_malformed_id_are_the_same_404_for_the_owner(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    client = _client(sm, wired(sm, readers=Readers()))
    world.delete()
    base = _url(world, STUDENT_CONSENT, TEACHER_CONSENT)
    for url in (
        base,
        base.replace(str(world.record_id), str(uuid.uuid4())),
        base.replace(str(world.record_id), "not-a-uuid"),
    ):
        act_as(client, world.actor, world.role)
        response = client.get(url, params={"confirmedPaper": THEORY})
        assert response.status_code == 404, url
        assert response.json()["detail"].startswith("Unknown paper: ")


def test_the_roles_the_route_does_not_name_are_refused_like_the_claim(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    student, teacher = StudentWorld(sm), TeacherWorld(sm)
    client = _client(sm, wired(sm, readers=Readers()))
    act_as(client, teacher.actor, Role.teacher)
    assert client.get(_url(student, STUDENT_CONSENT, TEACHER_CONSENT)).status_code == 403
    act_as(client, student.actor, Role.student)
    assert client.get(_url(teacher, STUDENT_CONSENT, TEACHER_CONSENT)).status_code == 403
    anonymous(client)
    assert client.get(_url(student, STUDENT_CONSENT, TEACHER_CONSENT)).status_code == 401
    assert client.get(_url(teacher, STUDENT_CONSENT, TEACHER_CONSENT)).status_code == 401


def test_an_unverified_student_cannot_read_the_consent(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    class _Unverified:
        def get_by_id(self, user_id: uuid.UUID) -> Any:
            return type("User", (), {"email_verified_at": None})()

    world = StudentWorld(sm)
    readers = Readers()
    app = _app(sm, wired(sm, readers=readers))
    app.dependency_overrides[get_user_mirror] = lambda: _Unverified()
    response = _consent(TestClient(app), world)
    assert (response.status_code, _code(response)) == (403, "email_unverified")
    assert readers.calls == []


# --- the round trip -------------------------------------------------------------------------------


@pytest.mark.parametrize("known", [MISSING, None])
def test_consent_then_claim_with_what_the_consent_returned_is_admitted(
    sm: sessionmaker[Session], switches_on: None, world: World, known: tuple[str, ...] | None
) -> None:
    _set_pages(world, 3)
    meter = Meter()
    client = _client(sm, wired(sm, meter, Readers(known=known)))
    consent = _consent(client, world)
    assert consent.status_code == 200, consent.text
    claim = _claim(client, world, _echo(consent))
    assert claim.status_code == 202, claim.text
    assert set(claim.json()) == {"generationId", "generation", "lane"}
    [row] = world.generations()
    assert life.split_claim_identity(row.claim_identity)[0] == consent.json()["photos"]
    assert (row.scope_snapshot or {}).get("list_digest", mpc.UNPROVEN_DIGEST) == (
        consent.json()["listDigest"]
    )
    assert len(meter.reserved) == 1 and len(meter.enqueued) == 1


def test_a_change_to_the_photos_between_consent_and_claim_is_pages_changed(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    _set_pages(world, 3)
    meter = Meter()
    client = _client(sm, wired(sm, meter, Readers()))
    consent = _consent(client, world)
    crops = _record(world).page_crops
    assert crops is not None
    with world.sm.begin() as session:  # the same pages in another order, after the consent
        model = Upload if world.kind == "student" else TeacherPaper
        session.execute(
            sa.update(model)
            .where(model.id == world.record_id)
            .values(page_crops=list(reversed(crops)))
        )
    stale = _claim(client, world, _echo(consent))
    assert (stale.status_code, _code(stale)) == (409, "pages_changed")
    assert _rows(world) == 0 and meter.reserved == [] and meter.enqueued == []
    fresh = _claim(client, world, _echo(_consent(client, world)))  # a new consent agrees
    assert fresh.status_code == 202, fresh.text


def test_a_change_to_the_list_between_consent_and_claim_is_consent_changed(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    _set_pages(world, 3)
    meter = Meter()
    readers = Readers(known=("q4", "q5"))
    client = _client(sm, wired(sm, meter, readers))
    consent = _consent(client, world)
    readers.known = ("q4", "q5", "q6")  # the readers now prove one more question absent
    stale = _claim(client, world, _echo(consent))
    assert (stale.status_code, _code(stale)) == (409, "consent_changed")
    assert _rows(world) == 0 and meter.reserved == []
    fresh = _claim(client, world, _echo(_consent(client, world)))
    assert fresh.status_code == 202, fresh.text


def test_a_list_the_person_never_saw_cannot_be_consented_to(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    """Shown no list (maybe missing) and the readers now prove one: it is a new consent."""
    _set_pages(world, 3)
    readers = Readers(known=None)
    client = _client(sm, wired(sm, readers=readers))
    consent = _consent(client, world)
    readers.known = MISSING
    stale = _claim(client, world, _echo(consent))
    assert (stale.status_code, _code(stale)) == (409, "consent_changed")


def test_the_claim_never_recomputes_what_the_consent_returned(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    _set_pages(world, 3)
    client = _client(sm, wired(sm, readers=Readers()))
    consent = _consent(client, world)
    forged = {**_echo(consent), "photos": "mp1:" + "f" * 64}
    refused = _claim(client, world, forged)
    assert (refused.status_code, _code(refused)) == (409, "pages_changed")
