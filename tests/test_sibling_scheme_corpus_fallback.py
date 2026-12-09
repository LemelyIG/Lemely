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
    corpus: MagicMock, *, fallback_enabled: bool, metadata: object | None
) -> MarkScheme | None:
    settings = Settings(gemini={"mark_scheme_fallback_enabled": fallback_enabled})
    return student.resolve_mark_scheme(
        Path("scheme.pdf"),
        corpus,
        settings,
        MagicMock(),
        metadata=metadata,  # type: ignore[arg-type]
    )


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
