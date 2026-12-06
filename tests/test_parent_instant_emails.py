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
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.enums import EmailOutboxStatus, NotificationType, Role
from lemely.db.models.tutoring import EmailOutbox
from lemely.db.models.users import ParentChildLink, User
from lemely.db.notification_prefs_repo import NotificationPreferencesService
from lemely.db.notification_repo import NotificationService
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
from lemely.web.push import RecordingPushTransport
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
ALLOWED_KEYS = {"child_name", "subject_name", "child_id", "audience", "audience_child_ids"}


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
    upload_id: uuid.UUID | None = None,
) -> int:
    history = _history(child, [*(previous or []), latest])
    upload_id = upload_id or uuid.uuid5(uuid.NAMESPACE_URL, str(latest.attempt_id))
    return notify_parents_of_marked_paper(
        child_id=child,
        record=latest,
        history=history,
        sessionmaker=sm,
        links=ParentLinkService(sm),
        now=now,
        upload_id=upload_id,
    )


def _announce(
    sm: sessionmaker[Session],
    student_ids: list[uuid.UUID],
    *,
    announcement: uuid.UUID | None = None,
    audience: str = "class",
    title: str = "Sports day",
    links: ParentLinkService | None = None,
) -> int:
    return notify_parents_of_announcement(
        announcement_id=announcement or uuid.uuid4(),
        student_ids=student_ids,
        sessionmaker=sm,
        links=links or ParentLinkService(sm),
        title=title,
        audience=audience,  # type: ignore[arg-type]
        notifications=NotificationService(sm, NotificationPreferencesService(sm)),
        transport=RecordingPushTransport(),
    )


def _notices(sm: sessionmaker[Session], user: uuid.UUID) -> list[object]:
    return list(NotificationService(sm, NotificationPreferencesService(sm)).list_for_user(user))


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
    assert rows[0].dedupe_key == (
        f"pm:{parent}:{child}:{uuid.uuid5(uuid.NAMESPACE_URL, str(paper.attempt_id))}"
    )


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
    _announce(pg_sessionmaker, [child])

    rows = _rows(pg_sessionmaker, parent)
    assert {r.template for r in rows} == {
        "child_paper_marked",
        "child_needs_attention",
        "teacher_message_for_child",
    }
    for row in rows:
        assert set(row.context) <= ALLOWED_KEYS
        text_values = [
            str(v) for k, v in row.context.items() if k not in {"child_id", "audience_child_ids"}
        ]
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
            upload_id=uuid.uuid4(),
        )
        == 0
    )
    assert _announce(pg_sessionmaker, [child], links=BrokenLinks(pg_sessionmaker)) == 0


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
        return _announce(
            pg_sessionmaker, [child_a, child_b], announcement=announcement, links=links
        )

    assert send() == 1
    assert send() == 0  # a retried fan-out
    (row,) = _rows(pg_sessionmaker)
    assert row.recipient_user_id == parent
    assert row.dedupe_key == f"tm:{parent}:{announcement}"
    assert row.template == "teacher_message_for_child"
    assert set(row.context) == {"child_id", "child_name", "audience", "audience_child_ids"}
    assert row.context["audience_child_ids"] == [str(child_a), str(child_b)]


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
        upload_id=uuid.uuid4(),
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
        upload_id=uuid.uuid4(),
    )
    _email_parents_of_marked_paper(
        history_store=Broken(),  # type: ignore[arg-type]
        parent_service=ParentLinkService(pg_sessionmaker),
        student_id="not-a-uuid",
        attempt_id="x",
        upload_id=uuid.uuid4(),
    )


# --- F5 review fixes -------------------------------------------------------------------------


def _seed_upload(sm: sessionmaker[Session], user: uuid.UUID, attempts: list[str]) -> uuid.UUID:
    """One upload with an ``attempts`` row per id (a paper marked once per entry)."""
    upload = uuid.uuid4()
    with sm.begin() as session:
        session.add(Upload(id=upload, user_id=user, storage_path="scan.pdf"))
        session.flush()
        for attempt in attempts:
            session.add(
                Attempt(
                    id=uuid.UUID(attempt),
                    user_id=user,
                    upload_id=upload,
                    awarded_marks=1,
                    maximum_marks=2,
                    percentage=50.0,
                    recorded_at=NOW,
                )
            )
    return upload


