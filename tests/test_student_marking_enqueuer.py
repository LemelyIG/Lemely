"""Which enqueuer student paper marking gets: its own switch, separate from the quiz's.

``get_student_marking_enqueuer`` mirrors ``get_marking_enqueuer``
(tests/test_web_quiz_marking_task.py) on ``tasks.student_marking_via_tasks``, so student papers
and quizzes can each be cut back alone. No database and no network.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from lemely.runtime.config import TasksSettings
from lemely.web.deps import get_marking_enqueuer, get_student_marking_enqueuer
from lemely.web.tasks import CloudTasksEnqueuer, InlineEnqueuer, TaskEnqueuer, TaskSpec


def _cloud() -> CloudTasksEnqueuer:
    return CloudTasksEnqueuer(
        TasksSettings(
            backend="cloud",
            secret="s",  # type: ignore[arg-type]
            project="p",
            worker_url="https://w.example",
            invoker_service_account="sa@p.iam.gserviceaccount.com",
        ),
        token=lambda: "t",
    )


def _settings(*, student: bool, quiz: bool) -> object:
    return SimpleNamespace(
        tasks=SimpleNamespace(student_marking_via_tasks=student, marking_via_tasks=quiz)
    )


@pytest.mark.parametrize(("flag", "goes_to_cloud"), [(False, False), (True, True)])
def test_student_marking_goes_to_the_worker_queue_only_when_its_own_flag_is_set(
    flag: bool, goes_to_cloud: bool
) -> None:
    """``backend=cloud`` alone never moves student marking: the switch is the kill switch."""
    chosen = get_student_marking_enqueuer(
        _settings(student=flag, quiz=False),  # type: ignore[arg-type]
        _cloud(),
    )
    assert isinstance(chosen, CloudTasksEnqueuer if goes_to_cloud else InlineEnqueuer)


@pytest.mark.parametrize(
    ("student", "quiz"), [(True, False), (False, True), (True, True), (False, False)]
)
def test_the_two_switches_decide_independently(student: bool, quiz: bool) -> None:
    settings = _settings(student=student, quiz=quiz)
    cloud = _cloud()

    student_chosen = get_student_marking_enqueuer(settings, cloud)  # type: ignore[arg-type]
    quiz_chosen = get_marking_enqueuer(settings, cloud)  # type: ignore[arg-type]

    assert isinstance(student_chosen, CloudTasksEnqueuer) is student
    assert isinstance(quiz_chosen, CloudTasksEnqueuer) is quiz


class _Recording:
    def enqueue(self, spec: TaskSpec) -> bool:  # pragma: no cover - never called here
        raise AssertionError("not used")


def test_a_fake_enqueuer_is_passed_through_untouched() -> None:
    fake: TaskEnqueuer = _Recording()
    settings = _settings(student=False, quiz=False)
    assert get_student_marking_enqueuer(settings, fake) is fake  # type: ignore[arg-type]
