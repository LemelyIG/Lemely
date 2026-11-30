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

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import sqlalchemy as sa
import structlog

from lemely.core.history import is_grade_bearing
from lemely.core.parent_alerts import LOOK_AT_HISTORY_PAPERS, look_at_reason
from lemely.db.email_outbox_repo import enqueue_parent_instant_in_session
from lemely.db.models.users import User
from lemely.io.det.profiles import get_profile
from lemely.io.notify_email import CHILD_NAME_FALLBACK, clean_name

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable, Mapping

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.core.history import PaperRecord, StudentHistory
    from lemely.db.parent_repo import ParentLinkService

log = structlog.get_logger(__name__)

SEAM: Final = "parent_instant_email"


def _child_name(session: Session, child_id: uuid.UUID) -> str:
    """The child's display name when mail may carry it, else a neutral phrase (never an address)."""
    name = session.scalar(sa.select(User.display_name).where(User.id == child_id))
    return name if name is not None and clean_name(name) else CHILD_NAME_FALLBACK


def _subject_name(code: str) -> str:
    name = get_profile(code).name or code
    return name if clean_name(name) else code


def _previous_papers(history: StudentHistory, record: PaperRecord) -> list[PaperRecord]:
    """The grade-bearing same-subject papers recorded before ``record``, newest last, at most 3."""
    records = history.records
    position = len(records)
    for index, candidate in enumerate(records):
        same_attempt = record.attempt_id is not None and candidate.attempt_id == record.attempt_id
        if same_attempt or candidate is record or candidate == record:
            position = index
            break
    code = record.metadata.subject_code
    earlier = [
        p for p in records[:position] if p.metadata.subject_code == code and is_grade_bearing(p)
    ]
    return earlier[-LOOK_AT_HISTORY_PAPERS:]


def notify_parents_of_marked_paper(
    *,
    child_id: uuid.UUID,
    record: PaperRecord,
    history: StudentHistory,
    sessionmaker: sessionmaker[Session],
    links: ParentLinkService,
    now: datetime,
) -> int:
    """Queue ``paper_marked`` (and ``look_at``) for the child's opted-in linked parents.

    Returns how many rows were written. Never raises.
    """
    try:
        code = record.metadata.subject_code
        subject_name = _subject_name(code)
        wants_look_at = look_at_reason(_previous_papers(history, record), record)
        paper_key = record.attempt_id or record.recorded_at
        day = now.astimezone(UTC).date().isoformat()
        written = 0
        with sessionmaker.begin() as session:
            parents = links.linked_parent_ids_in_session(session, child_id)
            if not parents:
                return 0
            context = {
                "child_id": str(child_id),
                "child_name": _child_name(session, child_id),
                "subject_name": subject_name,
            }
            for parent in parents:
                events = [("child_paper_marked", f"pm:{parent}:{child_id}:{paper_key}")]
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
) -> int:
    """Queue ``teacher_message`` once per linked parent of the announcement's audience.

    A parent of several children in the audience gets one email, naming the first child.
    Returns how many rows were written. Never raises.
    """
    try:
        written = 0
        with sessionmaker.begin() as session:
            first_child: dict[uuid.UUID, uuid.UUID] = {}
            for student in student_ids:
                for parent in links.linked_parent_ids_in_session(session, student):
                    first_child.setdefault(parent, student)
            for parent, child in first_child.items():
                written += _enqueue_isolated(
                    session,
                    parent=parent,
                    template="teacher_message_for_child",
                    context={"child_id": str(child), "child_name": _child_name(session, child)},
                    dedupe_key=f"tm:{parent}:{announcement_id}",
                    child_id=child,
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


__all__ = ["notify_parents_of_announcement", "notify_parents_of_marked_paper"]
