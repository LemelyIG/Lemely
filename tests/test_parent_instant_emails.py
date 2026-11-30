"""Event -> outbox: opt-in gate, dedupe, rate limit, link scope, privacy of the stored context.

Real Postgres (a throwaway database). Sending goes only through ``MockTransactionalEmailProvider``
or a recording stand-in; nothing here emails anyone.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from lemely.core.history import PaperRecord, StudentHistory
from lemely.db.email_outbox_repo import (
    INSTANT_MAX_PER_PARENT_PER_DAY,
    enqueue_parent_instant_in_session,
    template_enabled_in_session,
)
from lemely.db.models.enums import EmailOutboxStatus, Role
from lemely.db.models.tutoring import EmailOutbox
from lemely.db.models.users import User
from lemely.db.parent_instant_email_repo import ParentInstantEmailService
from lemely.db.parent_repo import ParentLinkService
from lemely.io.notify_email import (
    EMAIL_TEMPLATES,
    MockTransactionalEmailProvider,
    render_email,
    validate_context,
)
from lemely.web import parent_instant_emails
from lemely.web.parent_instant_emails import (
    notify_parents_of_announcement,
    notify_parents_of_marked_paper,
)
from lemely.web.tutoring_email import deliver_tutoring_email
from tests.test_web_parent import (  # noqa: F401
    _link,
    _paper,
    _seed_user,
    history_store,
    pg_sessionmaker,
    settings,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.history_store import HistoryStore

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
ALLOWED_KEYS = {"child_name", "subject_name", "child_id"}


def _history(student: uuid.UUID, records: list[PaperRecord]) -> StudentHistory:
    return StudentHistory(student_id=str(student), records=records)


def _p(
    student: uuid.UUID,
    pct: float,
    *,
    attempt: str | None = None,
    code: str = "0625",
    at: str = "2026-11-30T10:00:00+00:00",
) -> PaperRecord:
    record = _paper(
        student_id=student, percentage=pct, grade="B", subject_code=code, recorded_at=at
    )
    return record.model_copy(update={"attempt_id": attempt or str(uuid.uuid4())})


def _run(
    sm: sessionmaker[Session],
    child: uuid.UUID,
    latest: PaperRecord,
    previous: list[PaperRecord] | None = None,
    *,
    now: datetime = NOW,
) -> int:
    history = _history(child, [*(previous or []), latest])
    return notify_parents_of_marked_paper(
        child_id=child,
        record=latest,
        history=history,
        sessionmaker=sm,
        links=ParentLinkService(sm),
        now=now,
    )


def _rows(sm: sessionmaker[Session], parent: uuid.UUID | None = None) -> list[EmailOutbox]:
    with sm() as session:
        stmt = sa.select(EmailOutbox).order_by(EmailOutbox.created_at, EmailOutbox.id)
        if parent is not None:
            stmt = stmt.where(EmailOutbox.recipient_user_id == parent)
        return list(session.scalars(stmt))


def _family(sm: sessionmaker[Session], *kinds: str) -> tuple[uuid.UUID, uuid.UUID]:
    """A linked parent (opted in to ``kinds``) and child."""
    parent = _seed_user(sm, Role.parent)
    child = _seed_user(sm, Role.student, display_name="Sara")
    _link(sm, parent_id=parent, child_id=child)
    for kind in kinds:
        ParentInstantEmailService(sm).set_flag(parent, kind, True)
    return parent, child


def test_nothing_is_enqueued_when_the_parent_has_not_opted_in(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    _, child = _family(pg_sessionmaker)
    previous = [_p(child, 80), _p(child, 70), _p(child, 75)]

    assert _run(pg_sessionmaker, child, _p(child, 10), previous) == 0
    assert _rows(pg_sessionmaker) == []


def test_paper_marked_enqueues_once_per_paper_and_dedupes_a_repeat(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked")
    paper = _p(child, 70)

    assert _run(pg_sessionmaker, child, paper) == 1
    assert _run(pg_sessionmaker, child, paper) == 0

    rows = _rows(pg_sessionmaker, parent)
    assert [r.template for r in rows] == ["child_paper_marked"]
    assert rows[0].dedupe_key == f"pm:{parent}:{child}:{paper.attempt_id}"


def test_only_linked_parents_are_emailed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent_a, child = _family(pg_sessionmaker, "paper_marked")
    stranger = _seed_user(pg_sessionmaker, Role.parent)
    ParentInstantEmailService(pg_sessionmaker).set_flag(stranger, "paper_marked", True)

    assert _run(pg_sessionmaker, child, _p(child, 70)) == 1

    assert len(_rows(pg_sessionmaker, parent_a)) == 1
    assert _rows(pg_sessionmaker, stranger) == []


@pytest.mark.parametrize(("latest", "fires"), [(60.0, True), (61.0, False)])
def test_look_at_fires_on_a_fifteen_point_drop_and_not_on_fourteen(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    latest: float,
    fires: bool,
) -> None:
    parent, child = _family(pg_sessionmaker, "look_at")
    previous = [_p(child, 80), _p(child, 70), _p(child, 75)]  # mean 75

    assert _run(pg_sessionmaker, child, _p(child, latest), previous) == (1 if fires else 0)

    assert [r.template for r in _rows(pg_sessionmaker, parent)] == (
        ["child_needs_attention"] if fires else []
    )


def test_look_at_is_one_per_child_subject_day(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "look_at")
    previous = [_p(child, 80), _p(child, 80), _p(child, 80)]

    assert _run(pg_sessionmaker, child, _p(child, 40), previous) == 1
    # A second low paper the same day, same subject: no second email.
    assert _run(pg_sessionmaker, child, _p(child, 35), previous) == 0
    # The next day it may fire again.
    tomorrow = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    assert _run(pg_sessionmaker, child, _p(child, 30), previous, now=tomorrow) == 1
    # Another subject the same day is its own email.
    other = [_p(child, 80, code="0580") for _ in range(3)]
    assert _run(pg_sessionmaker, child, _p(child, 40, code="0580"), other) == 1

    keys = sorted(r.dedupe_key for r in _rows(pg_sessionmaker, parent))
    assert keys == sorted(
        [
            f"la:{parent}:{child}:0625:2026-11-30",
            f"la:{parent}:{child}:0625:2026-12-01",
            f"la:{parent}:{child}:0580:2026-11-30",
        ]
    )


def test_per_parent_daily_rate_limit_stops_the_eleventh(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked")
    assert INSTANT_MAX_PER_PARENT_PER_DAY == 10

    results = [_run(pg_sessionmaker, child, _p(child, 70)) for _ in range(11)]

    assert results == [1] * 10 + [0]
    assert len(_rows(pg_sessionmaker, parent)) == 10


def test_the_rate_limit_is_per_parent(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked")
    other_parent, other_child = _family(pg_sessionmaker, "paper_marked")
    for _ in range(10):
        _run(pg_sessionmaker, child, _p(child, 70))

    assert _run(pg_sessionmaker, child, _p(child, 70)) == 0
    assert _run(pg_sessionmaker, other_child, _p(other_child, 70)) == 1
    assert len(_rows(pg_sessionmaker, other_parent)) == 1
    assert len(_rows(pg_sessionmaker, parent)) == 10


def test_stored_context_holds_no_marks_grade_or_message_text(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked", "look_at", "teacher_message")
    previous = [_p(child, 80), _p(child, 80), _p(child, 80)]
    _run(pg_sessionmaker, child, _p(child, 23.0), previous)
    notify_parents_of_announcement(
        announcement_id=uuid.uuid4(),
        student_ids=[child],
        sessionmaker=pg_sessionmaker,
        links=ParentLinkService(pg_sessionmaker),
    )

    rows = _rows(pg_sessionmaker, parent)
    assert {r.template for r in rows} == {
        "child_paper_marked",
        "child_needs_attention",
        "teacher_message_for_child",
    }
    for row in rows:
        assert set(row.context) <= ALLOWED_KEYS
        text_values = [str(v) for k, v in row.context.items() if k != "child_id"]
        assert not any(ch.isdigit() for value in text_values for ch in value)  # no mark
        assert "B" not in text_values  # no grade
    marked = next(r for r in rows if r.template == "child_paper_marked")
    assert marked.context == {
        "child_id": str(child),
        "child_name": "Sara",
        "subject_name": "Physics",
    }
    assert (
        "subject_name"
        not in next(r for r in rows if r.template == "teacher_message_for_child").context
    )


def test_a_failure_in_the_fanout_never_reaches_the_caller(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, child = _family(pg_sessionmaker, "paper_marked")

    def boom(*_args: object, **_kwargs: object) -> bool:
        raise RuntimeError("outbox is down")

    monkeypatch.setattr(parent_instant_emails, "enqueue_parent_instant_in_session", boom)
    assert _run(pg_sessionmaker, child, _p(child, 70)) == 0
    assert _rows(pg_sessionmaker) == []

    # A failure before any row is written (the link lookup) is contained too.
    class BrokenLinks(ParentLinkService):
        def linked_parent_ids_in_session(self, session: Session, child_id: uuid.UUID):  # type: ignore[no-untyped-def]
            raise RuntimeError("links are down")

    record = _p(child, 70)
    assert (
        notify_parents_of_marked_paper(
            child_id=child,
            record=record,
            history=_history(child, [record]),
            sessionmaker=pg_sessionmaker,
            links=BrokenLinks(pg_sessionmaker),
            now=NOW,
        )
        == 0
    )
    assert (
        notify_parents_of_announcement(
            announcement_id=uuid.uuid4(),
            student_ids=[child],
            sessionmaker=pg_sessionmaker,
            links=BrokenLinks(pg_sessionmaker),
        )
        == 0
    )


def test_one_parents_failure_does_not_cost_the_other_parent_their_mail(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent_a, child = _family(pg_sessionmaker, "paper_marked")
    parent_b = _seed_user(pg_sessionmaker, Role.parent)
    _link(pg_sessionmaker, parent_id=parent_b, child_id=child)
    ParentInstantEmailService(pg_sessionmaker).set_flag(parent_b, "paper_marked", True)
    real = parent_instant_emails.enqueue_parent_instant_in_session

    def flaky(session: Session, **kwargs: object) -> bool:
        if kwargs["parent_id"] == parent_a:
            raise RuntimeError("one bad row")
        return real(session, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(parent_instant_emails, "enqueue_parent_instant_in_session", flaky)

    assert _run(pg_sessionmaker, child, _p(child, 70)) == 1
    assert len(_rows(pg_sessionmaker, parent_b)) == 1
    assert _rows(pg_sessionmaker, parent_a) == []


def test_a_bad_kind_or_id_in_the_gate_answers_off_instead_of_raising(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Task 4 review: ``instant_enabled_in_session`` raises on an unknown kind or a
    non-UUID id; reached through the outbox gate it must answer False, not roll back."""
    parent, _ = _family(pg_sessionmaker, "paper_marked")
    with pg_sessionmaker.begin() as session:
        assert template_enabled_in_session(session, parent, "child_paper_marked") is True
        # A non-UUID id.
        assert (
            template_enabled_in_session(session, "not-a-uuid", "child_paper_marked")  # type: ignore[arg-type]
            is False
        )
        # An unknown kind on the template.
        monkeypatch.setattr(EMAIL_TEMPLATES["child_paper_marked"], "instant_kind", "bogus")
        assert template_enabled_in_session(session, parent, "child_paper_marked") is False
        # The same transaction is still usable: nothing was poisoned.
        assert session.scalar(sa.select(sa.func.count()).select_from(User)) >= 1


