"""Quiz marking fencing token, without a database.

The claim's ``marking_claimed_at`` value is the run's fencing token. A run that lost it (a newer
delivery took the job after the lease ran out) must stop before its next paid call and must not
write a result. These tests drive :class:`QuizMarkingService` through a fake session and a fake
``correct_paper`` that makes "paid calls" through the real guard hook in :mod:`lemely.io.gemini`,
and prove that hook runs before the real provider call. The database-backed versions live in
``tests/test_quiz_marking_claim.py`` (they need Postgres, so they run in CI).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel

from lemely.db import quiz_marking_repo
from lemely.db.models.enums import QuizKind, QuizSubmissionStatus
from lemely.db.models.quizzes import Quiz, QuizAssignment, QuizSubmission
from lemely.db.quiz_marking_repo import (
    MarkingClaimLostError,
    MarkSubmissionResult,
    QuizMarkingService,
)
from lemely.io import gemini as gemini_module
from lemely.io.gemini import GeminiClient, paid_call_guard
from lemely.runtime.config import PathsSettings, load_settings
from lemely.web.routers.internal_tasks import run_quiz_marking
from tests.gemini_fakes import pin_pre_flip

if TYPE_CHECKING:
    from pathlib import Path

TOKEN = datetime(2026, 12, 1, 9, 30, 0, 123456, tzinfo=UTC)
#: The service clock, distinct from TOKEN so a write's token term is never its timestamp.
MARKED_AT = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# The guard hook in GeminiClient: it runs before the provider is called.
# ---------------------------------------------------------------------------


class _Reply(BaseModel):
    answer: str


def _client(tmp_path: Path) -> tuple[GeminiClient, MagicMock]:
    mock_genai = MagicMock()
    mock_genai.models.generate_content.return_value = MagicMock(
        text=json.dumps({"answer": "ok"}),
        candidates=[MagicMock(finish_reason=MagicMock(__str__=lambda s: "STOP"))],
        usage_metadata=MagicMock(prompt_token_count=10, candidates_token_count=20),
    )
    settings = pin_pre_flip(load_settings(toml_path=None, cwd=tmp_path))
    settings = settings.model_copy(
        update={
            "paths": PathsSettings(cache_dir=tmp_path / ".cache", output_dir=tmp_path / "outputs")
        }
    )
    return GeminiClient(settings, _genai_client=mock_genai, ledger=None), mock_genai


def _ask(client: GeminiClient) -> _Reply:
    return client.generate_structured(
        system_prompt="s",
        user_prompt="u",
        response_schema=_Reply,
        prompt_version="fence-test",
        cache_mode="bypass",
    )


def test_a_failing_guard_stops_the_provider_call(tmp_path: Path) -> None:
    client, mock_genai = _client(tmp_path)

    def lost() -> None:
        raise MarkingClaimLostError("taken over")

    with pytest.raises(MarkingClaimLostError), paid_call_guard(lost):
        _ask(client)
    mock_genai.models.generate_content.assert_not_called()


def test_a_passing_guard_is_checked_once_per_paid_call(tmp_path: Path) -> None:
    client, mock_genai = _client(tmp_path)
    checks: list[int] = []

    with paid_call_guard(lambda: checks.append(mock_genai.models.generate_content.call_count)):
        assert _ask(client).answer == "ok"
        assert _ask(client).answer == "ok"
    # Each check ran before its own call: zero calls made at the first, one at the second.
    assert checks == [0, 1]
    assert mock_genai.models.generate_content.call_count == 2


def test_the_guard_is_scoped_to_its_block(tmp_path: Path) -> None:
    client, mock_genai = _client(tmp_path)

    def lost() -> None:
        raise MarkingClaimLostError("taken over")

    with paid_call_guard(lost):
        pass
    assert _ask(client).answer == "ok"
    assert mock_genai.models.generate_content.call_count == 1


# ---------------------------------------------------------------------------
# QuizMarkingService.mark_submission with a claim, through a fake session.
# ---------------------------------------------------------------------------


class _Scalars:
    def all(self) -> list[object]:
        return []


class _FakeSession:
    """Answers the loads ``mark_submission`` makes and records every UPDATE it executes."""

    def __init__(self, submission_id: uuid.UUID, write_rowcount: int) -> None:
        assignment_id = uuid.uuid4()
        quiz_id = uuid.uuid4()
        self._rows: dict[type, object] = {
            QuizSubmission: SimpleNamespace(
                id=submission_id,
                status=QuizSubmissionStatus.submitted,
                assignment_id=assignment_id,
                student_id=uuid.uuid4(),
                attempt_id=None,
                marking_error=None,
            ),
            QuizAssignment: SimpleNamespace(id=assignment_id, quiz_id=quiz_id),
            Quiz: SimpleNamespace(id=quiz_id, subject_code="0625", kind=QuizKind.teacher),
        }
        self.write_rowcount = write_rowcount
        self.writes: list[dict[str, Any]] = []

    def get(self, model: type, _key: object, **_kw: object) -> object:
        return self._rows.get(model)

    def scalars(self, _stmt: object) -> _Scalars:
        return _Scalars()

    def execute(self, stmt: Any) -> SimpleNamespace:
        compiled = stmt.compile()
        self.writes.append(dict(compiled.params))
        return SimpleNamespace(rowcount=self.write_rowcount)


def _sessionmaker(session: _FakeSession) -> MagicMock:
    sm = MagicMock()
    for ctx in (sm.return_value, sm.begin.return_value):
        ctx.__enter__ = MagicMock(return_value=session)
        ctx.__exit__ = MagicMock(return_value=False)
    return sm


class _Persist:
    """Fake attempt repo: runs ``before_commit`` inside its "transaction" like the real one."""

    def __init__(self, session: _FakeSession) -> None:
        self._session = session
        self.calls = 0
        self.committed = False

    def persist_quiz_correction(self, **kwargs: Any) -> uuid.UUID:
        self.calls += 1
        attempt_id = uuid.uuid4()
        before_commit = kwargs.get("before_commit")
        if before_commit is not None:
            before_commit(self._session, attempt_id)  # raising here rolls the attempt back
        self.committed = True
        return attempt_id


@pytest.fixture
def stub_marking(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the marking engine with one that makes two "paid calls" through the guard."""
    calls: list[str] = []

    def fake_correct_paper(**_kwargs: object) -> object:
        for question in ("q1", "q2"):
            gemini_module.run_paid_call_guard()
            calls.append(question)
        return MagicMock()

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", fake_correct_paper)
    monkeypatch.setattr(quiz_marking_repo, "apply_integrity_checks", lambda c, *_a, **_k: c)
    monkeypatch.setattr(quiz_marking_repo, "fill_correction_topics", lambda *_a: None)
    monkeypatch.setattr(quiz_marking_repo, "summarize_weaknesses", lambda _c: MagicMock())
    monkeypatch.setattr(quiz_marking_repo, "_build_mark_scheme", lambda *_a: MagicMock())
    return calls


