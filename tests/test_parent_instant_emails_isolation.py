"""Each read in the instant-email fan-outs runs in its own savepoint. No database needed.

The pg-backed tests in ``test_parent_instant_emails.py`` prove the rows. This file proves the
shape that keeps one parent's failure from costing the others their mail: a recording session
counts open savepoints, and the module's three collaborators (the opt-in gate, the name read, the
enqueue) record the depth they were called at. What it cannot show is that Postgres recovers from
a failed statement inside a savepoint; that part is only visible against a real database.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest

from lemely.core.history import PaperRecord, StudentHistory
from lemely.core.schemas import ExamMetadata, WeakArea
from lemely.io.notify_email import CHILD_NAME_FALLBACK
from lemely.web import parent_instant_emails as emails

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.notification_repo import NotificationService
    from lemely.db.parent_repo import ParentLinkService
    from lemely.web.push import NotificationTransport

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


class _Session:
    """Counts open savepoints; answers every query with nothing."""

    def __init__(self) -> None:
        self.depth = 0
        #: What ``select(Attempt.id)`` answers: the attempts of the upload being marked.
        self.upload_attempts: list[uuid.UUID] = []

    @contextmanager
    def begin_nested(self) -> Iterator[_Session]:
        self.depth += 1
        try:
            yield self
        finally:
            self.depth -= 1

    def scalars(self, *_args: object, **_kwargs: object) -> list[object]:
        return list(self.upload_attempts)

    def execute(self, *_args: object, **_kwargs: object) -> list[object]:
        return []


class _Maker:
    def __init__(self, session: _Session) -> None:
        self.session = session

    @contextmanager
    def begin(self) -> Iterator[_Session]:
        yield self.session


class _Links:
    def __init__(self, parents_by_child: dict[uuid.UUID, list[uuid.UUID]]) -> None:
        self.parents_by_child = parents_by_child

    def linked_parent_ids_in_session(
        self, _session: object, child_id: uuid.UUID
    ) -> list[uuid.UUID]:
        return list(self.parents_by_child.get(child_id, []))


class _Probe:
    """What the fan-out did, and the switches that make its collaborators fail."""

    def __init__(self) -> None:
        self.session = _Session()
        self.opted_in: set[uuid.UUID] = set()
        self.failing_names: set[uuid.UUID] = set()
        self.gate_depths: list[int] = []
        self.name_depths: list[int] = []
        self.enqueue_depths: list[int] = []
        self.templates: list[str] = []
        self.rows: list[tuple[uuid.UUID, dict[str, object]]] = []

    def maker(self) -> sessionmaker[Session]:
        return cast("sessionmaker[Session]", _Maker(self.session))


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> _Probe:
    seen = _Probe()

    def gate(session: _Session, parent: uuid.UUID, _template: str) -> bool:
        seen.gate_depths.append(session.depth)
        return parent in seen.opted_in

    def name(session: _Session, child: uuid.UUID) -> str:
        seen.name_depths.append(session.depth)
        if child in seen.failing_names:
            raise RuntimeError("the name read failed")
        return f"Child {str(child)[:4]}"

    def enqueue(
        session: _Session,
        *,
        parent_id: uuid.UUID,
        template: str,
        context: dict[str, object],
        dedupe_key: str,
    ) -> bool:
        seen.enqueue_depths.append(session.depth)
        seen.templates.append(template)
        seen.rows.append((parent_id, dict(context)))
        return True

    monkeypatch.setattr(emails, "template_enabled_in_session", gate)
    monkeypatch.setattr(emails, "child_display_name", name)
    monkeypatch.setattr(emails, "enqueue_parent_instant_in_session", enqueue)
    monkeypatch.setattr(emails, "notify_safely", lambda *_a, **_k: None)
    return seen


def _announce(seen: _Probe, links: _Links) -> int:
    return emails.notify_parents_of_announcement(
        announcement_id=uuid.uuid4(),
        student_ids=list(links.parents_by_child),
        sessionmaker=seen.maker(),
        links=cast("ParentLinkService", links),
        title="Sports day",
        audience="class",
        notifications=cast("NotificationService", object()),
        transport=cast("NotificationTransport", object()),
    )


def _record(
    child: uuid.UUID, pct: float, *, grade: str = "B", attempt: uuid.UUID | None = None
) -> PaperRecord:
    return PaperRecord(
        student_id=str(child),
        metadata=ExamMetadata(
            subject_code="0625",
            paper_number=1,
            paper_variant=2,
            session_month="May/June",
            session_year=2020,
        ),
        awarded_marks=int(pct / 100 * 80),
        maximum_marks=80,
        percentage=pct,
        grade=grade,
        weak_areas=[
            WeakArea(
                topic="Thermal physics",
                lost_marks=4,
                maximum_marks=10,
                accuracy=0.6,
                question_ids=["3a"],
            )
        ],
        recorded_at="2026-11-30T10:00:00+00:00",
        origin="past_paper",
        attempt_id=str(attempt or uuid.uuid4()),
    )


def _mark(
    seen: _Probe,
    links: _Links,
    child: uuid.UUID,
    latest: PaperRecord | None = None,
    earlier: tuple[PaperRecord, ...] = (),
) -> int:
    record = latest or _record(child, 70.0)
    return emails.notify_parents_of_marked_paper(
        child_id=child,
        record=record,
        history=StudentHistory(student_id=str(child), records=[*earlier, record]),
        sessionmaker=seen.maker(),
        links=cast("ParentLinkService", links),
        now=NOW,
        upload_id=uuid.uuid4(),
    )


def _two_families() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, _Links]:
    child_a, child_b = uuid.uuid4(), uuid.uuid4()
    parent_a, parent_b = uuid.uuid4(), uuid.uuid4()
    return child_a, child_b, parent_a, parent_b, _Links({child_a: [parent_a], child_b: [parent_b]})


def test_each_parents_gate_read_runs_inside_a_savepoint(probe: _Probe) -> None:
    _, _, parent_a, parent_b, links = _two_families()
    probe.opted_in = {parent_a, parent_b}

    _announce(probe, links)

    assert probe.gate_depths == [1, 1]


def test_the_announcement_name_read_runs_inside_a_savepoint(probe: _Probe) -> None:
    _, _, parent_a, parent_b, links = _two_families()
    probe.opted_in = {parent_a, parent_b}

    _announce(probe, links)

    assert probe.name_depths == [1, 1]


def test_the_marked_paper_name_read_runs_inside_a_savepoint(probe: _Probe) -> None:
    child_a, _, parent_a, _, links = _two_families()
    probe.opted_in = {parent_a}

    assert _mark(probe, links, child_a) == 1

    assert probe.name_depths == [1]


def test_a_failing_name_read_costs_a_neutral_name_not_the_announcement_fan_out(
    probe: _Probe,
) -> None:
    child_a, child_b, parent_a, parent_b, links = _two_families()
    probe.opted_in = {parent_a, parent_b}
    probe.failing_names = {child_a}

    assert _announce(probe, links) == 2

    names = {parent: context["child_name"] for parent, context in probe.rows}
    assert names[parent_a] == CHILD_NAME_FALLBACK
    assert names[parent_b] == f"Child {str(child_b)[:4]}"


def test_a_failing_name_read_costs_a_neutral_name_not_the_marked_paper_mail(probe: _Probe) -> None:
    child_a, _, parent_a, _, links = _two_families()
    probe.opted_in = {parent_a}
    probe.failing_names = {child_a}

    assert _mark(probe, links, child_a) == 1

    ((parent, context),) = probe.rows
    assert parent == parent_a
    assert context["child_name"] == CHILD_NAME_FALLBACK


def test_no_name_is_read_for_a_parent_who_did_not_opt_in(probe: _Probe) -> None:
    _, _, _, _, links = _two_families()
    probe.opted_in = set()

    assert _announce(probe, links) == 0

    assert probe.name_depths == []
    assert probe.rows == []


def test_each_rows_enqueue_runs_inside_a_savepoint_in_both_fan_outs(probe: _Probe) -> None:
    child_a, _, parent_a, parent_b, links = _two_families()
    probe.opted_in = {parent_a, parent_b}

    _announce(probe, links)
    _mark(probe, links, child_a)

    assert probe.enqueue_depths == [1, 1, 1]


def _three_good_papers(child: uuid.UUID) -> tuple[PaperRecord, ...]:
    return tuple(_record(child, 80.0) for _ in range(3))


def test_a_re_mark_after_a_first_marking_nothing_was_sent_for_still_gets_its_look_at_chance(
    probe: _Probe,
) -> None:
    """The first marking had no grade, so it sent nothing and never had its chance at look_at."""
    child_a, _, parent_a, _, links = _two_families()
    probe.opted_in = {parent_a}
    first = _record(child_a, 50.0, grade="")
    remark = _record(child_a, 50.0)
    probe.session.upload_attempts = [
        uuid.UUID(str(first.attempt_id)),
        uuid.UUID(str(remark.attempt_id)),
    ]

    _mark(probe, links, child_a, remark, (*_three_good_papers(child_a), first))

    assert probe.templates == ["child_paper_marked", "child_needs_attention"]


def test_a_re_mark_after_a_graded_first_marking_does_not_get_a_second_look_at(
    probe: _Probe,
) -> None:
    child_a, _, parent_a, _, links = _two_families()
    probe.opted_in = {parent_a}
    first = _record(child_a, 45.0)
    remark = _record(child_a, 50.0)
    probe.session.upload_attempts = [
        uuid.UUID(str(first.attempt_id)),
        uuid.UUID(str(remark.attempt_id)),
    ]

    _mark(probe, links, child_a, remark, (*_three_good_papers(child_a), first))

    assert probe.templates == ["child_paper_marked"]


def test_a_re_mark_whose_first_marking_is_not_in_the_history_gets_no_second_look_at(
    probe: _Probe,
) -> None:
    """When the earlier marking cannot be seen, it is assumed to have had its chance."""
    child_a, _, parent_a, _, links = _two_families()
    probe.opted_in = {parent_a}
    remark = _record(child_a, 50.0)
    probe.session.upload_attempts = [uuid.uuid4(), uuid.UUID(str(remark.attempt_id))]

    _mark(probe, links, child_a, remark, _three_good_papers(child_a))

    assert probe.templates == ["child_paper_marked"]


def test_a_first_marking_that_drops_sharply_gets_its_look_at(probe: _Probe) -> None:
    child_a, _, parent_a, _, links = _two_families()
    probe.opted_in = {parent_a}
    latest = _record(child_a, 50.0)
    probe.session.upload_attempts = [uuid.UUID(str(latest.attempt_id))]

    _mark(probe, links, child_a, latest, _three_good_papers(child_a))

    assert probe.templates == ["child_paper_marked", "child_needs_attention"]
