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
import re
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError, OperationalError

from lemely.db import attempt_repo, deletion_repo, teacher_paper_repo, upload_repo
from lemely.db import missing_pages_claim as mpc
from lemely.db import missing_pages_drain as drain_mod
from lemely.db import missing_pages_lifecycle as life
from lemely.db import missing_pages_repo as repo
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.missing_pages_repo import FeatureOffError, NotFoundError, ShapeError
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.missing_pages import MarkingGeneration
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.runtime.config import GradingSettings, load_settings
from lemely.web import deps
from tests.b8_s2_fixtures import assert_cleared, make_generation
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
    no_reservation,
    paper_row,
    progress_attempt,
    progress_row,
    seed_attempt,
    seed_school_admin,
    set_switches,
    throwaway_database,
    upload_progress,
    upload_row,
)
from tests.test_attempt_repo import _report as student_report
from tests.test_teacher_paper_repo import _report as teacher_report

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from types import TracebackType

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


@pytest.mark.parametrize("name", ["policy", "on_admitted"])
def test_every_claim_entry_takes_its_policy_and_its_billing_hook_with_no_default(name: str) -> None:
    """A caller that forgets either must fail loudly: an admitted claim is never unmetered."""
    for entry in (mpc.claim_in, mpc.claim, mpc.claim_and_acquire_in, mpc.claim_and_acquire):
        param = inspect.signature(entry).parameters[name]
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
    "unknown_admission_type": _plain_request(admission=object()),
    "no_admission": _plain_request(admission=None),
}


@pytest.mark.parametrize("name", sorted(_MALFORMED))
def test_a_malformed_request_is_refused_before_any_database_call(name: str) -> None:
    request = _MALFORMED[name]
    with pytest.raises(ShapeError) as raised:
        mpc.claim_in(  # type: ignore[arg-type]
            _NoDatabase(), request, inputs_of=inputs_of, policy=POLICY, on_admitted=no_reservation
        )
    assert raised.value.status == 422
    with pytest.raises(ShapeError):
        mpc.claim(  # type: ignore[arg-type]
            _NoDatabase(), request, inputs_of=inputs_of, policy=POLICY, on_admitted=no_reservation
        )


def test_only_the_known_admission_types_are_judged_and_an_unknown_one_is_never_unproven() -> None:
    """An admission of neither type must not slip through as ``Unproven`` (no list, no basis)."""
    for admission in (object(), None, "unproven", mpc.Unproven):  # the class itself is not a value
        with pytest.raises(ShapeError) as raised:
            mpc.validate_request(_plain_request(admission=admission))
        assert raised.value.code == "admission"


def test_a_well_formed_request_passes_validation() -> None:
    for request in (
        _plain_request(),
        _known(),
        _plain_request(confirmed_paper=None, format=None),
        # A confirmed paper whose format is not yet known stays pinned, with the format NULL (§6.2).
        _plain_request(confirmed_paper=PAPER, format=None),
    ):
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
    args: dict[str, Any] = {"inputs_of": inputs_of, "policy": POLICY, "on_admitted": no_reservation}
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
                session,
                world.request(actor_id=stranger),
                inputs_of=inputs_of,
                policy=POLICY,
                on_admitted=no_reservation,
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
    for actor in (
        seed_user(sm, Role.student),
        seed_user(sm, Role.teacher),
        seed_user(sm, Role.platform_admin),
        seed_school_admin(sm, None),
    ):
        with pytest.raises(NotFoundError):
            _claim(sm, world.request(actor_id=actor))
    assert world.generations() == []


def test_a_teacher_paper_is_claimable_by_its_uploader_alone(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = TeacherWorld(sm)
    elsewhere = seed_school_admin(sm, seed_user(sm, Role.teacher))  # admin of another school
    for actor in (
        seed_user(sm, Role.teacher),
        seed_user(sm, Role.student),
        elsewhere,
    ):
        with pytest.raises(NotFoundError):
            _claim(sm, world.request(actor_id=actor))
    assert world.generations() == []


# --- T3b: authorization comes before any lock (B8 S7 M3) ---------------------------------------
#
# A stranger who knows a record id must not be able to hold its row lock, even briefly. The claim
# reads ownership without a lock first and refuses there; the check under the locks stays, because
# ownership can change between the two.

_CLAIM_IN_ENTRIES = [mpc.claim_in, mpc.claim_and_acquire_in]


def _transfer(sm: sessionmaker[Session], world: World, new_owner: uuid.UUID) -> None:
    """Hand the record to someone else, as a committed change another request could make."""
    with sm.begin() as session:
        if world.kind == "student":
            session.execute(
                sa.update(Upload).where(Upload.id == world.record_id).values(user_id=new_owner)
            )
        else:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == world.record_id)
                .values(uploaded_by=new_owner)
            )


def _probe_switches(sm: sessionmaker[Session]) -> None:
    """Try to lock the switches without waiting; ``OperationalError`` (55P03) if they are held."""
    with sm.begin() as probe:
        probe.execute(sa.text("SELECT 1 FROM feature_switches FOR UPDATE NOWAIT"))


def _probe_record(sm: sessionmaker[Session], world: World) -> None:
    """Try to lock the record row without waiting; ``OperationalError`` (55P03) if it is held."""
    with sm.begin() as probe:
        world.lock_row(probe, nowait=True)


def _probe_locks(sm: sessionmaker[Session], world: World) -> None:
    """Try to lock, without waiting, what a claim locks first: the switches and the record."""
    _probe_switches(sm)
    _probe_record(sm, world)


@pytest.mark.parametrize("entry", _CLAIM_IN_ENTRIES, ids=lambda entry: entry.__name__)
def test_a_stranger_is_refused_before_any_lock_is_taken(
    sm: sessionmaker[Session], switches_on: None, kind: str, entry: Any
) -> None:
    world = _world(sm, kind)
    stranger = seed_user(sm, world.role)
    with sm() as session:
        with pytest.raises(NotFoundError):
            entry(
                session,
                world.request(actor_id=stranger),
                inputs_of=inputs_of,
                policy=POLICY,
                on_admitted=no_reservation,
            )
        # The transaction is still open: anything the claim locked is still held. Nothing is.
        _probe_locks(sm, world)
        session.rollback()