def _service(
    *, write_rowcount: int, holds: list[bool]
) -> tuple[QuizMarkingService, _FakeSession, _Persist, uuid.UUID]:
    """A service whose ``holds_claim`` answers from ``holds`` in turn (last answer repeats)."""
    submission_id = uuid.uuid4()
    session = _FakeSession(submission_id, write_rowcount)
    persist = _Persist(session)
    service = QuizMarkingService(
        _sessionmaker(session),  # type: ignore[arg-type]
        persist,  # type: ignore[arg-type]
        MagicMock(),
        now=lambda: MARKED_AT,
    )
    answers = list(holds)

    def holds_claim(_sid: object, claim: datetime) -> bool:
        assert claim == TOKEN
        return answers.pop(0) if len(answers) > 1 else answers[0]

    service.holds_claim = holds_claim  # type: ignore[method-assign]
    return service, session, persist, submission_id


def test_the_claim_holder_marks_and_its_write_is_conditional_on_the_token(
    stub_marking: list[str],
) -> None:
    service, session, persist, sid = _service(write_rowcount=1, holds=[True])
    result = service.mark_submission(sid, claim=TOKEN)
    assert result.status == QuizSubmissionStatus.marked
    assert result.claim_lost is False
    assert stub_marking == ["q1", "q2"]
    assert persist.committed is True
    (write,) = session.writes
    assert TOKEN in write.values()  # the UPDATE is fenced on marking_claimed_at = token
    assert QuizSubmissionStatus.marked in write.values()


