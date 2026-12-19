"""Read side of the syllabus catalogue.

The only module that queries ``subjects`` / ``syllabus_papers`` /
``subject_topics`` for presentation. Returns plain frozen dataclasses rather
than ORM rows so the router never holds a detached instance, matching how the
other ``*_repo`` modules hand rows to their routers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlalchemy as sa

from lemely.core.coverage_window import window_refusal_messages
from lemely.core.practical_papers import marked_practical_papers, marks_practical_paper
from lemely.core.topics import topic_sort_key
from lemely.db.models.academic import Subject
from lemely.db.models.catalogue import SubjectTopic, SyllabusPaper
from lemely.db.paper_window import window_refusal

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


@dataclass(frozen=True, slots=True)
class CataloguePaper:
    """One paper offered for selection in S-01."""

    number: int
    name: str
    tier: str | None
    practical: bool


@dataclass(frozen=True, slots=True)
class CatalogueSubject:
    """One offered subject with its papers and top-level topics."""

    code: str
    name: str
    board: str
    qualification_level: str | None
    papers: list[CataloguePaper]
    topics: list[str]


def is_subject_active(session: Session, code: str) -> bool:
    """False only for a catalogued subject switched off; unknown codes keep today's behaviour."""
    active = session.scalars(sa.select(Subject.active).where(Subject.code == code)).first()
    return active is not False


#: What a student or teacher is told when a scan turns out to be a practical test Lemely does not
#: mark. Worded as a fact about the paper's type, never as missing data (owner decision 80). The
#: IGCSE sciences' Paper 5 is marked (:mod:`lemely.core.practical_papers`).
PRACTICAL_PAPER_MESSAGE = (
    "Lemely marks theory and multiple-choice papers; practical tests are assessed in the lab."
)
#: What a scan of a subject Lemely no longer offers is told.
INACTIVE_UPLOAD_MESSAGE = "This subject is no longer offered, so this paper can't be marked."
#: What a request for new work in a retired subject is told (it is read-only).
INACTIVE_SUBJECT_MESSAGE = "This subject is no longer offered."

#: What is told when nothing names the paper: the scan's exam could not be read and the mark
#: scheme alongside it names none. Lemely does not parse a scheme for a paper it cannot place
#: (owner decision 98), so the run stops here, before any model call, and charges nothing.
PAPER_UNIDENTIFIED_MESSAGE = (
    "We couldn't tell which paper this is, so it wasn't marked. "
    "Check that the cover page is in the scan, then try again."
)

#: Every marking refusal: written for the person marking, so they may be shown as they are.
#: The two window sentences (too old, too new) live in :mod:`lemely.core.coverage_window`.
PAPER_REFUSAL_MESSAGES: frozenset[str] = frozenset(
    {
        PRACTICAL_PAPER_MESSAGE,
        INACTIVE_UPLOAD_MESSAGE,
        PAPER_UNIDENTIFIED_MESSAGE,
        *window_refusal_messages(),
    }
)


class PaperRefusedError(Exception):
    """A scan Lemely will not mark; ``str()`` is the sentence the person is shown."""


def is_practical_paper(session: Session, code: str, paper_number: int) -> bool:
    """True when the catalogue marks this paper a practical test (not markable from a scan)."""
    practical = session.scalars(
        sa.select(SyllabusPaper.practical).where(
            SyllabusPaper.subject_code == code, SyllabusPaper.paper_number == paper_number
        )
    ).first()
    return practical is True


def paper_refusal(
    session: Session,
    code: str,
    paper_number: int,
    session_month: str | None = None,
    session_year: int | None = None,
    paper_variant: int | None = None,
    *,
    own_scheme: bool = False,
) -> str | None:
    """Why a scan of this paper is refused, or ``None`` when it may be marked.

    A switched-off subject, a practical test that is not marked like theory
    (:mod:`lemely.core.practical_papers`) and (when the session is named) a paper outside the
    subject's window are refused; ``own_scheme`` (the caller attached their own mark
    scheme) lifts the window's "too old" refusal only. The check reads three catalogue rows and
    nothing else, so a caller runs it before any scheme lookup or model call and a refused
    paper costs nothing.
    """
    if not is_subject_active(session, code):
        return INACTIVE_UPLOAD_MESSAGE
    if is_practical_paper(session, code, paper_number) and not marks_practical_paper(
        code, paper_number
    ):
        return PRACTICAL_PAPER_MESSAGE
    if session_month is not None:
        return window_refusal(
            session,
            code,
            session_month,
            session_year,
            paper_number=paper_number,
            paper_variant=paper_variant,
            own_scheme=own_scheme,
        )
    return None


class InactiveSubjectError(ValueError):
    """A retired subject was asked for new work (it is read-only). A 422 where ``ValueError`` is."""

    def __init__(self) -> None:
        super().__init__(INACTIVE_SUBJECT_MESSAGE)


