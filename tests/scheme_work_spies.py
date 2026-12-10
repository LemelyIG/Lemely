"""Spies for what a marking run does about a mark scheme (student and teacher paths).

A run can read a scheme's cover for its paper code (free), parse it deterministically (free),
and, when that hands on, parse it with a model (paid). These tests prove which of those a run
reached, so each is recorded and none touches a network.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lemely.io.scheme_parse import SchemeIdentity, WorkerSchemeIdentity
from lemely.runtime.errors import ParseError
from lemely.web.routers import student

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

    from lemely.core.loose_schemas import MarkScheme
    from lemely.runtime.config import Settings


class SchemeWork:
    """Each parse a run attempted (``"deterministic"``, ``"paid"``) and each cover it read."""

    def __init__(self) -> None:
        self.parses: list[str] = []
        self.identity_reads = 0


def spy_on_scheme_work(
    monkeypatch: pytest.MonkeyPatch, paid_parse: Callable[[], MarkScheme], settings: Settings
) -> SchemeWork:
    """Swap the scheme resolver's parsers for spies and count its cover reads.

    The deterministic parse always hands on (a ``ParseError``), so a run that reaches it reaches
    the paid model parse (the fin4 Claude parse behind ``[gemini] mark_scheme_fallback_enabled``),
    which returns ``paid_parse()``. The flag is turned on for *settings* (the object the app under
    test is handed): with it off the resolver never builds the paid parser, so a spy on it could
    not go red when a refused paper reached it. The cover read is the real one, run for real
    (pair this with the ``in_process_sandbox`` fixture).
    """
    work = SchemeWork()

    class _Deterministic:
        def __init__(self, _cfg: object) -> None: ...

        def __call__(self, _path: object) -> MarkScheme:
            work.parses.append("deterministic")
            raise ParseError("needs the model parser")

    class _Paid:
        def __init__(
            self, _client: object, _settings: object, *, request_deadline: float | None = None
        ) -> None: ...

        def __call__(self, _path: object) -> MarkScheme:
            work.parses.append("paid")
            return paid_parse()

    class _CountedIdentity(WorkerSchemeIdentity):
        def __call__(self, pdf_path: Path) -> SchemeIdentity:
            work.identity_reads += 1
            return super().__call__(pdf_path)

    monkeypatch.setattr(student, "WorkerSchemeParser", _Deterministic)
    monkeypatch.setattr(student, "Fin4MarkSchemeParser", _Paid)
    monkeypatch.setattr(settings.gemini, "mark_scheme_fallback_enabled", True)
    monkeypatch.setattr(student, "WorkerSchemeIdentity", _CountedIdentity)
    return work
