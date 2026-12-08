"""Metering on the two paper-read routes that ride the ``mark_paper`` price (owner decision 33).

* ``POST /api/papers/{id}/cover/retry`` reads a batch paper's cover again (a paid model
  call on a pool thread). The request reserves ``mark_paper`` for the lead teacher before it
  clears the failed read, so a 402 leaves the paper untouched and a 409 or any failure before
  the job runs releases the hold. The pool thread settles the actual cost.
* ``POST /api/student/uploads/{id}/detect`` reads the exam off the scan (a paid model call in
  the request). The subject is read off the scan, so it is the ``subject_pending`` pattern of
  ``POST /student/correct``: the request pre-checks every chain, the call runs inside the job,
  and ``bind_subject`` reserves once the subject is known.

Every model call here is a stub that records a fixed cost; no model is called. Metering is
enforced through an overridden meter, whatever the suite's ``LEMELY_USAGE__ENFORCE`` says.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.team import AssistantRole
from lemely.db.models.usage import UsageDebt, UsageGrantBalance, UsageJobStatus
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.db.teacher_team_repo import TeacherTeamStore
from lemely.db.upload_batch_repo import UploadBatchRepository
from lemely.db.upload_repo import StudentUploadRepository
from lemely.io.llm.cost_meter import record_llm_cost
from lemely.web.deps import ACTING_TEACHER_HEADER, get_teacher_team_store
from lemely.web.routers import marking
from lemely.web.routers import teacher as teacher_router
from lemely.web.usage import get_usage_meter
from tests.bulk_upload_fixtures import (
    PDF,
    Bulk,
    FakeExtractor,
    InlinePool,
    bulk,  # noqa: F401
    pg_sessionmaker,  # noqa: F401
    read_covers_with,
    seed_batch,
    seed_marked,
)
from tests.marking_fixtures import seed_upload
from tests.marking_fixtures import seed_user as seed_verified_user
from tests.test_marking_detect import META, _client, _settings, _store_scan
from tests.usage_helpers import (
    assistant,
    enforcing_meter,
    give,
    jobs_for,
    seed_catalogue,
)
from tests.usage_helpers import seed_user as seed_plain_user

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fastapi.testclient import TestClient
    from httpx import Response
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.scan_metadata import CoverRead

#: The ``mark_paper`` estimate is 40-120 units; a balance under 120 cannot cover its top.
TOP_OF_RANGE = 120
#: What one stubbed model read records: 30 units at the catalogue's price.
READ_USD = Decimal("0.030")
READ_UNITS = 30


def _remaining(sm: sessionmaker[Session], grant: uuid.UUID) -> tuple[int, int]:
    with sm() as session:
        balance = session.get(UsageGrantBalance, grant)
        assert balance is not None
        return balance.remaining, balance.held


def _statuses(sm: sessionmaker[Session], actor: uuid.UUID) -> list[tuple[str, UsageJobStatus, int]]:
    return [(j.action, j.status, j.charged) for j in jobs_for(sm, actor)]


# --- cover retry --------------------------------------------------------------------------


class _CostedExtractor(FakeExtractor):
    """A cover reader that records the cost of its one model call."""

    def read_cover(self, scan_path: Path, *, pages: int = 2) -> CoverRead:
        record_llm_cost(READ_USD)
        return super().read_cover(scan_path, pages=pages)


def _metered(bulk: Bulk, user: uuid.UUID) -> TestClient:  # noqa: F811
    """A client for ``user`` whose meter enforces on the test database."""
    seed_catalogue(bulk.sm)
    client = bulk.client(user)
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[get_usage_meter] = lambda: enforcing_meter(bulk.sm)
    overrides[get_teacher_team_store] = lambda: TeacherTeamStore(bulk.sm)
    return client


def _failed_cover(bulk: Bulk, owner: uuid.UUID) -> uuid.UUID:  # noqa: F811
    """A batch paper whose cover read failed, with its scan in storage."""
    paper = seed_marked(bulk.sm, owner, seed_batch(bulk.sm, owner), link_state="read_failed")
    row = bulk.row(paper)
    bulk.storage.upload(bulk.settings.storage.bucket, row.storage_path, PDF, "application/pdf")
    return paper


def _link_state(bulk: Bulk, paper: uuid.UUID) -> str | None:  # noqa: F811
    return bulk.row(paper).link_state


def _retry(client: TestClient, paper: uuid.UUID, acting_for: uuid.UUID | None = None) -> Response:
    headers = {ACTING_TEACHER_HEADER: str(acting_for)} if acting_for is not None else {}
    return client.post(f"/api/papers/{paper}/cover/retry", headers=headers)


def test_a_cover_retry_settles_one_charge_at_its_actual_cost(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = _CostedExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    owner = bulk.w.t1
    grant = give(bulk.sm, owner, units=1000)
    paper = _failed_cover(bulk, owner)

    resp = _retry(_metered(bulk, owner), paper)

    assert resp.status_code == 202, resp.text
    assert extractor.reads == 1
    assert _link_state(bulk, paper) == "no_name"
    assert _statuses(bulk.sm, owner) == [("mark_paper", UsageJobStatus.settled, READ_UNITS)]
    assert _remaining(bulk.sm, grant) == (1000 - READ_UNITS, 0)


@pytest.mark.parametrize(
    ("units", "reason"), [(0, "no_active_plan"), (TOP_OF_RANGE - 20, "insufficient_credits")]
)
def test_a_cover_retry_without_balance_is_402_and_leaves_the_paper_untouched(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    units: int,
    reason: str,
) -> None:
    extractor = _CostedExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    owner = bulk.w.t1
    grant = give(bulk.sm, owner, units=units) if units else None
    paper = _failed_cover(bulk, owner)

    resp = _retry(_metered(bulk, owner), paper)

    assert resp.status_code == 402, resp.text
    assert resp.json()["reason"] == reason
    assert extractor.reads == 0  # no model call
    assert _link_state(bulk, paper) == "read_failed"  # the failed read is still retryable
    assert jobs_for(bulk.sm, owner) == []
    if grant is not None:
        assert _remaining(bulk.sm, grant) == (units, 0)


def test_a_cover_retry_that_finds_nothing_to_retry_is_409_and_releases_its_hold(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = _CostedExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    owner = bulk.w.t1
    grant = give(bulk.sm, owner, units=1000)
    paper = seed_marked(bulk.sm, owner, seed_batch(bulk.sm, owner), link_state="weak")

    resp = _retry(_metered(bulk, owner), paper)

    assert resp.status_code == 409
    assert extractor.reads == 0
    assert _link_state(bulk, paper) == "weak"
    assert _statuses(bulk.sm, owner) == [("mark_paper", UsageJobStatus.released, 0)]
    assert _remaining(bulk.sm, grant) == (1000, 0)


def test_a_second_cover_retry_is_409_and_one_failure_is_charged_once(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = _CostedExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    owner = bulk.w.t1
    grant = give(bulk.sm, owner, units=1000)
    paper = _failed_cover(bulk, owner)
    client = _metered(bulk, owner)

    first = _retry(client, paper)
    second = _retry(client, paper)

    assert first.status_code == 202
    assert second.status_code == 409
    assert extractor.reads == 1
    assert _statuses(bulk.sm, owner) == [
        ("mark_paper", UsageJobStatus.settled, READ_UNITS),
        ("mark_paper", UsageJobStatus.released, 0),
    ]
    assert _remaining(bulk.sm, grant) == (1000 - READ_UNITS, 0)


def test_a_failure_clearing_the_failed_read_releases_the_hold(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = _CostedExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    owner = bulk.w.t1
    grant = give(bulk.sm, owner, units=1000)
    paper = _failed_cover(bulk, owner)

    def _down(*_a: object, **_k: object) -> bool:
        raise RuntimeError("database fault")

    monkeypatch.setattr(TeacherPaperRepository, "reset_cover_read", _down)
    with pytest.raises(RuntimeError, match="database fault"):
        _retry(_metered(bulk, owner), paper)

    assert extractor.reads == 0
    assert _statuses(bulk.sm, owner) == [("mark_paper", UsageJobStatus.released, 0)]
    assert _remaining(bulk.sm, grant) == (1000, 0)


def test_a_pool_that_refuses_the_job_releases_the_hold(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = _CostedExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    owner = bulk.w.t1
    grant = give(bulk.sm, owner, units=1000)
    paper = _failed_cover(bulk, owner)

    class _Refusing(InlinePool):
        def submit(self, fn: Callable[..., object], *args: object) -> None:
            raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(teacher_router, "_grading_pool", _Refusing())
    with pytest.raises(RuntimeError, match="cannot schedule"):
        _retry(_metered(bulk, owner), paper)

    assert extractor.reads == 0
    assert _statuses(bulk.sm, owner) == [("mark_paper", UsageJobStatus.released, 0)]
    assert _remaining(bulk.sm, grant) == (1000, 0)


def test_a_failure_inside_the_job_releases_the_hold_and_fails_the_read(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = _CostedExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    owner = bulk.w.t1
    grant = give(bulk.sm, owner, units=1000)
    paper = _failed_cover(bulk, owner)

    def _boom(*_a: object, **_k: object) -> None:
        record_llm_cost(READ_USD)
        raise RuntimeError("matcher fault")

    monkeypatch.setattr(teacher_router, "read_and_match", _boom)

    resp = _retry(_metered(bulk, owner), paper)

    assert resp.status_code == 202
    assert _link_state(bulk, paper) == "read_failed"  # the retry's failure is recorded again
    assert _statuses(bulk.sm, owner) == [("mark_paper", UsageJobStatus.released, 0)]
    assert _remaining(bulk.sm, grant) == (1000, 0)


def test_a_cover_retry_that_reads_no_cover_costs_nothing(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Detection unavailable: the paper is recorded unread and no model is called."""
    extractor = _CostedExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    monkeypatch.setattr(teacher_router, "_detection_available", lambda _settings: False)
    owner = bulk.w.t1
    grant = give(bulk.sm, owner, units=1000)
    paper = _failed_cover(bulk, owner)

    resp = _retry(_metered(bulk, owner), paper)

    assert resp.status_code == 202
    assert extractor.reads == 0
    assert _remaining(bulk.sm, grant) == (1000, 0)
    assert [(j.status, j.charged) for j in jobs_for(bulk.sm, owner)] == [
        (UsageJobStatus.settled, 0)
    ]


