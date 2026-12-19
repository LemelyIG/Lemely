# ruff: noqa: F811
"""Inactive subjects are read-only and practical papers are refused (launch-subjects A4)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, cast

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.schemas import ExamMetadata
from lemely.core.usage_types import GrantScope, Payer
from lemely.db.catalogue_repo import (
    INACTIVE_UPLOAD_MESSAGE,
    PAPER_REFUSAL_MESSAGES,
    PAPER_UNIDENTIFIED_MESSAGE,
    PRACTICAL_PAPER_MESSAGE,
    CatalogueService,
)
from lemely.db.models import Subject
from lemely.db.models.attempts import Upload
from lemely.db.models.catalogue import SyllabusPaper
from lemely.db.models.enums import UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.profiles import StudentSubjectEnrolment
from lemely.db.models.usage import UsageJob, UsageJobStatus
from lemely.db.practice_repo import PracticeRequest, PracticeService, PracticeUnavailableError
from lemely.db.student_profile_repo import StudentProfileService, StudentProfileValidationError
from lemely.db.usage_ledger_repo import UsageLedger
from lemely.web.deps import get_catalogue_service
from lemely.web.routers import student
from lemely.web.usage import get_usage_meter
from tests.fakes_scheme_pdfs import cover_only_scheme_pdf, pearson_scheme_pdf
from tests.sandbox_fixtures import in_process_sandbox  # noqa: F401
from tests.scheme_work_spies import SchemeWork, spy_on_scheme_work
from tests.test_student_correct import (  # noqa: F401
    _mcq_scheme,
    client,
    corpus_repo,
    gemini_client,
    pg_sessionmaker,
    settings,
)
from tests.usage_helpers import NOW, enforcing_meter, give, jobs_for

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from lemely.db.upload_repo import StudentUploadRepository
    from lemely.runtime.config import Settings


def _seed_subject(sm: sessionmaker[Session], code: str, *, active: bool = True) -> None:
    with sm.begin() as session:
        session.add(Subject(code=code, name=code, active=active))


def _seed_paper(sm: sessionmaker[Session], code: str, number: int, *, practical: bool) -> None:
    with sm.begin() as session:
        session.add(
            SyllabusPaper(
                subject_code=code,
                paper_number=number,
                name=f"Paper {number}",
                duration_minutes=60,
                total_marks=40,
                practical=practical,
                source_document="x",
                source_url="x",
                syllabus_version="x",
            )
        )


def _user(sm: sessionmaker[Session]) -> uuid.UUID:
    from lemely.db.models import User
    from lemely.db.models.enums import Role

    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=Role.student))
    return uid


def test_add_inactive_subject_refused(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    user = _user(pg_sessionmaker)
    with pytest.raises(StudentProfileValidationError):
        StudentProfileService(pg_sessionmaker).upsert_enrolment(user, "0606")


def test_existing_inactive_enrolment_resave_ok(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    user = _user(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        session.add(StudentSubjectEnrolment(user_id=user, subject_code="0606"))
    row = StudentProfileService(pg_sessionmaker).upsert_enrolment(user, "0606", target_grade="A")
    assert row.subject_code == "0606"


def test_practice_inactive_subject_refused(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    user = _user(pg_sessionmaker)
    with pytest.raises(PracticeUnavailableError):
        PracticeService(pg_sessionmaker).create(user, PracticeRequest(subject_code="0606", count=5))


def _correct(
    client_t: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
    metadata: ExamMetadata | None,
    sm: sessionmaker[Session],
    *,
    scheme_pdf: bytes | None = None,
    detection_fails: bool = False,
    detection_off: bool = False,
) -> tuple[str, str, StudentUploadRepository]:
    """Upload a scan (and a mark scheme beside it, with ``scheme_pdf``) and mark it.

    ``detection_fails`` makes the scan-exam read raise, as a model outage or a blurred cover
    does; ``detection_off`` is no key configured for it, so it is never tried. Otherwise it
    returns ``metadata``.
    """
    api, user_id, repo = client_t
    cast("FastAPI", api.app).dependency_overrides[get_catalogue_service] = lambda: CatalogueService(
        sm
    )
    monkeypatch.setattr(student, "llm_key_configured", lambda *a, **k: not detection_off)

    class _Detector:
        def __init__(self, _c: object) -> None: ...

        def __call__(self, _p: object) -> ExamMetadata | None:
            if detection_fails:
                raise RuntimeError("the cover could not be read")
            return metadata

    monkeypatch.setattr(student, "ScanMetadataExtractor", _Detector)
    files = {"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")}
    if scheme_pdf is not None:
        files["mark_scheme"] = ("ms.pdf", scheme_pdf, "application/pdf")
    up = api.post("/api/student/uploads", files=files)
    paper_id = up.json()["paperId"]
    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    return resp.text, paper_id, repo


def _meta(code: str, paper: int) -> ExamMetadata:
    return ExamMetadata(
        subject_code=code,
        paper_number=paper,
        paper_variant=1,
        session_month="May/June",
        session_year=2023,
    )


def _status(sm: sessionmaker[Session], paper_id: str) -> UploadStatus:
    with sm() as session:
        return session.scalars(select(Upload.status).where(Upload.id == uuid.UUID(paper_id))).one()


def _forbid_scheme_work(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every step after the refusal point: any call to one means a refused paper cost something."""
    calls: list[str] = []

    def spy(name: str) -> object:
        def _fail(*_a: object, **_k: object) -> object:
            calls.append(name)
            raise AssertionError(f"{name} ran for a refused paper")

        return _fail

    for name in ("resolve_mark_scheme", "extract_answers", "grade_paper"):
        monkeypatch.setattr(student, name, spy(name))
    return calls


