"""Start a missing-pages run over HTTP: the step in front of the worker (v17 §§0.1, 2, 4.1.1; B5).

A person asks to mark a record without its missing pages. This module takes that request from the
owner gate to the committed claim and hands the job on, in this order and no other:

1. **Owner gate.** The one ownership rule (:func:`~lemely.db.missing_pages_claim.owns_record`) is
   read before anything else, so a stranger, an absent record and a foreign one are the same
   :class:`~lemely.db.missing_pages_repo.NotFoundError` and nothing of the record is read for them.
2. **Context**, outside every lock: whether the page check flagged the record, what the local
   readers saw, the confirmed paper and its format, and any proven absence. It does **not** include
   the photos identity: that is what the person consented to, so it comes back from the client.
3. **Admission** (:func:`~lemely.core.missing_pages.decide_admission`, pure). Anything but
   ``identified`` is a refusal written nowhere: no generation row, no paid call, not counted
   toward the 24-hour bound (v17 §0, §2.3) and ordinary marking stays available (N1).
4. **The claim** (:func:`~lemely.db.missing_pages_claim.claim_and_acquire`): one transaction that
   judges the request under the locks, reserves the run (:meth:`ClaimWiring.reserve_run`), writes
   the claim and commits, expiry cleanup of a refusal included.
5. **The job**, only after the commit, and only for a claim that was admitted. A job handed on
   before the commit could run against a claim that was rolled back.

**Echo, never recompute.** The consent read hands the person ``photos`` (the identity of the pages
they were shown) and ``list_digest`` (the list of missing questions they were shown); the claim
sends both back and they are compared with the locked record's current state
(``pages_changed``, ``consent_changed``). The route must never recompute ``photos`` at claim time
and trust it: it would then agree with whatever the record has become, and "the crops were
reordered after consent" could never be seen. ``photos`` therefore has no place in
:class:`ClaimContext`.

**Nothing here is wired in production yet.** The page-check flag, the frozen format table, the
readers' evidence, ``inputs_of``, the billing reservation and the worker's queue do not exist on
this stack, so they come in through :class:`ClaimWiring`. The default, :class:`UnwiredClaimWiring`,
refuses every request that passes the owner gate with ``feature_off``: until those pieces are built
nothing is admitted, even with both switches on. A test pins that.

**Billing.** The real meter is not built (owner questions on price are pending), and v17 defines no
metered action for a feature run, so this module reserves nothing itself. It only fixes where the
reservation goes and makes it impossible to skip: :meth:`ClaimWiring.reserve_run` is called inside
the claim's own transaction after the generation row exists, with ``key`` = ``uuid5`` of the
generation id (:func:`run_job_key`). One generation, one key, so a ledger whose job id is that key
can hold at most one reservation per generation, and a reservation exists exactly when its
generation committed (a refusal raises, and the whole claim rolls back with it). Refusals before
the claim write nothing and reserve nothing. The default refuses, so an admitted claim is never
unmetered.

The lease token of a student side run (``Admitted.acquired``) goes to the worker in-process through
:meth:`ClaimWiring.enqueue` and nowhere else: it is never logged and never part of a response.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, Protocol

import structlog

from lemely.core.missing_pages import AdmissionKind, decide_admission
from lemely.db import missing_pages_claim as claims
from lemely.db.missing_pages_repo import FeatureOffError, MissingPagesError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.core.missing_pages import Admission, ImageEvidence
    from lemely.db import missing_pages_lifecycle as life
    from lemely.db.models.attempts import Upload
    from lemely.db.models.teacher_papers import TeacherPaper

log = structlog.get_logger(__name__)


# --- what the route needs from the rest of the feature --------------------------------------


#: The namespace of a run's reservation key (:func:`run_job_key`). Fixed forever: changing it would
#: give a replayed admission a second key and so a second reservation.
RUN_JOB_NAMESPACE: Final = uuid.uuid5(uuid.NAMESPACE_URL, "https://lemelyig.com/missing-pages/run")


def run_job_key(generation_id: uuid.UUID) -> uuid.UUID:
    """The one reservation key of a generation: ``uuid5`` of its id, so it cannot be two."""
    return uuid.uuid5(RUN_JOB_NAMESPACE, f"missing_pages:{generation_id}")


@dataclass(frozen=True, slots=True)
class ClaimContext:
    """What is known about a record before any lock is taken (computed outside every lock).

    ``flagged`` is the server's own page-check result, never a value a client sent: it decides
    whether the claim goes ahead. ``evidence`` is what the local readers saw per image, or ``None``
    when no reader is wired (every flagged record then gets the clearer-photos request).
    ``confirmed_paper`` and ``format`` come from the frozen table (``format`` is ``None`` with no
    confirmed paper). ``known_missing`` is the proven absence of §2 row 2, or ``None`` when none
    was proven (the claim is then made on the paper's identity alone, completeness unproven).

    There is no ``photos`` here, deliberately: the identity of the pages is what the person
    consented to and comes back from the client (see the module docstring).
    """

    flagged: bool
    evidence: Sequence[ImageEvidence] | None
    confirmed_paper: str | None
    format: Literal["theory", "mcq"] | None
    known_missing: claims.KnownEarly | None = None


class ClaimWiring(Protocol):
    """The three things a claim needs that this stack does not build yet."""

    def context(self, *, upload_id: uuid.UUID | None, paper_id: uuid.UUID | None) -> ClaimContext:
        """Read the record outside every lock. May do storage or network I/O."""
        ...

    def inputs_of(self, record: Upload | TeacherPaper) -> life.CurrentInputs:
        """The record's photos as they stand now. It runs under the claim's locks: rows only."""
        ...

    def reserve_run(
        self,
        session: Session,
        admitted: claims.Admitted,
        *,
        key: uuid.UUID,
        actor_id: uuid.UUID,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
    ) -> None:
        """Reserve the run against its payer, in the claim's own transaction.

        ``key`` is :func:`run_job_key` of the generation: use it as the ledger job id, so a replay
        cannot reserve twice. The generation row is already written in ``session`` and nothing has
        committed. Raise to refuse (the whole claim, the row included, rolls back); never commit.
        """
        ...

    def enqueue(
        self,
        admitted: claims.Admitted,
        *,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
    ) -> None:
        """Hand an admitted claim to the worker. Called after the commit, never before."""
        ...


class UnwiredClaimWiring:
    """The production default: refuses everything, so nothing is admitted until it is built."""

    def context(self, *, upload_id: uuid.UUID | None, paper_id: uuid.UUID | None) -> ClaimContext:
        raise FeatureOffError

    def inputs_of(self, record: Upload | TeacherPaper) -> life.CurrentInputs:
        raise FeatureOffError

    def reserve_run(
        self,
        session: Session,
        admitted: claims.Admitted,
        *,
        key: uuid.UUID,
        actor_id: uuid.UUID,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
    ) -> None:
        raise FeatureOffError  # no meter is wired: an admitted claim must never be unmetered

    def enqueue(
        self,
        admitted: claims.Admitted,
        *,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
    ) -> None:
        raise FeatureOffError


# --- refusals that write nothing -----------------------------------------------------------------


class NoRowRefusalError(MissingPagesError):
    """The request is refused locally: no generation row, no paid call, not counted (409).

    ``code`` is one of ``nothing_missing``, ``clearer_photos_needed``, ``answer_sheet_unsupported``
    or ``hold_contradiction``. ``reasons`` names the images and codes behind it, for logs and the
    route's tests; it is never shown.
    """

    def __init__(self, admission: Admission) -> None:
        super().__init__(admission.kind.value)
        self.reasons = admission.reasons


class EnqueueFailedError(MissingPagesError):
    """The claim committed but the job could not be handed on (503 ``try_again``).

    The row stays: it expires on its own (``queue_expired``, which is not counted; a student side
    run that already acquired shows as ``worker_lost`` and does count, v17 §4.1.1).
    """

    status = 503

    def __init__(self) -> None:
        super().__init__("try_again")


# --- the claim ------------------------------------------------------------------------------------


def start_claim(
    sm: sessionmaker[Session],
    wiring: ClaimWiring,
    policy: life.LeasePolicy,
    *,
    actor_id: uuid.UUID,
    upload_id: uuid.UUID | None,
    paper_id: uuid.UUID | None,
    photos: str,
    list_digest: str | None,
) -> claims.Admitted:
    """Run the five steps of the module docstring; return the admitted claim.

    Exactly one of ``upload_id`` and ``paper_id`` is set (a student's upload or a teacher's
    paper). ``photos`` and ``list_digest`` are what the person was shown at the consent read,
    echoed back: the identity of the pages, and the digest of the missing list (``None`` means they
    were shown none, the only digest an unproven claim may consent to). Both are compared under the
    locks, never recomputed here. Raises a
    :class:`~lemely.db.missing_pages_repo.MissingPagesError`; the route maps it to a status.
    """
    with sm() as session:
        owner = claims.owns_record(
            session, actor_id=actor_id, upload_id=upload_id, paper_id=paper_id
        )
    if not owner:
        raise NotFoundError

    context = wiring.context(upload_id=upload_id, paper_id=paper_id)
    admission = decide_admission(
        flagged=context.flagged,
        evidence=context.evidence,
        format=context.format,
        claimed_paper=context.confirmed_paper,
    )
    if admission.kind is not AdmissionKind.IDENTIFIED:
        log.info("missing_pages_claim_refused", code=admission.kind.value)
        raise NoRowRefusalError(admission)

    request = claims.ClaimRequest(
        actor_id=actor_id,
        upload_id=upload_id,
        paper_id=paper_id,
        photos=photos,
        confirmed_paper=context.confirmed_paper,
        format=context.format,
        admission=context.known_missing if context.known_missing is not None else claims.Unproven(),
        consent=claims.Consent(
            list_digest=list_digest if list_digest is not None else claims.UNPROVEN_DIGEST,
            venue="student_web" if upload_id is not None else "teacher_web",
        ),
    )

    def reserve(session: Session, admitted: claims.Admitted) -> None:
        wiring.reserve_run(
            session,
            admitted,
            key=run_job_key(admitted.generation_id),
            actor_id=actor_id,
            upload_id=upload_id,
            paper_id=paper_id,
        )

    admitted = claims.claim_and_acquire(
        sm, request, inputs_of=wiring.inputs_of, policy=policy, on_admitted=reserve
    )

    try:
        wiring.enqueue(admitted, upload_id=upload_id, paper_id=paper_id)
    except Exception:
        log.warning("missing_pages_enqueue_failed", generation=admitted.generation, exc_info=True)
        raise EnqueueFailedError from None
    log.info("missing_pages_claim_admitted", generation=admitted.generation, lane=admitted.lane)
    return admitted