def test_a_run_that_lost_its_claim_mid_marking_stops_before_the_next_paid_call(
    stub_marking: list[str],
) -> None:
    # Held at the start and for q1's call; a newer delivery took the job before q2's call.
    service, session, persist, sid = _service(write_rowcount=1, holds=[True, True, False])
    result = service.mark_submission(sid, claim=TOKEN)
    assert result.claim_lost is True
    assert result.status == QuizSubmissionStatus.submitted
    assert result.marking_error is None
    assert stub_marking == ["q1"]  # q2's paid call never happened
    assert persist.calls == 0
    assert session.writes == []  # no result and no marking_error written


def test_a_run_that_lost_its_claim_after_marking_writes_nothing(
    stub_marking: list[str],
) -> None:
    # The token still matched at every paid call, but the fenced write finds it changed.
    service, _session, persist, sid = _service(write_rowcount=0, holds=[True])
    result = service.mark_submission(sid, claim=TOKEN)
    assert result.claim_lost is True
    assert result.status == QuizSubmissionStatus.submitted
    assert persist.calls == 1
    assert persist.committed is False  # before_commit raised: the attempt is rolled back


def test_a_run_whose_claim_is_gone_at_the_start_does_nothing(stub_marking: list[str]) -> None:
    service, session, persist, sid = _service(write_rowcount=1, holds=[False])
    result = service.mark_submission(sid, claim=TOKEN)
    assert result.claim_lost is True
    assert stub_marking == []
    assert persist.calls == 0
    assert session.writes == []


def test_a_failed_run_that_lost_its_claim_does_not_record_its_error(
    monkeypatch: pytest.MonkeyPatch, stub_marking: list[str]
) -> None:
    def boom(**_kwargs: object) -> object:
        raise RuntimeError("model down")

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", boom)
    service, session, _persist, sid = _service(write_rowcount=0, holds=[True])
    result = service.mark_submission(sid, claim=TOKEN)
    assert result.claim_lost is True
    assert result.marking_error is None
    (write,) = session.writes  # the error write was attempted, fenced, and matched no row
    assert TOKEN in write.values()


def test_a_failed_run_that_holds_its_claim_records_its_error(
    monkeypatch: pytest.MonkeyPatch, stub_marking: list[str]
) -> None:
    def boom(**_kwargs: object) -> object:
        raise RuntimeError("model down")

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", boom)
    service, session, _persist, sid = _service(write_rowcount=1, holds=[True])
    result = service.mark_submission(sid, claim=TOKEN)
    assert result.claim_lost is False
    assert result.marking_error == "model down"
    (write,) = session.writes
    assert "model down" in write.values()
    assert TOKEN in write.values()


# ---------------------------------------------------------------------------
# run_quiz_marking: the token from the claim reaches mark_submission.
# ---------------------------------------------------------------------------


class _FakeMarking:
    def __init__(self, token: datetime | None, *, claim_lost: bool = False) -> None:
        self._token = token
        self._claim_lost = claim_lost
        self.marked_with: list[datetime | None] = []

    def acquire_marking_claim(self, _sid: str) -> datetime | None:
        return self._token

    def mark_submission(self, sid: str, *, claim: datetime | None = None) -> MarkSubmissionResult:
        self.marked_with.append(claim)
        return MarkSubmissionResult(
            submission_id=uuid.UUID(sid),
            status=QuizSubmissionStatus.submitted
            if self._claim_lost
            else QuizSubmissionStatus.marked,
            attempt_id=None,
            marking_error=None,
            claim_lost=self._claim_lost,
        )


def test_run_quiz_marking_hands_the_claim_token_to_the_marking_run() -> None:
    marking = _FakeMarking(TOKEN)
    assert run_quiz_marking(str(uuid.uuid4()), marking) == "ran"  # type: ignore[arg-type]
    assert marking.marked_with == [TOKEN]


def test_run_quiz_marking_skips_a_live_claim() -> None:
    marking = _FakeMarking(None)
    assert run_quiz_marking(str(uuid.uuid4()), marking) == "skipped"  # type: ignore[arg-type]
    assert marking.marked_with == []


def test_run_quiz_marking_reports_a_superseded_run() -> None:
    marking = _FakeMarking(TOKEN, claim_lost=True)
    assert run_quiz_marking(str(uuid.uuid4()), marking) == "superseded"  # type: ignore[arg-type]