def _progress(sm: sessionmaker[Session], paper_id: str) -> tuple[str | None, str | None]:
    with sm() as session:
        row = session.get(MarkingProgress, uuid.UUID(paper_id))
        assert row is not None
        return row.stage, row.error


def test_upload_inactive_subject_fails_cleanly(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    calls = _forbid_scheme_work(monkeypatch)
    body, pid, repo = _correct(client, monkeypatch, _meta("0606", 1), pg_sessionmaker)
    assert INACTIVE_UPLOAD_MESSAGE in body
    assert '"phase": "complete"' not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert calls == []
    assert _progress(pg_sessionmaker, pid) == ("refused", INACTIVE_UPLOAD_MESSAGE)


# 0610, 0620 and 0625 mark their practical test (T0.3b): O Level Chemistry's is still refused.
@pytest.mark.parametrize(("code", "paper"), [("5070", 3)])
def test_upload_practical_paper_refused_before_any_scheme_work(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    paper: int,
) -> None:
    _seed_subject(pg_sessionmaker, code)
    _seed_paper(pg_sessionmaker, code, paper, practical=True)
    calls = _forbid_scheme_work(monkeypatch)
    body, pid, repo = _correct(client, monkeypatch, _meta(code, paper), pg_sessionmaker)
    assert PRACTICAL_PAPER_MESSAGE in body
    # Neutral paper-type wording: never "missing data", never "not supported yet".
    lowered = body.lower()
    assert "no mark scheme" not in lowered
    assert "isn't supported" not in lowered
    assert "can't be marked yet" not in lowered
    assert "went wrong" not in lowered
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    # The scheme was never resolved, nothing was extracted or marked.
    assert calls == []
    assert _progress(pg_sessionmaker, pid) == ("refused", PRACTICAL_PAPER_MESSAGE)


@pytest.mark.parametrize("code", ["0610", "0620", "0625"])
def test_upload_a_science_practical_test_is_marked_like_theory(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    code: str,
) -> None:
    # The IGCSE sciences mark Paper 5 like their theory papers (owner, T0.3b).
    _seed_subject(pg_sessionmaker, code)
    _seed_paper(pg_sessionmaker, code, 5, practical=True)
    body, pid, repo = _correct(client, monkeypatch, _meta(code, 5), pg_sessionmaker)
    assert PRACTICAL_PAPER_MESSAGE not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete


def test_upload_non_practical_paper_proceeds(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0610")
    _seed_paper(pg_sessionmaker, "0610", 6, practical=False)
    body, pid, repo = _correct(client, monkeypatch, _meta("0610", 6), pg_sessionmaker)
    assert PRACTICAL_PAPER_MESSAGE not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete


def test_upload_no_metadata_unchanged(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body, pid, repo = _correct(client, monkeypatch, None, pg_sessionmaker)
    assert "no longer offered" not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete


def assert_nothing_held_or_charged(sm: sessionmaker[Session]) -> None:
    with sm() as session:
        jobs = session.scalars(select(UsageJob)).all()
    assert all(j.status is not UsageJobStatus.open for j in jobs)
    assert all(j.charged == 0 for j in jobs)


@pytest.mark.parametrize("refusal_source", ["scan", "scheme"])
def test_refused_upload_creates_no_hold(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    refusal_source: str,
) -> None:
    from types import SimpleNamespace

    api, user_id, _ = client
    actor = uuid.UUID(user_id)
    give(pg_sessionmaker, actor, units=10_000)
    cast("FastAPI", api.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(
        pg_sessionmaker
    )
    _seed_subject(pg_sessionmaker, "0606", active=False)
    if refusal_source == "scheme":
        _seed_subject(pg_sessionmaker, "0610")
        scan = _meta("0610", 6)
        scheme = SimpleNamespace(metadata=_meta("0606", 1))
        monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: scheme)
    else:
        scan = _meta("0606", 1)
    body, pid, _ = _correct(client, monkeypatch, scan, pg_sessionmaker)
    assert "no longer offered" in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    jobs = jobs_for(pg_sessionmaker, actor)
    if refusal_source == "scan":
        # Refused on the scan's identity, before the subject's chain was touched: no job at all.
        assert jobs == []
    else:
        # The scheme is read under the scan's subject chain (develop's order), so a job exists:
        # it is released, never settled, and nothing is held or charged.
        assert all(j.status is UsageJobStatus.released and j.charged == 0 for j in jobs)


#: The client fixture swaps the resolver for a canned scheme; these tests need the real one.
_REAL_RESOLVE_MARK_SCHEME = student.resolve_mark_scheme


@pytest.fixture
def scheme_work(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
    in_process_sandbox: None,
    settings: Settings,
) -> SchemeWork:
    """The real resolver and cover reader, with both parsers spies (``tests.scheme_work_spies``).

    Depends on ``client`` so its swap of the resolver is undone here, not after.
    """
    monkeypatch.setattr(student, "resolve_mark_scheme", _REAL_RESOLVE_MARK_SCHEME)
    return spy_on_scheme_work(monkeypatch, _mcq_scheme, settings)


def _forbid_marking_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The calls after the scheme: any one that runs means a refused paper cost something."""
    ran: list[str] = []

    def _spy(name: str) -> object:
        def _fail(*_a: object, **_k: object) -> object:
            ran.append(name)
            raise AssertionError(f"{name} ran for a refused paper")

        return _fail

    monkeypatch.setattr(student, "extract_answers", _spy("extract_answers"))
    monkeypatch.setattr(student, "grade_paper", _spy("grade_paper"))
    return ran


def _credits(sm: sessionmaker[Session], owner: uuid.UUID) -> int:
    """What the owner can still spend: a refused paper must leave it exactly as it was."""
    with sm() as session:
        return UsageLedger(session).available(
            [Payer(owner_user_id=owner, scope=GrantScope.CREDITS)], now=NOW
        )


def test_the_unidentified_paper_sentence_is_the_approved_one() -> None:
    """Approved wording, pinned: plain, no code, no internal term, shown as a refusal."""
    assert PAPER_UNIDENTIFIED_MESSAGE == (
        "We couldn't tell which paper this is, so it wasn't marked. "
        "Check that the cover page is in the scan, then try again."
    )
    assert PAPER_UNIDENTIFIED_MESSAGE in PAPER_REFUSAL_MESSAGES
    assert not any(ch.isdigit() for ch in PAPER_UNIDENTIFIED_MESSAGE)
    internal = ("metadata", "subject", "scheme", "model", "detect", "parse", "error", "stage")
    assert not [word for word in internal if word in PAPER_UNIDENTIFIED_MESSAGE.lower()]


def _enforce_billing(
    client_t: tuple[TestClient, str, StudentUploadRepository], sm: sessionmaker[Session]
) -> uuid.UUID:
    api, user_id, _ = client_t
    actor = uuid.UUID(user_id)
    give(sm, actor, units=10_000)
    cast("FastAPI", api.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(sm)
    return actor


@pytest.mark.parametrize(
    ("paper_code", "sentence"),
    [("0606/12", INACTIVE_UPLOAD_MESSAGE), ("5070/31", PRACTICAL_PAPER_MESSAGE)],
)
def test_a_refused_paper_is_never_parsed_when_the_scan_names_no_exam(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
    paper_code: str,
    sentence: str,
) -> None:
    """The scan's exam cannot be read, so only the scheme beside it places the paper.

    The scheme's cover is read for the paper and refused before any parse: neither the
    deterministic parse nor the paid model parse is attempted, nothing is extracted or marked,
    nothing is charged, and the student is told the refusal, never a generic failure.
    """
    actor = _enforce_billing(client, pg_sessionmaker)
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _seed_subject(pg_sessionmaker, "5070")
    _seed_paper(pg_sessionmaker, "5070", 3, practical=True)
    ran = _forbid_marking_calls(monkeypatch)

    body, pid, _repo = _correct(
        client,
        monkeypatch,
        None,
        pg_sessionmaker,
        scheme_pdf=cover_only_scheme_pdf(paper_code),
        detection_fails=True,
    )

    assert scheme_work.parses == []
    assert scheme_work.identity_reads == 1
    assert ran == []
    assert sentence in body
    assert "went wrong" not in body.lower()
    assert '"phase": "complete"' not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert _progress(pg_sessionmaker, pid) == ("refused", sentence)
    jobs = jobs_for(pg_sessionmaker, actor)
    assert all(j.status is UsageJobStatus.released and j.charged == 0 for j in jobs)
    assert_nothing_held_or_charged(pg_sessionmaker)


@pytest.mark.parametrize("detection", ["fails", "off"])
def test_a_paper_nothing_names_is_stopped_before_any_parse(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
    detection: str,
) -> None:
    """Neither the scan nor the scheme's cover names the paper: no blind parse, one sentence.

    The student is told they can check the cover and try again (and the screen offers "No,
    change paper"), never "no mark scheme" and never a generic failure.
    """
    actor = _enforce_billing(client, pg_sessionmaker)
    ran = _forbid_marking_calls(monkeypatch)

    body, pid, _repo = _correct(
        client,
        monkeypatch,
        None,
        pg_sessionmaker,
        scheme_pdf=cover_only_scheme_pdf(None),
        detection_fails=detection == "fails",
        detection_off=detection == "off",
    )

    assert scheme_work.parses == []
    assert scheme_work.identity_reads == 1
    assert ran == []
    assert PAPER_UNIDENTIFIED_MESSAGE in body
    assert "no mark scheme" not in body.lower()
    assert "went wrong" not in body.lower()
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert _progress(pg_sessionmaker, pid) == ("refused", PAPER_UNIDENTIFIED_MESSAGE)
    jobs = jobs_for(pg_sessionmaker, actor)
    assert all(j.status is UsageJobStatus.released and j.charged == 0 for j in jobs)
    assert_nothing_held_or_charged(pg_sessionmaker)
    # The student's balance is exactly what it was: nothing held, nothing spent.
    assert _credits(pg_sessionmaker, actor) == 10_000


@pytest.mark.parametrize("detection", ["fails", "off"])
def test_an_uncatalogued_pearson_scheme_is_stopped_free_before_any_parse(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
    detection: str,
) -> None:
    """A Pearson 4MA1 scheme beside an unreadable scan is stopped as a paper nothing names.

    No catalogue row holds 4MA1 yet, so no refusal can name it, and the deterministic parser
    hands on to the model parser, which cannot store a Pearson code: that would be paid spend
    for a subject that is not launched. So the scheme gate must treat the cover as unidentified,
    exactly as for any cover it cannot place: no parse of either kind, nothing charged.
    """
    actor = _enforce_billing(client, pg_sessionmaker)
    ran = _forbid_marking_calls(monkeypatch)

    body, pid, _repo = _correct(
        client,
        monkeypatch,
        None,
        pg_sessionmaker,
        scheme_pdf=pearson_scheme_pdf(),
        detection_fails=detection == "fails",
        detection_off=detection == "off",
    )

    assert scheme_work.identity_reads == 1
    assert scheme_work.parses == []
    assert ran == []
    assert PAPER_UNIDENTIFIED_MESSAGE in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert _progress(pg_sessionmaker, pid) == ("refused", PAPER_UNIDENTIFIED_MESSAGE)
    jobs = jobs_for(pg_sessionmaker, actor)
    assert all(j.status is UsageJobStatus.released and j.charged == 0 for j in jobs)
    assert_nothing_held_or_charged(pg_sessionmaker)
    assert _credits(pg_sessionmaker, actor) == 10_000


def test_a_supported_paper_with_an_unreadable_scan_is_still_marked(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
) -> None:
    """Reading the scheme's cover first costs a supported paper nothing but one free read."""
    _seed_subject(pg_sessionmaker, "0610")
    _seed_paper(pg_sessionmaker, "0610", 6, practical=False)

    body, pid, _repo = _correct(
        client,
        monkeypatch,
        None,
        pg_sessionmaker,
        scheme_pdf=cover_only_scheme_pdf("0610/61"),
        detection_fails=True,
    )

    assert scheme_work.identity_reads == 1
    # The same parses, in the same order, as before the cover was read.
    assert scheme_work.parses == ["deterministic", "paid"]
    assert PAPER_UNIDENTIFIED_MESSAGE not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete


@pytest.mark.parametrize("with_scheme", [True, False])
def test_a_normal_run_reads_no_scheme_cover_and_makes_no_new_call(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
    with_scheme: bool,
) -> None:
    """The scan names the exam: the paper is placed from it, so no new step runs at all."""
    _seed_subject(pg_sessionmaker, "0610")
    _seed_paper(pg_sessionmaker, "0610", 6, practical=False)
    if not with_scheme:
        monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: _mcq_scheme())

    body, pid, _repo = _correct(
        client,
        monkeypatch,
        _meta("0610", 6),
        pg_sessionmaker,
        scheme_pdf=cover_only_scheme_pdf("0610/61") if with_scheme else None,
    )

    assert scheme_work.identity_reads == 0
    assert scheme_work.parses == (["deterministic", "paid"] if with_scheme else [])
    assert PAPER_UNIDENTIFIED_MESSAGE not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete


def test_no_exam_and_no_scheme_is_the_unchanged_no_scheme_stop(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_work: SchemeWork,
) -> None:
    """Nothing to parse and nothing to read: today's "no mark scheme" stop, with no new step."""
    body, pid, _repo = _correct(client, monkeypatch, None, pg_sessionmaker, detection_fails=True)

    assert scheme_work.identity_reads == 0
    assert scheme_work.parses == []
    assert PAPER_UNIDENTIFIED_MESSAGE not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert _progress(pg_sessionmaker, pid)[0] == "no_scheme"


def test_upload_refused_from_the_resolved_scheme_when_detection_is_empty(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    _seed_subject(pg_sessionmaker, "0606", active=False)
    scheme = SimpleNamespace(metadata=_meta("0606", 1))
    monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: scheme)
    body, pid, _repo = _correct(client, monkeypatch, None, pg_sessionmaker)
    assert "no longer offered" in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert_nothing_held_or_charged(pg_sessionmaker)