def require_active_subject(session: Session, code: str) -> None:
    """Raise :class:`InactiveSubjectError` for a catalogued, switched-off subject."""
    if not is_subject_active(session, code):
        raise InactiveSubjectError


class CatalogueService:
    """Reads the offered catalogue."""

    def __init__(self, sessionmaker: sessionmaker[Session]) -> None:
        self._sessionmaker = sessionmaker

    def marking_refusal(
        self,
        code: str,
        paper_number: int,
        session_month: str | None = None,
        session_year: int | None = None,
        paper_variant: int | None = None,
        *,
        own_scheme: bool = False,
    ) -> str | None:
        """Why a paper of this subject cannot be marked, or ``None`` when it can.

        Unknown subjects and papers return ``None``: today's behaviour is kept for them. Name
        the session to have the subject's window judged too, and the variant to have a paper no
        source has judged. ``own_scheme`` lifts the window's "too old" refusal only.
        """
        with self._sessionmaker() as session:
            return paper_refusal(
                session,
                code,
                paper_number,
                session_month,
                session_year,
                paper_variant,
                own_scheme=own_scheme,
            )

    def window_refusal(
        self,
        code: str,
        session_month: str,
        session_year: int | None,
        paper_number: int | None = None,
        paper_variant: int | None = None,
        *,
        own_scheme: bool = False,
    ) -> str | None:
        """The sentence a paper outside the subject's window is told, or ``None``.

        ``own_scheme`` lifts the "too old" refusal only.
        """
        with self._sessionmaker() as session:
            return window_refusal(
                session,
                code,
                session_month,
                session_year,
                paper_number=paper_number,
                paper_variant=paper_variant,
                own_scheme=own_scheme,
            )

    def is_active(self, code: str) -> bool:
        """False only for a catalogued subject that is switched off."""
        with self._sessionmaker() as session:
            return is_subject_active(session, code)

    def retired_codes(self) -> list[str]:
        """Codes of catalogued subjects that are switched off, ordered by ``code``."""
        with self._sessionmaker() as session:
            return list(
                session.scalars(
                    sa.select(Subject.code).where(Subject.active.is_(False)).order_by(Subject.code)
                ).all()
            )

    def subjects(self) -> list[CatalogueSubject]:
        """Every active subject, ordered by ``code``.

        Ordered by code rather than by a display-order column: the spec (D3)
        drops that column, and code order is deterministic without one.
        Top-level topics only — S-02 asks about those, and the subtopic tree
        exists for the classifier, not for a picker.
        """
        with self._sessionmaker() as session:
            subjects = session.scalars(
                sa.select(Subject).where(Subject.active.is_(True)).order_by(Subject.code)
            ).all()
            # Practical tests are not offered, so no picker or search lists them (decision 71),
            # except those marked like theory (lemely.core.practical_papers, T0.3b).
            papers = session.scalars(
                sa.select(SyllabusPaper)
                .where(
                    sa.or_(
                        SyllabusPaper.practical.is_(False),
                        *(
                            sa.and_(
                                SyllabusPaper.subject_code == code,
                                SyllabusPaper.paper_number == number,
                            )
                            for code, number in sorted(marked_practical_papers())
                        ),
                    )
                )
                .order_by(SyllabusPaper.paper_number)
            ).all()
            topics = session.scalars(
                sa.select(SubjectTopic).where(SubjectTopic.parent_id.is_(None))
            ).all()
            # Ordered in Python, not SQL: `ORDER BY code` is a text sort, and
            # 0606 has fourteen top-level topics, so it would return 1, 10, 11
            # before 2. S-02 shows the first three of these, so the wrong order
            # is a wrong question asked of the student.
            topics = sorted(topics, key=lambda t: topic_sort_key(t.code))

        papers_by_subject: dict[str, list[CataloguePaper]] = {}
        for row in papers:
            papers_by_subject.setdefault(row.subject_code, []).append(
                CataloguePaper(
                    number=row.paper_number,
                    name=row.name,
                    tier=row.tier.value if row.tier else None,
                    practical=row.practical,
                )
            )

        topics_by_subject: dict[str, list[str]] = {}
        for topic in topics:
            # `"<code> <name>"` is the vocabulary `ConfidenceRating.topic` and
            # the weakness engine already use. Composed here, once, so no
            # caller has to know the convention.
            topics_by_subject.setdefault(topic.subject_code, []).append(
                f"{topic.code} {topic.name}"
            )

        return [
            CatalogueSubject(
                code=s.code,
                name=s.name,
                board=s.board.value,
                qualification_level=(
                    s.qualification_level.value if s.qualification_level else None
                ),
                papers=papers_by_subject.get(s.code, []),
                topics=topics_by_subject.get(s.code, []),
            )
            for s in subjects
        ]
