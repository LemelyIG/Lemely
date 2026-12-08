"""The production wiring of a missing-pages claim: the real pieces, and a refusal for the rest.

:class:`ServerClaimWiring` is what :func:`~lemely.web.routers.missing_pages.get_claim_wiring`
returns. It joins the pieces that exist on this stack and says ``feature_off`` for the ones that do
not:

* **Photos identity and ``inputs_of``** (#452): the function it is given, which production sets to
  :func:`lemely.db.missing_pages_inputs.current_inputs` through
  :func:`~lemely.web.deps.get_missing_pages_inputs`. The claim, the lifecycle fence and the worker
  all read that one function.
* **Format table, confirmed paper and page check** (#448): computed here from the paper the person
  confirmed, outside every lock (:meth:`ServerClaimWiring.context`). The flag is the server's: a
  client never sends one.
* **The readers' evidence, the billing reservation and the worker's queue** are injected, and the
  production wiring has none of them. With no meter and no queue, :meth:`context` raises
  ``feature_off`` before it reads anything, so nothing is offered, nothing is admitted and the
  consent read says so too. A record that is complete or unknown is then not even looked at for a
  paid run (N1: ordinary marking never waits on this).

**The page count (``have``)** is what the server holds about the record: the number of stored
crops (one per page photo) and, for a student's upload with none, its stored page count. A record
with neither, or with a count of zero, has an *unknown* count and is never flagged. The page count
of a PDF that was uploaded whole is not read from storage here: that needs a bounded download
outside the locks and is not built, so such a record gets ordinary marking (the fail-closed
outcome for a paid action).

**Paper identity.** Page facts are read from the CAIE page table only for a CAIE paper: another
board with a CAIE-looking syllabus code must never read it. A paper outside the page table, or with
no confirmed paper, is not flagged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from lemely.core.missing_pages.formats import ConfirmedPaper, format_for
from lemely.core.missing_pages.page_check import page_check
from lemely.db import missing_pages_claim as claims
from lemely.db.missing_pages_repo import FeatureOffError, NotFoundError
from lemely.db.models.attempts import Upload
from lemely.io.question_paper_pages import QuestionPaperPages, paper_pages, table_sha256
from lemely.web.services.missing_pages_claim import ClaimContext

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Sequence

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.core.missing_pages import ImageEvidence
    from lemely.db import missing_pages_lifecycle as life
    from lemely.db.models.teacher_papers import TeacherPaper

#: The one board whose page table exists (``lemely/data/question_paper_pages.json``).
PAGE_TABLE_BOARD = "caie"


@dataclass(frozen=True, slots=True)
class PageEvidence:
    """What the readers saw of a flagged record's pages.

    ``images`` is the evidence per image (the input of the admission decision). ``known_missing``
    is the list the readers proved absent (§2 row 2), or ``None`` when every page was identified
    but completeness is not proven.
    """

    images: Sequence[ImageEvidence]
    known_missing: claims.KnownEarly | None = None


class PageReader(Protocol):
    """Reads a flagged record's pages and says what they are. May do storage or model I/O.

    It is asked only about a flagged record with a confirmed paper, outside every lock, and it must
    name that paper in :meth:`ConfirmedPaper.canonical` form in the evidence it returns. It returns
    ``None`` when it cannot read (the person is then asked for clearer photos).
    """

    def __call__(
        self,
        *,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
        paper: ConfirmedPaper,
    ) -> PageEvidence | None: ...


class RunReserver(Protocol):
    """Reserves a run against its payer inside the claim's transaction (the billing hook)."""

    def __call__(
        self,
        session: Session,
        admitted: claims.Admitted,
        *,
        key: uuid.UUID,
        actor_id: uuid.UUID,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
    ) -> None: ...


class RunEnqueuer(Protocol):
    """Hands an admitted claim to the worker, after the commit."""

    def __call__(
        self,
        admitted: claims.Admitted,
        *,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
    ) -> None: ...


class ServerClaimWiring:
    """The claim's wiring: real inputs, format and page check; the meter and queue injected.

    ``reserve`` and ``enqueue`` default to ``None``, and with either missing every method that
    could admit anything raises :class:`~lemely.db.missing_pages_repo.FeatureOffError`: a claim
    that cannot be metered, or whose job cannot be handed on, must never be admitted.
    """

    def __init__(
        self,
        sm: sessionmaker[Session],
        *,
        inputs_of: Callable[[Upload | TeacherPaper], life.CurrentInputs],
        reserve: RunReserver | None = None,
        enqueue: RunEnqueuer | None = None,
        read_pages: PageReader | None = None,
    ) -> None:
        self._sm = sm
        self._inputs_of = inputs_of
        self._reserve = reserve
        self._enqueue = enqueue
        self._read_pages = read_pages

    # -- what the claim reads --------------------------------------------------------------

    def inputs_of(self, record: Upload | TeacherPaper) -> life.CurrentInputs:
        """The record's photos as they stand now (rows only; it runs under the claim's locks)."""
        return self._inputs_of(record)

    def context(
        self,
        *,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
        confirmed_paper: ConfirmedPaper | None,
    ) -> ClaimContext:
        """The flag, the format and the evidence of one record, outside every lock."""
        if self._reserve is None or self._enqueue is None:
            raise FeatureOffError  # no meter or no queue: nothing is offered, nothing admitted
        have = self._pages_held(upload_id=upload_id, paper_id=paper_id)
        flagged = page_check(have, _page_facts(confirmed_paper)).flagged
        found: PageEvidence | None = None
        if flagged and confirmed_paper is not None and self._read_pages is not None:
            found = self._read_pages(upload_id=upload_id, paper_id=paper_id, paper=confirmed_paper)
        return ClaimContext(
            flagged=flagged,
            evidence=None if found is None else found.images,
            confirmed_paper=None if confirmed_paper is None else confirmed_paper.canonical(),
            format=None if confirmed_paper is None else format_for(confirmed_paper),
            known_missing=None if found is None else found.known_missing,
            page_table_sha256=table_sha256(),
        )

    def _pages_held(self, *, upload_id: uuid.UUID | None, paper_id: uuid.UUID | None) -> int | None:
        """How many pages the record holds, or ``None`` when that is not known.

        The number of crops when there are any, else a student upload's stored page count. A count
        of zero or less is a failed count, not a paper with no pages.
        """
        with self._sm() as session:
            record = claims.read_record(session, upload_id=upload_id, paper_id=paper_id)
            if record is None:
                raise NotFoundError
            crops = record.page_crops
            if isinstance(crops, list) and crops:
                return len(crops)
            return record.page_count if isinstance(record, Upload) else None

    # -- what the claim hands on ---------------------------------------------------------------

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
        if self._reserve is None:
            raise FeatureOffError  # no meter is wired: an admitted claim must never be unmetered
        self._reserve(
            session, admitted, key=key, actor_id=actor_id, upload_id=upload_id, paper_id=paper_id
        )

    def enqueue(
        self,
        admitted: claims.Admitted,
        *,
        upload_id: uuid.UUID | None,
        paper_id: uuid.UUID | None,
    ) -> None:
        if self._enqueue is None:
            raise FeatureOffError
        self._enqueue(admitted, upload_id=upload_id, paper_id=paper_id)


def _page_facts(paper: ConfirmedPaper | None) -> QuestionPaperPages | None:
    """The page table's entry for the confirmed paper, or ``None`` when it has none to give."""
    if paper is None or paper.board != PAGE_TABLE_BOARD:
        return None
    return paper_pages(
        paper.syllabus, paper.component, paper.variant, paper.session_label, paper.year
    )
