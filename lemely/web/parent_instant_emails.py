"""Fan an event out to the linked parents' instant-email outbox rows (lane L11).

Two events: a paper was marked (``paper_marked``, and ``look_at`` when
:func:`lemely.core.parent_alerts.look_at_reason` says so), and a teacher announcement reached a
child's class or school (``teacher_message``). Each parent gets a row only when they opted in to
that kind (:func:`lemely.db.email_outbox_repo.enqueue_parent_instant_in_session`), only when
they are linked to the child right now, and at most
:data:`~lemely.db.email_outbox_repo.INSTANT_MAX_PER_PARENT_PER_DAY` a day.

**Privacy.** The stored context is ``child_id``, ``child_name`` and (for papers) ``subject_name``.
There is no field for a mark, a grade, a message or a teacher's name, so none can reach a mail.

**Never raises.** Both functions run after the event has committed (marking, announcing). Any
failure is logged with the seam and ids, and costs the parent an email, never the event.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, Literal

import sqlalchemy as sa
import structlog

from lemely.core.history import is_grade_bearing
from lemely.core.parent_alerts import LOOK_AT_HISTORY_PAPERS, look_at_reason
from lemely.db.email_outbox_repo import (
    enqueue_parent_instant_in_session,
    template_enabled_in_session,
)
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import NotificationType
from lemely.db.models.users import User
from lemely.io.det.profiles import get_profile
from lemely.io.notify_email import CHILD_NAME_FALLBACK, clean_name
from lemely.web.notify import notify_safely

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.core.history import PaperRecord, StudentHistory
    from lemely.db.notification_repo import NotificationService
    from lemely.db.parent_repo import ParentLinkService
    from lemely.web.push import NotificationTransport

log = structlog.get_logger(__name__)

SEAM: Final = "parent_instant_email"


def child_display_name(session: Session, child_id: uuid.UUID) -> str:
    """The child's display name when mail may carry it, else a neutral phrase (never an address)."""
    name = session.scalar(sa.select(User.display_name).where(User.id == child_id))
    return name if name is not None and clean_name(name) else CHILD_NAME_FALLBACK


def _child_name_isolated(session: Session, child_id: uuid.UUID) -> str:
    """The child's mail name, read in its own savepoint; a failed read gives the neutral phrase.

    A database error on the name must cost the mail its name at most, never the fan-out: outside a
    savepoint it would abort the whole transaction and drop every parent's mail and notice.
    """
    try:
        with session.begin_nested():
            return child_display_name(session, child_id)
    except Exception:
        log.exception(
            "parent_instant_email_failed", seam=SEAM, name_read=True, child_id=str(child_id)
        )
        return CHILD_NAME_FALLBACK


def _subject_name(code: str) -> str:
    name = get_profile(code).name or code
    return name if clean_name(name) else code


def _upload_of(session: Session, records: Iterable[PaperRecord]) -> dict[str, uuid.UUID]:
    """The upload each record's attempt belongs to (a record with no stored attempt is absent)."""
    ids: list[uuid.UUID] = []
    for candidate in records:
        try:
            ids.append(uuid.UUID(str(candidate.attempt_id)))
        except ValueError:
            continue
    if not ids:
        return {}
    rows = session.execute(sa.select(Attempt.id, Attempt.upload_id).where(Attempt.id.in_(ids)))
    return {str(attempt): upload for attempt, upload in rows if upload is not None}


