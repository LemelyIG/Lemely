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

**The consent read** (:func:`read_consent`) is the step before the claim. It runs the same owner
gate and the same context and decision, then returns what the person is shown and what the claim
must send back unchanged: ``photos`` and ``list_digest`` (from
:func:`~lemely.db.missing_pages_inputs.consent_read`), whether the record is flagged, the missing
questions and, when the claim could not go ahead, why. It writes nothing and takes no lock.

**What is wired.** The page check, the frozen format table and the photos identity are real
(:mod:`lemely.web.services.missing_pages_wiring`). The billing reservation, the worker's queue and
the readers' evidence do not exist on this stack, so they come in through :class:`ClaimWiring`, and
the production wiring has none of them: it refuses every request that passes the owner gate with
``feature_off``, even with both switches on. A test pins that. :class:`UnwiredClaimWiring` is the
same refusal with nothing wired at all.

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
from lemely.core.missing_pages.formats import ConfirmedPaper, InvalidConfirmedPaper
from lemely.db import missing_pages_claim as claims
from lemely.db import missing_pages_inputs
from lemely.db.missing_pages_repo import (
    FeatureOffError,
    MissingPagesError,
    NotFoundError,
    ShapeError,
)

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
    ``page_table_sha256`` is the digest of the page table the flag was computed from; the claim
    keeps it so a later regeneration of that data is attributable.

    There is no ``photos`` here, deliberately: the identity of the pages is what the person
    consented to and comes back from the client (see the module docstring).
    """

    flagged: bool
    evidence: Sequence[ImageEvidence] | None
    confirmed_paper: str | None
    format: Literal["theory", "mcq"] | None
    known_missing: claims.KnownEarly | None = None
    page_table_sha256: str | None = None


class ClaimWiring(Protocol):
    """The three things a claim needs that this stack does not build yet."""

    def context(
        self,
        *,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
        confirmed_paper: ConfirmedPaper | None,
    ) -> ClaimContext:
        """Read the record outside every lock. May do storage or network I/O.

        ``confirmed_paper`` is the paper the person confirmed, already validated (``None``: none).
        The flag and the format are computed from it, never from stored metadata.
        """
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

    def context(
        self,
        *,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
        confirmed_paper: ConfirmedPaper | None,
    ) -> ClaimContext:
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


# --- the confirmed paper --------------------------------------------------------------------------


def parse_confirmed_paper(text: str | None) -> ConfirmedPaper | None:
    """The paper a person confirmed, or ``None`` when they confirmed none.

    Only the one canonical spelling is accepted (``caie:0580:1:2:m:2019``); anything else is a 422
    ``confirmed_paper``, so no second spelling of a paper can reach a claim identity.
    """
    if text is None:
        return None
    try:
        return ConfirmedPaper.parse(text)
    except InvalidConfirmedPaper:
        raise ShapeError("confirmed_paper") from None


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
    confirmed_paper: str | None = None,
) -> claims.Admitted:
    """Run the five steps of the module docstring; return the admitted claim.

    Exactly one of ``upload_id`` and ``paper_id`` is set (a student's upload or a teacher's
    paper). ``photos`` and ``list_digest`` are what the person was shown at the consent read,
    echoed back: the identity of the pages, and the digest of the missing list (``None`` means they
    were shown none, the only digest an unproven claim may consent to). Both are compared under the
    locks, never recomputed here. ``confirmed_paper`` is the paper the person confirmed, in its one
    canonical spelling (``None``: none, which pins no format and flags nothing); anything else is a
    422 :class:`~lemely.db.missing_pages_repo.ShapeError`, after the owner gate. Raises a
    :class:`~lemely.db.missing_pages_repo.MissingPagesError`; the route maps it to a status.
    """
    with sm() as session:
        owner = claims.owns_record(
            session, actor_id=actor_id, upload_id=upload_id, paper_id=paper_id
        )
    if not owner:
        raise NotFoundError
    paper = parse_confirmed_paper(confirmed_paper)

    context = wiring.context(upload_id=upload_id, paper_id=paper_id, confirmed_paper=paper)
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
        page_table_sha256=context.page_table_sha256,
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


# --- the consent read -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConsentView:
    """What the person is shown, and what the claim must be sent back unchanged.

    ``photos`` and ``list_digest`` are :func:`~lemely.db.missing_pages_inputs.consent_read`'s pair.
    ``flagged`` is the server's own page check on the confirmed paper. ``missing`` is the list of
    questions the readers proved absent, in the canonical (sorted) form the digest hashes: empty
    when none was proven (the person is then told pages *may* be missing) and when ``refusal`` is
    set. ``refusal`` is the code a claim would be refused with before it writes anything
    (``nothing_missing``, ``clearer_photos_needed``, ``answer_sheet_unsupported``,
    ``hold_contradiction``), or ``None`` when the claim may go ahead.
    """

    photos: str
    list_digest: str
    flagged: bool
    missing: tuple[str, ...]
    refusal: str | None


def read_consent(
    sm: sessionmaker[Session],
    wiring: ClaimWiring,
    *,
    actor_id: uuid.UUID,
    upload_id: uuid.UUID | None,
    paper_id: uuid.UUID | None,
    confirmed_paper: str | None,
) -> ConsentView:
    """The consent read: the owner gate, the context, the decision, and what the person is shown.

    The owner gate is the claim's (:func:`~lemely.db.missing_pages_claim.owns_record`), so a
    stranger, an absent or deleted record and a foreign one are one
    :class:`~lemely.db.missing_pages_repo.NotFoundError` and nothing is read for them. Nothing here
    writes, takes a lock or changes how the record is marked (N1). The record is read *last*, so
    ``photos`` names the pages as they stand when the person is shown the answer: a change after
    it is a ``pages_changed`` at the claim, which compares it under the locks.
    """
    with sm() as session:
        owner = claims.owns_record(
            session, actor_id=actor_id, upload_id=upload_id, paper_id=paper_id
        )
    if not owner:
        raise NotFoundError
    paper = parse_confirmed_paper(confirmed_paper)

    context = wiring.context(upload_id=upload_id, paper_id=paper_id, confirmed_paper=paper)
    admission = decide_admission(
        flagged=context.flagged,
        evidence=context.evidence,
        format=context.format,
        claimed_paper=context.confirmed_paper,
    )
    refusal = None if admission.kind is AdmissionKind.IDENTIFIED else admission.kind.value
    known = context.known_missing
    missing = (
        claims.canonical_list(known.missing)
        if refusal is None and isinstance(known, claims.KnownEarly)
        else ()
    )
    with sm() as session:
        record = claims.read_record(session, upload_id=upload_id, paper_id=paper_id)
        if record is None:
            raise NotFoundError
        read = missing_pages_inputs.consent_read(record, missing)
    return ConsentView(
        photos=read.photos,
        list_digest=read.list_digest,
        flagged=context.flagged,
        missing=missing,
        refusal=refusal,
    )
