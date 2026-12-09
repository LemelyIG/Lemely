from __future__ import annotations

import pytest
from pydantic import ValidationError

from lemely.runtime.config import Settings, TasksSettings


def test_defaults_are_local_inline_and_off() -> None:
    s = TasksSettings()
    assert s.backend == "inline"
    assert s.secret is None
    assert s.serve_worker_routes is False
    assert s.marking_via_tasks is False
    assert s.student_marking_via_tasks is False
    assert s.location == "us-central1"
    assert s.dispatch_deadline_seconds == 1800


def test_env_maps_nested_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEMELY_TASKS__BACKEND", "cloud")
    monkeypatch.setenv("LEMELY_TASKS__SECRET", "s3cret")
    monkeypatch.setenv("LEMELY_TASKS__QUEUE", "lemely-staging-worker")
    s = Settings().tasks
    assert s.backend == "cloud"
    assert s.secret is not None and s.secret.get_secret_value() == "s3cret"
    assert s.queue == "lemely-staging-worker"


def test_student_and_quiz_marking_switches_are_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEMELY_TASKS__STUDENT_MARKING_VIA_TASKS", "true")
    s = Settings().tasks
    assert s.student_marking_via_tasks is True
    assert s.marking_via_tasks is False
    monkeypatch.delenv("LEMELY_TASKS__STUDENT_MARKING_VIA_TASKS")
    monkeypatch.setenv("LEMELY_TASKS__MARKING_VIA_TASKS", "true")
    s = Settings().tasks
    assert s.marking_via_tasks is True
    assert s.student_marking_via_tasks is False


def test_deadline_is_bounded_by_cloud_tasks_limits() -> None:
    with pytest.raises(ValidationError):
        TasksSettings(dispatch_deadline_seconds=1801)
    with pytest.raises(ValidationError):
        TasksSettings(dispatch_deadline_seconds=14)


def test_unknown_backend_is_refused() -> None:
    with pytest.raises(ValidationError):
        TasksSettings(backend="celery")  # type: ignore[arg-type]