def test_enqueue_with_a_bad_gate_never_aborts_an_unrelated_outbox_transaction(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, _ = _family(pg_sessionmaker, "paper_marked")
    context = {"child_id": str(uuid.uuid4()), "child_name": "Sara", "subject_name": "Physics"}
    with pg_sessionmaker.begin() as session:
        assert enqueue_parent_instant_in_session(
            session,
            parent_id=parent,
            template="child_paper_marked",
            context=context,
            dedupe_key="pm:direct",
        )
    assert [r.dedupe_key for r in _rows(pg_sessionmaker, parent)] == ["pm:direct"]


def test_send_time_recheck_stops_a_mail_after_the_parent_opts_out(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked")
    with pg_sessionmaker.begin() as session:
        session.execute(sa.update(User).where(User.id == parent).values(email_verified_at=NOW))
    assert _run(pg_sessionmaker, child, _p(child, 70)) == 1

    ParentInstantEmailService(pg_sessionmaker).set_flag(parent, "paper_marked", False)
    deliver_tutoring_email(
        sessionmaker=pg_sessionmaker,
        provider=MockTransactionalEmailProvider(),
        daily_cap=60,
        now=lambda: NOW,
    )

    (row,) = _rows(pg_sessionmaker, parent)
    assert row.status is EmailOutboxStatus.skipped
    assert row.last_error == "preference_off"


def test_send_time_recheck_control_a_still_opted_in_parent_reaches_the_provider(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """Non-vacuity for the test above: without the opt-out the row is not ``preference_off``."""
    parent, child = _family(pg_sessionmaker, "paper_marked")
    with pg_sessionmaker.begin() as session:
        session.execute(sa.update(User).where(User.id == parent).values(email_verified_at=NOW))
    _run(pg_sessionmaker, child, _p(child, 70))

    deliver_tutoring_email(
        sessionmaker=pg_sessionmaker,
        provider=MockTransactionalEmailProvider(),
        daily_cap=60,
        now=lambda: NOW,
    )

    (row,) = _rows(pg_sessionmaker, parent)
    assert row.last_error == "mock_provider"


class _Recording:
    delivers_out_of_band = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, object]]] = []

    def send(
        self,
        to: str,
        template: str,
        context: Mapping[str, object],
        *,
        outbox_id: uuid.UUID | None = None,
        **extra: object,
    ) -> None:
        self.calls.append((template, dict(extra)))