def _lead_and_assistant(
    bulk: Bulk,  # noqa: F811
    *,
    cap_units: int | None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """A lead outside any school (an assistant cannot act for one), and an assistant of theirs."""
    lead, helper = seed_plain_user(bulk.sm, Role.teacher), seed_plain_user(bulk.sm, Role.teacher)
    member = assistant(bulk.sm, teacher=lead, member=helper, cap_units=cap_units)
    return lead, helper, member


def test_an_assistant_can_open_the_leads_batch_and_upload_to_it(
    bulk: Bulk,  # noqa: F811
) -> None:
    lead, helper, _member = _lead_and_assistant(bulk, cap_units=500)
    give(bulk.sm, lead, units=1000)
    client = _metered(bulk, helper)
    headers = {ACTING_TEACHER_HEADER: str(lead)}

    opened = client.post("/api/papers/batches", headers=headers)
    assert opened.status_code == 201, opened.text
    batch_id = uuid.UUID(opened.json()["batchId"])
    batch = UploadBatchRepository(bulk.sm).get_for_upload(batch_id, actor_id=lead)
    assert batch.uploaded_by == lead
    uploaded = client.post(
        "/api/papers/upload",
        headers=headers,
        files={"scan": ("scan.pdf", PDF, "application/pdf")},
        data={"batch_id": str(batch_id)},
    )
    assert uploaded.status_code == 200, uploaded.text
    paper = bulk.row(uuid.UUID(uploaded.json()["paperId"]))
    assert (paper.uploaded_by, paper.batch_id) == (lead, batch_id)


def test_batch_creation_refuses_an_assistant_without_mark_and_an_outsider(
    bulk: Bulk,  # noqa: F811
) -> None:
    lead, viewer, outsider = (seed_plain_user(bulk.sm, Role.teacher) for _ in range(3))
    assistant(bulk.sm, teacher=lead, member=viewer, role=AssistantRole.viewer)
    headers = {ACTING_TEACHER_HEADER: str(lead)}
    for caller in (viewer, outsider):
        response = _metered(bulk, caller).post("/api/papers/batches", headers=headers)
        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "team_permission_denied"


def test_cover_retry_requires_mark_and_the_acting_leads_paper(
    bulk: Bulk,  # noqa: F811
) -> None:
    lead, helper, viewer, outsider = (seed_plain_user(bulk.sm, Role.teacher) for _ in range(4))
    assistant(bulk.sm, teacher=lead, member=helper, role=AssistantRole.marker)
    assistant(bulk.sm, teacher=lead, member=viewer, role=AssistantRole.viewer)
    lead_paper = _failed_cover(bulk, lead)
    other_paper = _failed_cover(bulk, outsider)
    assert _retry(_metered(bulk, viewer), lead_paper, acting_for=lead).status_code == 403
    assert _retry(_metered(bulk, outsider), lead_paper, acting_for=lead).status_code == 403
    assert _retry(_metered(bulk, helper), other_paper, acting_for=lead).status_code == 404
    assert _link_state(bulk, lead_paper) == "read_failed"
    assert _link_state(bulk, other_paper) == "read_failed"


def test_an_assistants_cover_retry_bills_the_lead_within_the_assistants_cap(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = _CostedExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    lead, helper, member = _lead_and_assistant(bulk, cap_units=500)
    own = give(bulk.sm, helper, units=1000)
    lead_grant = give(bulk.sm, lead, units=1000)
    paper = _failed_cover(bulk, lead)

    resp = _retry(_metered(bulk, helper), paper, acting_for=lead)

    assert resp.status_code == 202, resp.text
    assert [
        (j.action, j.teacher_member_id, j.status, j.charged) for j in jobs_for(bulk.sm, helper)
    ] == [("mark_paper", member, UsageJobStatus.settled, READ_UNITS)]
    assert _remaining(bulk.sm, lead_grant) == (1000 - READ_UNITS, 0)
    assert _remaining(bulk.sm, own) == (1000, 0)  # the assistant's own balance is never in it


def test_an_assistant_over_its_cap_is_402_and_the_paper_and_lead_are_untouched(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extractor = _CostedExtractor(name=None)
    read_covers_with(monkeypatch, extractor)
    lead, helper, _member = _lead_and_assistant(bulk, cap_units=READ_UNITS)  # under 120
    lead_grant = give(bulk.sm, lead, units=5000)
    paper = _failed_cover(bulk, lead)

    resp = _retry(_metered(bulk, helper), paper, acting_for=lead)

    assert resp.status_code == 402, resp.text
    assert extractor.reads == 0
    assert _link_state(bulk, paper) == "read_failed"
    assert jobs_for(bulk.sm, helper) == []
    assert _remaining(bulk.sm, lead_grant) == (5000, 0)


# --- paper check (detect) -----------------------------------------------------------------


class _Detector:
    """Stands in for ``ScanMetadataExtractor``: one costed read, or a fault after it."""

    reads = 0
    fail = False

    def __init__(self, _client: object) -> None: ...

    def __call__(self, _path: object) -> object:
        type(self).reads += 1
        record_llm_cost(READ_USD)
        if type(self).fail:
            raise RuntimeError("model fault")
        return META


class _World:
    def __init__(
        self, sm: sessionmaker[Session], api: TestClient, student: uuid.UUID, paper: uuid.UUID
    ):
        self.sm, self.api, self.student, self.paper = sm, api, student, paper

    def detect(self) -> Response:
        return self.api.post(f"/api/student/uploads/{self.paper}/detect")

    def status(self) -> UploadStatus:
        with self.sm() as session:
            row = session.get(Upload, self.paper)
            assert row is not None
            return row.status

    def stored(self) -> object:
        return StudentUploadRepository(self.sm).get_metadata(self.paper)


@pytest.fixture
def detect_world(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> _World:
    from tests.storage_fakes import FakeStorageBackend

    sm, storage = pg_sessionmaker, FakeStorageBackend()
    settings = _settings(tmp_path, key=True)
    seed_catalogue(sm)
    student = seed_verified_user(sm)
    paper = seed_upload(sm, student)
    _store_scan(sm, storage, settings, paper)
    _Detector.reads, _Detector.fail = 0, False
    monkeypatch.setattr(marking, "ScanMetadataExtractor", _Detector)
    monkeypatch.setattr(marking, "llm_key_configured", lambda *_a, **_k: True)
    api = _client(sm, student, settings, storage, found=True)
    api.app.dependency_overrides[get_usage_meter] = lambda: enforcing_meter(sm)  # type: ignore[attr-defined]
    return _World(sm, api, student, paper)


def test_a_paper_check_settles_one_charge_at_its_actual_cost(detect_world: _World) -> None:
    w = detect_world
    grant = give(w.sm, w.student, units=1000)

    resp = w.detect()

    assert resp.status_code == 200, resp.text
    assert resp.json()["paper"]["code"] == "0580/42"
    assert _Detector.reads == 1
    assert w.stored() == META
    assert _statuses(w.sm, w.student) == [("mark_paper", UsageJobStatus.settled, READ_UNITS)]
    assert _remaining(w.sm, grant) == (1000 - READ_UNITS, 0)


@pytest.mark.parametrize(
    ("units", "reason"), [(0, "no_active_plan"), (TOP_OF_RANGE - 20, "insufficient_credits")]
)
def test_a_paper_check_without_balance_is_402_and_calls_no_model(
    detect_world: _World, units: int, reason: str
) -> None:
    w = detect_world
    grant = give(w.sm, w.student, units=units) if units else None

    resp = w.detect()

    assert resp.status_code == 402, resp.text
    assert resp.json()["reason"] == reason
    assert _Detector.reads == 0
    assert w.stored() is None
    assert w.status() is UploadStatus.pending
    assert jobs_for(w.sm, w.student) == []
    if grant is not None:
        assert _remaining(w.sm, grant) == (units, 0)


def test_a_repeat_paper_check_reuses_the_stored_exam_and_is_charged_once(
    detect_world: _World,
) -> None:
    w = detect_world
    grant = give(w.sm, w.student, units=1000)

    first, second = w.detect(), w.detect()

    assert first.json() == second.json()
    assert _Detector.reads == 1
    assert _statuses(w.sm, w.student) == [("mark_paper", UsageJobStatus.settled, READ_UNITS)]
    assert _remaining(w.sm, grant) == (1000 - READ_UNITS, 0)


def test_a_paper_check_with_the_exam_already_stored_costs_nothing_even_with_no_balance(
    detect_world: _World,
) -> None:
    w = detect_world
    StudentUploadRepository(w.sm).set_metadata_if_unset(w.paper, META)

    resp = w.detect()

    assert resp.status_code == 200, resp.text
    assert _Detector.reads == 0
    assert jobs_for(w.sm, w.student) == []


def test_a_failed_detection_is_not_remembered_so_each_repeat_is_charged(
    detect_world: _World,
) -> None:
    w = detect_world
    grant = give(w.sm, w.student, units=1000)
    _Detector.fail = True

    first, second = w.detect(), w.detect()

    assert first.json()["paper"] is None
    assert second.json()["paper"] is None
    assert _Detector.reads == 2
    assert w.stored() is None
    assert _statuses(w.sm, w.student) == [
        ("mark_paper", UsageJobStatus.settled, READ_UNITS),
        ("mark_paper", UsageJobStatus.settled, READ_UNITS),
    ]
    assert _remaining(w.sm, grant) == (1000 - 2 * READ_UNITS, 0)


def test_a_failure_after_the_hold_releases_it_and_charges_nothing(
    detect_world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = detect_world
    grant = give(w.sm, w.student, units=1000)

    def _down(*_a: object, **_k: object) -> bool:
        raise RuntimeError("database fault")

    monkeypatch.setattr(StudentUploadRepository, "set_metadata_if_unset", _down)
    with pytest.raises(RuntimeError, match="database fault"):
        w.detect()

    assert _Detector.reads == 1
    assert _statuses(w.sm, w.student) == [("mark_paper", UsageJobStatus.released, 0)]
    assert _remaining(w.sm, grant) == (1000, 0)


def test_a_balance_lost_while_the_model_read_is_a_402_with_nothing_charged_or_stored(
    detect_world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The subject binds after the read; a block there is the 402, and the exam is not kept."""
    w = detect_world
    grant = give(w.sm, w.student, units=1000)

    class _ThenDebt(_Detector):
        def __call__(self, path: object) -> object:
            exam = super().__call__(path)
            with w.sm.begin() as session:
                session.add(
                    UsageDebt(owner_user_id=w.student, job_id=None, units=10, outstanding=10)
                )
            return exam

    monkeypatch.setattr(marking, "ScanMetadataExtractor", _ThenDebt)

    resp = w.detect()

    assert resp.status_code == 402, resp.text
    assert resp.json()["reason"] == "outstanding_debt"
    assert w.stored() is None
    assert jobs_for(w.sm, w.student) == []
    assert _remaining(w.sm, grant) == (1000, 0)


def test_a_paper_being_marked_is_409_before_any_hold(detect_world: _World) -> None:
    w = detect_world
    give(w.sm, w.student, units=1000)
    with w.sm.begin() as session:
        row = session.get(Upload, w.paper)
        assert row is not None
        row.status = UploadStatus.complete

    resp = w.detect()

    assert resp.status_code == 409
    assert _Detector.reads == 0
    assert jobs_for(w.sm, w.student) == []
