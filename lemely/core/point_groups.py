"""Non-additive mark-point structure, derived from a scheme's flags.

``AnswerPoint.is_alternative`` means only "an alternative to the *previous*
point", and ``is_optional`` means "a member of an 'any N from' pool", so a
group exists in scheme order and nowhere else. This module turns those flags
into ``(group_key, group_max_marks)`` per point, at the one moment a
``Question`` is in hand. It is pure: no session, no I/O, ``core`` only.

Two consumers read it: :func:`lemely.db.question_points.derive_point_rows`
(persisting ``group_key``/``group_max_marks`` on every ledger row) and
:func:`lemely.io.correction_ai._awarded_from_verdicts` (capping a marker's
verdict total at what each group is worth), so the two group points the same
way and agree on each group's cap whenever they pass the same ``total``. They
can differ on a ``marks == 0`` container leaf: the ledger falls back to the
marker's maximum there, where correction passes the 0.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from lemely.core.loose_schemas import AnswerPoint


#: ``group_key`` of every point of a question scored by an explicit
#: ``Question.scoring_rule``. It is written with no ``group_max_marks``: a
#: rule's nested caps and exclusive routes do not fit one cap per group, so the
#: rows say only "the rule scores these". Every flat reader fails closed on a
#: named group with no cap (:func:`group_capped_points_total` counts it 0,
#: ``points_are_settleable`` refuses it), including readers deployed before
#: this key existed.
RULE_GROUP_KEY = "rule"

#: Key prefix of an either/or group whose members are never added together
#: (an ``AnswerPoint.exclusive`` member made it so): the group scores its single
#: highest awarded member. Printed "B2 for X or B1 for Y", "M2 or M1", the 0625
#: "A3 / C2 / C1" compensation ladder. A reader deployed before this prefix
#: existed sums the members up to the same cap, which is what every group did
#: before, so it is never paid more than it was.
BEST_GROUP_PREFIX = "best:"


def group_credit(group_key: str, cap: int, tariffs: Iterable[int]) -> int:
    """What one group contributes for the awarded member ``tariffs``.

    ``min(cap, max)`` for an exclusive group (:data:`BEST_GROUP_PREFIX`),
    ``min(cap, sum)`` for every other group. The one place the two differ, used
    by :func:`group_capped_points_total` and by the self-review settlement.
    """
    values = list(tariffs)
    if group_key.startswith(BEST_GROUP_PREFIX):
        return min(cap, max(values, default=0))
    return min(cap, sum(values))


def group_points(
    points: Sequence[AnswerPoint], *, total: int, select_count: int | None
) -> list[tuple[str | None, int | None]]:
    """``(group_key, group_max_marks)`` per point, from the scheme's flags.

    Grouping is by run in scheme order — all the flags can express:

    * an ``is_alternative`` point joins the group of the point before it,
      forming a new either/or group with that point when it had none, or
      standing alone when there is no previous point;
    * an ``is_optional`` point joins the pool the previous point is in, else
      starts a new pool;
    * anything else is independent.

    A one-member group is not a group (``(None, None)``). Keys are ``alt:n``
    / ``best:n`` / ``pool:n``, numbered per kind in scheme order after that
    pruning, so they are gapless and stable for a given scheme. An either/or
    group with an ``exclusive`` member is a ``best`` group: same cap (its best
    member), but :func:`group_credit` pays its single highest awarded member
    instead of adding them up to the cap.

    ``group_max_marks`` is the most the group can contribute, never above
    ``total``: an either/or group is worth its best member; a pool with a
    ``select_count`` is worth its N largest tariffs, further capped by
    whatever ``total`` has left after every independent point and every
    either/or group — a pool can never claim more room than the question
    actually has once its siblings are paid for.

    That leftover is ``max(0, total - independent tariffs - either/or
    caps)``. How pools draw on it depends on whether N is stated:

    * a pool WITH a ``select_count`` is worth ``min(room, N largest
      tariffs)``, where ``room`` starts at the leftover and each such pool
      consumes what it takes, in scheme order -- so a later stated-N pool can
      end capped at 0 once an earlier one has taken the room;
    * a pool WITHOUT a ``select_count`` is worth ``min(leftover, sum of its
      own tariffs)``. The leftover is NOT shared: every unstated pool is
      bounded by the same full leftover independently and consumes none of
      it (triage F5, user decision 2026-09-29). Sharing it capped a later
      unstated pool at 0 and under-credited a fully correct answer. Such a
      pool is 0 only when the leftover itself is 0 -- the fixed points
      already fill the question.

    Unstated pools can therefore promise more together than the leftover;
    the consumers clamp the question's total at ``total``, which bounds the
    sum.
    """
    groups: list[tuple[str, list[int]]] = []
    member_of: dict[int, int] = {}

    def start(kind: str, *indexes: int) -> None:
        groups.append((kind, list(indexes)))
        for index in indexes:
            member_of[index] = len(groups) - 1

    def join(group: int, index: int) -> None:
        groups[group][1].append(index)
        member_of[index] = group

    for index, point in enumerate(points):
        previous = index - 1
        if point.is_alternative:
            if previous in member_of:
                join(member_of[previous], index)
            elif previous >= 0:
                start("alt", previous, index)
            else:
                start("alt", index)
        elif point.is_optional:
            if previous in member_of and groups[member_of[previous]][0] == "pool":
                join(member_of[previous], index)
            else:
                start("pool", index)

    real = [
        (
            "best"
            if kind == "alt" and any(getattr(points[i], "exclusive", False) for i in members)
            else kind,
            members,
        )
        for kind, members in groups
        if len(members) > 1
    ]
    grouped = {index for _kind, members in real for index in members}

    def alt_cap(members: list[int]) -> int:
        return min(total, max(points[index].marks for index in members))

    independent_total = sum(p.marks for index, p in enumerate(points) if index not in grouped)
    alt_cap_total = sum(alt_cap(members) for kind, members in real if kind in ("alt", "best"))
    leftover = max(0, total - independent_total - alt_cap_total)

    result: list[tuple[str | None, int | None]] = [(None, None)] * len(points)
    counters = {"alt": 0, "best": 0, "pool": 0}
    # The leftover is the room *the question has* for its stated-N pools
    # together, so those consume it in scheme order rather than each receiving
    # the whole figure. Measured on a 4-mark question (one independent point
    # plus an "any 1 from" pool of three), a student claiming all three pool
    # points gained 3 where the scheme allows 1, and the question-level clamp
    # never fired because 3 sits under maximum_marks. A pool WITHOUT a stated N
    # does not draw on the room (triage F5): sharing it silently capped a later
    # unstated pool at 0 and under-credited a fully-correct answer 4/6 with no
    # review flag. Each such pool is bounded by the full leftover on its own
    # (never by ``total`` alone, so the fixed points' marks are still
    # deducted), and the question clamp bounds the total.
    pool_room = leftover
    for kind, members in real:
        counters[kind] += 1
        if kind in ("alt", "best"):
            group_max = alt_cap(members)
        elif select_count is not None:
            tariffs = sorted((points[index].marks for index in members), reverse=True)
            group_max = max(0, min(pool_room, sum(tariffs[:select_count])))
            pool_room -= group_max
        else:
            group_max = min(leftover, sum(points[index].marks for index in members))
        key = f"{kind}:{counters[kind]}"
        for index in members:
            result[index] = (key, group_max)
    return result


def group_capped_points_total(
    awarded: Iterable[tuple[int, str | None, int | None]], *, total: int | None
) -> int:
    """The group rule over ``(tariff, group_key, group_max_marks)`` triples.

    ``awarded`` holds only the points that count as earned. Independent
    points (``group_key is None``) add their tariff, each group adds
    :func:`group_credit` (``min(cap, sum)``, or ``min(cap, max)`` for a
    ``best`` group), and the whole is capped at ``total``
    -- group caps can sum past the question (unstated pools are each bounded
    by the full leftover, triage F5), so only that clamp bounds the total.
    ``total=None`` skips the clamp, for a caller that needs the per-group
    figure alone.

    The one implementation of this arithmetic, over the pairs
    :func:`group_points` produces. :func:`lemely.io.correction_ai._group_capped_total`
    feeds it from a ``Question``; :mod:`lemely.db.self_review_repo` feeds it
    from the persisted ledger's ``group_key``/``group_max_marks`` columns,
    which :func:`group_points` wrote, so the marker's total and a self-review
    settlement cannot disagree. A named group with no cap counts 0: no
    producer writes one, and ``points_are_settleable`` refuses such rows.
    """
    independent = 0
    by_group: dict[str, tuple[int, list[int]]] = {}  # key -> (cap, awarded tariffs)
    for tariff, key, cap in awarded:
        if key is None:
            independent += tariff
        else:
            by_group.setdefault(key, (cap or 0, []))[1].append(tariff)
    grouped = sum(group_credit(key, cap, tariffs) for key, (cap, tariffs) in by_group.items())
    capped = independent + grouped
    return capped if total is None else min(capped, total)
