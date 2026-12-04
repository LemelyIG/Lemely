"""Missing pages B8 slice 7: claim admission (design v17 §§2, 2.2 item 3, 4.1, 4.1.1, 6.1, 6.2).

``lemely.db.missing_pages_claim`` is the one entry that inserts a ``claimed`` generation. It takes
the §4.1 locks, authorizes the actor under them, cleans up expired claims, decides the lane from the
locked rows, applies the refusal set in a fixed order, claims the record on the main lane through
slice 2's session-taking ``claim_run_in`` and inserts the row, all in the caller's one transaction.

Each rule has a test that goes red without it. Races use two real connections; the database is one
throwaway per module, built from ``Base.metadata`` (the migration's own tests prove the schema
matches it). Seeds take their times from the database clock, never the test host's.
"""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa

from lemely.db import deletion_repo, upload_repo
from lemely.db import missing_pages_claim as mpc
from lemely.db import missing_pages_lifecycle as life
from lemely.db import missing_pages_repo as repo
from lemely.db.missing_pages_repo import FeatureOffError, NotFoundError, ShapeError
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.runtime.config import GradingSettings, load_settings
from lemely.web import deps
from tests.marking_fixtures import seed_user, wait_for_lock_waiters
from tests.mp_claim_support import (
    EVIDENCE,
    MISSING,
    PAPER,
    PHOTOS,
    POLICY,
    STAMP,
    StudentWorld,
    TeacherWorld,
    World,
    gen_row,
    in_thread,
    inputs_of,
    join,
    known_early,
    progress_attempt,
    seed_attempt,
    seed_school_admin,
    set_switches,
    throwaway_database,
    upload_progress,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

# --- T1: the lease policy is one configured value, read by worker and claim ------------------

_WORKER_ENTRY_POINTS = ["acquire", "begin_fenced", "renew", "write_progress", "end_without_result"]


@pytest.mark.parametrize("name", _WORKER_ENTRY_POINTS)
def test_a_worker_entry_point_takes_its_policy_with_no_default(name: str) -> None:
    """A caller that forgets the configured policy must fail loudly, not run on 900 s."""
    param = inspect.signature(getattr(life, name)).parameters["policy"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is inspect.Parameter.empty


@pytest.fixture
def _cleared_singletons() -> Iterator[None]:
    deps.get_lease_policy.cache_clear()
    deps.get_teacher_paper_repo.cache_clear()
    yield
    deps.get_lease_policy.cache_clear()
    deps.get_teacher_paper_repo.cache_clear()


def test_the_lease_policy_and_the_teacher_repo_read_one_stale_time(
    monkeypatch: pytest.MonkeyPatch, _cleared_singletons: None
) -> None:
    settings = load_settings().model_copy(
        update={"grading": GradingSettings(stale_run_after_seconds=300)}
    )
    monkeypatch.setattr(deps, "get_settings", lambda: settings)
    policy = deps.get_lease_policy()
    assert policy.teacher_main_stale_after == timedelta(seconds=300)
    assert deps.get_teacher_paper_repo()._stale_after == policy.teacher_main_stale_after


def test_the_lease_policy_defaults_to_the_pinned_900_seconds(_cleared_singletons: None) -> None:
    assert deps.get_lease_policy().teacher_main_stale_after == timedelta(seconds=900)


def test_claim_in_takes_its_policy_with_no_default() -> None:
    param = inspect.signature(mpc.claim_in).parameters["policy"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is inspect.Parameter.empty
    param = inspect.signature(mpc.claim).parameters["policy"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is inspect.Parameter.empty


# --- T2: a malformed request is refused before any database call ----------------------------


class _NoDatabase:
    """A session or sessionmaker that fails the test if anything touches it."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the database was touched ({name}) before the request was judged")


def _plain_request(**over: Any) -> mpc.ClaimRequest:
    values: dict[str, Any] = {
        "actor_id": uuid.uuid4(),
        "actor_role": Role.student,
        "upload_id": uuid.uuid4(),
        "paper_id": None,
        "photos": PHOTOS,
        "confirmed_paper": PAPER,
        "format": "theory",
        "admission": mpc.Unproven(),
        "consent": mpc.Consent(list_digest=mpc.UNPROVEN_DIGEST, venue="student_web"),
    }
    values.update(over)
    return mpc.ClaimRequest(**values)


def _known(**over: Any) -> mpc.ClaimRequest:
    admission = over.pop("admission", known_early())
    digest = mpc.list_digest(admission.missing)
    return _plain_request(
        admission=admission,
        consent=mpc.Consent(list_digest=digest, venue="student_web"),
        **over,
    )


_MALFORMED: dict[str, mpc.ClaimRequest] = {
    "empty_list": _known(admission=mpc.KnownEarly(missing=(), evidence_version="ev-1")),
    "repeated_leaf": _known(admission=mpc.KnownEarly(missing=("q4", "q4"), evidence_version="v1")),
    "blank_leaf": _known(admission=mpc.KnownEarly(missing=("",), evidence_version="v1")),
    "bad_evidence_shape": _known(admission=mpc.KnownEarly(missing=("q4",), evidence_version="a b")),
    "overlong_evidence": _known(
        admission=mpc.KnownEarly(missing=("q4",), evidence_version="v" * 65)
    ),
    "unproven_digest_not_empty_list": _plain_request(
        consent=mpc.Consent(list_digest="0" * 64, venue="student_web")
    ),
    "digest_not_hex": _plain_request(consent=mpc.Consent(list_digest="x", venue="student_web")),
    "format_without_paper": _plain_request(confirmed_paper=None, format="theory"),
    "paper_without_format": _plain_request(confirmed_paper=PAPER, format=None),
    "known_early_without_paper": _known(confirmed_paper=None, format=None),
    "unknown_format": _plain_request(format="essay"),
    "no_record": _plain_request(upload_id=None, paper_id=None),
    "two_records": _plain_request(paper_id=uuid.uuid4()),
    "empty_photos": _plain_request(photos=""),
    "newline_in_photos": _plain_request(photos="a\nb"),
    "newline_in_paper": _plain_request(confirmed_paper="0580\n42", format="theory"),
    "venue_does_not_fit_record": _plain_request(
        consent=mpc.Consent(list_digest=mpc.UNPROVEN_DIGEST, venue="teacher_web")
    ),
}


@pytest.mark.parametrize("name", sorted(_MALFORMED))
def test_a_malformed_request_is_refused_before_any_database_call(name: str) -> None:
    request = _MALFORMED[name]
    with pytest.raises(ShapeError) as raised:
        mpc.claim_in(_NoDatabase(), request, inputs_of=inputs_of, policy=POLICY)  # type: ignore[arg-type]
    assert raised.value.status == 422
    with pytest.raises(ShapeError):
        mpc.claim(_NoDatabase(), request, inputs_of=inputs_of, policy=POLICY)  # type: ignore[arg-type]


def test_a_well_formed_request_passes_validation() -> None:
    for request in (_plain_request(), _known(), _plain_request(confirmed_paper=None, format=None)):
        mpc.validate_request(request)


def test_the_list_digest_ignores_order_and_repeats_and_names_the_empty_list() -> None:
    assert mpc.list_digest(["q5", "q4"]) == mpc.list_digest(["q4", "q5"])
    assert mpc.list_digest(["q4", "q4"]) == mpc.list_digest(["q4"])
    assert mpc.list_digest(["q4"]) != mpc.list_digest(["q5"])
    assert mpc.UNPROVEN_DIGEST == hashlib.sha256(b"[]").hexdigest() == mpc.list_digest(())


# --- plumbing ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def sm() -> Iterator[sessionmaker[Session]]:
    """One throwaway database for the module, built from the ORM."""
    with throwaway_database() as maker:
        yield maker


@pytest.fixture
def switches_on(sm: sessionmaker[Session]) -> Iterator[None]:
    set_switches(sm)
    yield
    set_switches(sm, main=False, mcq=False)


def _claim(sm: sessionmaker[Session], request: mpc.ClaimRequest, **over: Any) -> mpc.Admitted:
    args: dict[str, Any] = {"inputs_of": inputs_of, "policy": POLICY}
    args.update(over)
    return mpc.claim(sm, request, **args)


def _world(sm: sessionmaker[Session], kind: str, **kw: Any) -> World:
    return StudentWorld(sm, **kw) if kind == "student" else TeacherWorld(sm, **kw)


@pytest.fixture(params=["student", "teacher"])
def kind(request: pytest.FixtureRequest) -> str:
    """The checks every record shares run on a student upload and on a teacher paper."""
    return str(request.param)


def _other_record_key(world: World) -> str:
    return next(iter(world.ids))


# --- T3: the locks, and who may claim (v17 §0.1, req. 1) --------------------------------------


def test_a_stranger_gets_not_found_and_not_even_the_cleanup_is_written(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind, status=UploadStatus.processing)
    expired = world.claim_row(expires=timedelta(seconds=-5))
    stranger = seed_user(sm, world.role)
    with pytest.raises(NotFoundError):
        _claim(sm, world.request(actor_id=stranger))
    row = gen_row(sm, expired)
    assert row.state == "claimed"  # expiry did not run: authorization is first
    assert world.status() is UploadStatus.processing
    assert len(world.generations()) == 1


def test_claim_in_writes_nothing_before_it_raises_not_found(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    """Even a caller that commits after the raise finds no cleanup: authorization runs first."""
    world = _world(sm, kind, status=UploadStatus.processing)
    expired = world.claim_row(expires=timedelta(seconds=-5))
    stranger = seed_user(sm, world.role)
    with sm() as session:
        with pytest.raises(NotFoundError):
            mpc.claim_in(
                session, world.request(actor_id=stranger), inputs_of=inputs_of, policy=POLICY
            )
        session.commit()
    assert gen_row(sm, expired).state == "claimed"
    assert world.status() is UploadStatus.processing


def test_a_deleted_record_is_not_found_and_nothing_is_created(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    world.delete()
    with pytest.raises(NotFoundError):
        _claim(sm, world.request())
    assert world.generations() == []


def test_an_absent_record_is_not_found(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    over: dict[str, Any] = {_other_record_key(world): uuid.uuid4()}
    with pytest.raises(NotFoundError):
        _claim(sm, world.request(**over))


def test_a_student_upload_is_claimable_by_its_owner_alone(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm)
    for actor, role in (
        (seed_user(sm, Role.student), Role.student),
        (seed_user(sm, Role.teacher), Role.teacher),
        (seed_user(sm, Role.platform_admin), Role.platform_admin),
        (seed_school_admin(sm, None), Role.school_admin),
    ):
        with pytest.raises(NotFoundError):
            _claim(sm, world.request(actor_id=actor, actor_role=role))
    assert world.generations() == []


def test_a_teacher_paper_is_not_claimable_by_someone_who_may_not_regrade_it(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = TeacherWorld(sm)
    elsewhere = seed_school_admin(sm, seed_user(sm, Role.teacher))  # admin of another school
    for actor, role in (
        (seed_user(sm, Role.teacher), Role.teacher),
        (seed_user(sm, Role.student), Role.student),
        (elsewhere, Role.school_admin),
    ):
        with pytest.raises(NotFoundError):
            _claim(sm, world.request(actor_id=actor, actor_role=role))
    assert world.generations() == []


def test_the_lock_timeout_is_the_delete_paths_own() -> None:
    assert mpc._LOCK_TIMEOUT == deletion_repo._LOCK_TIMEOUT


def test_a_lock_that_stays_busy_is_503_try_again_and_writes_nothing(
    sm: sessionmaker[Session], switches_on: None, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mpc, "_LOCK_TIMEOUT", "200ms")
    world = _world(sm, kind, status=UploadStatus.processing)
    expired = world.claim_row(expires=timedelta(seconds=-5))
    with sm.begin() as holder:
        world.lock_row(holder)
        with pytest.raises(mpc.LockBusyError) as raised:
            _claim(sm, world.request())
    assert raised.value.status == 503
    assert raised.value.code == "try_again"
    assert gen_row(sm, expired).state == "claimed"
    assert len(world.generations()) == 1


# --- T4: a refusal still commits the expiry cleanup (req. 8) ----------------------------------


def _owned_by_expired_main(
    sm: sessionmaker[Session], kind: str, **claim: Any
) -> tuple[World, uuid.UUID]:
    """A processing record whose expired main claim still owns it."""
    if kind == "student":
        world = StudentWorld(sm, status=UploadStatus.processing, attempt=1)
    else:
        world = TeacherWorld(sm, status=UploadStatus.processing, stamp=STAMP)
    claim.setdefault("expires", timedelta(seconds=-5))
    return world, world.claim_row(**claim)


def _feature_off(sm: sessionmaker[Session], kind: str) -> tuple[World, uuid.UUID, str, str, bool]:
    world, expired = _owned_by_expired_main(sm, kind)
    set_switches(sm, main=False, mcq=True)
    return world, expired, "feature_off", "queue_expired", True


def _try_later(sm: sessionmaker[Session], kind: str) -> tuple[World, uuid.UUID, str, str, bool]:
    world, expired = _owned_by_expired_main(sm, kind, number=3, acquired_ago=timedelta(minutes=5))
    for number in (1, 2):
        world.claim_row(number=number, state="failed", acquired_ago=timedelta(hours=1))
    return world, expired, "try_later", "worker_lost", True


def _side_while_processing(
    sm: sessionmaker[Session], kind: str
) -> tuple[World, uuid.UUID, str, str, bool]:
    if kind == "student":
        world: World = StudentWorld(
            sm, status=UploadStatus.processing, attempt=1, live_attempt=True
        )
    else:
        world = TeacherWorld(sm, status=UploadStatus.processing, report=True, stamp=STAMP)
    expired = world.claim_row(lane="side", expires=timedelta(seconds=-5))
    return world, expired, "already_running", "queue_expired", False  # a side run never frees it


def _regrade_first(sm: sessionmaker[Session], kind: str) -> tuple[World, uuid.UUID, str, str, bool]:
    world = TeacherWorld(sm, report=True, stamp=None)
    expired = world.claim_row(lane="side", expires=timedelta(seconds=-5))
    return world, expired, "regrade_first", "queue_expired", False


_CLEANUP_CASES = {
    "feature_off": (_feature_off, ("student", "teacher")),
    "try_later": (_try_later, ("student", "teacher")),
    "already_running": (_side_while_processing, ("student", "teacher")),
    "regrade_first": (_regrade_first, ("teacher",)),
}


@pytest.mark.parametrize("case", sorted(_CLEANUP_CASES))
def test_a_refusal_commits_the_expiry_cleanup_before_it_raises(
    sm: sessionmaker[Session], switches_on: None, kind: str, case: str
) -> None:
    build, kinds = _CLEANUP_CASES[case]
    if kind not in kinds:
        pytest.skip(f"{case} has no {kind} case")
    world, expired, code, reason, frees_record = build(sm, kind)
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request())
    assert raised.value.code == code
    row = gen_row(sm, expired)
    assert (row.state, row.hold_reason) == ("failed", reason)
    expected = UploadStatus.failed if frees_record else UploadStatus.processing
    if case == "regrade_first":
        expected = UploadStatus.pending
    assert world.status() is expected
    assert len(world.generations()) == len({g.generation for g in world.generations()})


def test_the_refusal_errors_carry_their_codes_and_statuses(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world, _, _, _, _ = _feature_off(sm, "student")
    with pytest.raises(FeatureOffError) as off:
        _claim(sm, world.request())
    assert (off.value.code, off.value.status) == ("feature_off", 409)
    world, _, _, _, _ = _try_later(sm, "student")
    set_switches(sm)
    with pytest.raises(life.TryLaterError) as later:
        _claim(sm, world.request())
    assert (later.value.code, later.value.status) == ("try_later", 429)


# --- T7: the refusal set ----------------------------------------------------------------------


def test_a_live_claim_gives_already_running_and_is_left_alone(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    live = world.claim_row(expires=timedelta(minutes=10))
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request())
    assert raised.value.code == "already_running"
    row = gen_row(sm, live)
    assert row.state == "claimed"
    assert len(world.generations()) == 1


def test_a_third_acquired_run_in_a_day_is_try_later(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    for number in (1, 2):
        world.claim_row(number=number, state="failed", acquired_ago=timedelta(hours=2))
    with pytest.raises(life.TryLaterError):
        _claim(sm, world.request())
    assert len(world.generations()) == 2


# --- more of the refusal set: the side lane's not-lost test and the order -----------------------


def _lost(world: World, kind: str, *, lost_in: timedelta) -> None:
    """Make the record ``processing`` with a clock that runs out ``lost_in`` from now."""
    stale = (
        POLICY.teacher_main_stale_after if kind == "teacher" else POLICY.student_main_stale_after
    )
    world.set_status(UploadStatus.processing)
    world.set_updated_at(-stale + lost_in)


def _official(sm: sessionmaker[Session], kind: str, **kw: Any) -> World:
    """A record that already has an official result (so a claim on it is a side run)."""
    kw.setdefault("status", UploadStatus.complete)
    if kind == "student":
        return StudentWorld(sm, attempt=1, live_attempt=True, **kw)
    return TeacherWorld(sm, report=True, stamp=STAMP, **kw)


def _only(world: World) -> Any:
    (row,) = world.generations()
    return row


def test_a_side_claim_on_a_record_that_is_processing_and_not_lost_is_already_running(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _official(sm, kind, status=UploadStatus.processing)
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request())
    assert raised.value.code == "already_running"
    assert world.generations() == []


def test_a_side_claim_on_a_lost_record_is_admitted(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _official(sm, kind)
    _lost(world, kind, lost_in=timedelta(seconds=-5))
    assert _claim(sm, world.request()).lane == "side"


def test_the_not_lost_test_reads_the_clock_after_the_lock_wait(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    """A record that runs out of clock while the claim waits for the lock is lost by then."""
    world = _official(sm, kind)
    _lost(world, kind, lost_in=timedelta(seconds=2))
    with sm.begin() as holder:
        world.lock_row(holder)
        thread, box = in_thread(lambda: _claim(sm, world.request()))
        assert wait_for_lock_waiters(sm, 1)
        time.sleep(
            2.5
        )  # past the moment the record became lost, still inside the claim's transaction
    join(thread)
    assert "error" not in box, box.get("error")
    assert box["value"].lane == "side"


def _delete_generations(sm: sessionmaker[Session], world: World, *, state: str) -> None:
    column = "upload_id" if world.kind == "student" else "teacher_paper_id"
    with sm.begin() as session:
        session.execute(
            sa.text(f"DELETE FROM marking_generations WHERE state = :s AND {column} = :r"),  # noqa: S608
            {"s": state, "r": world.record_id},
        )


def test_the_refusals_come_in_the_documented_order(
    sm: sessionmaker[Session],
    switches_on: None,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every fault is present at once; removing the one that refuses next shows the next refusal."""
    world = _official(sm, kind, status=UploadStatus.processing)
    request_args: dict[str, Any] = {
        "photos": "gone.pdf",
        "admission": known_early(),
        "digest": mpc.list_digest(("q9",)),
    }
    faults: list[tuple[str, Any]] = []
    set_switches(sm, main=False, mcq=True)
    faults.append(("feature_off", lambda: set_switches(sm)))
    if kind == "teacher":
        with sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == world.record_id)
                .values(run_started_at=None)
            )
        faults.append(("regrade_first", lambda: _set_stamp(sm, world, STAMP)))
    world.claim_row(number=3, lane="side", expires=timedelta(minutes=10))
    faults.append(("already_running", lambda: _delete_generations(sm, world, state="claimed")))
    faults.append(("already_running", lambda: _lost(world, kind, lost_in=timedelta(seconds=-5))))
    for number in (1, 2):
        world.claim_row(number=number, state="failed", acquired_ago=timedelta(hours=1), lane="side")
    faults.append(("try_later", lambda: _delete_generations(sm, world, state="failed")))
    faults.append(("photos_changed", lambda: request_args.update(photos=PHOTOS)))
    faults.append(("consent_mismatch", lambda: request_args.pop("digest")))
    monkeypatch.setattr(repo, "EVIDENCE_DENYLIST", frozenset({EVIDENCE}))
    faults.append(
        ("evidence_withdrawn", lambda: monkeypatch.setattr(repo, "EVIDENCE_DENYLIST", frozenset()))
    )
    for expected, remove in faults:
        with pytest.raises(repo.MissingPagesError) as raised:
            _claim(sm, world.request(**request_args))
        assert raised.value.code == expected
        remove()
    assert _claim(sm, world.request(**request_args)).lane == "side"


def _set_stamp(sm: sessionmaker[Session], world: World, stamp: datetime | None) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == world.record_id)
            .values(run_started_at=stamp)
        )


