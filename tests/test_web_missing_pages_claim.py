"""Missing pages B5: the claim routes (student, teacher) at the HTTP seam (design v17 §0.1, §4.1.1).

What this file proves, each with a test that goes red without the rule:

* **Who may claim.** The owning student and the uploading teacher, and nobody else: another
  student, another teacher, a school admin of the uploader's school, a platform admin and an
  assistant acting for the uploader all get the same 404 as an unknown id, and nothing of the
  record is read for them (the wiring is never asked). Wrong roles are 403, anonymous is 401, an
  unverified student is refused before any work.
* **Nothing is admitted in production.** With no wiring (the default), even the owner of a record
  with both switches on gets ``feature_off`` and no row.
* **The refusals that write nothing.** Not flagged, no readers, a sheet and a contradiction each
  give their code, no generation row, no job and an untouched record (ordinary marking stands).
* **Commit, then enqueue.** The job is handed on only after the claim is committed, once, and a
  failure to hand it on is a 503 that keeps the row (it expires, it is not retried).
* **Double claims and races.** A second claim is ``already_running``; two at once admit exactly one,
  enqueue exactly one, and leave one row, on the main lane and on the side lane (where the ordinary
  run claim does not help and only the live-claim check stands).
* **Echo, never recompute.** The claim carries the ``photos`` the person consented to; crops
  reordered after consent are refused (``pages_changed``), and a route that recomputed them would
  admit.
* **Billing seam.** The injected ``reserve_run`` runs once per admitted generation, inside the
  claim's transaction, keyed by ``uuid5`` of the generation id; never on a refusal, a double claim
  or the losing side of a race; a refusal from it rolls the whole claim back. The default refuses.
* **No real charge.** No path writes a usage row; the routes do not even depend on the meter.

The database is one throwaway per module, built from the ORM, as in ``test_missing_pages_claim``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from lemely.core.missing_pages import ImageEvidence, OrdinalVote, PaperVote
from lemely.core.missing_pages.formats import ConfirmedPaper
from lemely.db import missing_pages_claim as mpc
from lemely.db import missing_pages_lifecycle as life
from lemely.db.missing_pages_repo import FeatureOffError
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.missing_pages import MarkingGeneration
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.web.app import create_app
from lemely.web.deps import get_lease_policy, get_missing_pages_inputs, get_user_mirror
from lemely.web.routers import missing_pages as routes
from lemely.web.services.missing_pages_claim import (
    ClaimContext,
    UnwiredClaimWiring,
    run_job_key,
)
from lemely.web.services.missing_pages_wiring import ServerClaimWiring
from lemely.web.usage import get_usage_meter
from tests.marking_fixtures import seed_user
from tests.mp_claim_support import (
    EVIDENCE,
    MISSING,
    PAPER,
    POLICY,
    STAMP,
    StudentWorld,
    TeacherWorld,
    World,
    paper_row,
    seed_school_admin,
    set_switches,
    throwaway_database,
    upload_row,
)
from tests.tutoring_db import act_as, anonymous

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI
    from sqlalchemy.orm import Session, sessionmaker


STUDENT_URL = "/api/student/uploads/{id}/missing-pages/claim"
TEACHER_URL = "/api/papers/{id}/missing-pages/claim"
NO_STORE = "private, no-store"
DIGEST_RE = r"^[0-9a-f]{64}$"
USAGE_TABLES = ("usage_jobs", "usage_entries", "usage_debts", "usage_grants")


# --- the wiring a test injects ----------------------------------------------------------------


def identified(paper: str = PAPER, pages: int = 2) -> tuple[ImageEvidence, ...]:
    """Every question page named by its layout and its code, and no sheet: ``identified`` (B3)."""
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


def _one(**over: Any) -> tuple[ImageEvidence, ...]:
    """One question page, identified, with the given fields changed."""
    return (_replace(identified(pages=1)[0], **over),)


def _replace(evidence: ImageEvidence, **over: Any) -> ImageEvidence:
    return dataclasses.replace(evidence, **over)


def flagged_context(**over: Any) -> ClaimContext:
    """A flagged record whose pages are all identified, on the seeds' paper."""
    values: dict[str, Any] = {
        "flagged": True,
        "evidence": identified(),
        "confirmed_paper": PAPER,
        "format": "theory",
    }
    values.update(over)
    return ClaimContext(**values)


