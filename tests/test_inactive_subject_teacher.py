# ruff: noqa: F811
"""Teacher upload/regrade refuse retired subjects and practical papers (launch-subjects A4)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, cast

import pytest
from sqlalchemy import select

from lemely.core.schemas import ExamMetadata
from lemely.db.catalogue_repo import (
    INACTIVE_UPLOAD_MESSAGE,
    PAPER_UNIDENTIFIED_MESSAGE,
    PRACTICAL_PAPER_MESSAGE,
    CatalogueService,
)
from lemely.db.models.enums import UploadStatus
from lemely.db.models.usage import UsageJob, UsageJobStatus
from lemely.web.deps import get_catalogue_service
from lemely.web.routers import student, teacher
from lemely.web.services import grading
from lemely.web.usage import get_usage_meter
from tests.bulk_upload_fixtures import FakeExtractor
from tests.fakes_scheme_pdfs import cover_only_scheme_pdf, pearson_scheme_pdf
from tests.sandbox_fixtures import in_process_sandbox  # noqa: F401
from tests.scheme_work_spies import SchemeWork, spy_on_scheme_work
from tests.test_inactive_subject_upload import _credits, _meta, _seed_paper, _seed_subject
from tests.test_web_teacher import (  # noqa: F401
    _report,
    _scheme,
    _seed_graded_paper,
    _settle,
    _upload,
    client,
    corpus_repo,
    gemini_client,
    history_store,
    paper_repo,
    pg_sessionmaker,
    settings,
    storage_backend,
    teacher_user,
)
from tests.usage_helpers import enforcing_meter, give, jobs_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.teacher_paper_repo import TeacherPaperRepository
    from lemely.runtime.config import Settings
    from tests.storage_fakes import FakeStorageBackend


class _Extractor(FakeExtractor):
    """The cover reader a batch paper uses, and the exam-only call any other paper makes."""

    def __call__(self, _scan_path: object) -> ExamMetadata | None:
        return self.metadata


def _detect(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    sm: sessionmaker[Session],
    code: str,
    paper: int,
) -> None:
    cast("FastAPI", client.app).dependency_overrides[get_catalogue_service] = lambda: (
        CatalogueService(sm)
    )
    meta = ExamMetadata(
        subject_code=code,
        paper_number=paper,
        paper_variant=1,
        session_month="May/June",
        session_year=2023,
    )
    extractor = _Extractor(metadata=meta)
    monkeypatch.setattr(teacher, "_detection_available", lambda _s: True)
    monkeypatch.setattr(teacher, "ScanMetadataExtractor", lambda _client: extractor)


def _forbid_scheme_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any scheme lookup, extraction or marking call means a refused paper cost something."""

    def spy(name: str) -> Callable[..., object]:
        def _fail(*_a: object, **_k: object) -> object:
            raise AssertionError(f"{name} ran for a refused paper")

        return _fail

    monkeypatch.setattr(student, "resolve_mark_scheme", spy("resolve_mark_scheme"))
    monkeypatch.setattr(grading, "extract_answers", spy("extract_answers"))
    monkeypatch.setattr(grading, "grade_paper", spy("grade_paper"))


def _nothing_held_or_charged(sm: sessionmaker[Session]) -> None:
    with sm() as session:
        jobs = session.scalars(select(UsageJob)).all()
    assert all(j.status is not UsageJobStatus.open for j in jobs)
    assert all(j.charged == 0 for j in jobs)