def _previous_papers(
    history: StudentHistory,
    record: PaperRecord,
    *,
    same_upload: frozenset[str] = frozenset(),
    upload_of: Mapping[str, uuid.UUID] | None = None,
) -> list[PaperRecord]:
    """The grade-bearing same-subject papers recorded before ``record``, newest last, at most 3.

    ``same_upload`` holds the attempt ids of the paper being marked: earlier markings of that same
    paper are not "previous papers", or a re-mark would be compared with itself. ``upload_of``
    maps an attempt to its upload: one paper marked three times is one previous paper, so each
    upload counts once, by its latest marking.
    """
    records = history.records
    position = len(records)
    for index, candidate in enumerate(records):
        same_attempt = record.attempt_id is not None and candidate.attempt_id == record.attempt_id
        if same_attempt or candidate is record or candidate == record:
            position = index
            break
    code = record.metadata.subject_code
    earlier = [
        p
        for p in records[:position]
        if p.metadata.subject_code == code
        and is_grade_bearing(p)
        and (p.attempt_id is None or p.attempt_id not in same_upload)
    ]
    owners = upload_of or {}
    one_per_upload: dict[object, PaperRecord] = {}
    for index, paper in enumerate(earlier):
        key: object = owners.get(str(paper.attempt_id), ("solo", index))
        one_per_upload.pop(key, None)  # re-insert, so the order is that of the latest marking
        one_per_upload[key] = paper
    return list(one_per_upload.values())[-LOOK_AT_HISTORY_PAPERS:]


def _already_marked(
    history: StudentHistory, record: PaperRecord, same_upload: frozenset[str]
) -> bool:
    """Whether an earlier marking of this upload could already have sent a look-at mail.

    An earlier marking with no grade sent nothing, so it never had its chance. One that cannot be
    found in the history is assumed to have had it: a missed alert beats a repeated one.
    """
    marked = {p.attempt_id: p for p in history.records if p.attempt_id is not None}
    for attempt in same_upload - {str(record.attempt_id)}:
        earlier = marked.get(attempt)
        if earlier is None or is_grade_bearing(earlier):
            return True
    return False


def notify_parents_of_marked_paper(
    *,
    child_id: uuid.UUID,
    record: PaperRecord,
    history: StudentHistory,
    sessionmaker: sessionmaker[Session],
    links: ParentLinkService,
    now: datetime,
    upload_id: uuid.UUID,
) -> int:
    """Queue ``paper_marked`` (and ``look_at``) for the child's opted-in linked parents.

    ``paper_marked`` is keyed on the **upload**, not the attempt: ``persist_correction`` mints a
    fresh attempt on every run, so an attempt key would re-send for every re-mark of one paper.
    A record that is not grade-bearing (a quiz, an unreadable grade) is not a paper a parent can
    open, so it queues nothing. Returns how many rows were written. Never raises.
    """
    try:
        if not is_grade_bearing(record):
            return 0
        code = record.metadata.subject_code
        subject_name = _subject_name(code)
        day = now.astimezone(UTC).date().isoformat()
        written = 0
        with sessionmaker.begin() as session:
            same_upload = frozenset(
                str(attempt_id)
                for attempt_id in session.scalars(
                    sa.select(Attempt.id).where(Attempt.upload_id == upload_id)
                )
            )
            # A re-mark is not news: the upload already had a marking, so it already had its
            # chance at "something to look at" (the day-keyed dedupe would let it fire again).
            first_marking = not _already_marked(history, record, same_upload)
            wants_look_at = first_marking and look_at_reason(
                _previous_papers(
                    history,
                    record,
                    same_upload=same_upload,
                    upload_of=_upload_of(session, history.records),
                ),
                record,
            )
            parents = links.linked_parent_ids_in_session(session, child_id)
            if not parents:
                return 0
            context = {
                "child_id": str(child_id),
                "child_name": _child_name_isolated(session, child_id),
                "subject_name": subject_name,
            }
            for parent in parents:
                events = [("child_paper_marked", f"pm:{parent}:{child_id}:{upload_id}")]
                if wants_look_at:
                    events.append(("child_needs_attention", f"la:{parent}:{child_id}:{code}:{day}"))
                for template, dedupe_key in events:
                    written += _enqueue_isolated(
                        session,
                        parent=parent,
                        template=template,
                        context=context,
                        dedupe_key=dedupe_key,
                        child_id=child_id,
                    )
        return written
    except Exception:
        log.exception(
            "parent_instant_email_failed", seam=SEAM, trigger="paper_marked", child_id=str(child_id)
        )
        return 0