def test_a_stranger_does_not_queue_behind_the_record_lock(
    sm: sessionmaker[Session], switches_on: None, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mpc, "_LOCK_TIMEOUT", "200ms")
    world = _world(sm, kind)
    stranger = seed_user(sm, world.role)
    with sm.begin() as holder:
        world.lock_row(holder)
        started = time.monotonic()
        with pytest.raises(NotFoundError):  # not LockBusyError: it never reached the lock
            _claim(sm, world.request(actor_id=stranger))
        assert time.monotonic() - started < 0.2  # refused without waiting out the lock timeout
    assert world.generations() == []


@pytest.mark.parametrize("entry", _CLAIM_IN_ENTRIES, ids=lambda entry: entry.__name__)
def test_an_owner_claim_still_takes_the_locks(
    sm: sessionmaker[Session], switches_on: None, kind: str, entry: Any
) -> None:
    """The unlocked check is a gate, not a replacement: the owner's claim locks as before."""
    world = _world(sm, kind)
    with sm() as session:
        result = entry(
            session,
            world.request(),
            inputs_of=inputs_of,
            policy=POLICY,
            on_admitted=no_reservation,
        )
        assert isinstance(result, mpc.Admitted)
        # The claim holds both until its transaction ends: each probe is checked on its own, so a
        # lock released early (the switches, say) cannot hide behind the other one.
        with pytest.raises(OperationalError):
            _probe_switches(sm)
        with pytest.raises(OperationalError):
            _probe_record(sm, world)
        session.rollback()