def photos_of(record: Upload | TeacherPaper) -> str:
    """A stand-in for the real photos identity: the file name and the crops *in stored order*."""
    body = json.dumps(
        {"name": record.original_filename, "crops": record.page_crops}, sort_keys=True
    )
    return "t1:" + hashlib.sha256(body.encode()).hexdigest()


def consent_photos(world: World) -> str:
    """What the consent read would show now: the record as it is in the database."""
    if world.kind == "student":
        return photos_of(upload_row(world.sm, world.record_id))
    return photos_of(paper_row(world.sm, world.record_id))


@dataclass
class Enqueued:
    admitted: mpc.Admitted
    visible_state: str | None  # the row's state as a *separate* connection saw it at that moment
    upload_id: uuid.UUID | None
    paper_id: uuid.UUID | None


@dataclass
class Reserved:
    """One call of ``reserve_run``, with what it could see from inside the claim."""

    key: uuid.UUID
    generation_id: uuid.UUID
    actor_id: uuid.UUID
    upload_id: uuid.UUID | None
    paper_id: uuid.UUID | None
    state_in_claim: str | None  # the claimed row, read in the claim's own session
    state_elsewhere: str | None  # the same row from another connection: nothing is committed yet


@dataclass
class Wiring:
    """The injected wiring: records every call, and reads the row the way a worker would.

    ``reserve_run`` writes its key into ``mp_test_reservations`` in the claim's own session, as the
    real ledger would write a job row: the key is the primary key (one job per key, enforced by the
    database) and the row lives and dies with the claim's transaction.
    """

    sm: sessionmaker[Session]
    ctx: ClaimContext = field(default_factory=flagged_context)
    enqueue_error: Exception | None = None
    reserve_error: Exception | None = None
    contexts: int = 0
    enqueued: list[Enqueued] = field(default_factory=list)
    reserved: list[Reserved] = field(default_factory=list)
    gate: threading.Barrier | None = None

    def context(
        self,
        *,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
        confirmed_paper: ConfirmedPaper | None = None,
    ) -> ClaimContext:
        self.contexts += 1
        if self.gate is not None:
            self.gate.wait(15)  # hold every racer here so they enter the claim together
        return self.ctx

    def inputs_of(self, record: Upload | TeacherPaper) -> life.CurrentInputs:
        return life.CurrentInputs(photos=photos_of(record))

    def reserve_run(
        self,
        session: Session,
        admitted: mpc.Admitted,
        *,
        key: uuid.UUID,
        actor_id: uuid.UUID,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
    ) -> None:
        if self.reserve_error is not None:
            raise self.reserve_error
        state = sa.select(MarkingGeneration.state).where(
            MarkingGeneration.id == admitted.generation_id
        )
        with self.sm() as elsewhere:
            seen_elsewhere = elsewhere.scalar(state)
        session.execute(
            sa.text("INSERT INTO mp_test_reservations (key, generation_id) VALUES (:k, :g)"),
            {"k": key, "g": admitted.generation_id},
        )
        self.reserved.append(
            Reserved(
                key,
                admitted.generation_id,
                actor_id,
                upload_id,
                paper_id,
                session.scalar(state),
                seen_elsewhere,
            )
        )

    def enqueue(
        self,
        admitted: mpc.Admitted,
        *,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
    ) -> None:
        if self.enqueue_error is not None:
            raise self.enqueue_error
        with self.sm() as session:  # a fresh connection sees only what was committed
            state = session.scalar(
                sa.select(MarkingGeneration.state).where(
                    MarkingGeneration.id == admitted.generation_id
                )
            )
        self.enqueued.append(Enqueued(admitted, state, upload_id, paper_id))


# --- plumbing ---------------------------------------------------------------------------------


class _Mirror:
    """Only ``get_by_id`` is read, by ``require_verified_email``."""

    def __init__(self, verified: bool) -> None:
        self.verified = verified

    def get_by_id(self, user_id: uuid.UUID) -> Any:
        return type(
            "User", (), {"email_verified_at": datetime.now(UTC) if self.verified else None}
        )()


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


