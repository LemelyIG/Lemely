"""What a release would do now: the preview the admin reads before commit (plan R12, Task 9).

The diff is computed exactly as :func:`~lemely.reference_admin.release_commit.commit_release`
computes it before its transaction (objects looked up first, then an unlocked diff), so the
``previewSha256`` answered here is the one a commit recomputes and compares.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast

from sqlalchemy import event
from sqlalchemy.exc import DBAPIError

from lemely.reference_admin import limits
from lemely.reference_admin.deadline import Deadline
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.release_commit import _lookup
from lemely.reference_admin.release_diff import (
    Accept,
    Impact,
    ReleaseDiff,
    Verdict,
    compute_diff,
    impact,
    next_release_no,
    preview_sha256,
    verdict,
)
from lemely.reference_admin.release_transfer import _own, _require_production, load_rows

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterator

    from sqlalchemy.orm import ORMExecuteState, Session, sessionmaker

    from lemely.db.models.reference_release import ReleaseTransfer
    from lemely.io.storage import CorpusStore
    from lemely.runtime.config import Settings

#: Rows of each dataset and category the preview shows; the rest are paged.
SAMPLES_PER_CATEGORY: Final = 5


@dataclass(frozen=True)
class ReleasePreview:
    preview_sha256: str
    next_release_no: int
    diff: ReleaseDiff
    verdict: Verdict
    impact: Impact


def _diff(
    session: Session,
    store: CorpusStore,
    *,
    transfer_id: uuid.UUID,
    admin_id: uuid.UUID,
    deadline: Deadline,
) -> tuple[ReleaseTransfer, ReleaseDiff]:
    transfer, expired = _own(session, transfer_id, admin_id, lock=False)
    if transfer.status != "open":
        raise AdminError("transfer_closed", 409)
    if expired:
        raise AdminError("bundle_expired", 409)
    rows = load_rows(session, transfer_id, deadline=deadline)
    known = _lookup(
        store, [cast("str", row["sha256"]) for row in rows.get("corpus_files", [])], deadline
    )
    diff = compute_diff(
        session, rows=rows, transfer_id=transfer_id, lock=False, objects=known, deadline=deadline
    )
    return transfer, diff


def _deadline() -> Deadline:
    return Deadline.after(limits.RELEASE_REQUEST_SECONDS - limits.RELEASE_ANSWER_MARGIN_SECONDS)


@contextmanager
def _preview_budget(session: Session, deadline: Deadline) -> Iterator[None]:
    """Refresh the statement timeout even for queries inside shared diff helpers."""
    binding = False

    def before_query(_state: ORMExecuteState) -> None:
        nonlocal binding
        if binding:
            return  # The SET LOCAL in bound() also goes through Session.execute().
        binding = True
        try:
            deadline.bound(session)
        finally:
            binding = False

    event.listen(session, "do_orm_execute", before_query)
    try:
        yield
        deadline.check()
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "57014":  # statement timeout
            raise AdminError("busy_retry", 503) from exc
        raise
    finally:
        event.remove(session, "do_orm_execute", before_query)


def preview_release(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    transfer_id: uuid.UUID,
    accept: Accept,
    admin_id: uuid.UUID,
    settings: Settings,
) -> ReleasePreview:
    """The diff, checks, impact and hash of committing the caller's open transfer now.

    409 ``release_in_production`` outside production, before any query; 404 ``not_found`` for
    another admin's transfer; 409 ``transfer_closed`` once it is committed or abandoned, and
    ``bundle_expired``; 409 ``transfer_incomplete`` while chunks are missing; 503 ``busy_retry``
    when storage fails or the request runs out of time.
    """
    _require_production(settings)
    deadline = _deadline()
    with sm() as session, _preview_budget(session, deadline):
        transfer, diff = _diff(
            session, store, transfer_id=transfer_id, admin_id=admin_id, deadline=deadline
        )
        next_no = next_release_no(session)
        return ReleasePreview(
            preview_sha256=preview_sha256(
                manifest_sha256=transfer.manifest_sha256, next_no=next_no, diff=diff, accept=accept
            ),
            next_release_no=next_no,
            diff=diff,
            verdict=verdict(diff, accept),
            impact=impact(session, diff),
        )


def release_rows(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    transfer_id: uuid.UUID,
    admin_id: uuid.UUID,
    settings: Settings,
) -> ReleaseDiff:
    """The same diff as :func:`preview_release`, for paging its rows; same refusals."""
    _require_production(settings)
    deadline = _deadline()
    with sm() as session, _preview_budget(session, deadline):
        return _diff(session, store, transfer_id=transfer_id, admin_id=admin_id, deadline=deadline)[
            1
        ]