def test_ownership_lost_between_the_unlocked_check_and_the_lock_is_still_refused(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    """Stop the claim just before its first lock, hand the record away, let it go on.

    The unlocked check has already passed for the owner, so only the check under the locks can
    refuse now. Nothing is written.
    """
    world = _world(sm, kind, status=UploadStatus.processing)
    expired = world.claim_row(expires=timedelta(seconds=-5))
    new_owner = seed_user(sm, world.role)
    with _ClaimGate(sm, kind, "switches") as gate:
        thread, box = gate.run_claim(sm, world.request())
        assert gate.inside.wait(10), "the claim never reached its first lock"
        _transfer(sm, world, new_owner)
        gate.release.set()
        join(thread)
    assert isinstance(box.get("error"), NotFoundError), box
    assert gen_row(sm, expired).state == "claimed"  # no cleanup either
    assert len(world.generations()) == 1


def test_the_lock_timeout_is_the_delete_paths_own() -> None:
    assert mpc._LOCK_TIMEOUT == deletion_repo._LOCK_TIMEOUT
    assert life._LOCK_TIMEOUT == deletion_repo._LOCK_TIMEOUT


def test_a_wait_that_ran_out_inside_the_lock_and_outside_it_is_one_error() -> None:
    assert mpc.LockBusyError is life.LockBusyError
    assert issubclass(mpc.LockBusyError, life.LockOrderError)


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


class _FakeDbError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


@pytest.mark.parametrize("sqlstate", ["55P03", "40P01"])
def test_a_lock_timeout_and_a_deadlock_are_both_503_try_again(sqlstate: str) -> None:
    """The database aborts a deadlock victim; the person sees the same retryable 503 as a wait."""
    with pytest.raises(mpc.LockBusyError) as raised, mpc._busy_on_lock_timeout():
        raise OperationalError("SELECT 1", {}, _FakeDbError(sqlstate))
    assert (raised.value.status, raised.value.code) == (503, "try_again")


@pytest.mark.parametrize("sqlstate", ["23505", "40001", "57014"])
def test_any_other_database_error_is_not_swallowed_as_busy(sqlstate: str) -> None:
    with pytest.raises(OperationalError), mpc._busy_on_lock_timeout():
        raise OperationalError("SELECT 1", {}, _FakeDbError(sqlstate))


@pytest.mark.parametrize("prior", [None, "17s"])
@pytest.mark.parametrize("outcome", ["admitted", "refused", "not_found"])
def test_claim_in_leaves_the_callers_lock_timeout_as_it_found_it(
    sm: sessionmaker[Session],
    switches_on: None,
    kind: str,
    outcome: str,
    prior: str | None,
) -> None:
    """``SET LOCAL`` lasts to the end of the transaction, so a route that composes ``claim_in`` into
    a larger one must not find its own later statements bound by the claim's 5 s."""
    world = _world(sm, kind)
    request = world.request()
    if outcome == "refused":
        set_switches(sm, main=False, mcq=False)  # feature_off: a refusal that returns
    if outcome == "not_found":
        request = world.request(actor_id=seed_user(sm, world.role))  # raises
    show = sa.text("SELECT current_setting('lock_timeout')")
    with sm() as session:
        if prior is not None:
            session.execute(sa.text(f"SET LOCAL lock_timeout = '{prior}'"))
        before = session.execute(show).scalar_one()
        try:
            result = mpc.claim_in(
                session, request, inputs_of=inputs_of, policy=POLICY, on_admitted=no_reservation
            )
        except NotFoundError:
            assert outcome == "not_found"
        else:
            assert type(result) is (mpc.Admitted if outcome == "admitted" else mpc.Refused)
        assert session.execute(show).scalar_one() == before
        session.rollback()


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


#: Every ``(case, kind)`` that exists; ``kind`` here overrides the shared fixture of that name, so
#: a case with no student scenario is never generated (rather than generated and skipped).
_CLEANUP_PAIRS = [
    (case, kind) for case, (_, kinds) in sorted(_CLEANUP_CASES.items()) for kind in kinds
]


@pytest.mark.parametrize(("case", "kind"), _CLEANUP_PAIRS)
def test_a_refusal_commits_the_expiry_cleanup_before_it_raises(
    sm: sessionmaker[Session], switches_on: None, case: str, kind: str
) -> None:
    build, _kinds = _CLEANUP_CASES[case]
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
    faults.append(("pages_changed", lambda: request_args.update(photos=PHOTOS)))
    faults.append(("consent_changed", lambda: request_args.pop("digest")))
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


def test_the_snapshot_stores_the_list_in_the_canonical_order_the_digest_uses(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    """A list that arrives unsorted is stored sorted: the digest is computed over that form."""
    world = _world(sm, kind)
    unsorted = mpc.KnownEarly(missing=("q9", "q4"), evidence_version=EVIDENCE)
    _claim(sm, world.request(admission=unsorted))
    snapshot = _only(world).scope_snapshot
    assert snapshot["missing"] == ["q4", "q9"]
    assert snapshot["list_digest"] == mpc.list_digest(snapshot["missing"])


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


def test_changed_pages_refuse_the_claim(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request(photos="other.pdf"))
    assert raised.value.code == "pages_changed"
    assert world.generations() == []


@pytest.mark.parametrize("seen", [("q9",), ()])
def test_a_list_the_person_did_not_see_refuses_the_claim(
    sm: sessionmaker[Session], switches_on: None, kind: str, seen: tuple[str, ...]
) -> None:
    world = _world(sm, kind)
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request(admission=known_early(), digest=mpc.list_digest(seen)))
    assert raised.value.code == "consent_changed"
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


def test_a_confirmed_paper_with_no_format_is_admitted_with_the_format_null(
    sm: sessionmaker[Session], kind: str
) -> None:
    """The paper stays pinned in the claim identity; the format is decided later, so it is NULL."""
    set_switches(sm, main=True, mcq=True)
    try:
        world = _world(sm, kind)
        _claim(sm, world.request(confirmed_paper=PAPER, format=None))
        row = _only(world)
        assert row.format is None
        assert row.claim_identity == life.make_claim_identity(PHOTOS, PAPER)
        assert life.split_claim_identity(row.claim_identity) == (PHOTOS, PAPER)
    finally:
        set_switches(sm, main=False, mcq=False)


def test_a_confirmed_paper_with_no_format_is_feature_off_while_mcq_is_off(
    sm: sessionmaker[Session], kind: str
) -> None:
    """A format that is not yet known may be MCQ, so it needs the MCQ switch like an MCQ run."""
    set_switches(sm, main=True, mcq=False)
    try:
        world = _world(sm, kind)
        with pytest.raises(FeatureOffError):
            _claim(sm, world.request(confirmed_paper=PAPER, format=None))
        assert world.generations() == []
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
            result = mpc.claim_in(
                session,
                world.request(),
                inputs_of=inputs_of,
                policy=POLICY,
                on_admitted=no_reservation,
            )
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
    """The claim's window is counted from the end of the wait; the ordinary clock from its start.

    The default clock (30 minutes) is longer than the student window (20), so the window ends first
    and the clock never binds. A clock equal to the window is where a lock wait would push the
    window past it, and the lease must still end with the clock.
    """
    world = StudentWorld(sm, attempt=1, status=UploadStatus.failed)
    policy = life.LeasePolicy(student_main_stale_after=timedelta(minutes=20))
    with sm.begin() as holder:
        world.lock_row(holder)
        thread, box = in_thread(lambda: _claim(sm, world.request(), policy=policy))
        assert wait_for_lock_waiters(sm, 1)
        time.sleep(1.5)
    join(thread)
    assert "error" not in box, box.get("error")
    row = _only(world)
    assert row.lease_expires_at == world.updated_at() + policy.student_main_stale_after


def test_a_student_main_claim_under_the_default_clock_waits_its_window_after_a_lock_wait(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The default student clock is 30 minutes: the window, counted from the wait's end, binds."""
    world = StudentWorld(sm, attempt=1, status=UploadStatus.failed)
    with sm.begin() as holder:
        world.lock_row(holder)
        thread, box = in_thread(lambda: _claim(sm, world.request()))
        assert wait_for_lock_waiters(sm, 1)
        time.sleep(1.5)
    join(thread)
    assert "error" not in box, box.get("error")
    row = _only(world)
    assert row.lease_expires_at <= world.updated_at() + POLICY.student_main_stale_after
    # The 20 minute window binds, not the 30 minute clock. The window is read from the end of the
    # wait, so it is a few microseconds past 20 minutes, never exactly 20.
    assert timedelta(minutes=19) < _window(row) < timedelta(minutes=20, seconds=1)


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


# --- who may claim a teacher paper: the uploader alone (owner decision 114) -------------------


def test_a_school_admin_of_the_uploaders_school_and_a_platform_admin_may_not_claim_a_teacher_paper(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """A claim is paid for and only the uploader can see its result (v17 §5.1), so an
    administrator who may *regrade* the paper may not claim it: ownership is the one rule."""
    for make in (
        lambda w: seed_school_admin(sm, w.teacher),
        lambda w: seed_user(sm, Role.platform_admin),
    ):
        world = TeacherWorld(sm)
        with pytest.raises(NotFoundError):
            _claim(sm, world.request(actor_id=make(world)))
        assert world.generations() == []


# --- T13: a first-ever claim against a delete, both orders, two connections (req. 9) ------------


def _delete_record(sm: sessionmaker[Session], world: World) -> Any:
    """Delete the world's record through the real S5 service the claim must order with."""
    if world.kind == "student":
        return deletion_repo.PaperDeletionService(sm).delete_upload(
            str(world.actor), str(world.record_id)
        )
    return deletion_repo.TeacherPaperDeletionService(sm).delete(
        str(world.actor), str(world.record_id)
    )


def _pause_delete_after_it_marks_the_record(
    monkeypatch: pytest.MonkeyPatch, inside: threading.Event, release: threading.Event
) -> None:
    """Stop a delete after ``deleted_at`` is set and before it commits, holding the record lock."""
    original = deletion_repo._retire_live_publications

    def paused(*args: Any, **kw: Any) -> Any:
        inside.set()
        assert release.wait(15)
        return original(*args, **kw)

    monkeypatch.setattr(deletion_repo, "_retire_live_publications", paused)


def _record_deleted_at(sm: sessionmaker[Session], world: World) -> datetime | None:
    if world.kind == "student":
        return upload_row(sm, world.record_id).deleted_at
    return paper_row(sm, world.record_id).deleted_at


def test_a_delete_that_queues_behind_a_first_ever_claim_fences_the_claim(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    """T13a/c. The claim holds the record; a student's first claim also inserts the progress row."""
    world = _world(sm, kind)  # no progress row, no attempt, no report
    inside, release = threading.Event(), threading.Event()
    claim_thread, claim_box = _hold_claim_open(sm, world, inside, release)
    assert inside.wait(10)
    delete_thread, delete_box = in_thread(lambda: _delete_record(sm, world))
    assert wait_for_lock_waiters(sm, 1)
    release.set()
    join(claim_thread)
    join(delete_thread)  # joins inside the bound: no deadlock (40P01) and no lock timeout
    assert "error" not in claim_box, claim_box.get("error")
    assert "error" not in delete_box, delete_box.get("error")
    row = _only(world)
    assert (row.state, row.hold_reason) == ("superseded", "record_deleted")
    assert _record_deleted_at(sm, world) is not None
    assert _acquire(sm, row.id) is None
    if kind == "student":
        assert progress_attempt(sm, world.record_id) == 2  # the claim's 1, then the delete's lease
    else:
        assert world.status() is UploadStatus.failed  # a first run with no report freed the paper


def test_a_claim_that_queues_behind_a_delete_finds_nothing_and_creates_nothing(
    sm: sessionmaker[Session],
    switches_on: None,
    kind: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T13b/d. The claim waits for the record lock and then finds the record deleted."""
    world = _world(sm, kind)
    inside, release = threading.Event(), threading.Event()
    _pause_delete_after_it_marks_the_record(monkeypatch, inside, release)
    delete_thread, delete_box = in_thread(lambda: _delete_record(sm, world))
    assert inside.wait(10)
    before = world.status()
    claim_thread, claim_box = in_thread(lambda: _claim(sm, world.request()))
    assert wait_for_lock_waiters(sm, 1)
    release.set()
    join(delete_thread)
    join(claim_thread)
    assert "error" not in delete_box, delete_box.get("error")
    assert isinstance(claim_box.get("error"), NotFoundError), claim_box
    assert world.generations() == []
    assert world.status() is before  # nothing was written to the record
    if kind == "student":
        assert progress_row(sm, world.record_id) is None  # no first attempt was begun


# --- T14: the claim and every other writer of a record, both orders, no deadlock (v17 §4.1) ----


def _events() -> tuple[threading.Event, threading.Event]:
    return threading.Event(), threading.Event()


def _official_world(sm: sessionmaker[Session], kind: str, status: UploadStatus) -> World:
    """A record at ``status`` with a run at attempt 1 (or a stamp) and no official result yet."""
    if kind == "student":
        return StudentWorld(sm, attempt=1, status=status)
    return TeacherWorld(sm, status=status, stamp=STAMP)


class _WhicheverRun(datetime):
    """The run token of "the run that holds the paper when the writer's turn comes".

    A teacher's ``finish`` refuses a run whose token is not the paper's ``run_started_at``. A
    writer that queues behind a main claim is the run that claim made, whose stamp is the claim's
    ``now()``: unknowable before the claim commits. This equals whatever stamp the paper then
    carries, so the race under test is about locks and order, and the fence has its own test below.
    """

    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return False

    __hash__ = datetime.__hash__


def _record_official_result(sm: sessionmaker[Session], world: World, *, attempt: int) -> Any:
    """The ordinary writer of an official result: a student's persist, a teacher's finish.

    ``attempt`` 1 is the run the record already held; a higher one is the run a claim just made, so
    a teacher's writer then carries whichever token the paper holds once the claim has committed.
    """
    if world.kind == "student":
        return AttemptRepository(sm).persist_correction(
            user_id=str(world.actor),
            report=student_report(),
            upload_id=world.record_id,
        )
    repository = TeacherPaperRepository(sm, stale_after=POLICY.teacher_main_stale_after)
    token = repository.run_token(world.record_id) if attempt == 1 else _WhicheverRun(2000, 1, 1)
    return repository.finish(world.record_id, teacher_report(), run_token=token)


def _pause_official_result(
    monkeypatch: pytest.MonkeyPatch, kind: str, inside: threading.Event, release: threading.Event
) -> None:
    """Stop the official-result writer after its last write and before it commits, locks held."""
    module = attempt_repo if kind == "student" else teacher_paper_repo
    original = module.retire_partial_publications_in

    def paused(*args: Any, **kw: Any) -> Any:
        inside.set()
        assert release.wait(15)
        return original(*args, **kw)

    monkeypatch.setattr(module, "retire_partial_publications_in", paused)


def test_a_teacher_run_that_a_main_claim_replaced_cannot_finish(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The ordinary run fence holds against a feature claim: the claim re-stamps the paper."""
    world = _official_world(sm, "teacher", UploadStatus.failed)
    repository = TeacherPaperRepository(sm, stale_after=POLICY.teacher_main_stale_after)
    replaced = repository.run_token(world.record_id)
    assert _claim(sm, world.request()).lane == "main"
    assert repository.run_token(world.record_id) != replaced
    with pytest.raises(teacher_paper_repo.TeacherRunSupersededError):
        repository.finish(world.record_id, teacher_report(), run_token=replaced)
    assert _only(world).state == "claimed"


def test_an_official_result_that_commits_first_makes_the_claim_a_side_run(
    sm: sessionmaker[Session], switches_on: None, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _official_world(sm, kind, UploadStatus.complete)
    inside, release = _events()
    _pause_official_result(monkeypatch, kind, inside, release)
    official_thread, official_box = in_thread(lambda: _record_official_result(sm, world, attempt=1))
    assert inside.wait(10)
    claim_thread, claim_box = in_thread(lambda: _claim(sm, world.request()))
    assert wait_for_lock_waiters(sm, 1)
    release.set()
    join(official_thread)
    join(claim_thread)  # inside the bound: no deadlock (40P01) and no lock timeout
    assert "error" not in official_box, official_box.get("error")
    assert "error" not in claim_box, claim_box.get("error")
    assert claim_box["value"].lane == "side"
    assert _only(world).lane == "side"


def test_an_official_result_that_queues_behind_a_claim_supersedes_it(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    """After the result the claim is ``superseded``, and the next claim is a side run."""
    world = _official_world(sm, kind, UploadStatus.failed)
    inside, release = _events()
    claim_thread, claim_box = _hold_claim_open(sm, world, inside, release)
    assert inside.wait(10)
    attempt = 2  # the claim's own attempt: a student result must name the run it belongs to
    official_thread, official_box = in_thread(
        lambda: _record_official_result(sm, world, attempt=attempt)
    )
    assert wait_for_lock_waiters(sm, 1)
    release.set()
    join(claim_thread)
    join(official_thread)
    assert "error" not in claim_box, claim_box.get("error")
    assert "error" not in official_box, official_box.get("error")
    row = _only(world)
    assert row.state == "superseded"
    assert_cleared(row)
    assert _acquire(sm, row.id) is None
    world.set_status(UploadStatus.complete)  # a student's route sets this after the persist
    assert _claim(sm, world.request()).lane == "side"


@pytest.mark.parametrize("lane", ["main", "side"])
def test_an_acquire_that_commits_first_leaves_a_second_claim_already_running(
    sm: sessionmaker[Session], switches_on: None, kind: str, lane: str
) -> None:
    """A main claim also owns the record's status; a side claim has only the live-claim check."""
    world = _official(sm, kind) if lane == "side" else _world(sm, kind)
    first = _claim(sm, world.request())
    inside, release = _events()

    def hold_acquire() -> life.Acquired | None:
        with sm.begin() as session:
            got = life.acquire(
                session, generation_id=first.generation_id, inputs_of=inputs_of, policy=POLICY
            )
            inside.set()
            assert release.wait(15)
        return got

    acquire_thread, acquire_box = in_thread(hold_acquire)
    assert inside.wait(10)
    claim_thread, claim_box = in_thread(lambda: _claim(sm, world.request()))
    assert wait_for_lock_waiters(sm, 1)
    release.set()
    join(acquire_thread)
    join(claim_thread)
    assert "error" not in acquire_box, acquire_box.get("error")
    acquired = acquire_box["value"]
    assert acquired is not None
    error = claim_box.get("error")
    assert isinstance(error, repo.MissingPagesError) and error.code == "already_running"
    row = _only(world)  # the second claim wrote nothing and left the first alone
    assert (row.state, row.lease_token) == ("claimed", acquired.lease_token)


def test_a_claim_that_cleans_up_an_expired_claim_beats_a_worker_acquiring_it(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world, expired = _owned_by_expired_main(sm, kind)
    inside, release = _events()
    claim_thread, claim_box = _hold_claim_open(sm, world, inside, release)
    assert inside.wait(10)
    acquire_thread, acquire_box = in_thread(lambda: _acquire(sm, expired))
    assert wait_for_lock_waiters(sm, 1)
    release.set()
    join(claim_thread)
    join(acquire_thread)
    assert "error" not in claim_box, claim_box.get("error")
    assert "error" not in acquire_box, acquire_box.get("error")
    assert acquire_box["value"] is None  # the worker finds the row already ended
    ended = gen_row(sm, expired)
    assert (ended.state, ended.hold_reason) == ("failed", "queue_expired")
    assert isinstance(claim_box["value"], mpc.Admitted)


def test_a_drain_that_runs_after_a_claim_counts_and_supersedes_it(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    inside, release = _events()
    claim_thread, claim_box = _hold_claim_open(sm, world, inside, release)
    assert inside.wait(10)
    off_thread, off_box = in_thread(lambda: _switch_off(sm))
    assert wait_for_lock_waiters(sm, 1)  # the off queues behind the claim's switch share
    release.set()
    join(claim_thread)
    join(off_thread)
    assert "error" not in claim_box and "error" not in off_box
    with sm.begin() as session:
        preview = drain_mod.preview_drain(session, repo.MAIN_SWITCH)
    assert preview.claims_to_supersede >= 1  # the claim is counted
    with sm.begin() as session:
        result = drain_mod.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=preview.epoch)
    assert result.claims_superseded == preview.claims_to_supersede
    assert result.runs_released >= 1
    row = _only(world)
    assert row.state == "superseded"
    assert world.status() is not UploadStatus.processing  # the record went back to ordinary work


def test_a_claim_that_queues_behind_a_drain_is_refused_and_creates_nothing(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    _switch_off(sm)
    with sm.begin() as session:
        epoch = drain_mod.preview_drain(session, repo.MAIN_SWITCH).epoch
    inside, release = _events()

    def hold_drain() -> drain_mod.DrainResult:
        with sm.begin() as session:
            result = drain_mod.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=epoch)
            inside.set()
            assert release.wait(15)
        return result

    drain_thread, drain_box = in_thread(hold_drain)
    assert inside.wait(10)
    claim_thread, claim_box = in_thread(lambda: _claim(sm, world.request()))
    assert wait_for_lock_waiters(sm, 1)  # the claim queues behind the drain's exclusive switch lock
    release.set()
    join(drain_thread)
    join(claim_thread)
    assert "error" not in drain_box, drain_box.get("error")
    assert isinstance(claim_box.get("error"), FeatureOffError), claim_box
    assert world.generations() == []


def _draft_main(sm: sessionmaker[Session], world: World) -> uuid.UUID:
    """A draft main partial the record's owner may publish (generation 1)."""
    student = world.kind == "student"
    return make_generation(
        sm,
        state="draft",
        number=1,
        upload=world.record_id if student else None,
        paper=None if student else world.record_id,
    )


def _publish(
    sm: sessionmaker[Session],
    world: World,
    generation_id: uuid.UUID,
    *,
    inside: threading.Event | None = None,
    release: threading.Event | None = None,
) -> repo.Published | repo.Replayed:
    student = world.actor if world.kind == "student" else None
    with sm.begin() as session:
        result = repo.publish_in(
            session,
            generation_id=generation_id,
            scope="partial",
            student_id=student,
            actor_id=world.actor,
            authority="owner_consent" if student else "teacher_publish",
            acknowledged_leaf_ids=frozenset(),
            idempotency_key=uuid.uuid4().hex,
            input_revision_of=lambda _record: "rev",
        )
        if inside is not None and release is not None:
            inside.set()
            assert release.wait(15)
    return result


def test_a_publish_that_commits_first_leaves_the_claim_admitted_behind_it(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    draft = _draft_main(sm, world)
    inside, release = _events()
    publish_thread, publish_box = in_thread(
        lambda: _publish(sm, world, draft, inside=inside, release=release)
    )
    assert inside.wait(10)
    claim_thread, claim_box = in_thread(lambda: _claim(sm, world.request()))
    assert wait_for_lock_waiters(sm, 1)
    release.set()
    join(publish_thread)
    join(claim_thread)
    assert "error" not in publish_box, publish_box.get("error")
    assert "error" not in claim_box, claim_box.get("error")
    assert gen_row(sm, draft).state == "current"  # a published partial is not an official result
    assert claim_box["value"].lane == "main"
    assert [g.generation for g in world.generations()] == [1, 2]


def test_a_publish_that_queues_behind_a_claim_is_stale(
    sm: sessionmaker[Session], switches_on: None, kind: str
) -> None:
    world = _world(sm, kind)
    draft = _draft_main(sm, world)
    inside, release = _events()
    claim_thread, claim_box = _hold_claim_open(sm, world, inside, release)
    assert inside.wait(10)
    publish_thread, publish_box = in_thread(lambda: _publish(sm, world, draft))
    assert wait_for_lock_waiters(sm, 1)
    release.set()
    join(claim_thread)
    join(publish_thread)
    assert "error" not in claim_box, claim_box.get("error")
    error = publish_box.get("error")
    assert isinstance(error, repo.MissingPagesError) and error.code == "stale_generation"
    assert gen_row(sm, draft).state == "draft"  # the newer claim overtook it, nothing was written


# --- T15: the lock order, proven mid-walk (v17 §4.1) --------------------------------------------
#
# T13 and T14 let one transaction take every lock before the other starts, so whatever the order,
# the second only queues. Two transactions deadlock only when each holds *part* of its lock set
# while it waits for the other. These tests stop the claim just before one locking statement, so it
# holds exactly the locks that precede that statement in §4.1 order, and run the other writer in
# that window. A claim that took any lock out of order (the record before the switches or the
# progress row, say) deadlocks with a peer here and goes red; it stays green in T13 and T14.

_SEAMS = ("switches", "progress", "record", "generations")


def _seam_statement(kind: str, seam: str) -> re.Pattern[str]:
    """The claim's first locking statement on this table: the claim stops just before it."""
    table = {
        "switches": "feature_switches",
        "progress": "marking_progress" if kind == "student" else "teacher_upload_batches",
        "record": "uploads" if kind == "student" else "teacher_papers",
        "generations": "marking_generations",
    }[seam]
    mode = "FOR SHARE" if seam == "switches" else "FOR UPDATE"
    return re.compile(rf"\bFROM {table}\b.*\b{mode}\b", re.DOTALL)


class _ClaimGate:
    """Holds the claim's own thread just before one locking statement, until released.

    A ``before_cursor_execute`` listener on the engine matches the statement text. Only the thread
    that runs the claim through :meth:`run_claim` stops, and only once, so a peer's identical
    statement passes. If the claim never reaches the statement the test fails; nothing is skipped.
    """

    def __init__(self, sm: sessionmaker[Session], kind: str, seam: str) -> None:
        self._engine = sm.kw["bind"]
        self._pattern = _seam_statement(kind, seam)
        self._thread: int | None = None
        self.inside = threading.Event()
        self.release = threading.Event()

    def _on_execute(self, conn: Any, cursor: Any, statement: str, *_rest: Any) -> None:
        if (
            threading.get_ident() == self._thread
            and not self.inside.is_set()
            and self._pattern.search(statement)
        ):
            self.inside.set()
            assert self.release.wait(15), "the paused claim was never released"

    def __enter__(self) -> _ClaimGate:
        event.listen(self._engine, "before_cursor_execute", self._on_execute)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release.set()
        event.remove(self._engine, "before_cursor_execute", self._on_execute)

    def run_claim(
        self, sm: sessionmaker[Session], request: mpc.ClaimRequest
    ) -> tuple[threading.Thread, dict[str, Any]]:
        def run() -> mpc.Admitted:
            self._thread = threading.get_ident()
            return _claim(sm, request)

        return in_thread(run)


def _peer_finished_or_queued(sm: sessionmaker[Session], peer: threading.Thread) -> bool:
    """Wait until the peer has either finished (``True``: it went first) or queued on a lock
    (``False``: the paused claim holds something it needs)."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        peer.join(timeout=0.05)
        if not peer.is_alive():
            return True
        if wait_for_lock_waiters(sm, 1, timeout=0.05):
            return False
    raise AssertionError("the peer neither finished nor queued behind the paused claim")


def _in_a_batch(sm: sessionmaker[Session], world: World) -> World:
    """Put a teacher paper in a batch, so the batch -> paper walk of §4.1 is really taken."""
    if world.kind == "teacher":
        batch = uuid.uuid4()
        with sm.begin() as session:
            session.add(TeacherUploadBatch(id=batch, uploaded_by=world.actor))
            session.flush()
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == world.record_id)
                .values(batch_id=batch)
            )
    return world


def _lock_head(session: Session, world: World) -> None:
    """Lock what a claim takes before the record: the progress row, or the batch."""
    if world.kind == "student":
        session.execute(
            sa.select(MarkingProgress.paper_id)
            .where(MarkingProgress.paper_id == world.record_id)
            .with_for_update()
        )
    else:
        session.execute(
            sa.select(TeacherUploadBatch.id)
            .join(TeacherPaper, TeacherPaper.batch_id == TeacherUploadBatch.id)
            .where(TeacherPaper.id == world.record_id)
            .with_for_update(of=TeacherUploadBatch)
        )


@dataclasses.dataclass(frozen=True)
class _Case:
    """One peer writer against one record: what it runs and what must hold when both are done."""

    world: World
    run: Callable[[], Any]
    check: Callable[[dict[str, Any], dict[str, Any]], None]  # (claim box, peer box)


def _peer_delete(sm: sessionmaker[Session], kind: str, peer_first: bool) -> _Case:
    world = _in_a_batch(sm, _official_world(sm, kind, UploadStatus.failed))

    def check(claim_box: dict[str, Any], peer_box: dict[str, Any]) -> None:
        assert "error" not in peer_box, peer_box.get("error")
        assert _record_deleted_at(sm, world) is not None
        if peer_first:
            assert isinstance(claim_box.get("error"), NotFoundError), claim_box
            assert world.generations() == []
        else:
            assert isinstance(claim_box.get("value"), mpc.Admitted), claim_box
            row = _only(world)
            assert (row.state, row.hold_reason) == ("superseded", "record_deleted")

    return _Case(world, lambda: _delete_record(sm, world), check)


def _peer_result(sm: sessionmaker[Session], kind: str, peer_first: bool) -> _Case:
    """The ordinary writer of an official result: a student's persist, a teacher's finish."""
    status = UploadStatus.complete if peer_first else UploadStatus.failed
    world = _in_a_batch(sm, _official_world(sm, kind, status))
    attempt = 1 if peer_first else 2  # a student result names the run it belongs to

    def check(claim_box: dict[str, Any], peer_box: dict[str, Any]) -> None:
        assert "error" not in peer_box, peer_box.get("error")
        assert "error" not in claim_box, claim_box.get("error")
        row = _only(world)
        if peer_first:
            assert (claim_box["value"].lane, row.lane) == ("side", "side")
        else:
            assert row.state == "superseded"
            assert_cleared(row)

    return _Case(world, lambda: _record_official_result(sm, world, attempt=attempt), check)


def _peer_publish(sm: sessionmaker[Session], kind: str, peer_first: bool) -> _Case:
    world = _in_a_batch(sm, _official_world(sm, kind, UploadStatus.failed))
    draft = _draft_main(sm, world)

    def check(claim_box: dict[str, Any], peer_box: dict[str, Any]) -> None:
        assert "error" not in claim_box, claim_box.get("error")
        if peer_first:
            assert "error" not in peer_box, peer_box.get("error")
            assert gen_row(sm, draft).state == "current"
            assert claim_box["value"].lane == "main"
            assert [g.generation for g in world.generations()] == [1, 2]
        else:
            error = peer_box.get("error")
            assert isinstance(error, repo.MissingPagesError), peer_box
            assert error.code == "stale_generation"
            assert gen_row(sm, draft).state == "draft"

    return _Case(world, lambda: _publish(sm, world, draft), check)


def _peer_drain(sm: sessionmaker[Session], kind: str, peer_first: bool) -> _Case:
    """A switch-off and its drain, against a record a live claim already owns."""
    world, owned = _owned_by_expired_main(sm, kind, expires=timedelta(minutes=10))
    _in_a_batch(sm, world)

    def run() -> drain_mod.DrainResult:
        _switch_off(sm)
        with sm.begin() as session:
            epoch = drain_mod.preview_drain(session, repo.MAIN_SWITCH).epoch
        with sm.begin() as session:
            return drain_mod.drain(session, repo.MAIN_SWITCH, actor_id=None, epoch=epoch)

    def check(claim_box: dict[str, Any], peer_box: dict[str, Any]) -> None:
        assert "error" not in peer_box, peer_box.get("error")
        assert gen_row(sm, owned).state == "superseded"
        assert world.status() is not UploadStatus.processing
        error = claim_box.get("error")
        if peer_first:  # the switch was already off when the claim took its share
            assert isinstance(error, FeatureOffError), claim_box
        else:  # the claim ran in the open epoch and found the live claim
            assert isinstance(error, repo.MissingPagesError), claim_box
            assert error.code == "already_running"

    return _Case(world, run, check)


_EARLY = frozenset({"switches", "progress"})  # before the claim holds a progress row or a batch

#: ``name -> (builder, {kind: the seams at which the peer finishes before the claim's locks})``.
#: This is the §4.1 order written down: a peer queues behind the claim exactly when the claim
#: already holds the first lock the peer wants. Delete and the result writers start at the progress
#: row (a student) or the batch (a teacher). Publish takes a switch share, which does not conflict
#: with the claim's, and then the *upload* row directly (it never takes the progress row), so a
#: student's publish also gets past a claim that holds only the progress row. A drain starts at the
#: switch rows themselves, so it waits for the claim's share from the second seam on. A student's
#: result writer is the upload row too: ``persist_correction`` locks the upload and never the
#: progress row (its run is fenced by the claim token, not by a progress attempt).
_PEERS: dict[
    str,
    tuple[Callable[[sessionmaker[Session], str, bool], _Case], dict[str, frozenset[str]]],
] = {
    "delete": (_peer_delete, {"student": _EARLY, "teacher": _EARLY}),
    "result": (_peer_result, {"student": _EARLY | {"record"}, "teacher": _EARLY}),
    "publish": (_peer_publish, {"student": _EARLY | {"record"}, "teacher": _EARLY}),
    "drain": (
        _peer_drain,
        {"student": frozenset({"switches"}), "teacher": frozenset({"switches"})},
    ),
}


@pytest.mark.parametrize("seam", _SEAMS)
@pytest.mark.parametrize("peer", sorted(_PEERS))
def test_a_claim_stopped_mid_walk_and_a_peer_writer_never_deadlock(
    sm: sessionmaker[Session], switches_on: None, kind: str, peer: str, seam: str
) -> None:
    """Pause the claim before one lock, run the peer in that window, release: no 40P01, no
    timeout, the order the table above documents, and the outcome of that serial order."""
    build, first_at = _PEERS[peer]
    peer_first = seam in first_at[kind]
    case = build(sm, kind, peer_first)
    with _ClaimGate(sm, kind, seam) as gate:
        claim_thread, claim_box = gate.run_claim(sm, case.world.request())
        assert gate.inside.wait(10), f"the claim never reached its {seam} lock"
        peer_thread, peer_box = in_thread(case.run)
        went_first = _peer_finished_or_queued(sm, peer_thread)
        gate.release.set()
        join(claim_thread)
        join(peer_thread)
    for box in (claim_box, peer_box):
        # a deadlock victim (40P01) or an expired wait (55P03): raw, or as the claim's 503
        assert not isinstance(box.get("error"), DBAPIError | mpc.LockBusyError), box
    assert went_first == peer_first, "the peer did not meet the claim in the documented order"
    case.check(claim_box, peer_box)


def test_a_claim_the_database_picks_as_a_deadlock_victim_is_503_try_again(
    sm: sessionmaker[Session], switches_on: None, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer that takes the record *before* the head lock (the inverse of §4.1) deadlocks with
    the claim. The database aborts the claim, which queued first; the person sees the retryable
    503, not a 500, and nothing is written."""
    monkeypatch.setattr(mpc, "_LOCK_TIMEOUT", "30s")  # only the deadlock detector may end the wait
    world = _in_a_batch(sm, _official_world(sm, kind, UploadStatus.failed))
    with _ClaimGate(sm, kind, "record") as gate:
        claim_thread, claim_box = gate.run_claim(sm, world.request())
        assert gate.inside.wait(10)
        has_record, go = threading.Event(), threading.Event()

        def inverse_writer() -> None:
            with sm.begin() as session:
                world.lock_row(session)  # the record first
                has_record.set()
                assert go.wait(15)
                _lock_head(session, world)  # then the lock the claim holds

        holder_thread, holder_box = in_thread(inverse_writer)
        assert has_record.wait(10)
        gate.release.set()  # the claim resumes and queues for the record
        assert wait_for_lock_waiters(sm, 1)
        go.set()  # now the writer asks for what the claim holds: a cycle
        join(claim_thread)
        join(holder_thread)
    error = claim_box.get("error")
    assert isinstance(error, mpc.LockBusyError), claim_box
    assert (error.status, error.code) == (503, "try_again")
    assert "error" not in holder_box, holder_box.get("error")
    assert world.generations() == []


# --- T16: a student side run acquires at the request, so it never waits in line (v17 §4.1.1) -----
#
# "A student side run acquires at request start and renews while it waits" (owner decision, Q7):
# its generation is claimed and acquired in the one request, so the lease is a real, renewable
# lease rather than the 20-minute queue window. Teacher runs and main-lane runs stay queued.


def _claim_and_acquire(
    sm: sessionmaker[Session], request: mpc.ClaimRequest, **over: Any
) -> mpc.Admitted:
    args: dict[str, Any] = {"inputs_of": inputs_of, "policy": POLICY, "on_admitted": no_reservation}
    args.update(over)
    return mpc.claim_and_acquire(sm, request, **args)


def _age_lease(sm: sessionmaker[Session], generation_id: uuid.UUID, by: timedelta) -> None:
    """Move a claim's lease clock back as if ``by`` had passed (the database clock is the clock)."""
    with sm.begin() as session:
        session.execute(
            sa.update(MarkingGeneration)
            .where(MarkingGeneration.id == generation_id)
            .values(
                lease_expires_at=MarkingGeneration.lease_expires_at - by,
                lease_acquired_at=MarkingGeneration.lease_acquired_at - by,  # NULL stays NULL
            )
            .execution_options(synchronize_session=False)
        )


def test_a_student_side_claim_is_acquired_in_the_same_request(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = _official(sm, "student")
    admitted = _claim_and_acquire(sm, world.request())
    assert admitted.lane == "side"
    assert admitted.acquired is not None
    row = _only(world)
    assert row.state == "claimed"
    assert row.lease_token == admitted.acquired.lease_token
    assert row.lease_acquired_at is not None
    assert admitted.lease_expires_at == row.lease_expires_at == admitted.acquired.lease_expires_at
    # a lease of the policy's length, not the 20-minute window of a claim nobody acquired
    assert abs(_window(row) - POLICY.lease) < timedelta(seconds=2)
    assert POLICY.lease != life.queue_window(lane="side", teacher=False)


def test_the_lease_token_never_appears_in_the_outcome_a_handler_might_log(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The token is the worker's alone (v17 §4.1.1: the browser never receives one).

    A handler that logs or echoes the whole ``Admitted`` must not carry it out with the rest.
    """
    world = _official(sm, "student")
    admitted = _claim_and_acquire(sm, world.request())
    assert admitted.acquired is not None
    token = admitted.acquired.lease_token
    assert str(token) not in repr(admitted)
    assert str(token) not in str(admitted)
    assert token.hex not in repr(admitted)


def test_a_second_acquire_of_a_student_side_run_matches_nothing_and_changes_nothing(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """Why the worker must run on ``Admitted.acquired`` and never call ``life.acquire`` for it.

    The row already holds its lease, so a second acquire finds no claim to take: it returns
    ``None`` (a worker that exits on that drops the run) and leaves the lease as it was.
    """
    world = _official(sm, "student")
    admitted = _claim_and_acquire(sm, world.request())
    assert admitted.acquired is not None
    before = gen_row(sm, admitted.generation_id)
    with sm.begin() as session:
        again = life.acquire(
            session, generation_id=admitted.generation_id, inputs_of=inputs_of, policy=POLICY
        )
    assert again is None
    after = gen_row(sm, admitted.generation_id)
    assert (after.state, after.lease_token, after.lease_expires_at) == (
        before.state,
        admitted.acquired.lease_token,
        before.lease_expires_at,
    )


def test_a_student_side_run_that_waits_past_twenty_minutes_keeps_its_lease(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The v17 §4.1.1 red. It waits for the process's run slot and renews while it does."""
    world = _official(sm, "student")
    admitted = _claim_and_acquire(sm, world.request())
    assert admitted.acquired is not None
    token = admitted.acquired.lease_token
    for _ in range(3):  # three waits of 14 minutes, each ended by a renewal: 42 minutes in all
        _age_lease(sm, admitted.generation_id, timedelta(minutes=14))
        with sm.begin() as session:
            life.renew(
                session,
                generation_id=admitted.generation_id,
                lease_token=token,
                inputs_of=inputs_of,
                policy=POLICY,
            )
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim(sm, world.request())  # a later request does not find an expired queue entry
    assert raised.value.code == "already_running"
    row = gen_row(sm, admitted.generation_id)
    assert (row.state, row.lease_token) == ("claimed", token)


def test_the_same_wait_ends_a_student_side_claim_that_nobody_acquired(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    """The control for the test above: a queued claim has only its 20-minute window."""
    world = _official(sm, "student")
    queued = _claim(sm, world.request())
    _age_lease(sm, queued.generation_id, timedelta(minutes=21))
    _claim(sm, world.request())  # expires the old claim first, then admits this one
    old = gen_row(sm, queued.generation_id)
    assert (old.state, old.hold_reason) == ("failed", "queue_expired")


@pytest.mark.parametrize(
    ("kind_", "lane"), [("teacher", "side"), ("teacher", "main"), ("student", "main")]
)
def test_only_a_student_side_claim_is_acquired_at_the_request(
    sm: sessionmaker[Session], switches_on: None, kind_: str, lane: str
) -> None:
    world = _official(sm, kind_) if lane == "side" else _world(sm, kind_)
    admitted = _claim_and_acquire(sm, world.request())
    assert admitted.lane == lane
    assert admitted.acquired is None
    row = _only(world)
    assert (row.state, row.lease_token, row.lease_acquired_at) == ("claimed", None, None)
    assert admitted.lease_expires_at == row.lease_expires_at


def test_a_student_side_acquire_that_matches_nothing_is_could_not_start_and_leaves_no_queued_row(
    sm: sessionmaker[Session], switches_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The claim and the acquire are one transaction: if the acquire loses, the claim rolls back.

    The fault has its own code (owner decision 120): ``try_later`` is only the real daily limit, so
    a person who hit a fault is never told they have no tries left.
    """
    world = _official(sm, "student")
    monkeypatch.setattr(mpc.life, "acquire", lambda *_args, **_kw: None)
    with pytest.raises(mpc.CouldNotStartError) as raised:
        _claim_and_acquire(sm, world.request())
    assert (raised.value.status, raised.value.code) == (503, "could_not_start")
    assert not isinstance(raised.value, life.TryLaterError)
    assert world.generations() == []


def test_the_daily_limit_is_still_try_later_and_never_could_not_start(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = _world(sm, "student")
    for number in (1, 2):
        world.claim_row(number=number, state="failed", acquired_ago=timedelta(hours=2))
    with pytest.raises(life.TryLaterError) as raised:
        _claim_and_acquire(sm, world.request())
    assert (raised.value.status, raised.value.code) == (429, "try_later")
    assert not isinstance(raised.value, mpc.CouldNotStartError)


def test_claim_and_acquire_raises_the_refusals_claim_raises(
    sm: sessionmaker[Session], switches_on: None
) -> None:
    world = _official(sm, "student", status=UploadStatus.processing)  # a side run, not lost
    with pytest.raises(repo.MissingPagesError) as raised:
        _claim_and_acquire(sm, world.request())
    assert raised.value.code == "already_running"
    assert world.generations() == []
