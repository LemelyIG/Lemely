"""Weekly summary email flags for a parent's linked children (lane L11).

Kept out of :mod:`lemely.web.routers.me` so that router stays a thin
translation of the preference row. Authz: every child id comes from
:meth:`ParentLinkService.linked_children` on read, and is checked with
:meth:`ParentLinkService.get_child` on write, so a parent can never read or
set a flag for a child who is not linked to them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException

from lemely.db.parent_weekly_email_repo import DEFAULT_WEEKLY_ENABLED
from lemely.io.det.profiles import get_profile
from lemely.web.schemas_me import WeeklySummaryDTO

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from lemely.core.history import HistoryStoreProtocol
    from lemely.db.class_repo import ClassService
    from lemely.db.parent_repo import ParentLinkService
    from lemely.db.parent_weekly_email_repo import ParentWeeklyEmailService
    from lemely.db.student_profile_repo import StudentProfileService
    from lemely.web.schemas_me import WeeklySummaryUpdateDTO


def _subject_name(code: str) -> str:
    return get_profile(code).name or code


def child_subject_codes(
    child_id: uuid.UUID,
    *,
    classes: ClassService,
    profiles: StudentProfileService,
    history: HistoryStoreProtocol,
) -> list[str]:
    """Enrolments, class subjects and history subjects, sorted by subject name."""
    codes = {e.subject_code for e in profiles.list_enrolments(child_id)}
    codes |= {c.subject_code for c in classes.student_classes(child_id) if c.subject_code}
    codes |= {r.metadata.subject_code for r in history.load(str(child_id)).records}
    return sorted(codes, key=lambda code: (_subject_name(code), code))


def weekly_summary_dtos(
    parent_id: str,
    *,
    links: ParentLinkService,
    classes: ClassService,
    profiles: StudentProfileService,
    history: HistoryStoreProtocol,
    flags: ParentWeeklyEmailService,
) -> list[WeeklySummaryDTO]:
    stored = flags.flags_for(parent_id)
    rows: list[WeeklySummaryDTO] = []
    for child in links.linked_children(parent_id):
        for code in child_subject_codes(
            child.child_id, classes=classes, profiles=profiles, history=history
        ):
            rows.append(
                WeeklySummaryDTO(
                    childId=str(child.child_id),
                    childName=child.display_name,
                    subjectCode=code,
                    subjectName=_subject_name(code),
                    enabled=stored.get((child.child_id, code), DEFAULT_WEEKLY_ENABLED),
                )
            )
    return rows


def apply_weekly_updates(
    parent_id: str,
    updates: Sequence[WeeklySummaryUpdateDTO],
    *,
    links: ParentLinkService,
    classes: ClassService,
    profiles: StudentProfileService,
    history: HistoryStoreProtocol,
    flags: ParentWeeklyEmailService,
) -> None:
    """Validate every update first (422/403), then store them in one transaction."""
    checked: list[tuple[uuid.UUID, str, bool]] = []
    subjects_by_child: dict[uuid.UUID, set[str]] = {}
    for update in updates:
        try:
            child = links.get_child(parent_id, update.childId)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if child is None:
            raise HTTPException(
                status_code=403, detail=f"Child {update.childId} is not linked to this parent"
            )
        if child.child_id not in subjects_by_child:
            subjects_by_child[child.child_id] = set(
                child_subject_codes(
                    child.child_id, classes=classes, profiles=profiles, history=history
                )
            )
        if update.subjectCode not in subjects_by_child[child.child_id]:
            raise HTTPException(
                status_code=422,
                detail=f"{update.subjectCode} is not one of this child's subjects.",
            )
        checked.append((child.child_id, update.subjectCode, update.enabled))
    flags.set_flags(parent_id, checked)


__all__ = ["apply_weekly_updates", "child_subject_codes", "weekly_summary_dtos"]