def reservations(sm: sessionmaker[Session]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """The committed reservations as ``(key, generation_id)``."""
    with sm() as session:
        rows = session.execute(
            sa.text("SELECT key, generation_id FROM mp_test_reservations ORDER BY generation_id")
        )
        return [(row.key, row.generation_id) for row in rows]


@pytest.fixture
def switches_on(sm: sessionmaker[Session]) -> Iterator[None]:
    set_switches(sm)
    yield
    set_switches(sm, main=False, mcq=False)


def _app(sm: sessionmaker[Session], wiring: Wiring | None, *, verified: bool = True) -> FastAPI:
    """The real app with the database, the lease policy and (optionally) the wiring replaced."""
    app = create_app()
    app.dependency_overrides[routes.get_claim_sessionmaker] = lambda: sm
    app.dependency_overrides[get_lease_policy] = lambda: POLICY
    app.dependency_overrides[get_user_mirror] = lambda: _Mirror(verified)
    if wiring is not None:
        app.dependency_overrides[routes.get_claim_wiring] = lambda: wiring
    return app


def _client(
    sm: sessionmaker[Session], wiring: Wiring | None, *, verified: bool = True
) -> TestClient:
    return TestClient(_app(sm, wiring, verified=verified))


def _url(world: World) -> str:
    return (STUDENT_URL if world.kind == "student" else TEACHER_URL).format(id=world.record_id)


def _claim(
    client: TestClient,
    world: World,
    actor: uuid.UUID | None = None,
    role: Role | None = None,
    **kw: Any,
) -> Any:
    act_as(client, actor or world.actor, role or world.role)
    body = {"photos": consent_photos(world), **(kw.pop("json", None) or {})}
    return client.post(_url(world), json=body, **kw)


def _usage(sm: sessionmaker[Session]) -> tuple[int, ...]:
    with sm() as session:
        return tuple(
            int(session.scalar(sa.text(f"SELECT count(*) FROM {table}")) or 0)  # noqa: S608
            for table in USAGE_TABLES
        )


def _code(response: Any) -> str:
    return str(response.json()["detail"]["code"])


@pytest.fixture(params=["student", "teacher"])
def world(request: pytest.FixtureRequest, sm: sessionmaker[Session]) -> World:
    """The checks every record shares run on a student upload and on a teacher paper."""
    return StudentWorld(sm) if request.param == "student" else TeacherWorld(sm)


# --- an admitted claim ------------------------------------------------------------------------


def test_the_owner_claims_and_the_answer_names_only_the_generation(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    wiring = Wiring(sm)
    response = _claim(_client(sm, wiring), world)
    assert response.status_code == 202, response.text
    row = world.generations()[0]
    assert response.json() == {
        "generationId": str(row.id),
        "generation": 1,
        "lane": "main",
    }
    assert response.headers["cache-control"] == NO_STORE
    assert (row.state, row.consent_by, row.scope) == (
        "claimed",
        world.actor,
        "unverified_completeness",
    )
    assert len(world.generations()) == 1


def test_a_student_side_run_acquires_and_its_token_reaches_the_worker_never_the_browser(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm, live_attempt=True)  # an official result: the run is a side run
    wiring = Wiring(sm)
    response = _claim(_client(sm, wiring), world)
    assert response.status_code == 202, response.text
    assert response.json()["lane"] == "side"
    (job,) = wiring.enqueued
    assert job.admitted.acquired is not None
    token = str(job.admitted.acquired.lease_token)
    assert token in str(world.generations()[0].lease_token)
    assert token not in response.text
    assert "lease" not in response.text.lower()
    assert "token" not in response.text.lower()


def test_the_job_is_handed_on_once_and_only_after_the_claim_is_committed(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    wiring = Wiring(sm)
    assert _claim(_client(sm, wiring), world).status_code == 202
    (job,) = wiring.enqueued
    assert job.visible_state == "claimed"  # another connection already saw the committed row
    assert job.admitted.generation_id == world.generations()[0].id
    assert (job.upload_id, job.paper_id) == (
        world.ids.get("upload_id"),
        world.ids.get("paper_id"),
    )


def test_a_job_that_cannot_be_handed_on_is_a_503_and_the_row_stays_to_expire(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    wiring = Wiring(sm, enqueue_error=RuntimeError("queue down"))
    client = _client(sm, wiring)
    response = _claim(client, world)
    assert (response.status_code, _code(response)) == (503, "try_again")
    assert response.headers["retry-after"] == "2"
    assert "queue down" not in response.text
    assert [g.state for g in world.generations()] == ["claimed"]
    # Nothing retries by itself, and the live row is not a second chance to start another run.
    again = _claim(client, world)
    assert (again.status_code, _code(again)) == (409, "already_running")
    assert len(world.generations()) == 1


# --- who may claim ----------------------------------------------------------------------------


def _strangers(sm: sessionmaker[Session], world: World) -> list[tuple[str, uuid.UUID, Role]]:
    """Everyone who is not the owner and may reach the route with the right role."""
    if world.kind == "student":
        return [("another student", seed_user(sm, Role.student), Role.student)]
    uploader = world.actor
    return [
        ("another teacher", seed_user(sm, Role.teacher), Role.teacher),
        (
            "the school admin of the uploader's school",
            seed_school_admin(sm, uploader),
            Role.school_admin,
        ),
        ("a platform admin", seed_user(sm, Role.platform_admin), Role.platform_admin),
    ]


def test_everyone_but_the_owner_gets_the_404_of_an_unknown_record_and_nothing_is_read(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    wiring = Wiring(sm)
    client = _client(sm, wiring)
    for who, actor, role in _strangers(sm, world):
        response = _claim(client, world, actor=actor, role=role)
        assert response.status_code == 404, who
        assert response.json()["detail"].startswith("Unknown paper: "), who
    assert wiring.contexts == 0  # no photograph was read, no job queued, for any stranger
    assert wiring.enqueued == []
    assert world.generations() == []


def test_an_unknown_deleted_and_malformed_id_are_the_same_404_for_the_owner(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    client = _client(sm, Wiring(sm))
    world.delete()
    base = _url(world)
    for url in (
        base,
        base.replace(str(world.record_id), str(uuid.uuid4())),
        base.replace(str(world.record_id), "not-a-uuid"),
    ):
        act_as(client, world.actor, world.role)
        response = client.post(url, json={"photos": "t1:" + "0" * 64})
        assert response.status_code == 404, url
        assert response.json()["detail"].startswith("Unknown paper: ")
    assert world.generations() == []


def test_an_assistant_acting_for_the_uploader_may_not_claim_for_them(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The acting-teacher header would lend an assistant the uploader's identity: the owner only."""
    world = TeacherWorld(sm)
    wiring = Wiring(sm)
    other = seed_user(sm, Role.teacher)
    response = _claim(
        _client(sm, wiring),
        world,
        actor=other,
        role=Role.teacher,
        headers={"X-Lemely-Acting-Teacher": str(world.actor)},
    )
    assert response.status_code == 404
    assert wiring.contexts == 0
    assert world.generations() == []


def test_a_role_the_route_does_not_name_is_a_403_and_anonymous_is_a_401(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    wiring = Wiring(sm)
    client = _client(sm, wiring)
    student, teacher = StudentWorld(sm), TeacherWorld(sm)
    assert _claim(client, student, actor=teacher.actor, role=Role.teacher).status_code == 403
    assert _claim(client, student, actor=student.actor, role=Role.parent).status_code == 403
    assert _claim(client, teacher, actor=student.actor, role=Role.student).status_code == 403
    anonymous(client)
    assert client.post(_url(student)).status_code == 401
    assert client.post(_url(teacher)).status_code == 401
    assert wiring.contexts == 0 and student.generations() == [] and teacher.generations() == []


def test_an_unverified_student_is_refused_before_any_work_and_no_row_is_written(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm)
    wiring = Wiring(sm)
    response = _claim(_client(sm, wiring, verified=False), world)
    assert response.status_code == 403
    assert response.json()["detail"] == {"code": "email_unverified"}
    assert wiring.contexts == 0 and world.generations() == []


def test_ownership_is_not_the_role_the_token_carries(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """A school admin who uploaded the paper is its uploader, so the owner may claim in any role."""
    world = TeacherWorld(sm)
    wiring = Wiring(sm)
    response = _claim(_client(sm, wiring), world, role=Role.school_admin)
    assert response.status_code == 202, response.text


# --- production wiring ------------------------------------------------------------------------


def test_the_production_wiring_has_no_meter_and_no_queue(sm: sessionmaker[Session]) -> None:
    """The real pieces are wired, the meter and the queue are not: so nothing can be admitted."""
    wiring = routes.get_claim_wiring(sm, get_missing_pages_inputs())
    assert isinstance(wiring, ServerClaimWiring)
    with pytest.raises(FeatureOffError):
        wiring.context(upload_id=uuid.uuid4(), paper_id=None, confirmed_paper=None)
    with pytest.raises(FeatureOffError):
        wiring.reserve_run(
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            key=uuid.uuid4(),
            actor_id=uuid.uuid4(),
            upload_id=uuid.uuid4(),
            paper_id=None,
        )


def test_in_production_nothing_is_admitted_even_with_the_switches_on(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    client = _client(sm, None)  # the real, unreplaced wiring
    response = _claim(client, world)
    assert (response.status_code, _code(response)) == (409, "feature_off")
    assert world.generations() == []
    # The owner gate still comes first: a stranger learns nothing, not even that it is off.
    stranger = seed_user(sm, world.role)
    assert _claim(client, world, actor=stranger).status_code == 404
    assert _usage(sm) == (0,) * len(USAGE_TABLES)
    assert reservations(sm) == []


def test_the_unwired_billing_hook_refuses_so_an_admitted_claim_is_never_unmetered() -> None:
    with pytest.raises(FeatureOffError):
        UnwiredClaimWiring().reserve_run(
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            key=uuid.uuid4(),
            actor_id=uuid.uuid4(),
            upload_id=uuid.uuid4(),
            paper_id=None,
        )


# --- refusals that write nothing --------------------------------------------------------------


def _snapshot(world: World) -> Any:
    """What ordinary marking reads of the record: status, clock and the official run's key."""
    if isinstance(world, StudentWorld):
        return world.official_state()
    assert isinstance(world, TeacherWorld)
    return (world.status(), world.updated_at(), world.stamp())


NO_ROW_CASES: dict[str, tuple[ClaimContext, str]] = {
    "not_flagged": (flagged_context(flagged=False), "nothing_missing"),
    "no_readers": (flagged_context(evidence=None), "clearer_photos_needed"),
    "no_images": (flagged_context(evidence=()), "clearer_photos_needed"),
    "a_page_without_identity": (
        flagged_context(evidence=_one(code=PaperVote("abstains"), layout=PaperVote("abstains"))),
        "clearer_photos_needed",
    ),
    "a_sheet": (flagged_context(evidence=_one(sheet="sheet")), "answer_sheet_unsupported"),
    "another_papers_code": (
        flagged_context(evidence=_one(code=PaperVote("names", "0625/22/M/J/25"))),
        "hold_contradiction",
    ),
}


@pytest.mark.parametrize("case", sorted(NO_ROW_CASES))
def test_a_local_refusal_writes_no_row_queues_no_job_and_leaves_ordinary_marking_alone(
    sm: sessionmaker[Session], switches_on: None, world: World, case: str
) -> None:
    ctx, code = NO_ROW_CASES[case]
    wiring = Wiring(sm, ctx=ctx)
    before = _snapshot(world)
    response = _claim(_client(sm, wiring), world)
    assert (response.status_code, _code(response)) == (409, code)
    assert response.headers["cache-control"] == NO_STORE
    assert world.generations() == []
    assert wiring.enqueued == []
    assert wiring.reserved == [] and reservations(sm) == []
    assert _snapshot(world) == before  # N1: nothing about ordinary marking changed
    assert _usage(sm) == (0,) * len(USAGE_TABLES)


def test_the_refusal_answer_has_a_code_and_no_prose(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    response = _claim(_client(sm, Wiring(sm, ctx=flagged_context(evidence=None))), world)
    assert response.json() == {"detail": {"code": "clearer_photos_needed"}}


# --- refusals the claim itself decides --------------------------------------------------------


def test_with_the_switch_off_the_claim_is_feature_off_and_writes_no_row(
    sm: sessionmaker[Session], world: World
) -> None:
    set_switches(sm, main=False, mcq=False)
    wiring = Wiring(sm)
    response = _claim(_client(sm, wiring), world)
    assert (response.status_code, _code(response)) == (409, "feature_off")
    assert world.generations() == [] and wiring.enqueued == []
    assert _nothing_reserved(sm, wiring)


def _nothing_reserved(sm: sessionmaker[Session], wiring: Wiring) -> bool:
    return wiring.reserved == [] and reservations(sm) == []


def test_photos_that_are_not_the_ones_consented_to_are_refused(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    wiring = Wiring(sm)
    response = _claim(_client(sm, wiring), world, json={"photos": "t1:" + "0" * 64})
    assert (response.status_code, _code(response)) == (409, "pages_changed")
    assert world.generations() == [] and wiring.enqueued == []
    assert _nothing_reserved(sm, wiring)


CROPS = [{"page": 1, "box": [0, 0, 10, 10]}, {"page": 2, "box": [0, 0, 20, 20]}]


def _set_crops(world: World, crops: list[dict[str, Any]]) -> None:
    model = Upload if world.kind == "student" else TeacherPaper
    with world.sm.begin() as session:
        session.execute(
            sa.update(model).where(model.id == world.record_id).values(page_crops=crops)
        )


def test_crops_reordered_after_consent_are_refused_and_a_fresh_consent_is_admitted(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    """The claim echoes what the person consented to: it never recomputes the photos itself."""
    _set_crops(world, CROPS)
    consented = consent_photos(world)  # what the person was shown
    _set_crops(world, list(reversed(CROPS)))  # the same pages in another order, after consent
    assert consent_photos(world) != consented  # the recipe sees crop order, or this proves nothing
    wiring = Wiring(sm)
    client = _client(sm, wiring)

    stale = _claim(client, world, json={"photos": consented})
    assert (stale.status_code, _code(stale)) == (409, "pages_changed")
    assert world.generations() == [] and wiring.enqueued == []
    assert _nothing_reserved(sm, wiring)

    fresh = _claim(client, world)  # a new consent read shows the new order, and agrees to it
    assert fresh.status_code == 202, fresh.text
    assert len(world.generations()) == 1


def test_the_body_must_carry_the_photos_that_were_consented_to(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    wiring = Wiring(sm)
    client = _client(sm, wiring)
    act_as(client, world.actor, world.role)
    for body in (
        None,
        {},
        {"listDigest": mpc.UNPROVEN_DIGEST},
        {"photos": ""},
        {"photos": "x" * 257},
    ):
        response = client.post(_url(world), json=body)
        assert response.status_code == 422, body
    shaped = _claim(client, world, json={"photos": "two\nlines"})  # the claim identity's separator
    assert (shaped.status_code, _code(shaped)) == (422, "claim_identity")
    assert (world.generations() == [] and wiring.contexts == 0) or world.generations() == []
    assert _nothing_reserved(sm, wiring)


def test_a_third_run_in_a_day_is_a_429_try_later(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    for number in (1, 2):
        world.claim_row(number=number, state="failed", acquired_ago=timedelta(hours=2))
    wiring = Wiring(sm)
    response = _claim(_client(sm, wiring), world)
    assert (response.status_code, _code(response)) == (429, "try_later")
    assert len(world.generations()) == 2 and wiring.enqueued == []
    assert _nothing_reserved(sm, wiring)


def test_a_start_fault_is_could_not_start_apart_from_the_daily_limit(
    sm: sessionmaker[Session], switches_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner decision 120: ``try_later`` is only the daily limit; a claim fault has its own code."""
    world = StudentWorld(sm, status=UploadStatus.complete, attempt=1, live_attempt=True)
    monkeypatch.setattr(mpc.life, "acquire", lambda *_args, **_kw: None)  # a side run's acquire
    wiring = Wiring(sm)
    response = _claim(_client(sm, wiring), world)
    assert (response.status_code, _code(response)) == (503, "could_not_start")
    assert response.headers["retry-after"] == "2"
    assert world.generations() == [] and wiring.enqueued == []  # rolled back, nothing handed on
    assert reservations(sm) == []  # whatever the hook wrote in the claim's transaction went too


def test_a_teacher_report_with_no_run_stamp_must_be_regraded_first(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = TeacherWorld(sm, report=True)  # an official report but no run stamp
    response = _claim(_client(sm, Wiring(sm)), world)
    assert (response.status_code, _code(response)) == (409, "regrade_first")
    assert world.generations() == []


# --- consent ----------------------------------------------------------------------------------


def test_a_known_early_claim_consents_to_the_list_the_person_was_shown(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    known = mpc.KnownEarly(missing=mpc.canonical_list(MISSING), evidence_version=EVIDENCE)
    wiring = Wiring(sm, ctx=flagged_context(known_missing=known))
    response = _claim(_client(sm, wiring), world, json={"listDigest": mpc.list_digest(MISSING)})
    assert response.status_code == 202, response.text
    row = world.generations()[0]
    assert (row.scope, row.completeness_basis) == ("partial", "known_missing")
    assert row.scope_snapshot["list_digest"] == mpc.list_digest(MISSING)
    assert row.scope_snapshot["venue"] == (
        "student_web" if world.kind == "student" else "teacher_web"
    )


@pytest.mark.parametrize(
    "body", [None, {"listDigest": mpc.list_digest(("q9",))}], ids=["none", "other"]
)
def test_a_list_that_is_not_the_one_the_person_saw_is_consent_changed(
    sm: sessionmaker[Session], switches_on: None, world: World, body: dict[str, str] | None
) -> None:
    known = mpc.KnownEarly(missing=mpc.canonical_list(MISSING), evidence_version=EVIDENCE)
    wiring = Wiring(sm, ctx=flagged_context(known_missing=known))
    response = _claim(_client(sm, wiring), world, json=body)
    assert (response.status_code, _code(response)) == (409, "consent_changed")
    assert world.generations() == [] and wiring.enqueued == []
    assert _nothing_reserved(sm, wiring)


def test_a_client_cannot_name_the_missing_list_or_send_a_malformed_digest(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    client = _client(sm, Wiring(sm))
    for body in ({"listDigest": "xyz"}, {"missing": ["q1"]}, {"listDigest": "A" * 64}):
        assert _claim(client, world, json=body).status_code == 422, body
    assert world.generations() == []


# --- double claim and races -------------------------------------------------------------------


@pytest.fixture(params=["student", "teacher"])
def side_world(request: pytest.FixtureRequest, sm: sessionmaker[Session]) -> World:
    """A record that already has an official result, so a claim on it is a side run.

    A side run never touches the record's status, so nothing but the live-claim check (and, last of
    all, the unique index) stands between a second claim and a second row.
    """
    if request.param == "student":
        return StudentWorld(sm, status=UploadStatus.complete, attempt=1, live_attempt=True)
    return TeacherWorld(sm, status=UploadStatus.complete, report=True, stamp=STAMP)


def _race(sm: sessionmaker[Session], world: World, wiring: Wiring) -> list[tuple[int, str | None]]:
    """Two claims by the owner, both past the owner gate before either enters the claim."""
    wiring.gate = threading.Barrier(2)
    app = _app(sm, wiring)
    results: list[tuple[int, str | None]] = []
    errors: list[BaseException] = []

    def go() -> None:
        try:
            response = _claim(TestClient(app), world)
            code = None if response.status_code == 202 else _code(response)
            results.append((response.status_code, code))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not errors, errors
    return results


def _one_generation_one_job_one_reservation(
    sm: sessionmaker[Session], world: World, wiring: Wiring
) -> None:
    (row,) = world.generations()
    assert len(wiring.enqueued) == 1
    assert [r.generation_id for r in wiring.reserved] == [row.id]
    assert reservations(sm) == [(run_job_key(row.id), row.id)]
    assert _usage(sm) == (0,) * len(USAGE_TABLES)


def test_a_second_claim_while_the_first_is_live_is_already_running(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    wiring = Wiring(sm)
    client = _client(sm, wiring)
    assert _claim(client, world).status_code == 202
    second = _claim(client, world)
    assert (second.status_code, _code(second)) == (409, "already_running")
    _one_generation_one_job_one_reservation(sm, world, wiring)


def test_a_second_claim_on_a_side_run_is_already_running(
    sm: sessionmaker[Session], switches_on: None, side_world: World
) -> None:
    wiring = Wiring(sm)
    client = _client(sm, wiring)
    first = _claim(client, side_world)
    assert (first.status_code, first.json()["lane"]) == (202, "side"), first.text
    second = _claim(client, side_world)
    assert (second.status_code, _code(second)) == (409, "already_running")
    _one_generation_one_job_one_reservation(sm, side_world, wiring)


def test_two_claims_at_once_admit_exactly_one_and_queue_exactly_one_job(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    wiring = Wiring(sm)
    assert sorted(_race(sm, world, wiring), key=str) == [(202, None), (409, "already_running")]
    _one_generation_one_job_one_reservation(sm, world, wiring)


def test_two_claims_at_once_on_a_side_run_admit_exactly_one_and_queue_exactly_one_job(
    sm: sessionmaker[Session], switches_on: None, side_world: World
) -> None:
    wiring = Wiring(sm)
    assert sorted(_race(sm, side_world, wiring), key=str) == [(202, None), (409, "already_running")]
    _one_generation_one_job_one_reservation(sm, side_world, wiring)


# --- the billing seam --------------------------------------------------------------------------


def test_an_admitted_claim_reserves_its_run_once_inside_its_own_transaction(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    wiring = Wiring(sm)
    assert _claim(_client(sm, wiring), world).status_code == 202
    (row,) = world.generations()
    (reserved,) = wiring.reserved
    # The key is pinned: uuid5 of the generation id under a fixed namespace, nothing random.
    namespace = uuid.uuid5(uuid.NAMESPACE_URL, "https://lemelyig.com/missing-pages/run")
    assert reserved.key == uuid.uuid5(namespace, f"missing_pages:{row.id}") == run_job_key(row.id)
    assert (reserved.generation_id, reserved.actor_id) == (row.id, world.actor)
    assert (reserved.upload_id, reserved.paper_id) == (
        world.ids.get("upload_id"),
        world.ids.get("paper_id"),
    )
    # It ran after the row existed and before anything committed: the claim's session saw the row,
    # another connection did not: a reservation and its generation commit together, or not at all.
    assert (reserved.state_in_claim, reserved.state_elsewhere) == ("claimed", None)
    assert reservations(sm) == [(reserved.key, row.id)]


def test_a_refusal_from_the_billing_hook_rolls_the_whole_claim_back(
    sm: sessionmaker[Session], switches_on: None, world: World
) -> None:
    wiring = Wiring(sm, reserve_error=FeatureOffError())
    response = _claim(_client(sm, wiring), world)
    assert (response.status_code, _code(response)) == (409, "feature_off")
    assert world.generations() == [] and wiring.enqueued == []  # no row without a reservation
    assert reservations(sm) == []


def test_each_generation_has_its_own_key_and_the_ledger_cannot_hold_two_for_one(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    for build in (StudentWorld, TeacherWorld, StudentWorld):
        assert _claim(_client(sm, Wiring(sm)), build(sm)).status_code == 202
    keys = {key for key, _ in reservations(sm)}
    assert len(keys) == 3  # three generations, three distinct keys, none reused
    with pytest.raises(sa.exc.IntegrityError), sm.begin() as session:  # the same key twice: refused
        (key, generation_id) = reservations(sm)[0]
        session.execute(
            sa.text("INSERT INTO mp_test_reservations (key, generation_id) VALUES (:k, :g)"),
            {"k": key, "g": generation_id},
        )


# --- no charge --------------------------------------------------------------------------------


def _dependency_calls(route: APIRoute) -> set[Any]:
    seen: set[Any] = set()
    stack = [route.dependant]
    while stack:
        dependant = stack.pop()
        if dependant.call is not None:
            seen.add(dependant.call)
        stack.extend(dependant.dependencies)
    return seen


def test_the_claim_and_consent_routes_do_not_depend_on_the_usage_meter() -> None:
    claim_routes = [r for r in routes.router.routes if isinstance(r, APIRoute)]
    assert sorted(r.path for r in claim_routes) == [
        "/api/papers/{paper_id}/missing-pages/claim",
        "/api/papers/{paper_id}/missing-pages/consent",
        "/api/student/uploads/{upload_id}/missing-pages/claim",
        "/api/student/uploads/{upload_id}/missing-pages/consent",
    ]
    for route in claim_routes:
        assert get_usage_meter not in _dependency_calls(route), route.path


def test_no_path_through_the_claim_writes_a_usage_row(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    before = _usage(sm)
    for build in (StudentWorld, TeacherWorld):
        world = build(sm)
        client = _client(sm, Wiring(sm))
        _claim(client, world)  # admitted
        _claim(client, world)  # already running
        stranger = seed_user(sm, world.role)
        _claim(client, world, actor=stranger)  # not found
        _claim(
            _client(sm, Wiring(sm, ctx=flagged_context(evidence=None))), build(sm)
        )  # clearer photos
    assert _usage(sm) == before