# --- T5: the lane is decided from the locked rows (req. 2) -----------------------------------


def test_the_request_has_no_lane_field() -> None:
    assert "lane" not in {f.name for f in dataclasses.fields(mpc.ClaimRequest)}


def test_a_record_with_no_official_result_claims_on_the_main_lane(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    admitted = _claim(sm, world.request())
    assert admitted.lane == "main"
    row = _only(world)
    assert (row.lane, row.state, row.generation) == ("main", "claimed", 1)
    assert row.id == admitted.generation_id


def test_a_record_with_an_official_result_claims_on_the_side_lane_and_leaves_it_alone(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _official(sm, kind)
    before = world.official_state()
    assert _claim(sm, world.request()).lane == "side"
    assert world.official_state() == before
    row = _only(world)
    assert row.lane == "side"
    if kind == "student":
        assert row.run_attempt == 1
    else:
        assert row.run_stamp == STAMP


@pytest.mark.parametrize(
    "status", [UploadStatus.complete, UploadStatus.failed, UploadStatus.pending]
)
def test_the_lane_follows_the_official_result_and_not_the_status(
    sm: sessionmaker[Session], switches_on: None, kind: str, status: UploadStatus
) -> None:
    assert _claim(sm, _official(sm, kind, status=status).request()).lane == "side"
    assert _claim(sm, _world(sm, kind, status=status).request()).lane == "main"


def test_a_deleted_attempt_is_not_an_official_result(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm, status=UploadStatus.complete, attempt=1)
    seed_attempt(sm, world.owner, world.upload, deleted_at=datetime.now(UTC))
    assert _claim(sm, world.request()).lane == "main"


def test_an_official_result_that_lands_during_the_lock_wait_makes_the_claim_a_side_run(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = TeacherWorld(sm, stamp=STAMP) if kind == "teacher" else StudentWorld(sm)
    with sm.begin() as holder:
        world.make_official(holder)  # holds the row until the block ends
        thread, box = in_thread(lambda: _claim(sm, world.request()))
        assert wait_for_lock_waiters(sm, 1)
    join(thread)
    assert "error" not in box, box.get("error")
    assert box["value"].lane == "side"


# --- T6: regrade_first (req. 3) ---------------------------------------------------------------


def test_a_teacher_side_claim_without_a_stamp_is_regrade_first_and_writes_no_row(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = TeacherWorld(sm, report=True, stamp=None, status=UploadStatus.complete)
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request())
    assert raised.value.code == "regrade_first"
    assert world.generations() == []


def test_a_teacher_main_claim_with_no_stamp_is_admitted_and_stamps_the_paper(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = TeacherWorld(sm)
    assert world.stamp() is None
    _claim(sm, world.request())
    assert world.stamp() is not None
    assert _only(world).run_stamp == world.stamp()


# --- T8: the record claim and the generation are one transaction (req. 6) ---------------------


def test_a_failed_generation_insert_rolls_the_record_claim_back(
    sm: sessionmaker[Session], switches_on: None, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(sm, kind, status=UploadStatus.failed)
    before = world.official_state()

    def failing_insert(*args: Any, **kw: Any) -> None:
        raise RuntimeError("the generation flush failed")

    monkeypatch.setattr(mpc, "_insert_generation", failing_insert)
    with pytest.raises(RuntimeError, match="flush failed"):
        _claim(sm, world.request())
    assert world.official_state() == before
    assert world.generations() == []
    if kind == "student":
        assert upload_progress(sm, world.record_id) is None  # no first attempt was begun


def test_a_record_claim_that_matches_nothing_is_already_running_with_only_the_cleanup_written(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    """The ordinary claim finds a live run (a live ordinary run, not a feature claim)."""
    if kind == "student":
        world: World = StudentWorld(sm, status=UploadStatus.processing, attempt=1)
    else:
        world = TeacherWorld(sm, status=UploadStatus.processing, stamp=STAMP)
    cleanup = world.claim_row(lane="side", expires=timedelta(seconds=-5))  # frees nothing
    before = world.official_state()
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request())
    assert raised.value.code == "already_running"
    assert gen_row(sm, cleanup).state == "failed"
    assert len(world.generations()) == 1
    assert world.official_state() == before


# --- T9: the attempt and stamp are read fresh (req. 5) ----------------------------------------


def _acquire(sm: sessionmaker[Session], generation_id: uuid.UUID) -> life.Acquired | None:
    with sm.begin() as session:
        return life.acquire(
            session, generation_id=generation_id, inputs_of=inputs_of, policy=POLICY
        )


def test_a_first_ever_student_claim_stores_attempt_one_and_the_worker_can_acquire(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm)
    admitted = _claim(sm, world.request())
    assert _only(world).run_attempt == 1 == progress_attempt(sm, world.upload)
    assert _acquire(sm, admitted.generation_id) is not None


def test_a_student_claim_after_earlier_runs_stores_the_next_attempt(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm, status=UploadStatus.failed, attempt=3)
    admitted = _claim(sm, world.request())
    assert _only(world).run_attempt == 4 == progress_attempt(sm, world.upload)
    assert _acquire(sm, admitted.generation_id) is not None


def test_a_teacher_main_claim_stores_the_stamp_the_paper_now_carries(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = TeacherWorld(sm, stamp=STAMP, status=UploadStatus.failed)
    admitted = _claim(sm, world.request())
    assert world.stamp() != STAMP
    assert _only(world).run_stamp == world.stamp()
    assert _acquire(sm, admitted.generation_id) is not None


def test_an_ordinary_run_that_ends_during_the_lock_wait_leaves_the_post_commit_attempt(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The claim queues on the progress row; the attempt it stores is read after that wait."""
    world = StudentWorld(sm, status=UploadStatus.failed, attempt=1)
    with sm.begin() as holder:
        upload_repo.claim_run_in(holder, world.upload, stale_after=POLICY.student_main_stale_after)
        holder.execute(
            sa.update(Upload).where(Upload.id == world.upload).values(status=UploadStatus.failed)
        )
        thread, box = in_thread(lambda: _claim(sm, world.request()))
        assert wait_for_lock_waiters(sm, 1)
    join(thread)
    assert "error" not in box, box.get("error")
    assert _only(world).run_attempt == 3 == progress_attempt(sm, world.upload)
    assert _acquire(sm, box["value"].generation_id) is not None


# --- T10: a known-early claim commits its snapshot (req. 4) -----------------------------------


def test_a_known_early_claim_stores_the_consented_snapshot(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    _claim(sm, world.request(admission=known_early()))
    row = _only(world)
    venue = "student_web" if kind == "student" else "teacher_web"
    assert (row.scope, row.completeness_basis, row.evidence_version) == (
        "partial",
        "known_missing",
        EVIDENCE,
    )
    assert row.scope_snapshot == {
        "missing": list(MISSING),
        "list_digest": mpc.list_digest(MISSING),
        "venue": venue,
        "claim_identity": life.make_claim_identity(PHOTOS, PAPER),
    }
    assert row.consent_by == world.actor
    assert row.consent_at is not None
    assert row.input_revision is None  # bound at resolution, not at claim
    assert row.claim_identity == life.make_claim_identity(PHOTOS, PAPER)
    assert (row.format, row.main_epoch, row.mcq_epoch) == ("theory", 0, 0)


def test_an_unproven_claim_stores_consent_and_no_basis(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    _claim(sm, world.request())
    row = _only(world)
    assert (row.scope, row.completeness_basis, row.evidence_version, row.scope_snapshot) == (
        "unverified_completeness",
        None,
        None,
        None,
    )
    assert row.consent_by == world.actor
    assert row.consent_at is not None


def test_changed_photos_refuse_the_claim(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request(photos="other.pdf"))
    assert raised.value.code == "photos_changed"
    assert world.generations() == []


@pytest.mark.parametrize("seen", [("q9",), ()])
def test_a_list_the_person_did_not_see_refuses_the_claim(
    sm: sessionmaker[Session], switches_on: None, kind: str, seen: tuple[str, ...]
) -> None:
    world = _world(sm, kind)
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request(admission=known_early(), digest=mpc.list_digest(seen)))
    assert raised.value.code == "consent_mismatch"
    assert world.generations() == []


def test_a_withdrawn_evidence_version_refuses_the_claim(
    sm: sessionmaker[Session], switches_on: None, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo, "EVIDENCE_DENYLIST", frozenset({EVIDENCE}))
    world = _world(sm, kind)
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request(admission=known_early()))
    assert raised.value.code == "evidence_withdrawn"
    assert world.generations() == []


def test_a_held_known_early_run_keeps_its_basis_and_a_later_claim_hears_of_it(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    first = _claim(sm, world.request(admission=known_early()))
    acquired = _acquire(sm, first.generation_id)
    assert acquired is not None
    with sm.begin() as session:
        life.end_without_result(
            session,
            generation_id=first.generation_id,
            lease_token=acquired.lease_token,
            inputs_of=inputs_of,
            state="held",
            reason="worker_lost",
            policy=POLICY,
        )
    held = gen_row(sm, first.generation_id)
    assert (held.state, held.scope_snapshot, held.completeness_basis) == (
        "held",
        None,
        "known_missing",
    )
    second = _claim(sm, world.request())  # the same photos, now without a list
    again = _acquire(sm, second.generation_id)
    assert again is not None and again.known_missing_earlier is True


# --- T11: epochs and format (v17 §6.2) --------------------------------------------------------


def test_a_theory_claim_with_mcq_off_is_admitted_and_snapshots_both_epochs(
    sm: sessionmaker[Session], kind: str
) -> None:
    set_switches(sm, main=True, mcq=False, main_epoch=3, mcq_epoch=7)
    try:
        world = _world(sm, kind)
        _claim(sm, world.request())
        row = _only(world)
        assert (row.main_epoch, row.mcq_epoch) == (3, 7)
    finally:
        set_switches(sm, main=False, mcq=False)


@pytest.mark.parametrize(
    ("confirmed_paper", "format"), [(None, None), (PAPER, "mcq")], ids=["no_paper", "mcq"]
)
def test_a_claim_that_may_be_mcq_needs_the_mcq_switch(
    sm: sessionmaker[Session], kind: str, confirmed_paper: str | None, format: str | None
) -> None:
    set_switches(sm, main=True, mcq=False)
    try:
        world = _world(sm, kind)
        with pytest.raises(FeatureOffError):
            _claim(sm, world.request(confirmed_paper=confirmed_paper, format=format))
        assert world.generations() == []
        set_switches(sm, main=True, mcq=True)
        _claim(sm, world.request(confirmed_paper=confirmed_paper, format=format))
        assert _only(world).format == format
    finally:
        set_switches(sm, main=False, mcq=False)


@pytest.mark.parametrize(("main", "mcq"), [(None, True), (True, None), (False, True)])
def test_an_absent_or_off_switch_row_fails_closed(
    sm: sessionmaker[Session], kind: str, main: bool | None, mcq: bool | None
) -> None:
    set_switches(sm, main=main, mcq=mcq)
    try:
        world = _world(sm, kind)
        with pytest.raises(FeatureOffError):
            _claim(sm, world.request())  # a theory claim: an absent MCQ row still fails closed
        assert world.generations() == []
    finally:
        set_switches(sm, main=False, mcq=False)


def _hold_claim_open(
    sm: sessionmaker[Session], world: World, inside: threading.Event, release: threading.Event
) -> Any:
    def run() -> mpc.Admitted | mpc.Refused:
        with sm.begin() as session:
            result = mpc.claim_in(session, world.request(), inputs_of=inputs_of, policy=POLICY)
            inside.set()
            assert release.wait(15)
        return result

    return in_thread(run)


def _switch_off(sm: sessionmaker[Session]) -> None:
    with sm.begin() as session:
        repo.switch_off(session, repo.MAIN_SWITCH, actor_id=None, reason="test")


def test_a_switch_off_waits_for_a_claim_that_holds_the_switch_share(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    inside, release = threading.Event(), threading.Event()
    claim_thread, claim_box = _hold_claim_open(sm, world, inside, release)
    assert inside.wait(10)
    off_thread, off_box = in_thread(lambda: _switch_off(sm))
    assert wait_for_lock_waiters(sm, 1)  # the off queues behind the claim's FOR SHARE
    assert off_thread.is_alive()
    release.set()
    join(claim_thread)
    join(off_thread)
    assert "error" not in claim_box and "error" not in off_box
    assert isinstance(claim_box["value"], mpc.Admitted)
    row = _only(world)
    assert row.main_epoch == 0  # claimed in the epoch the off then ended


def test_a_claim_that_queues_behind_a_switch_off_is_refused(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    with sm.begin() as session:
        repo.switch_off(session, repo.MAIN_SWITCH, actor_id=None, reason="test")
        thread, box = in_thread(lambda: _claim(sm, world.request()))
        assert wait_for_lock_waiters(sm, 1)
    join(thread)
    assert isinstance(box.get("error"), FeatureOffError)
    assert world.generations() == []


# --- T12: queue windows (§4.1.1, "Waiting in line") -------------------------------------------


def _window(row: Any) -> timedelta:
    return row.lease_expires_at - row.consent_at


def test_a_teacher_main_claim_waits_fifteen_minutes_and_no_longer_than_the_stale_clock(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = TeacherWorld(sm)
    _claim(sm, world.request())
    row = _only(world)
    stale = POLICY.teacher_main_stale_after
    assert row.lease_expires_at <= world.updated_at() + stale  # never past the ordinary clock
    assert timedelta(minutes=14) < _window(row) <= timedelta(minutes=15)
    short = TeacherWorld(sm)
    policy = life.LeasePolicy(teacher_main_stale_after=timedelta(seconds=300))
    _claim(sm, short.request(), policy=policy)
    again = _only(short)
    assert again.lease_expires_at <= short.updated_at() + timedelta(seconds=300)
    assert timedelta(seconds=290) < _window(again) <= timedelta(seconds=300)


def test_a_student_main_claim_ends_with_the_run_clock_even_after_a_lock_wait(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = StudentWorld(sm, attempt=1, status=UploadStatus.failed)
    with sm.begin() as holder:
        world.lock_row(holder)
        thread, box = in_thread(lambda: _claim(sm, world.request()))
        assert wait_for_lock_waiters(sm, 1)
        time.sleep(1.5)
    join(thread)
    assert "error" not in box, box.get("error")
    row = _only(world)
    assert row.lease_expires_at == world.updated_at() + POLICY.student_main_stale_after


@pytest.mark.parametrize(("kind_", "minutes"), [("teacher", 60), ("student", 20)])
def test_a_side_claim_waits_its_window_counted_from_the_end_of_the_lock_wait(
    sm: sessionmaker[Session], switches_on: None, kind_: str, minutes: int
) -> None:
    world = _official(sm, kind_)
    with sm.begin() as holder:
        world.lock_row(holder)
        thread, box = in_thread(lambda: _claim(sm, world.request()))
        assert wait_for_lock_waiters(sm, 1)
        time.sleep(1.5)
    join(thread)
    assert "error" not in box, box.get("error")
    window = _window(_only(world))
    assert abs(window - timedelta(minutes=minutes)) < timedelta(seconds=0.5)


# --- who may claim a teacher paper: the regrade rule (owner answer 1) --------------------------


def test_a_school_admin_of_the_uploaders_school_and_a_platform_admin_may_claim_a_teacher_paper(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    for make, role in (
        (lambda w: seed_school_admin(sm, w.teacher), Role.school_admin),
        (lambda w: seed_user(sm, Role.platform_admin), Role.platform_admin),
    ):
        world = TeacherWorld(sm)
        actor = make(world)
        _claim(sm, world.request(actor_id=actor, actor_role=role))
        assert _only(world).consent_by == actor