def notify_parents_of_announcement(
    *,
    announcement_id: uuid.UUID,
    student_ids: Iterable[uuid.UUID],
    sessionmaker: sessionmaker[Session],
    links: ParentLinkService,
    title: str,
    audience: Literal["class", "school"],
    notifications: NotificationService,
    transport: NotificationTransport,
) -> int:
    """Queue ``teacher_message`` once per linked parent of the announcement's audience.

    A parent of several children in the audience gets one email, naming the first child, and
    one inbox notice (the announcement's title is the pointer) for the email to open: a parent
    cannot read the announcement itself, so ``/parent/notifications`` is where the mail lands.
    Both the teacher email and announcement inbox preferences must be on. Returns how many
    email rows were written.
    Never raises.
    """
    try:
        written = 0
        notices: list[tuple[uuid.UUID, uuid.UUID]] = []
        with sessionmaker.begin() as session:
            children_of: dict[uuid.UUID, list[uuid.UUID]] = {}
            for student in student_ids:
                for parent in links.linked_parent_ids_in_session(session, student):
                    children_of.setdefault(parent, []).append(student)
            # In id order, like the paper fan-out, so two concurrent fan-outs take the per-parent
            # locks in the same order and cannot deadlock.
            for parent, children in sorted(children_of.items()):
                child = children[0]
                opted_in = _gate_isolated(session, parent)
                if not opted_in:
                    # A failed read (None) or no opt-in: no mail, no notice, and no name read.
                    continue
                notices.append((parent, child))
                written += _enqueue_isolated(
                    session,
                    parent=parent,
                    template="teacher_message_for_child",
                    context={
                        "child_id": str(child),
                        "child_name": _child_name_isolated(session, child),
                        "audience": audience,
                        "audience_child_ids": [str(c) for c in children],
                    },
                    dedupe_key=f"tm:{parent}:{announcement_id}",
                    child_id=child,
                )
        for parent, child in notices:
            notify_safely(
                notifications,
                transport,
                user_id=parent,
                type=NotificationType.announcement,
                title="New announcement",
                body=title,
                payload={"announcementId": str(announcement_id), "studentId": str(child)},
                dedupe_key=str(announcement_id),
                seam="parent_announcement",
            )
        return written
    except Exception:
        log.exception(
            "parent_instant_email_failed",
            seam=SEAM,
            trigger="teacher_message",
            announcement_id=str(announcement_id),
        )
        return 0


def _gate_isolated(session: Session, parent: uuid.UUID) -> bool | None:
    """Whether ``parent`` opted in to the teacher message; ``None`` when the read itself failed.

    In its own savepoint: a database error on one parent's read rolls back to it, and costs that
    parent their mail and notice, never the other parents'.
    """
    try:
        with session.begin_nested():
            return template_enabled_in_session(session, parent, "teacher_message_for_child")
    except Exception:
        log.exception("parent_instant_email_failed", seam=SEAM, gate=True, parent_id=str(parent))
        return None


def _enqueue_isolated(
    session: Session,
    *,
    parent: uuid.UUID,
    template: str,
    context: Mapping[str, object],
    dedupe_key: str,
    child_id: uuid.UUID,
) -> int:
    """One parent's row in its own savepoint: a failure costs that parent's mail only."""
    try:
        with session.begin_nested():
            return int(
                enqueue_parent_instant_in_session(
                    session,
                    parent_id=parent,
                    template=template,
                    context=context,
                    dedupe_key=dedupe_key,
                )
            )
    except Exception:
        log.exception(
            "parent_instant_email_failed",
            seam=SEAM,
            template=template,
            parent_id=str(parent),
            child_id=str(child_id),
        )
        return 0


__all__ = [
    "child_display_name",
    "notify_parents_of_announcement",
    "notify_parents_of_marked_paper",
]
