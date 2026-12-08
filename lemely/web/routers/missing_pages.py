"""Claim a "mark without the missing pages" run: student and teacher (v17 §0.1, §4.1.1; B5).

* ``POST /api/student/uploads/{upload_id}/missing-pages/claim``: the student who owns the upload,
  signed in with a verified email (the same gate as ``/student/correct``).
* ``POST /api/papers/{paper_id}/missing-pages/claim``: the teacher who uploaded the paper. A school
  admin or platform admin who may regrade the paper may not claim it, and neither may an assistant
  acting for the uploader: only the owner (owner decision 114).

Both take ``{"photos": ..., "listDigest": ...}``: the identity of the pages and the digest of the
missing list that the consent read showed, **echoed back**. The server compares them with the record
as it is now and never recomputes them at claim time (``pages_changed``, ``consent_changed``).
``listDigest`` is left out when the person was shown no list.

Both answer ``202`` with ``{generationId, generation, lane}`` for an admitted claim, and otherwise
``{"detail": {"code": ...}}`` with a stable code and no prose (the words are the web's):

========================== ====== ==================================================================
``nothing_missing``         409    the page check does not flag the record; ordinary marking stands
``clearer_photos_needed``   409    a page has no positive paper identity (no reader is wired yet)
``answer_sheet_unsupported`` 409   a recognised answer sheet; clearer photos would not help
``hold_contradiction``      409    a page names another paper; offer repair
``feature_off``             409    a switch is off, or a piece (page check, meter) is not wired
``already_running``         409    a claim is live, or the record is being marked
``regrade_first``           409    a teacher report with no run stamp must be regraded once first
``pages_changed``           409    the pages are not the ones the person consented to
``consent_changed``         409    the missing list changed since the person saw it
``evidence_withdrawn``      409    the evidence version was withdrawn for safety
``try_later``               429    only the daily limit: two runs already acquired in 24 hours
``could_not_start``         503    admitted, but the run could not be started; nothing saved
``try_again``               503    a lock wait ran out, or the job could not be handed on
========================== ====== ==================================================================

A stranger, an absent record, a deleted one and a malformed id are one ``404``, as everywhere else.
No refusal writes a generation row (a refusal that reaches the claim may commit the expiry
cleanup of an *earlier*, overdue claim) and none makes a paid call; the claim itself reserves and
charges nothing (see :mod:`lemely.web.services.missing_pages_claim`). Every answer is
``private, no-store``.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, HTTPException

from lemely.db.missing_pages_lifecycle import LeasePolicy
from lemely.db.missing_pages_repo import MissingPagesError, NotFoundError
from lemely.db.models.enums import Role
from lemely.db.session import get_sessionmaker
from lemely.web.deps import (
    AuthContext,
    get_lease_policy,
    get_settings,
    require_role,
    require_verified_email,
)
from lemely.web.schemas_missing_pages import ClaimAdmittedDTO, ClaimBodyDTO
from lemely.web.services.missing_pages_claim import ClaimWiring, UnwiredClaimWiring, start_claim
from lemely.web.tutoring_http import TutoringRoute

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.missing_pages_claim import Admitted

router = APIRouter(prefix="/api", tags=["missing-pages"], route_class=TutoringRoute)

_STAFF_ROLES = (Role.teacher, Role.school_admin, Role.platform_admin)


def get_claim_sessionmaker() -> sessionmaker[Session]:
    """The process-wide sessionmaker (overridden in tests)."""
    return get_sessionmaker(get_settings())


def get_claim_wiring() -> ClaimWiring:
    """What a claim needs that this stack does not build yet; the default admits nothing.

    The page-check flag, the photos identity, the frozen format table, the readers' evidence,
    ``inputs_of`` and the worker's queue arrive by replacing this dependency. Until they exist,
    production answers ``feature_off`` to every owner (see :class:`UnwiredClaimWiring`).
    """
    return UnwiredClaimWiring()


Sessions = Annotated["sessionmaker[Session]", Depends(get_claim_sessionmaker)]
Wiring = Annotated[ClaimWiring, Depends(get_claim_wiring)]
Policy = Annotated[LeasePolicy, Depends(get_lease_policy)]


def _not_found(record_id: str) -> HTTPException:
    """The one 404 for a record that is not the caller's (the marking routes' body)."""
    return HTTPException(status_code=404, detail=f"Unknown paper: {record_id}")


def _record_id(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise _not_found(raw) from None


def _actor_id(auth: AuthContext) -> uuid.UUID:
    try:
        return uuid.UUID(auth.user_id)
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid access token subject") from None


def _refusal(exc: MissingPagesError, record_id: str) -> HTTPException:
    """A refusal as its status and code; a lock-bound 503 also says when to try again."""
    if isinstance(exc, NotFoundError):
        return _not_found(record_id)
    headers = {"Retry-After": "2"} if exc.status == 503 else None
    return HTTPException(status_code=exc.status, detail={"code": exc.code}, headers=headers)


def _dto(admitted: Admitted) -> ClaimAdmittedDTO:
    """The response is built field by field: ``admitted.acquired`` holds the lease token."""
    return ClaimAdmittedDTO(
        generationId=str(admitted.generation_id),
        generation=admitted.generation,
        lane=admitted.lane,
    )


@router.post(
    "/student/uploads/{upload_id}/missing-pages/claim",
    status_code=202,
    response_model=ClaimAdmittedDTO,
)
def claim_student_upload(
    upload_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    # A feature run can spend the model: the same soft gate as `/student/correct`, declared after
    # the role guard so a non-student is refused first.
    _verified: Annotated[AuthContext, Depends(require_verified_email)],
    sm: Sessions,
    wiring: Wiring,
    policy: Policy,
    body: ClaimBodyDTO,
) -> ClaimAdmittedDTO:
    """Claim a run for the caller's own upload, then hand the job on once the claim is committed."""
    record = _record_id(upload_id)
    try:
        admitted = start_claim(
            sm,
            wiring,
            policy,
            actor_id=_actor_id(auth),
            upload_id=record,
            paper_id=None,
            photos=body.photos,
            list_digest=body.listDigest,
        )
    except MissingPagesError as exc:
        raise _refusal(exc, upload_id) from exc
    return _dto(admitted)


@router.post(
    "/papers/{paper_id}/missing-pages/claim",
    status_code=202,
    response_model=ClaimAdmittedDTO,
)
def claim_teacher_paper(
    paper_id: str,
    # Not `require_team_permission`: the acting-teacher header would let an assistant borrow the
    # uploader's identity, and only the uploader may claim.
    auth: Annotated[AuthContext, Depends(require_role(*_STAFF_ROLES))],
    sm: Sessions,
    wiring: Wiring,
    policy: Policy,
    body: ClaimBodyDTO,
) -> ClaimAdmittedDTO:
    """Claim a run for a paper the caller uploaded, then hand the job on once it is committed."""
    record = _record_id(paper_id)
    try:
        admitted = start_claim(
            sm,
            wiring,
            policy,
            actor_id=_actor_id(auth),
            upload_id=None,
            paper_id=record,
            photos=body.photos,
            list_digest=body.listDigest,
        )
    except MissingPagesError as exc:
        raise _refusal(exc, paper_id) from exc
    return _dto(admitted)
