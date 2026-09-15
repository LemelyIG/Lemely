"""The weekly leaderboard query engine (P5.3 chunk A, D5.1 §6/§7/§9/§10).

Read-only — this module never writes an ``xp_events`` row (that is
:mod:`lemely.db.xp_repo`); it only ranks students by XP already awarded.

**The constraint that outranks everything else in this module (D5.1 §0):**
XP answers "did you do the work", never "were you good at it". The queries
here therefore must never join to a marking table — ``attempts``,
``question_results``, ``papers``, ``weakness_records`` — because doing so
would let a mark leak onto a public surface the product promises stays
private. That rule is pinned by
``tests/test_leaderboard_repo.py::TestSqlGuard``, which compiles the actual
``SELECT`` this module emits and asserts none of those four table names
appear, for every scope x basis combination. A comment is not a control; a
failing test is (D5.1 §0's own words).

**No denormalized weekly-XP column (D5.1 §6).** Every board sums
``xp_events`` live, every call. This build has been burned four times by a
hand-written mirror nothing regenerates; a ``weekly_xp`` column would be a
fifth.

**Scopes.** Four: ``class``, ``school``, ``global``, ``friends`` — see
:class:`LeaderboardScope`. **``friends`` (P5.4 chunk A) reads the
``friendships`` table directly**, in :func:`_membership_subquery`, rather
than calling into :class:`~lemely.db.friend_repo.FriendService` — the same
choice this module already made for ``class``/``school`` (it reads
``ClassEnrollment``/``Seat`` directly rather than going through a
class/seat service). The membership set is the union of "everyone the viewer
has an *accepted* friendship with" and **the viewer's own id**: a student
must appear on their own friends board (the other three scopes get this for
free because class/school/global membership always includes the viewer by
construction; ``friends`` does not, since nobody is their own friend row).
A friends board with zero friends is therefore an honest board of one — the
viewer, alone — never a fabricated ``LeaderboardUnavailableReason``: "too few
friends to rank" is a *display* state S-29 handles by looking at
``len(rows)``, not a backend refusal this module invents. The
ranking/opt-out/window machinery below is unchanged and fully scope-agnostic;
adding ``friends`` cost exactly one new membership-subquery branch.

**Opt-out is enforced in the query's WHERE clause (D5.1 §9), never in
Python.** :func:`_ranked_subquery` left-outer-joins ``student_profiles`` (a
student with no profile row at all has never opted out and must still
appear — an inner join here would silently erase every student who never
onboarded, which is exactly the trap D5.1 names) and filters on
``coalesce(leaderboard_opt_out, false) = false`` in the same ``SELECT`` that
does the ranking. No later layer re-checks the flag, and none should have
to: a row that never leaves Postgres cannot leak through a serialization bug.

**Ranking.** Standard competition ranking (``1,2,2,4``), computed by Postgres
via ``RANK() OVER (ORDER BY xp DESC)``. The rank itself is computed on XP
alone — ``user_id`` is deliberately NOT part of that ``ORDER BY``, because
``RANK()`` ties are decided over the whole ``ORDER BY`` tuple: adding a
tiebreak column there would silently turn every real XP tie into two
adjacent ranks, defeating "equal XP -> equal rank" by construction. The
``user_id`` tiebreak instead lives only in the *display* ordering
(:meth:`LeaderboardService.board`'s ``.order_by(rank, user_id)``), which
makes row order deterministic across runs without touching a single rank
value. Only students with at least one
matching ``xp_events`` row this week are ranked at all: the inner join from
the ranking subquery to ``xp_events`` (rather than an outer join) means a
student with zero XP simply never appears in the ranked set, and
:meth:`LeaderboardService.board` never invents a rank for them (UI spec
§1.4: never invent precision).

**Own-row pinning.** :meth:`LeaderboardService.board` always resolves the
viewer's true rank via a second, narrower query against the same ranked set
— even when the viewer falls outside the returned top-N, or is absent from
the ranked set altogether (zero XP this week, or opted out). The viewer's
own XP total is computed separately, with none of the scope/opt-out
filtering applied, because a student always sees their own real total
(D5.1 §9: "they keep earning XP... and still see their own totals") even on
a week they are unranked.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, cast

import sqlalchemy as sa
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from lemely.db.models.engagement import Streak, XpEvent
from lemely.db.models.enums import FriendshipStatus, Role, SeatStatus
from lemely.db.models.orgs import ClassEnrollment, Seat
from lemely.db.models.profiles import StudentProfile
from lemely.db.models.users import Friendship, User
from lemely.db.xp_repo import DEFAULT_ZONE, civil_date_in_zone, week_bounds

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from zoneinfo import ZoneInfo

    from sqlalchemy import Select
    from sqlalchemy.orm import Session, sessionmaker

#: Default number of ranked rows a board returns (S-29 does not fix a number;
#: this is a generous, still-bounded default — callers may pass their own).
DEFAULT_TOP_N = 50

#: Shown in place of a student who has never set a ``display_name`` (it is
#: nullable at signup). Never their email — see
#: :meth:`LeaderboardService.display_names_for` for why a leaderboard cannot
#: reuse the ``display_name or email`` fallback the rest of the codebase uses.
ANONYMOUS_DISPLAY_NAME = "Student"


def _utcnow() -> datetime:
    """Default clock: aware UTC now. Production wiring only — tests inject their own."""
    return datetime.now(UTC)


class LeaderboardScope(StrEnum):
    """The four ranking scopes this module implements (D5.1)."""

    class_ = "class"
    school = "school"
    global_ = "global"
    friends = "friends"


class LeaderboardUnavailableReason(StrEnum):
    """Why :meth:`LeaderboardService.board` returned a tri-state "unavailable" result."""

    no_school = "no_school"
    """The viewer holds no non-revoked seat at any school — the ``school``
    scope has nothing to rank them against. Modelled honestly as an
    unavailable outcome (mirroring P4.5's practice-generator refusal shape),
    never as an empty board pretending to be a real empty board."""


class LeaderboardError(Exception):
    """Base class for leaderboard-service failures."""


class LeaderboardUserNotFoundError(LeaderboardError):
    """No user exists for the supplied viewer id (→ 404)."""


class LeaderboardIneligibleViewerError(LeaderboardError):
    """The viewer exists but is not a student (→ 403-shaped; D5.1 §10)."""


class LeaderboardClassAccessError(LeaderboardError):
    """The viewer is not enrolled in the requested ``class_id`` (→ 403-shaped).

    Enforced here, in the service, not only at the router — a class-scope
    board is only ever reachable for a class the viewer is themselves
    enrolled in.
    """


@dataclass(frozen=True, slots=True)
class LeaderboardRow:
    """One ranked entry. Only students with at least one XP event this week appear here."""

    user_id: uuid.UUID
    xp: int
    rank: int
    """Standard competition ranking (equal XP -> equal rank; ties skip the next rank)."""
    previous_rank: int | None
    """The student's standard-competition rank on this same scope's board for
    the previous civil week (``week_bounds(today - 7 days)``), computed by the
    same :func:`_ranked_subquery` over that window — never a stored or
    denormalised column (D5.1 §6). ``None`` when the student had no XP event
    last week, or was opted out."""


@dataclass(frozen=True, slots=True)
class LeaderboardViewerRow:
    """The viewer's own row, always present, even when unranked or outside the top-N."""

    user_id: uuid.UUID
    xp: int
    rank: int | None
    """``None`` when the viewer has no XP this week, or is opted out — never a
    fabricated last place (UI spec §1.4)."""
    previous_rank: int | None
    """Same contract as :attr:`LeaderboardRow.previous_rank` — the viewer's
    rank on last week's board, or ``None`` when they had no XP last week or
    were opted out."""


@dataclass(frozen=True, slots=True)
class LeaderboardResult:
    """Outcome of :meth:`LeaderboardService.board`."""

    status: str
    """``"ok"`` or ``"unavailable"``."""
    unavailable_reason: LeaderboardUnavailableReason | None
    week_start: date
    week_end: date
    rows: list[LeaderboardRow]
    """The top-N ranked rows. Empty when ``status="unavailable"``."""
    viewer: LeaderboardViewerRow | None
    """``None`` iff ``status="unavailable"``."""
    viewer_opted_out: bool
    """The explicit "viewer opted out" fact D5.1 §9 requires the route be
    able to surface honestly, independent of whether the viewer happens to
    have XP this week."""


def _membership_subquery(
    scope: LeaderboardScope,
    *,
    class_id: uuid.UUID | None,
    school_id: uuid.UUID | None,
    viewer_id: uuid.UUID,
) -> Select[tuple[uuid.UUID]] | None:
    """The set of user ids eligible for ``scope``, or ``None`` for no restriction (``global``)."""
    if scope is LeaderboardScope.class_:
        return select(ClassEnrollment.student_id).where(ClassEnrollment.class_id == class_id)
    if scope is LeaderboardScope.school:
        # Seat.assigned_user_id is nullable at the column level (an
        # unassigned seat), but the ``is_not(None)`` filter guarantees every
        # row this yields is non-null — cast makes that guarantee explicit
        # to mypy rather than widening the return type for every caller.
        return cast(
            "Select[tuple[uuid.UUID]]",
            select(Seat.assigned_user_id).where(
                Seat.school_id == school_id,
                Seat.status != SeatStatus.revoked,
                Seat.assigned_user_id.is_not(None),
            ),
        )
    if scope is LeaderboardScope.friends:
        # Union of both directions of an *accepted* friendship, plus the
        # viewer's own id (P5.4 chunk A). The other three scopes include the
        # viewer for free because class/school/global membership is defined
        # in terms of something the viewer already belongs to; a friendship
        # row never names the viewer as their own counterparty, so it has to
        # be added explicitly or a student would be unranked on their own
        # friends board (D5.1 §9's own-totals guarantee, extended here to
        # the fourth scope).
        via_outgoing = select(Friendship.addressee_id).where(
            Friendship.requester_id == viewer_id,
            Friendship.status == FriendshipStatus.accepted,
        )
        via_incoming = select(Friendship.requester_id).where(
            Friendship.addressee_id == viewer_id,
            Friendship.status == FriendshipStatus.accepted,
        )
        self_row = select(sa.literal(viewer_id, type_=PG_UUID(as_uuid=True)))
        return cast(
            "Select[tuple[uuid.UUID]]",
            sa.union(via_outgoing, via_incoming, self_row),
        )
    return None


def _ranked_subquery(
    *,
    window_start: date,
    window_end: date,
    subject_code: str | None,
    membership: Select[tuple[uuid.UUID]] | None,
) -> Select[tuple[uuid.UUID, int, int]]:
    """Build the ranked-students SELECT (user_id, xp, rank) for one board.

    This is the statement the SQL guard test compiles and inspects — it must
    never grow a join to ``attempts``, ``question_results``, ``papers`` or
    ``weakness_records`` (D5.1 §0). It touches exactly ``xp_events``,
    ``users`` and ``student_profiles``, plus whichever membership table the
    caller's ``membership`` subquery contributes.
    """
    xp_sum = func.sum(XpEvent.amount)
    conditions = [
        XpEvent.awarded_on >= window_start,
        XpEvent.awarded_on <= window_end,
        User.role == Role.student,
        sa.or_(
            StudentProfile.leaderboard_opt_out.is_(None),
            StudentProfile.leaderboard_opt_out.is_(False),
        ),
    ]
    if subject_code is not None:
        conditions.append(XpEvent.subject_code == subject_code)
    if membership is not None:
        conditions.append(XpEvent.user_id.in_(membership))

    inner = (
        select(
            XpEvent.user_id.label("user_id"),
            xp_sum.label("xp"),
            # Rank is computed on xp alone — standard competition ranking
            # requires equal xp to produce equal rank. user_id is NOT part of
            # this ORDER BY: RANK() ties are decided over the *entire*
            # ORDER BY tuple, so adding user_id here would silently turn
            # every tie into two distinct ranks. The user_id tiebreak lives
            # only in the caller's *display* ordering (LeaderboardService
            # .board's .order_by(rank, user_id)), which is free to break ties
            # for a stable row order without touching the rank values.
            func.rank().over(order_by=xp_sum.desc()).label("rank"),
        )
        .select_from(XpEvent)
        .join(User, User.id == XpEvent.user_id)
        .outerjoin(StudentProfile, StudentProfile.user_id == XpEvent.user_id)
        .where(*conditions)
        .group_by(XpEvent.user_id)
    )
    ranked = inner.subquery("ranked")
    return select(ranked.c.user_id, ranked.c.xp, ranked.c.rank)


class LeaderboardService:
    """Rank students by weekly XP against ``xp_events`` (D5.1).

    Constructed with a ``sessionmaker``, an injectable clock, and the
    civil-date zone the weekly window is derived in — mirrors
    :class:`~lemely.db.xp_repo.XpService`'s shape, **minus** that service's
    per-user zone reader. A leaderboard is a shared artifact: summing two
    students' XP over two different weeks would make the ranking mean
    nothing, so the week here is one global week for everyone
    (push-delivery spec §3), and this class takes no ``UserZoneReader`` on
    purpose.
    """

    def __init__(
        self,
        sessionmaker: sessionmaker[Session],
        *,
        now: Callable[[], datetime] = _utcnow,
        zone: ZoneInfo = DEFAULT_ZONE,
    ) -> None:
        """Wire the service to a session factory, a clock, and the week's civil-date zone."""
        self._sessionmaker = sessionmaker
        self._now = now
        self._zone = zone

    def board(
        self,
        viewer_id: uuid.UUID | str,
        scope: LeaderboardScope,
        *,
        subject_code: str | None = None,
        class_id: uuid.UUID | str | None = None,
        top_n: int = DEFAULT_TOP_N,
        now: datetime | None = None,
    ) -> LeaderboardResult:
        """Resolve one weekly board for ``viewer_id``.

        Args:
            viewer_id: The student viewing the board. Must resolve to a
                ``users`` row with ``role=Role.student`` (D5.1 §10).
            scope: ``class``, ``school``, ``global`` or ``friends`` — see the
                module docstring for how ``friends`` membership is built.
            subject_code: ``None`` for a total-XP board (all subjects); a
                syllabus code to filter to a per-subject board. Total boards
                ignore this entirely; per-subject boards filter
                ``xp_events.subject_code`` on it (D5.1 §7 as amended by
                D5.2).
            class_id: Required when ``scope=class``. The service verifies the
                viewer is themselves enrolled in this class before building
                any board (:class:`LeaderboardClassAccessError` otherwise) —
                this scope is only ever reachable for a class the viewer
                belongs to.
            top_n: How many ranked rows to return. Does not affect the
                viewer's own pinned row, which is always resolved regardless
                of whether it falls inside this cut.
            now: Injected clock override for tests; defaults to this
                service's constructor-supplied clock.

        Raises:
            ValueError: ``scope=class`` without a ``class_id``.
            LeaderboardUserNotFoundError: no user exists for ``viewer_id``.
            LeaderboardIneligibleViewerError: the viewer exists but is not a
                student.
            LeaderboardClassAccessError: ``scope=class`` and the viewer is
                not enrolled in ``class_id``.
        """
        viewer_uuid = _as_uuid(viewer_id)
        if scope is LeaderboardScope.class_ and class_id is None:
            raise ValueError("class_id is required for scope=class")
        class_uuid = _as_uuid(class_id) if class_id is not None else None

        moment = now if now is not None else self._now()
        # The global zone, deliberately. Per-user zones (spec §3) move every
        # *personal* civil date to the student's own calendar; a shared ranking
        # has to sum every student over the same week, so this stays on
        # DEFAULT_ZONE. ``tests/test_user_zones.py`` pins it.
        today = civil_date_in_zone(moment, zone=self._zone)
        week_start, week_end = week_bounds(today)

        with self._sessionmaker() as session:
            viewer = session.get(User, viewer_uuid)
            if viewer is None:
                raise LeaderboardUserNotFoundError(f"Unknown user: {viewer_uuid}")
            if viewer.role != Role.student:
                raise LeaderboardIneligibleViewerError(
                    f"User {viewer_uuid} has role={viewer.role!r}; "
                    "leaderboards are student-only (D5.1 §10)"
                )

            profile = session.scalar(
                select(StudentProfile).where(StudentProfile.user_id == viewer_uuid)
            )
            viewer_opted_out = bool(profile.leaderboard_opt_out) if profile is not None else False

            school_uuid: uuid.UUID | None = None
            if scope is LeaderboardScope.class_:
                enrolled = session.scalar(
                    select(ClassEnrollment.id).where(
                        ClassEnrollment.class_id == class_uuid,
                        ClassEnrollment.student_id == viewer_uuid,
                    )
                )
                if enrolled is None:
                    raise LeaderboardClassAccessError(
                        f"Viewer {viewer_uuid} is not enrolled in class {class_uuid}"
                    )
            elif scope is LeaderboardScope.school:
                school_uuid = session.scalar(
                    select(Seat.school_id).where(
                        Seat.assigned_user_id == viewer_uuid,
                        Seat.status != SeatStatus.revoked,
                    )
                )
                if school_uuid is None:
                    return LeaderboardResult(
                        status="unavailable",
                        unavailable_reason=LeaderboardUnavailableReason.no_school,
                        week_start=week_start,
                        week_end=week_end,
                        rows=[],
                        viewer=None,
                        viewer_opted_out=viewer_opted_out,
                    )

            membership = _membership_subquery(
                scope, class_id=class_uuid, school_id=school_uuid, viewer_id=viewer_uuid
            )
            ranked = _ranked_subquery(
                window_start=week_start,
                window_end=week_end,
                subject_code=subject_code,
                membership=membership,
            )
            ranked_sub = ranked.subquery("board")

            top_rows = session.execute(
                select(ranked_sub.c.user_id, ranked_sub.c.xp, ranked_sub.c.rank)
                .order_by(ranked_sub.c.rank, ranked_sub.c.user_id)
                .limit(top_n)
            ).all()

            # `previousRank` (D1a): the same scope's board for the previous
            # civil week, built with the same `_ranked_subquery` and the same
            # `membership` — never a denormalised column (D5.1 §6). Two
            # queries, mirroring the top-N/viewer pattern already used above:
            # one batched lookup for the rows just resolved, one for the
            # viewer.
            prev_week_start, prev_week_end = week_bounds(today - timedelta(days=7))
            prev_ranked = _ranked_subquery(
                window_start=prev_week_start,
                window_end=prev_week_end,
                subject_code=subject_code,
                membership=membership,
            )
            top_row_ids = [r.user_id for r in top_rows]
            previous_ranks: dict[uuid.UUID, int] = {}
            if top_row_ids:
                prev_ranked_sub = prev_ranked.subquery("board_prev")
                previous_ranks = {
                    row.user_id: int(row.rank)
                    for row in session.execute(
                        select(prev_ranked_sub.c.user_id, prev_ranked_sub.c.rank).where(
                            prev_ranked_sub.c.user_id.in_(top_row_ids)
                        )
                    ).all()
                }

            rows = [
                LeaderboardRow(
                    user_id=r.user_id,
                    xp=int(r.xp),
                    rank=int(r.rank),
                    previous_rank=previous_ranks.get(r.user_id),
                )
                for r in top_rows
            ]

            viewer_conditions = [
                XpEvent.user_id == viewer_uuid,
                XpEvent.awarded_on >= week_start,
                XpEvent.awarded_on <= week_end,
            ]
            if subject_code is not None:
                viewer_conditions.append(XpEvent.subject_code == subject_code)
            viewer_xp = (
                session.scalar(
                    select(func.coalesce(func.sum(XpEvent.amount), 0)).where(*viewer_conditions)
                )
                or 0
            )

            viewer_rank_sub = ranked.subquery("board_viewer")
            viewer_rank = session.scalar(
                select(viewer_rank_sub.c.rank).where(viewer_rank_sub.c.user_id == viewer_uuid)
            )

            viewer_prev_rank_sub = prev_ranked.subquery("board_viewer_prev")
            viewer_previous_rank = session.scalar(
                select(viewer_prev_rank_sub.c.rank).where(
                    viewer_prev_rank_sub.c.user_id == viewer_uuid
                )
            )

            viewer_row = LeaderboardViewerRow(
                user_id=viewer_uuid,
                xp=int(viewer_xp),
                rank=int(viewer_rank) if viewer_rank is not None else None,
                previous_rank=(
                    int(viewer_previous_rank) if viewer_previous_rank is not None else None
                ),
            )

            return LeaderboardResult(
                status="ok",
                unavailable_reason=None,
                week_start=week_start,
                week_end=week_end,
                rows=rows,
                viewer=viewer_row,
                viewer_opted_out=viewer_opted_out,
            )

    def display_names_for(self, user_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
        """Batch-resolve display identity for a board.

        P5.3 chunk B's addition, not part of the ranking machinery above: it
        plays no part in :func:`_ranked_subquery`/:func:`_membership_subquery`
        (the SQL the guard test in ``tests/test_leaderboard_repo.py`` compiles
        and inspects is unchanged by this method) and reads only ``users``.
        Lives here rather than as a raw query in the router because the web
        layer talks to services, never a SQLAlchemy session, in this
        codebase's layering.

        **It deliberately does NOT fall back to ``email``**, unlike the
        ``display_name or email`` pattern that ``lemely.db.quiz_taking_repo``
        and friends re-declare locally. That fallback is defensible where it
        is used — a quiz result list is seen only by the class that sat the
        quiz. A leaderboard is not that: ``LeaderboardScope.global_`` shows
        every ranked student on the platform to every other student, so the
        same fallback would broadcast the real email address of every user
        who never set a display name (it is nullable at signup) to an
        audience of strangers. D5.1 §0 makes the leaderboard the one public
        surface in this product and reasons about it from exactly that
        premise; leaking a contact address there would undercut it just as
        surely as leaking a mark, and it is not information the ranking needs.
        Unnamed students therefore rank normally under a neutral placeholder.
        """
        ids = list(user_ids)
        if not ids:
            return {}
        with self._sessionmaker() as session:
            rows = session.execute(select(User.id, User.display_name).where(User.id.in_(ids))).all()
        return {row.id: (row.display_name or ANONYMOUS_DISPLAY_NAME) for row in rows}

    def streaks_for(self, user_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Batch-resolve current streak length for a board (P5.8 chunk C, D5.14 §2).

        The exact sibling of :meth:`display_names_for`: one batched read over
        the ids the board already resolved, never a per-row query, and no part
        of the ranking machinery above (:func:`_ranked_subquery` and the SQL
        the ``TestSqlGuard`` guard test compiles are untouched by this).

        **A streak is effort, not attainment**, so surfacing it here stays
        inside MISSION §3's "leaderboards show XP (effort), never grades" and
        adds nothing grade-shaped to D5.1 §0's public surface. It is also
        already public to a narrower audience — ``FriendDTO.streak`` (D5.6 §5)
        shows it to friends — and S-29's ``friends`` scope ranks exactly those
        people, so omitting it here would make two adjacent screens disagree
        about the same fact.

        **A missing key means "no ``streaks`` row", which the caller must
        render as absent and never as ``0``.** The distinction is real: a
        student who broke a streak has ``current_length = 0``, a genuine zero
        this method returns as ``0``, while a student who has never earned XP
        has no row at all. Collapsing the two would state "0 day streak" about
        someone the table knows nothing about (UI spec §1.4), which is the same
        rule ``FriendDTO``'s nullable ``xp``/``streak`` already follow.

        Opted-out students never reach here: they are removed in the ranking
        query's own ``WHERE`` clause (D5.1 §9), so their ids are not among the
        ones a caller resolves, and their streak is not reachable through this
        surface at all.
        """
        ids = list(user_ids)
        if not ids:
            return {}
        with self._sessionmaker() as session:
            rows = session.execute(
                select(Streak.user_id, Streak.current_length).where(Streak.user_id.in_(ids))
            ).all()
        return {row.user_id: row.current_length for row in rows}


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    """Coerce a str/UUID to :class:`uuid.UUID`, raising ``ValueError`` if invalid."""
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Identifier must be a UUID, got {value!r}") from exc


__all__ = [
    "ANONYMOUS_DISPLAY_NAME",
    "DEFAULT_TOP_N",
    "LeaderboardClassAccessError",
    "LeaderboardError",
    "LeaderboardIneligibleViewerError",
    "LeaderboardResult",
    "LeaderboardRow",
    "LeaderboardScope",
    "LeaderboardService",
    "LeaderboardUnavailableReason",
    "LeaderboardUserNotFoundError",
    "LeaderboardViewerRow",
]