def test_the_sweeper_gives_an_instant_mail_its_unsubscribe_link_and_no_other(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked")
    with pg_sessionmaker.begin() as session:
        session.execute(sa.update(User).where(User.id == parent).values(email_verified_at=NOW))
        session.add(
            EmailOutbox(
                recipient_user_id=parent,
                template="parent_linked",
                context={"event_id": str(uuid.uuid4())},
                dedupe_key="other:1",
            )
        )
    _run(pg_sessionmaker, child, _p(child, 70))
    provider = _Recording()

    deliver_tutoring_email(
        sessionmaker=pg_sessionmaker,
        provider=provider,
        daily_cap=60,
        now=lambda: NOW,
        unsubscribe_url_for=lambda pid, kind: f"https://x.example/u?p={pid}&k={kind}",
    )

    by_template = {template: extra for template, extra in provider.calls}
    assert by_template["child_paper_marked"] == {
        "unsubscribe_url": f"https://x.example/u?p={parent}&k=paper_marked"
    }
    assert by_template["parent_linked"] == {}


def test_rendered_mail_has_no_mark_or_name_of_a_teacher_and_a_footer_link() -> None:
    context = {"child_id": str(uuid.uuid4()), "child_name": "Sara", "subject_name": "Physics"}
    url = "https://app.example/email/unsubscribe?token=abc"
    subject, html_body, text_body = render_email(
        "child_paper_marked", context, app_base_url="https://app.example", unsubscribe_url=url
    )
    assert "There is a new marked paper to see." in text_body
    assert "Sara\u2019s Physics paper" in text_body
    assert not re.search(r"\d+\s*%|\bgrade\b|\bmark(s)?\b: ", subject + html_body + text_body)
    assert "Don\u2019t want these emails? Turn this one off." in html_body
    assert url in html_body
    assert url in text_body
    # A non-instant template ignores the argument; no url means no footer.
    _, plain_html, _ = render_email(
        "parent_linked",
        {"event_id": str(uuid.uuid4())},
        app_base_url="https://app.example",
        unsubscribe_url=url,
    )
    assert url not in plain_html
    _, no_footer, _ = render_email(
        "child_paper_marked", context, app_base_url="https://app.example"
    )
    assert "Turn this one off" not in no_footer


@pytest.mark.parametrize(
    "name",
    ["a@b.c", "x/y", "<b>", "Sara‮", "", " Sara"],
)
def test_a_child_name_outside_the_allow_list_is_refused_in_the_schema(name: str) -> None:
    from lemely.io.notify_email import InvalidEmailContext

    with pytest.raises(InvalidEmailContext):
        validate_context(
            "child_paper_marked",
            {"child_id": str(uuid.uuid4()), "child_name": name, "subject_name": "Physics"},
        )


def test_an_address_as_display_name_is_replaced_not_mailed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    child = _seed_user(pg_sessionmaker, Role.student, display_name="sara@example.org")
    _link(pg_sessionmaker, parent_id=parent, child_id=child)
    ParentInstantEmailService(pg_sessionmaker).set_flag(parent, "paper_marked", True)

    assert _run(pg_sessionmaker, child, _p(child, 70)) == 1

    (row,) = _rows(pg_sessionmaker, parent)
    assert row.context["child_name"] == "your child"


def test_a_teacher_message_emails_each_linked_parent_once_per_announcement(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child_a = _family(pg_sessionmaker, "teacher_message")
    child_b = _seed_user(pg_sessionmaker, Role.student, display_name="Omar")
    _link(pg_sessionmaker, parent_id=parent, child_id=child_b)
    stranger = _seed_user(pg_sessionmaker, Role.parent)
    ParentInstantEmailService(pg_sessionmaker).set_flag(stranger, "teacher_message", True)
    announcement = uuid.uuid4()
    links = ParentLinkService(pg_sessionmaker)

    def send() -> int:
        return notify_parents_of_announcement(
            announcement_id=announcement,
            student_ids=[child_a, child_b],
            sessionmaker=pg_sessionmaker,
            links=links,
        )

    assert send() == 1
    assert send() == 0  # a retried fan-out
    (row,) = _rows(pg_sessionmaker)
    assert row.recipient_user_id == parent
    assert row.dedupe_key == f"tm:{parent}:{announcement}"
    assert row.template == "teacher_message_for_child"
    assert set(row.context) == {"child_id", "child_name"}


def test_the_marking_hook_finds_the_stored_paper_and_its_three_predecessors(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    from lemely.web.routers.student import _email_parents_of_marked_paper

    parent, child = _family(pg_sessionmaker, "paper_marked", "look_at")
    for index, pct in enumerate((80, 70, 75)):
        history_store.append(str(child), _p(child, pct, attempt=f"old-{index}"))
    history_store.append(str(child), _p(child, 60, attempt="new"))

    _email_parents_of_marked_paper(
        history_store=history_store,
        parent_service=ParentLinkService(pg_sessionmaker),
        student_id=str(child),
        attempt_id="new",
    )

    assert sorted(r.template for r in _rows(pg_sessionmaker, parent)) == [
        "child_needs_attention",
        "child_paper_marked",
    ]


def test_the_marking_hook_never_raises(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    from lemely.web.routers.student import _email_parents_of_marked_paper

    class Broken:
        def load(self, student_id: str) -> StudentHistory:
            raise RuntimeError("history is down")

    _email_parents_of_marked_paper(
        history_store=Broken(),  # type: ignore[arg-type]
        parent_service=ParentLinkService(pg_sessionmaker),
        student_id=str(uuid.uuid4()),
        attempt_id="x",
    )
    _email_parents_of_marked_paper(
        history_store=Broken(),  # type: ignore[arg-type]
        parent_service=ParentLinkService(pg_sessionmaker),
        student_id="not-a-uuid",
        attempt_id="x",
    )
