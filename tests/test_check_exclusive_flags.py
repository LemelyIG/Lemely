"""scripts/check_exclusive_flags.py: the read-only data check for ``exclusive`` flags."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_exclusive_flags.py"
_SPEC = importlib.util.spec_from_file_location("check_exclusive_flags_under_test", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
mod = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = mod
_SPEC.loader.exec_module(mod)

_METADATA: dict[str, Any] = {
    "subject": "Physics",
    "subject_code": "0625",
    "paper_number": 3,
    "paper_variant": 2,
    "session_month": "May/June",
    "session_year": 2025,
    "paper_type": "theory_extended",
    "maximum_mark": 3,
    "scheme_format": "point_based",
    "assessment_objectives_weighting": {},
    "published": True,
}


def _point(pid: str, marks: int, *, alt: bool = False, exclusive: bool = False) -> dict[str, Any]:
    return {"id": pid, "point": pid, "marks": marks, "is_alternative": alt, "exclusive": exclusive}


def _scheme(*leaves: dict[str, Any]) -> str:
    questions = [
        {"id": qid, "marks": marks, "type": "calculation", "answer_points": points}
        for qid, marks, points in leaves
    ]
    return json.dumps({"metadata": _METADATA, "questions": questions})


def _ladder(*rows: dict[str, Any]) -> tuple[str, int, list[dict[str, Any]]]:
    return ("1a", 3, [_point("p1", 3), *rows])


def test_a_clean_ladder_has_no_findings(tmp_path: Path) -> None:
    (tmp_path / "ok.json").write_text(
        _scheme(
            _ladder(
                _point("p2", 2, alt=True, exclusive=True), _point("p3", 1, alt=True, exclusive=True)
            )
        )
    )
    counts, mixed, no_effect = mod.check(tmp_path)
    assert (mixed, no_effect) == ([], [])
    assert (counts["files"], counts["unreadable"]) == (1, 0)
    assert (counts["flagged_leaves"], counts["best_groups"]) == (1, 1)
    assert mod.main(["check", str(tmp_path)]) == 0


def test_mixed_groups_need_a_human_look(tmp_path: Path) -> None:
    unflagged = _ladder(_point("p2", 2, alt=True, exclusive=True), _point("p3", 1, alt=True))
    repeated = (
        "1b",
        3,
        [
            _point("p1", 3),
            _point("p2", 1, alt=True, exclusive=True),
            _point("p3", 1, alt=True, exclusive=True),
        ],
    )
    (tmp_path / "mixed.json").write_text(_scheme(unflagged, repeated))
    counts, mixed, no_effect = mod.check(tmp_path)
    assert counts["unreadable"] == 0
    assert no_effect == []
    assert len(mixed) == 2
    assert "not exclusive" in mixed[0]
    assert "repeat a tariff" in mixed[1]
    assert mod.main(["check", str(tmp_path)]) == 1


def test_flags_with_no_effect_are_reported(tmp_path: Path) -> None:
    lone = ("1a", 1, [_point("p1", 1, exclusive=True)])
    same = ("1b", 1, [_point("p1", 1), _point("p2", 1, alt=True, exclusive=True)])
    (tmp_path / "noop.json").write_text(_scheme(lone, same))
    counts, mixed, no_effect = mod.check(tmp_path)
    assert counts["unreadable"] == 0
    assert mixed == []
    assert len(no_effect) == 2
    assert "no either/or group" in no_effect[0]
    assert "already equals the sum" in no_effect[1]
    assert counts["flagged_leaves"] == 2