def test_teacher_upload_inactive_subject_refused(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _detect(monkeypatch, client, pg_sessionmaker, "0606", 1)
    _forbid_scheme_work(monkeypatch)
    row = _settle(paper_repo, _upload(client, scheme=False))
    assert row.error == INACTIVE_UPLOAD_MESSAGE
    _nothing_held_or_charged(pg_sessionmaker)


def test_teacher_upload_practical_paper_refused(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # O Level Chemistry's practical test is refused; the IGCSE sciences mark theirs (T0.3b).
    _seed_subject(pg_sessionmaker, "5070")
    _seed_paper(pg_sessionmaker, "5070", 3, practical=True)
    _detect(monkeypatch, client, pg_sessionmaker, "5070", 3)
    _forbid_scheme_work(monkeypatch)
    row = _settle(paper_repo, _upload(client, scheme=False))
    assert row.error == PRACTICAL_PAPER_MESSAGE
    _nothing_held_or_charged(pg_sessionmaker)


def test_teacher_regrade_inactive_subject_refused(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _detect(monkeypatch, client, pg_sessionmaker, "0606", 1)
    paper_id = _upload(client, scheme=False)
    _settle(paper_repo, paper_id)
    resp = client.post(f"/api/papers/{paper_id}/regrade")
    assert resp.status_code == 409
    assert "no longer offered" in resp.text
    _nothing_held_or_charged(pg_sessionmaker)
    assert uuid.UUID(paper_id)


@pytest.mark.parametrize("refusal_source", ["scheme", "report"])
def test_regrade_checks_all_stored_identities_before_hold(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    refusal_source: str,
) -> None:
    give(pg_sessionmaker, teacher_user, units=10_000)
    cast("FastAPI", client.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(
        pg_sessionmaker
    )
    _seed_subject(pg_sessionmaker, "5070")
    _seed_paper(pg_sessionmaker, "5070", 3, practical=True)
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _detect(monkeypatch, client, pg_sessionmaker, "5070", 4)
    report = _report()
    if refusal_source == "report":
        report.correction.metadata = _meta("0606", 1)
    paper_id = _seed_graded_paper(paper_repo, storage_backend, teacher_user, report)
    pid = uuid.UUID(paper_id)
    paper_repo.set_metadata(pid, _meta("5070", 4))
    scheme = _scheme()
    scheme.metadata = scheme.metadata.model_copy(
        update={"subject_code": "5070", "paper_number": 3 if refusal_source == "scheme" else 4}
    )
    paper_repo.set_mark_scheme(pid, scheme)

    response = client.post(f"/api/papers/{paper_id}/regrade")
    row = _settle(paper_repo, paper_id)
    assert response.status_code == 409
    assert row.status is UploadStatus.complete
    assert jobs_for(pg_sessionmaker, teacher_user) == []
    detail = client.get(f"/api/papers/{paper_id}").json()
    assert detail["awardedMarks"] == report.correction.awarded_marks


def test_late_regrade_refusal_releases_hold_and_preserves_grade(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    give(pg_sessionmaker, teacher_user, units=10_000)
    cast("FastAPI", client.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(
        pg_sessionmaker
    )
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _detect(monkeypatch, client, pg_sessionmaker, "0606", 1)
    report = _report()
    paper_id = _seed_graded_paper(paper_repo, storage_backend, teacher_user, report)

    assert client.post(f"/api/papers/{paper_id}/regrade").status_code == 202
    row = _settle(paper_repo, paper_id)
    [job] = jobs_for(pg_sessionmaker, teacher_user)
    assert (job.status, job.charged) == (UsageJobStatus.released, 0)
    assert row.error is not None and "no longer offered" in row.error
    detail = client.get(f"/api/papers/{paper_id}").json()
    assert detail["kind"] == "review"
    assert detail["awardedMarks"] == report.correction.awarded_marks
    assert detail["questions"]


@pytest.mark.parametrize("route", ["preview", "generate"])
@pytest.mark.parametrize("inferred", [False, True])
def test_quiz_for_retired_subject_refused_before_hold(
    client: TestClient,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    inferred: bool,
) -> None:
    give(pg_sessionmaker, teacher_user, units=10_000)
    app = cast("FastAPI", client.app)
    app.dependency_overrides[get_usage_meter] = lambda: enforcing_meter(pg_sessionmaker)
    app.dependency_overrides[get_catalogue_service] = lambda: CatalogueService(pg_sessionmaker)
    _seed_subject(pg_sessionmaker, "0606", active=False)

    def _never(*_a: object, **_k: object) -> None:
        raise AssertionError("the builder ran for a retired subject")

    monkeypatch.setattr(teacher, "_build_quiz", _never)
    monkeypatch.setattr(teacher, "_infer_subject_code", lambda _h: "0606")
    params = {} if inferred else {"subject_code": "0606"}

    response = client.post(f"/api/quizzes/{route}", params=params)
    assert response.status_code == 422, response.text
    assert "no longer offered" in response.text
    assert jobs_for(pg_sessionmaker, teacher_user) == []


# -- the scan names no exam: the scheme beside it places the paper before it is parsed ---------


def _unreadable_scan(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, sm: sessionmaker[Session], *, off: bool
) -> None:
    """The scan's exam cannot be read: the read raises (an outage, a blurred cover), or is off."""
    cast("FastAPI", client.app).dependency_overrides[get_catalogue_service] = lambda: (
        CatalogueService(sm)
    )

    def _fails(_scan_path: object) -> ExamMetadata:
        raise RuntimeError("the cover could not be read")

    monkeypatch.setattr(teacher, "_detection_available", lambda _s: not off)
    monkeypatch.setattr(teacher, "ScanMetadataExtractor", lambda _client: _fails)


def _upload_with_scheme(client: TestClient, scheme_pdf: bytes) -> str:
    files = {
        "scan": ("scan.pdf", b"%PDF-1.4 scan", "application/pdf"),
        "mark_scheme": ("ms.pdf", scheme_pdf, "application/pdf"),
    }
    response = client.post("/api/papers/upload", files=files)
    assert response.status_code == 200
    return str(response.json()["paperId"])


def _forbid_marking_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The calls after the scheme: any one that runs means a refused paper cost something."""
    ran: list[str] = []

    def spy(name: str) -> Callable[..., object]:
        def _fail(*_a: object, **_k: object) -> object:
            ran.append(name)
            raise AssertionError(f"{name} ran for a refused paper")

        return _fail

    monkeypatch.setattr(grading, "extract_answers", spy("extract_answers"))
    monkeypatch.setattr(grading, "grade_paper", spy("grade_paper"))
    return ran


def _enforce_billing(
    client: TestClient, teacher_user: uuid.UUID, sm: sessionmaker[Session]
) -> None:
    give(sm, teacher_user, units=10_000)
    cast("FastAPI", client.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(sm)


def _hold_was_released_uncharged(sm: sessionmaker[Session], teacher_user: uuid.UUID) -> None:
    jobs = jobs_for(sm, teacher_user)
    assert jobs, "the upload took a hold, and it must have been given back"
    assert all(j.status is UsageJobStatus.released and j.charged == 0 for j in jobs)
    _nothing_held_or_charged(sm)


@pytest.fixture
def scheme_work(
    monkeypatch: pytest.MonkeyPatch, in_process_sandbox: None, settings: Settings
) -> SchemeWork:
    """Both parsers spies (``tests.scheme_work_spies``), the cover read real, run in-process."""
    return spy_on_scheme_work(monkeypatch, _scheme, settings)


@pytest.mark.parametrize("off", [False, True])
@pytest.mark.parametrize(
    ("paper_code", "sentence"),
    [("0606/12", INACTIVE_UPLOAD_MESSAGE), ("5070/31", PRACTICAL_PAPER_MESSAGE)],
)
def test_a_refused_paper_is_never_parsed_when_the_scan_names_no_exam(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
    paper_code: str,
    sentence: str,
    off: bool,
) -> None:
    """Only the scheme beside the scan places the paper: it is refused before any parse.

    Neither the deterministic parse nor the paid model parse is attempted, nothing is extracted
    or marked, the hold is given back with nothing charged, and the teacher's paper carries
    the refusal sentence, not a generic failure.
    """
    _enforce_billing(client, teacher_user, pg_sessionmaker)
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _seed_subject(pg_sessionmaker, "5070")
    _seed_paper(pg_sessionmaker, "5070", 3, practical=True)
    _unreadable_scan(monkeypatch, client, pg_sessionmaker, off=off)
    ran = _forbid_marking_calls(monkeypatch)

    row = _settle(paper_repo, _upload_with_scheme(client, cover_only_scheme_pdf(paper_code)))

    assert scheme_work.parses == []
    assert scheme_work.identity_reads == 1
    assert ran == []
    assert (row.status, row.error) == (UploadStatus.failed, sentence)
    _hold_was_released_uncharged(pg_sessionmaker, teacher_user)


@pytest.mark.parametrize("off", [False, True])
def test_a_paper_nothing_names_is_stopped_before_any_parse(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
    off: bool,
) -> None:
    """Neither the scan nor the scheme's cover names the paper: no blind parse, one sentence."""
    _enforce_billing(client, teacher_user, pg_sessionmaker)
    _unreadable_scan(monkeypatch, client, pg_sessionmaker, off=off)
    ran = _forbid_marking_calls(monkeypatch)

    row = _settle(paper_repo, _upload_with_scheme(client, cover_only_scheme_pdf(None)))

    assert scheme_work.parses == []
    assert scheme_work.identity_reads == 1
    assert ran == []
    assert (row.status, row.error) == (UploadStatus.failed, PAPER_UNIDENTIFIED_MESSAGE)
    _hold_was_released_uncharged(pg_sessionmaker, teacher_user)
    # The teacher's balance is exactly what it was: nothing held, nothing spent.
    assert _credits(pg_sessionmaker, teacher_user) == 10_000
    detail = client.get(f"/api/papers/{row.id}").json()
    assert PAPER_UNIDENTIFIED_MESSAGE in str(detail)
    assert "Grading failed" not in str(detail)


@pytest.mark.parametrize("off", [False, True])
def test_an_uncatalogued_pearson_scheme_is_stopped_free_before_any_parse(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
    off: bool,
) -> None:
    """A Pearson 4MA1 scheme beside an unreadable scan is stopped as a paper nothing names.

    No catalogue row holds 4MA1 yet, so no refusal can name it, and the deterministic parser
    hands on to the model parser, which cannot store a Pearson code: that would be paid spend
    for a subject that is not launched. The scheme gate treats the cover as unidentified, as
    for any cover it cannot place: no parse of either kind, nothing charged.
    """
    _enforce_billing(client, teacher_user, pg_sessionmaker)
    _unreadable_scan(monkeypatch, client, pg_sessionmaker, off=off)
    ran = _forbid_marking_calls(monkeypatch)

    row = _settle(paper_repo, _upload_with_scheme(client, pearson_scheme_pdf()))

    assert scheme_work.identity_reads == 1
    assert scheme_work.parses == []
    assert ran == []
    assert (row.status, row.error) == (UploadStatus.failed, PAPER_UNIDENTIFIED_MESSAGE)
    _hold_was_released_uncharged(pg_sessionmaker, teacher_user)
    assert _credits(pg_sessionmaker, teacher_user) == 10_000


def _grading_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(grading, "extract_answers", lambda *_a, **_k: {"5b": "42"})
    monkeypatch.setattr(grading, "grade_paper", lambda *_a, **_k: _report())


def test_a_supported_paper_with_an_unreadable_scan_is_still_marked(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
) -> None:
    """Reading the scheme's cover first costs a supported paper nothing but one free read."""
    _seed_subject(pg_sessionmaker, "0610")
    _seed_paper(pg_sessionmaker, "0610", 6, practical=False)
    _unreadable_scan(monkeypatch, client, pg_sessionmaker, off=False)
    _grading_succeeds(monkeypatch)

    row = _settle(paper_repo, _upload_with_scheme(client, cover_only_scheme_pdf("0610/61")))

    assert scheme_work.identity_reads == 1
    # The same parses, in the same order, as before the cover was read.
    assert scheme_work.parses == ["deterministic", "paid"]
    assert (row.status, row.error) == (UploadStatus.complete, None)


def test_a_normal_run_reads_no_scheme_cover_and_makes_no_new_call(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
) -> None:
    """The scan names the exam: the paper is placed from it, so no new step runs at all."""
    _seed_subject(pg_sessionmaker, "0610")
    _seed_paper(pg_sessionmaker, "0610", 6, practical=False)
    _detect(monkeypatch, client, pg_sessionmaker, "0610", 6)
    _grading_succeeds(monkeypatch)

    row = _settle(paper_repo, _upload_with_scheme(client, cover_only_scheme_pdf("0610/61")))

    assert scheme_work.identity_reads == 0
    assert scheme_work.parses == ["deterministic", "paid"]
    assert (row.status, row.error) == (UploadStatus.complete, None)


def test_no_exam_and_no_scheme_is_the_unchanged_no_scheme_stop(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
) -> None:
    """Nothing to parse and nothing to read: today's "no mark scheme" stop, with no new step."""
    _unreadable_scan(monkeypatch, client, pg_sessionmaker, off=False)

    row = _settle(paper_repo, _upload(client, scheme=False))

    assert scheme_work.identity_reads == 0
    assert scheme_work.parses == []
    assert (row.status, row.error) == (UploadStatus.failed, teacher.NO_SCHEME_MESSAGE)


def test_a_regrade_with_a_stored_scheme_reads_no_cover_and_parses_nothing(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
) -> None:
    """A paper already holds its parsed scheme: the attached file is neither read nor parsed."""
    from lemely.runtime.config import load_settings

    _unreadable_scan(monkeypatch, client, pg_sessionmaker, off=False)
    _grading_succeeds(monkeypatch)
    pid = uuid.uuid4()
    bucket = load_settings().storage.bucket
    key = f"teacher/{teacher_user}/{pid.hex}"
    storage_backend.upload(bucket, f"{key}/scan.pdf", b"%PDF-1.4 seeded", "application/pdf")
    storage_backend.upload(
        bucket, f"{key}/mark_scheme.pdf", cover_only_scheme_pdf("0606/12"), "application/pdf"
    )
    paper_repo.create(
        paper_id=pid,
        uploaded_by=teacher_user,
        storage_path=f"{key}/scan.pdf",
        scheme_storage_path=f"{key}/mark_scheme.pdf",
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=15,
    )
    paper_repo.claim_run(pid)
    paper_repo.set_mark_scheme(pid, _scheme())
    paper_repo.finish(pid, _report(), run_token=paper_repo.run_token(pid))

    assert client.post(f"/api/papers/{pid}/regrade").status_code == 202
    row = _settle(paper_repo, str(pid))

    assert scheme_work.identity_reads == 0
    assert scheme_work.parses == []
    assert (row.status, row.error) == (UploadStatus.complete, None)
