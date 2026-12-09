#!/usr/bin/env python3
"""Read-only data check for ``exclusive`` flags in scheme JSON files.

Usage: ``python scripts/check_exclusive_flags.py DIR`` (every ``*.json`` under DIR is read with
the repo's ``MarkScheme`` loader). Run it on every data edit that sets ``exclusive`` and before
the data publishes. Exit 1 when a finding needs a human look, 0 otherwise.

* ``mixed``: a best group with an alternative row that is not ``exclusive``, or a best
  group whose lower rows repeat a tariff (C1 + C1). The flag makes the WHOLE group score its
  best row, so rows that were meant to add up lose marks. Needs a human look or a scoring rule.
* ``no-effect``: an ``exclusive`` flag that changes nothing: on a point that is in no either/or
  group (a lone row, a pool member), or on a group whose best-of score already equals its sum.
"""

from __future__ import annotations

import itertools
import sys
from collections import Counter
from pathlib import Path

from lemely.core.loose_schemas import MarkScheme, Question
from lemely.core.point_groups import group_credit, group_points


def _leaf_findings(question: Question) -> tuple[list[str], list[str], int]:
    """``(mixed, no_effect, best_groups)`` for one question's own answer points."""
    points = question.answer_points
    keys = group_points(points, total=question.marks, select_count=question.select_count)
    mixed: list[str] = []
    no_effect: list[str] = []
    members: dict[str, list[int]] = {}
    for index, (key, _cap) in enumerate(keys):
        if key:
            members.setdefault(key, []).append(index)
    for index, point in enumerate(points):
        key = keys[index][0]
        if point.exclusive and not (key and key.startswith(("alt:", "best:"))):
            no_effect.append(
                f"{question.id} {point.id}: exclusive on a point in no either/or group"
            )
    best = {key: rows for key, rows in members.items() if key.startswith("best:")}
    for key, rows in best.items():
        cap = keys[rows[0]][1] or 0
        tariffs = [points[i].marks for i in rows]
        # The head row of a group is not an alternative; every row after it should carry the flag.
        unflagged = [
            points[i].id for i in rows if points[i].is_alternative and not points[i].exclusive
        ]
        lower = sorted(tariffs, reverse=True)[1:]
        if unflagged:
            mixed.append(f"{question.id} {key}: alternative rows {unflagged} are not exclusive")
        elif len(lower) != len(set(lower)):
            mixed.append(f"{question.id} {key}: lower rows repeat a tariff, they may add up")
        same = all(
            group_credit("alt:", cap, [tariffs[i] for i in subset])
            == group_credit("best:", cap, [tariffs[i] for i in subset])
            for size in range(len(tariffs) + 1)
            for subset in itertools.combinations(range(len(tariffs)), size)
        )
        if same:
            no_effect.append(f"{question.id} {key}: best-of already equals the sum")
    return mixed, no_effect, len(best)


def check(root: Path) -> tuple[Counter[str], list[str], list[str]]:
    """``(counts, mixed, no_effect)`` over every ``*.json`` under ``root``.

    A file that is not a scheme is counted as ``unreadable``, not fatal.
    """
    counts: Counter[str] = Counter()
    mixed: list[str] = []
    no_effect: list[str] = []
    for path in sorted(root.rglob("*.json")):
        counts["files"] += 1
        try:
            scheme = MarkScheme.model_validate_json(path.read_text(encoding="utf-8"))
        except ValueError:
            counts["unreadable"] += 1
            continue
        for question in scheme.all_questions_flat():
            if not any(p.exclusive for p in question.answer_points):
                continue
            counts["flagged_leaves"] += 1
            found_mixed, found_noop, groups = _leaf_findings(question)
            counts["best_groups"] += groups
            mixed += [f"{path.name}: {line}" for line in found_mixed]
            no_effect += [f"{path.name}: {line}" for line in found_noop]
    return counts, mixed, no_effect


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not Path(argv[1]).is_dir():
        print(__doc__)
        return 2
    counts, mixed, no_effect = check(Path(argv[1]))
    for line in mixed:
        print(f"mixed: {line}")
    for line in no_effect:
        print(f"no-effect: {line}")
    print(f"counts: {dict(counts)} mixed={len(mixed)} no-effect={len(no_effect)}")
    return 1 if mixed or no_effect else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
