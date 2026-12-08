"""The scheme fallback switch and request ownership at the resolver boundary."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from structlog.testing import capture_logs

from lemely.io.scheme_parse import SchemeReadFailedError
from lemely.runtime.config import Settings
from lemely.runtime.errors import ParseError
from lemely.web.routers import student


def test_disabled_fallback_never_calls_a_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Deterministic:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __call__(self, path: Path) -> object:
            raise ParseError("cannot parse")

    monkeypatch.setattr(student, "WorkerSchemeParser", Deterministic)
    client = MagicMock()
    settings = Settings()
    assert not settings.gemini.mark_scheme_fallback_enabled
    with capture_logs() as logs, pytest.raises(SchemeReadFailedError) as caught:
        student.resolve_mark_scheme(
            tmp_path / "scheme.pdf", MagicMock(), settings, client, metadata=None
        )
    assert str(caught.value) == "Could not read this mark scheme"
    assert isinstance(caught.value.__cause__, ParseError)
    assert any(entry["event"] == "scheme_fallback_off" for entry in logs)
    client.generate_structured.assert_not_called()
    client.complete_mark_scheme.assert_not_called()


def test_enabled_fallback_receives_the_request_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Deterministic:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __call__(self, path: Path) -> object:
            raise ParseError("cannot parse")

    expected = object()
    observed: dict[str, object] = {}

    class Fallback:
        def __init__(
            self, client: object, settings: object, *, request_deadline: float | None = None
        ) -> None:
            observed["deadline"] = request_deadline

        def __call__(self, path: Path) -> object:
            return expected

    monkeypatch.setattr(student, "WorkerSchemeParser", Deterministic)
    monkeypatch.setattr(student, "Fin4MarkSchemeParser", Fallback)
    settings = Settings(gemini={"mark_scheme_fallback_enabled": True})
    result = student.resolve_mark_scheme(
        tmp_path / "scheme.pdf",
        MagicMock(),
        settings,
        MagicMock(),
        metadata=None,
        request_deadline=123.0,
    )
    assert result is expected
    assert observed["deadline"] == 123.0


def test_the_teacher_pool_asks_for_no_request_deadline_so_the_wall_budget_bounds_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The teacher's background grading calls the shared resolver without a request deadline."""
    import inspect

    from lemely.web.routers import teacher

    source = inspect.getsource(teacher)
    assert "resolve_mark_scheme(" in source
    assert "request_deadline" not in source

    class Deterministic:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __call__(self, path: Path) -> object:
            raise ParseError("cannot parse")

    observed: dict[str, object] = {}

    class Fallback:
        def __init__(
            self, client: object, cfg: object, *, request_deadline: float | None = None
        ) -> None:
            observed["deadline"] = request_deadline

        def __call__(self, path: Path) -> object:
            return object()

    monkeypatch.setattr(student, "WorkerSchemeParser", Deterministic)
    monkeypatch.setattr(student, "Fin4MarkSchemeParser", Fallback)
    settings = Settings(gemini={"mark_scheme_fallback_enabled": True})
    student.resolve_mark_scheme(
        tmp_path / "s.pdf", MagicMock(), settings, MagicMock(), metadata=None
    )
    assert observed["deadline"] is None


def test_the_standalone_scheme_upload_and_saved_selection_make_no_model_call() -> None:
    """``POST /api/schemes`` is the deterministic worker parse only, and a saved row scheme wins."""
    import ast
    import inspect

    from lemely.web.routers import teacher

    tree = ast.parse(inspect.getsource(teacher))
    upload = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
        and "parse_scheme_in_worker" in ast.unparse(n)
    )
    names = {n.id for n in ast.walk(upload) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(upload) if isinstance(n, ast.Attribute)
    }
    forbidden = {"GeminiClient", "gemini_client", "Fin4MarkSchemeParser", "complete_mark_scheme"}
    assert names.isdisjoint(forbidden)
    pool = inspect.getsource(teacher)
    assert "row.mark_scheme or resolve_mark_scheme(" in pool


def _deploy_env(job_step_index: int) -> str:
    import yaml

    deploy = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "deploy.yml"
    steps = yaml.safe_load(deploy.read_text())["jobs"]["deploy-backend"]["steps"]
    matches = [s for s in steps if "env_vars" in s.get("with", {})]
    return str(matches[job_step_index]["with"]["env_vars"])


def test_the_deploy_ships_the_fallback_switch_off_unless_the_repo_variable_says_so() -> None:
    expected = (
        "LEMELY_GEMINI__MARK_SCHEME_FALLBACK_ENABLED="
        "${{ vars.MARK_SCHEME_FALLBACK_ENABLED == 'true' && 'true' || 'false' }}"
    )
    envs = [_deploy_env(i) for i in range(2)]
    for env in envs:
        lines = [ln.strip() for ln in env.splitlines()]
        assert expected in lines
        # Its own switch: not coupled to the quiz-marking one or the tasks backend.
        (line,) = [ln for ln in lines if "MARK_SCHEME_FALLBACK" in ln]
        assert "MARKING_VIA_TASKS" not in line and "TASKS_BACKEND" not in line