def test_remarking_the_same_upload_does_not_resend_paper_marked(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked")
    upload = uuid.uuid4()

    assert _run(pg_sessionmaker, child, _p(child, 70), upload_id=upload) == 1
    # A re-mark mints a fresh attempt for the same upload: still one email.
    assert _run(pg_sessionmaker, child, _p(child, 72), upload_id=upload) == 0
    # A different paper is its own email.
    assert _run(pg_sessionmaker, child, _p(child, 72), upload_id=uuid.uuid4()) == 1
    assert next(r.dedupe_key for r in _rows(pg_sessionmaker, parent)) == (
        f"pm:{parent}:{child}:{upload}"
    )


@pytest.mark.parametrize(("same_upload", "fires"), [(True, False), (False, True)])
def test_earlier_markings_of_the_same_upload_are_not_previous_papers(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    same_upload: bool,
    fires: bool,
) -> None:
    parent, child = _family(pg_sessionmaker, "look_at")
    earlier = [str(uuid.uuid4()) for _ in range(3)]
    latest_attempt = str(uuid.uuid4())
    shared = _seed_upload(pg_sessionmaker, child, [earlier[2], latest_attempt])
    if not same_upload:
        _seed_upload(pg_sessionmaker, child, [str(uuid.uuid4())])  # the latest's own upload
    previous = [_p(child, 80, attempt=a) for a in earlier]
    upload = (
        shared
        if same_upload
        else _seed_upload(pg_sessionmaker, child, [latest_attempt2 := str(uuid.uuid4())])
    )
    latest = _p(child, 60, attempt=latest_attempt if same_upload else latest_attempt2)

    assert _run(pg_sessionmaker, child, latest, previous, upload_id=upload) == (1 if fires else 0)


def test_a_record_that_is_not_grade_bearing_sends_no_paper_marked(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    _, child = _family(pg_sessionmaker, "paper_marked", "look_at")
    quiz = _p(child, 40).model_copy(update={"origin": "quiz", "grade": ""})

    assert _run(pg_sessionmaker, child, quiz) == 0
    assert _rows(pg_sessionmaker) == []


def test_the_marking_hook_returns_when_the_stored_attempt_is_not_found(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    from lemely.web.routers.student import _email_parents_of_marked_paper

    _, child = _family(pg_sessionmaker, "paper_marked")
    history_store.append(str(child), _p(child, 70, attempt="older"))

    _email_parents_of_marked_paper(
        history_store=history_store,
        parent_service=ParentLinkService(pg_sessionmaker),
        student_id=str(child),
        attempt_id="missing",
        upload_id=uuid.uuid4(),
    )

    assert _rows(pg_sessionmaker) == []


def test_teacher_email_requires_an_announcement_inbox(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    child = _seed_user(pg_sessionmaker, Role.student)
    _link(pg_sessionmaker, parent_id=parent, child_id=child)
    ParentInstantEmailService(pg_sessionmaker).set_flag(parent, "teacher_message", True)
    prefs = NotificationPreferencesService(pg_sessionmaker)
    prefs.set(parent, announcement=False)

    assert _announce(pg_sessionmaker, [child]) == 0
    assert _notices(pg_sessionmaker, parent) == []

    prefs.set(parent, announcement=True)
    assert _announce(pg_sessionmaker, [child]) == 1
    assert len(_notices(pg_sessionmaker, parent)) == 1


def test_a_class_post_gives_each_opted_in_linked_parent_an_inbox_notice(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "teacher_message")
    quiet_parent, _ = _family(pg_sessionmaker)  # linked to its own child, not opted in
    stranger = _seed_user(pg_sessionmaker, Role.parent)
    ParentInstantEmailService(pg_sessionmaker).set_flag(stranger, "teacher_message", True)
    announcement = uuid.uuid4()

    _announce(pg_sessionmaker, [child], announcement=announcement, title="Sports day")
    _announce(pg_sessionmaker, [child], announcement=announcement, title="Sports day")

    (notice,) = _notices(pg_sessionmaker, parent)
    assert notice.type is NotificationType.announcement  # type: ignore[attr-defined]
    assert notice.body == "Sports day"  # type: ignore[attr-defined]
    assert notice.payload["announcementId"] == str(announcement)  # type: ignore[attr-defined]
    assert _notices(pg_sessionmaker, quiet_parent) == []
    assert _notices(pg_sessionmaker, stranger) == []


@pytest.mark.parametrize(("audience", "word"), [("class", "class"), ("school", "school")])
def test_the_teacher_message_mail_says_where_it_went_and_not_what_it_is_about(
    audience: str, word: str
) -> None:
    context = {"child_id": str(uuid.uuid4()), "child_name": "Sara", "audience": audience}
    subject, html_body, text_body = render_email(
        "teacher_message_for_child", context, app_base_url="https://app.example"
    )
    assert f"Sara\u2019s {word}" in text_body
    assert "is about" not in subject + html_body + text_body


def test_the_announcement_fanout_locks_parents_in_id_order(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parents: list[uuid.UUID] = []
    children: list[uuid.UUID] = []
    for _ in range(4):
        parent, child = _family(pg_sessionmaker, "teacher_message")
        parents.append(parent)
        children.append(child)
    seen: list[uuid.UUID] = []
    real = parent_instant_emails.enqueue_parent_instant_in_session

    def spy(session: Session, **kwargs: object) -> bool:
        seen.append(kwargs["parent_id"])  # type: ignore[arg-type]
        return real(session, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(parent_instant_emails, "enqueue_parent_instant_in_session", spy)

    # Children in reverse parent order, so first-seen order differs from id order.
    by_parent = dict(zip(parents, children, strict=True))
    _announce(pg_sessionmaker, [by_parent[p] for p in sorted(parents, reverse=True)])

    assert seen == sorted(parents)


def test_the_instant_advisory_lock_key_is_namespaced(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, _ = _family(pg_sessionmaker, "paper_marked")
    context = {"child_id": str(uuid.uuid4()), "child_name": "Sara", "subject_name": "Physics"}
    held = """
        SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()
        AND ((classid::bigint << 32) | objid::bigint) = hashtextextended(:name, 1)
    """
    with pg_sessionmaker.begin() as session:
        enqueue_parent_instant_in_session(
            session,
            parent_id=parent,
            template="child_paper_marked",
            context=context,
            dedupe_key="pm:lock",
        )
        namespaced = session.scalar(sa.text(held), {"name": f"parent_instant_email:{parent}"})
        bare = session.scalar(sa.text(held), {"name": str(parent)})
    assert (namespaced, bare) == (1, 0)


def _instant_row(parent: uuid.UUID, child: uuid.UUID, key: str) -> EmailOutbox:
    return EmailOutbox(
        recipient_user_id=parent,
        template="child_paper_marked",
        context={"child_id": str(child), "child_name": "Sara", "subject_name": "Physics"},
        dedupe_key=key,
    )


def _verify(sm: sessionmaker[Session], parent: uuid.UUID) -> None:
    with sm.begin() as session:
        session.execute(sa.update(User).where(User.id == parent).values(email_verified_at=NOW))


def _seed_sent(sm: sessionmaker[Session], parent: uuid.UUID, template: str, count: int) -> None:
    with sm.begin() as session:
        for index in range(count):
            session.add(
                EmailOutbox(
                    recipient_user_id=parent,
                    template=template,
                    context={},
                    dedupe_key=f"seed:{template}:{index}",
                    status=EmailOutboxStatus.sent,
                    attempts=1,
                    sent_at=NOW,
                )
            )


def _deliver(sm: sessionmaker[Session], provider: object) -> None:
    deliver_tutoring_email(
        sessionmaker=sm,
        provider=provider,  # type: ignore[arg-type]
        daily_cap=60,
        instant_daily_cap=60,
        now=lambda: NOW,
    )


def test_a_send_time_unlink_stops_the_instant_mail(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked")
    _verify(pg_sessionmaker, parent)
    assert _run(pg_sessionmaker, child, _p(child, 70)) == 1
    with pg_sessionmaker.begin() as session:
        session.execute(sa.delete(ParentChildLink).where(ParentChildLink.parent_id == parent))
    provider = _Recording()

    _deliver(pg_sessionmaker, provider)

    (row,) = _rows(pg_sessionmaker, parent)
    assert (row.status, row.last_error) == (EmailOutboxStatus.skipped, "unlinked")
    assert provider.calls == []


def test_sixty_sent_instant_mails_do_not_skip_a_tutoring_mail(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, _ = _family(pg_sessionmaker, "paper_marked")
    _verify(pg_sessionmaker, parent)
    _seed_sent(pg_sessionmaker, parent, "child_paper_marked", 60)
    with pg_sessionmaker.begin() as session:
        session.add(
            EmailOutbox(
                recipient_user_id=parent,
                template="parent_linked",
                context={"event_id": str(uuid.uuid4())},
                dedupe_key="tutoring:1",
            )
        )
    provider = _Recording()

    _deliver(pg_sessionmaker, provider)

    row = next(r for r in _rows(pg_sessionmaker, parent) if r.dedupe_key == "tutoring:1")
    assert (row.status, row.last_error) == (EmailOutboxStatus.sent, None)


def test_sixty_sent_tutoring_mails_do_not_skip_an_instant_mail(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked")
    _verify(pg_sessionmaker, parent)
    _seed_sent(pg_sessionmaker, parent, "parent_linked", 60)
    with pg_sessionmaker.begin() as session:
        session.add(_instant_row(parent, child, "instant:1"))
    provider = _Recording()

    _deliver(pg_sessionmaker, provider)

    row = next(r for r in _rows(pg_sessionmaker, parent) if r.dedupe_key == "instant:1")
    assert (row.status, row.last_error) == (EmailOutboxStatus.sent, None)


def test_instant_mails_stop_at_their_own_cap_and_tutoring_at_its_own(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked")
    _verify(pg_sessionmaker, parent)
    _seed_sent(pg_sessionmaker, parent, "child_paper_marked", 60)
    _seed_sent(pg_sessionmaker, parent, "parent_linked", 60)
    with pg_sessionmaker.begin() as session:
        session.add(_instant_row(parent, child, "instant:2"))
        session.add(
            EmailOutbox(
                recipient_user_id=parent,
                template="parent_linked",
                context={"event_id": str(uuid.uuid4())},
                dedupe_key="tutoring:2",
            )
        )

    _deliver(pg_sessionmaker, _Recording())

    by_key = {r.dedupe_key: r for r in _rows(pg_sessionmaker, parent)}
    assert by_key["instant:2"].last_error == "daily_cap"
    assert by_key["tutoring:2"].last_error == "daily_cap"


# --- F5 re-review fixes ----------------------------------------------------------------------


def _add_attempt(
    sm: sessionmaker[Session], user: uuid.UUID, upload: uuid.UUID, attempt: str
) -> None:
    """Another marking (a re-mark) of an existing upload."""
    with sm.begin() as session:
        session.add(
            Attempt(
                id=uuid.UUID(attempt),
                user_id=user,
                upload_id=upload,
                awarded_marks=1,
                maximum_marks=2,
                percentage=50.0,
                recorded_at=NOW,
            )
        )


def _three_papers(sm: sessionmaker[Session], child: uuid.UUID, pct: float) -> list[PaperRecord]:
    """Three grade-bearing papers, each its own stored upload."""
    papers = []
    for _ in range(3):
        attempt = str(uuid.uuid4())
        _seed_upload(sm, child, [attempt])
        papers.append(_p(child, pct, attempt=attempt))
    return papers


def test_three_markings_of_three_distinct_papers_still_fire_look_at(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "look_at")
    previous = _three_papers(pg_sessionmaker, child, 80)
    attempt = str(uuid.uuid4())
    upload = _seed_upload(pg_sessionmaker, child, [attempt])

    assert _run(pg_sessionmaker, child, _p(child, 60, attempt=attempt), previous, upload_id=upload)
    assert [r.template for r in _rows(pg_sessionmaker, parent)] == ["child_needs_attention"]


def test_re_marks_of_one_other_paper_count_once_in_the_look_at_history(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """One paper marked three times is one previous paper, not three."""
    parent, child = _family(pg_sessionmaker, "look_at")
    other = [str(uuid.uuid4()) for _ in range(3)]
    _seed_upload(pg_sessionmaker, child, other)
    previous = [_p(child, 80, attempt=a) for a in other]
    attempt = str(uuid.uuid4())
    upload = _seed_upload(pg_sessionmaker, child, [attempt])

    written = _run(
        pg_sessionmaker, child, _p(child, 60, attempt=attempt), previous, upload_id=upload
    )

    assert written == 0
    assert _rows(pg_sessionmaker, parent) == []


def test_a_re_mark_after_midnight_does_not_resend_look_at(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "look_at")
    previous = _three_papers(pg_sessionmaker, child, 80)
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    upload = _seed_upload(pg_sessionmaker, child, [first])
    first_record = _p(child, 40, attempt=first)
    assert _run(pg_sessionmaker, child, first_record, previous, upload_id=upload) == 1

    _add_attempt(pg_sessionmaker, child, upload, second)
    tomorrow = datetime(2026, 12, 1, 0, 5, tzinfo=UTC)
    written = _run(
        pg_sessionmaker,
        child,
        _p(child, 30, attempt=second),
        [*previous, first_record],
        now=tomorrow,
        upload_id=upload,
    )

    assert written == 0
    assert len(_rows(pg_sessionmaker, parent)) == 1


def _second_parent(sm: sessionmaker[Session], child: uuid.UUID, *kinds: str) -> uuid.UUID:
    parent = _seed_user(sm, Role.parent)
    _link(sm, parent_id=parent, child_id=child)
    for kind in kinds:
        ParentInstantEmailService(sm).set_flag(parent, kind, True)
    return parent


def test_a_parent_of_the_same_child_who_did_not_opt_in_gets_neither_mail_nor_notice(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "teacher_message")
    quiet = _second_parent(pg_sessionmaker, child)
    other_child = _seed_user(pg_sessionmaker, Role.student, display_name="Omar")
    elsewhere = _second_parent(pg_sessionmaker, other_child, "teacher_message")
    announcement = uuid.uuid4()

    assert _announce(pg_sessionmaker, [child], announcement=announcement) == 1

    assert [r.recipient_user_id for r in _rows(pg_sessionmaker)] == [parent]
    assert _notices(pg_sessionmaker, quiet) == []
    assert _notices(pg_sessionmaker, elsewhere) == []
    (notice,) = _notices(pg_sessionmaker, parent)
    assert notice.title == "New announcement"  # type: ignore[attr-defined]
    assert notice.body == "Sports day"  # type: ignore[attr-defined]
    assert notice.payload == {  # type: ignore[attr-defined]
        "announcementId": str(announcement),
        "studentId": str(child),
    }


class _Audience:
    """Stands in for ``AnnouncementService``: the fixed audience, and the session factory."""

    def __init__(self, sm: sessionmaker[Session], students: list[uuid.UUID]) -> None:
        self.sessionmaker = sm
        self._students = students

    def student_recipients(self, row: object) -> list[uuid.UUID]:
        return list(self._students)


@pytest.mark.parametrize(("class_id", "audience"), [(uuid.uuid4(), "class"), (None, "school")])
def test_the_announcement_fanout_reaches_the_parents_with_the_title_and_the_audience(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    class_id: uuid.UUID | None,
    audience: str,
) -> None:
    from lemely.db.announcement_repo import AnnouncementRow
    from lemely.web.scheduled_notifications import notify_announcement_audience

    parent, child = _family(pg_sessionmaker, "teacher_message")
    announcement = uuid.uuid4()
    row = AnnouncementRow(
        announcement_id=announcement,
        author_id=uuid.uuid4(),
        school_id=None,
        class_id=class_id,
        title="Sports day",
        body="Bring a hat and lunch money for the trip.",
        publish_at=None,
        created_at=NOW,
    )
    notifications = NotificationService(
        pg_sessionmaker, NotificationPreferencesService(pg_sessionmaker)
    )

    ran = notify_announcement_audience(
        _Audience(pg_sessionmaker, [child]),  # type: ignore[arg-type]
        notifications,
        RecordingPushTransport(),
        [row],
    )

    assert ran
    (mail,) = _rows(pg_sessionmaker, parent)
    assert mail.context["audience"] == audience
    assert mail.dedupe_key == f"tm:{parent}:{announcement}"
    (notice,) = _notices(pg_sessionmaker, parent)
    assert notice.body == "Sports day"  # type: ignore[attr-defined]
    assert notice.payload["announcementId"] == str(announcement)  # type: ignore[attr-defined]
    assert notice.payload["studentId"] == str(child)  # type: ignore[attr-defined]


def test_a_parent_unlinked_from_the_named_child_still_gets_the_mail_for_a_linked_one(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child_a = _family(pg_sessionmaker, "teacher_message")
    child_b = _seed_user(pg_sessionmaker, Role.student, display_name="Omar")
    _link(pg_sessionmaker, parent_id=parent, child_id=child_b)
    _verify(pg_sessionmaker, parent)
    assert _announce(pg_sessionmaker, [child_a, child_b]) == 1
    with pg_sessionmaker.begin() as session:
        session.execute(
            sa.delete(ParentChildLink).where(
                ParentChildLink.parent_id == parent, ParentChildLink.child_id == child_a
            )
        )
    provider = _Contexts()

    _deliver(pg_sessionmaker, provider)

    (row,) = _rows(pg_sessionmaker, parent)
    assert row.status is EmailOutboxStatus.sent
    (context,) = provider.contexts
    assert (context["child_id"], context["child_name"]) == (str(child_b), "Omar")


def test_a_parent_unlinked_from_every_child_in_the_audience_gets_no_mail(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "teacher_message")
    _verify(pg_sessionmaker, parent)
    _announce(pg_sessionmaker, [child])
    with pg_sessionmaker.begin() as session:
        session.execute(sa.delete(ParentChildLink).where(ParentChildLink.parent_id == parent))
    provider = _Recording()

    _deliver(pg_sessionmaker, provider)

    (row,) = _rows(pg_sessionmaker, parent)
    assert (row.status, row.last_error) == (EmailOutboxStatus.skipped, "unlinked")
    assert provider.calls == []


def test_a_parent_linked_only_to_another_child_is_not_mailed_about_this_one(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, "paper_marked")
    other = _seed_user(pg_sessionmaker, Role.student, display_name="Omar")
    _link(pg_sessionmaker, parent_id=parent, child_id=other)
    _verify(pg_sessionmaker, parent)
    with pg_sessionmaker.begin() as session:
        session.add(_instant_row(parent, uuid.uuid4(), "instant:stranger-child"))
    provider = _Recording()

    _deliver(pg_sessionmaker, provider)

    (row,) = _rows(pg_sessionmaker, parent)
    assert (row.status, row.last_error) == (EmailOutboxStatus.skipped, "unlinked")


def test_a_gate_failure_for_one_parent_costs_that_parent_only(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken, child_a = _family(pg_sessionmaker, "teacher_message")
    fine, child_b = _family(pg_sessionmaker, "teacher_message")
    real = parent_instant_emails.template_enabled_in_session

    def flaky(session: Session, parent: uuid.UUID, template: str) -> bool:
        if parent == broken:
            raise RuntimeError("gate read failed")
        return real(session, parent, template)

    monkeypatch.setattr(parent_instant_emails, "template_enabled_in_session", flaky)

    _announce(pg_sessionmaker, [child_a, child_b])

    assert [r.recipient_user_id for r in _rows(pg_sessionmaker)] == [fine]
    assert _notices(pg_sessionmaker, broken) == []
    assert len(_notices(pg_sessionmaker, fine)) == 1


class _Contexts(_Recording):
    """A recording provider that also keeps the context each mail was rendered from."""

    def __init__(self) -> None:
        super().__init__()
        self.contexts: list[Mapping[str, object]] = []

    def send(
        self,
        to: str,
        template: str,
        context: Mapping[str, object],
        *,
        outbox_id: uuid.UUID | None = None,
        **extra: object,
    ) -> None:
        self.contexts.append(dict(context))
        super().send(to, template, context, outbox_id=outbox_id, **extra)


def _cap_scenario(
    sm: sessionmaker[Session],
) -> tuple[uuid.UUID, uuid.UUID]:
    """Tutoring at its cap of 1, instant two under its cap of 3, one pending row of each."""
    parent, child = _family(sm, "paper_marked")
    _verify(sm, parent)
    _seed_sent(sm, parent, "parent_linked", 1)
    _seed_sent(sm, parent, "child_paper_marked", 2)
    with sm.begin() as session:
        session.add(_instant_row(parent, child, "instant:cap"))
        session.add(
            EmailOutbox(
                recipient_user_id=parent,
                template="parent_linked",
                context={"event_id": str(uuid.uuid4())},
                dedupe_key="tutoring:cap",
            )
        )
    return parent, child


def _cap_outcomes(sm: sessionmaker[Session], parent: uuid.UUID) -> dict[str, str | None]:
    return {
        r.dedupe_key: r.last_error
        for r in _rows(sm, parent)
        if r.dedupe_key in {"instant:cap", "tutoring:cap"}
    }


def test_delivery_applies_the_tutoring_cap_to_tutoring_and_the_instant_cap_to_instant(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, _ = _cap_scenario(pg_sessionmaker)

    deliver_tutoring_email(
        sessionmaker=pg_sessionmaker,
        provider=_Recording(),
        daily_cap=1,
        instant_daily_cap=3,
        now=lambda: NOW,
    )

    assert _cap_outcomes(pg_sessionmaker, parent) == {
        "instant:cap": None,
        "tutoring:cap": "daily_cap",
    }


def test_the_sweeper_hands_each_cap_to_its_own_kind_of_mail(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    from lemely.db.announcement_repo import AnnouncementService
    from lemely.db.class_repo import ClassService
    from lemely.runtime.config import NotificationsSettings
    from lemely.web.scheduled_notifications import Sweeper

    parent, _ = _cap_scenario(pg_sessionmaker)
    sweeper = Sweeper(
        sessionmaker=pg_sessionmaker,
        announcements=AnnouncementService(pg_sessionmaker, ClassService(pg_sessionmaker)),
        notifications=NotificationService(
            pg_sessionmaker, NotificationPreferencesService(pg_sessionmaker)
        ),
        transport=RecordingPushTransport(),
        settings=NotificationsSettings(),
        now=lambda: NOW,
        email_provider=_Recording(),
        email_daily_cap=1,
        parent_instant_email_daily_cap=3,
    )

    sweeper.sweep_unbounded_for_tests()

    assert _cap_outcomes(pg_sessionmaker, parent) == {
        "instant:cap": None,
        "tutoring:cap": "daily_cap",
    }


def test_the_app_builds_its_sweeper_with_both_configured_caps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lemely.runtime.config import Settings
    from lemely.web import deps

    configured = Settings.model_validate(
        {"tutoring": {"email_daily_cap": 7, "parent_instant_email_daily_cap": 11}}
    )
    monkeypatch.setattr(deps, "get_settings", lambda: configured)
    deps.get_sweeper.cache_clear()
    try:
        sweeper = deps.get_sweeper()
    finally:
        deps.get_sweeper.cache_clear()

    assert (sweeper.email_daily_cap, sweeper.parent_instant_email_daily_cap) == (7, 11)


def test_the_teacher_message_mail_points_at_the_title_and_says_so_once() -> None:
    context = {"child_id": str(uuid.uuid4()), "child_name": "Sara", "audience": "class"}
    _, html_body, text_body = render_email(
        "teacher_message_for_child", context, app_base_url="https://app.example"
    )
    for body in (html_body, text_body):
        assert body.count("Open Lemely to see") == 1
        assert "title" in body
        assert "see it." not in body
        assert "see the details" not in body


def test_the_paper_mails_say_open_lemely_to_see_only_once() -> None:
    context = {"child_id": str(uuid.uuid4()), "child_name": "Sara", "subject_name": "Physics"}
    for template in ("child_paper_marked", "child_needs_attention"):
        _, html_body, text_body = render_email(
            template, context, app_base_url="https://app.example"
        )
        assert html_body.count("Open Lemely to see") == 1
        assert text_body.count("Open Lemely to see") == 1
        assert "Sara\u2019s Physics paper" in text_body
