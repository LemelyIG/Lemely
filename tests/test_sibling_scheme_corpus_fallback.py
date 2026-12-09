"""A scheme uploaded beside a scan that cannot be read falls back to the paper's stored scheme.

A student whose in-window paper has a stored scheme must never meet a read error because the
PDF they happened to upload parsed badly: the detected paper identity finds the stored one, as
it does when no scheme is uploaded. A paper with no stored scheme fails as before.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from structlog.testing import capture_logs

from lemely.core.loose_schemas import MarkScheme
from lemely.io.fin4_scheme_parser import SchemeFallbackFailed
from lemely.io.scheme_parse import SchemeReadFailedError
from lemely.runtime.config import Settings
from lemely.runtime.errors import ParseError, SchemeStructureRefused
from lemely.runtime.sandbox import SandboxBusy, SandboxCrash, SandboxTimeout
from lemely.web.routers import student


def _stored() -> MarkScheme:
    from tests.conftest import _scheme

    return _scheme()


def _wire(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None, fallback: Exception | None = None
) -> MagicMock:
    """The worker parse raises *error* (or returns a scheme); the fin4 parse raises *fallback*."""
    parsed = _stored()
    fin4_calls = MagicMock()

    class Deterministic:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __call__(self, path: Path) -> MarkScheme:
            if error is not None:
                raise error
            return parsed

    class Fin4:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __call__(self, path: Path) -> MarkScheme:
            fin4_calls(path)
            raise fallback or AssertionError("the AI parser must not be called")

    monkeypatch.setattr(student, "WorkerSchemeParser", Deterministic)
    monkeypatch.setattr(student, "Fin4MarkSchemeParser", Fin4)
    return fin4_calls


def _resolve(
    corpus: MagicMock,
    *,
    fallback_enabled: bool,
    metadata: object | None,
    stored_fallback: bool = True,
) -> MarkScheme | None:
    """The student path (the stored-scheme fallback on) unless *stored_fallback* is False."""
    settings = Settings(gemini={"mark_scheme_fallback_enabled": fallback_enabled})
    return student.resolve_mark_scheme(
        Path("scheme.pdf"),
        corpus,
        settings,
        MagicMock(),
        metadata=metadata,  # type: ignore[arg-type]
        fall_back_to_stored=stored_fallback,
    )


def _read_failed(cause: Exception) -> SchemeReadFailedError:
    """A `SchemeReadFailedError` as the worker parser raises it: *cause* travels as `__cause__`."""
    try:
        raise SchemeReadFailedError from cause
    except SchemeReadFailedError as exc:
        return exc


def _corpus(stored: MarkScheme | None) -> MagicMock:
    corpus = MagicMock()
    corpus.find_for.return_value = stored
    return corpus


@pytest.mark.parametrize(
    ("fallback_enabled", "error", "fallback"),
    [
        (False, ParseError("cannot parse"), None),
        (False, SchemeStructureRefused("Question 4: planning methods cannot be scored"), None),
        (True, SchemeStructureRefused("Question 4: planning methods cannot be scored"), None),
        (True, ParseError("cannot parse"), SchemeFallbackFailed("invalid_reply")),
    ],
    ids=["off-parse-error", "off-refused", "on-refused", "on-fin4-failed"],
)
def test_an_unreadable_sibling_scheme_marks_with_the_stored_scheme(
    monkeypatch: pytest.MonkeyPatch,
    fallback_enabled: bool,
    error: Exception,
    fallback: Exception | None,
) -> None:
    _wire(monkeypatch, error, fallback)
    stored = _stored()
    corpus = _corpus(stored)
    metadata = object()
    with capture_logs() as logs:
        result = _resolve(corpus, fallback_enabled=fallback_enabled, metadata=metadata)
    assert result is stored
    corpus.find_for.assert_called_once_with(metadata)
    assert [e["event"] for e in logs if e["event"] == "sibling_scheme_replaced_by_stored"] == [
        "sibling_scheme_replaced_by_stored"
    ]


#: Failures that reach the resolver as a plain `SchemeReadFailedError`, not a `ParseError`: a
#: worker failure (the parse worker busy with other scans is `SandboxBusy`) and a fin4 input
#: failure. Under load these are the ones a student meets.
_PLAIN_READ_FAILURES = [
    _read_failed(SandboxBusy()),
    _read_failed(SandboxTimeout("scheme parse timed out", "timeout")),
    _read_failed(SandboxCrash("worker died", "crash")),
    SchemeFallbackFailed("input"),
]
_PLAIN_READ_FAILURE_IDS = ["busy", "timeout", "crash", "fin4-input"]


@pytest.mark.parametrize("fallback_enabled", [False, True])
@pytest.mark.parametrize("error", _PLAIN_READ_FAILURES, ids=_PLAIN_READ_FAILURE_IDS)
def test_a_worker_or_input_failure_on_the_sibling_scheme_marks_with_the_stored_scheme(
    monkeypatch: pytest.MonkeyPatch, fallback_enabled: bool, error: SchemeReadFailedError
) -> None:
    fin4_calls = _wire(monkeypatch, error)
    stored = _stored()
    corpus = _corpus(stored)
    metadata = object()
    with capture_logs() as logs:
        result = _resolve(corpus, fallback_enabled=fallback_enabled, metadata=metadata)
    assert result is stored
    corpus.find_for.assert_called_once_with(metadata)
    fin4_calls.assert_not_called()
    assert [e["event"] for e in logs if e["event"] == "sibling_scheme_replaced_by_stored"] == [
        "sibling_scheme_replaced_by_stored"
    ]


@pytest.mark.parametrize("fallback_enabled", [False, True])
@pytest.mark.parametrize("error", _PLAIN_READ_FAILURES, ids=_PLAIN_READ_FAILURE_IDS)
def test_a_worker_or_input_failure_with_no_stored_scheme_or_no_metadata_fails_as_before(
    monkeypatch: pytest.MonkeyPatch, fallback_enabled: bool, error: SchemeReadFailedError
) -> None:
    _wire(monkeypatch, error)
    no_stored = _corpus(None)
    with pytest.raises(SchemeReadFailedError) as no_scheme:
        _resolve(no_stored, fallback_enabled=fallback_enabled, metadata=object())
    assert no_scheme.value is error
    no_stored.find_for.assert_called_once()

    with_stored = _corpus(_stored())
    with pytest.raises(SchemeReadFailedError) as no_metadata:
        _resolve(with_stored, fallback_enabled=fallback_enabled, metadata=None)
    assert no_metadata.value is error
    with_stored.find_for.assert_not_called()


@pytest.mark.parametrize("fallback_enabled", [False, True])
def test_a_busy_worker_reaches_the_resolver_as_the_fixed_error_and_still_falls_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fallback_enabled: bool
) -> None:
    """The real `WorkerSchemeParser`: a `SandboxBusy` from the worker, not a stand-in parser."""

    def busy(*_args: object, **_kwargs: object) -> MarkScheme:
        raise SandboxBusy()

    class Fin4:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __call__(self, path: Path) -> MarkScheme:
            raise AssertionError("the AI parser must not be called")

    monkeypatch.setattr("lemely.io.scheme_parse.parse_scheme_in_worker", busy)
    monkeypatch.setattr(student, "Fin4MarkSchemeParser", Fin4)
    monkeypatch.chdir(tmp_path)
    Path("scheme.pdf").write_bytes(b"%PDF-1.4")
    stored = _stored()
    result = _resolve(_corpus(stored), fallback_enabled=fallback_enabled, metadata=object())
    assert result is stored


@pytest.mark.parametrize(
    ("fallback_enabled", "error", "fallback"),
    [
        (False, ParseError("cannot parse"), None),
        (True, SchemeStructureRefused("Question 4: planning methods cannot be scored"), None),
        (True, ParseError("cannot parse"), SchemeFallbackFailed("invalid_reply")),
        (False, _read_failed(SandboxBusy()), None),
        (True, _read_failed(SandboxBusy()), None),
    ],
    ids=["off-parse-error", "on-refused", "on-fin4-failed", "off-busy", "on-busy"],
)
def test_the_teacher_path_does_not_fall_back_to_the_stored_scheme(
    monkeypatch: pytest.MonkeyPatch,
    fallback_enabled: bool,
    error: Exception,
    fallback: Exception | None,
) -> None:
    """The fallback is the student path's: a teacher's attached scheme is never swapped silently."""
    _wire(monkeypatch, error, fallback)
    corpus = _corpus(_stored())
    with capture_logs() as logs, pytest.raises(SchemeReadFailedError) as caught:
        _resolve(
            corpus, fallback_enabled=fallback_enabled, metadata=object(), stored_fallback=False
        )
    assert str(caught.value) == "Could not read this mark scheme"
    corpus.find_for.assert_not_called()
    assert not [e for e in logs if e["event"] == "sibling_scheme_replaced_by_stored"]


def test_the_teacher_call_leaves_the_fallback_off_and_the_student_call_turns_it_on() -> None:
    """Pins the two call sites: the resolver defaults off, only the student upload asks for it."""
    import inspect

    from lemely.web.routers import teacher

    assert "fall_back_to_stored" not in inspect.getsource(teacher)
    assert "fall_back_to_stored=True" in inspect.getsource(student.student_correct)


@pytest.mark.parametrize("fallback_enabled", [False, True])
def test_a_paper_with_no_stored_scheme_still_fails_with_the_fixed_error(
    monkeypatch: pytest.MonkeyPatch, fallback_enabled: bool
) -> None:
    error = SchemeStructureRefused("Question 4: planning methods cannot be scored")
    _wire(monkeypatch, error)
    corpus = _corpus(None)
    with pytest.raises(SchemeReadFailedError) as caught:
        _resolve(corpus, fallback_enabled=fallback_enabled, metadata=object())
    assert str(caught.value) == "Could not read this mark scheme"
    assert caught.value.__cause__ is error
    corpus.find_for.assert_called_once()


@pytest.mark.parametrize(
    ("fallback_enabled", "error"),
    [(False, ParseError("cannot parse")), (True, SchemeStructureRefused("planning"))],
)
def test_without_detected_metadata_the_corpus_is_not_consulted(
    monkeypatch: pytest.MonkeyPatch, fallback_enabled: bool, error: Exception
) -> None:
    _wire(monkeypatch, error)
    corpus = _corpus(_stored())
    with pytest.raises(SchemeReadFailedError):
        _resolve(corpus, fallback_enabled=fallback_enabled, metadata=None)
    corpus.find_for.assert_not_called()


def test_a_sibling_scheme_that_parses_wins_over_the_stored_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _wire(monkeypatch, None)
    corpus = _corpus(_stored())
    result = _resolve(corpus, fallback_enabled=False, metadata=object())
    assert result is not None
    corpus.find_for.assert_not_called()


def test_the_fin4_parse_is_still_tried_before_the_stored_scheme_for_a_plain_parse_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fin4_calls = _wire(monkeypatch, ParseError("cannot parse"), SchemeFallbackFailed("refused"))
    result = _resolve(_corpus(_stored()), fallback_enabled=True, metadata=object())
    assert result is not None
    fin4_calls.assert_called_once()
