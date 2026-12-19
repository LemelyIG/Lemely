"""The either/or ladders of the model-parsed (fin4) schemes carry ``exclusive``, as reviewed.

Scope: every file a non-``det`` addition of ``corpus/manifest.json`` lists (the fin4 schemes of
#461). The deterministic (det) schemes are covered by ``tests/test_corpus_compensation_ladders.py``.

``tests/fixtures/exclusive_flags_fin4.json`` is the reviewed selection: one entry per either/or
group whose lower rows reach the group cap, keyed by ``(file, leaf, head point id)``, flagged or
left with the reason read off the printed mark scheme. A ``scoring_rule`` is never written here
(fin4 data is model-parsed and the AI-parse paths strip it): groups whose lower rows really add
(``A4 / C3 / C1 / C1``, ``M1 + M1`` routes, steps that add to the head tariff) are left as they
were and named in the selection with the reason.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lemely.core.point_groups import group_capped_points_total, group_points
from lemely.reference_admin.sources.scheme_corpus import load_manifest, read_scheme

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lemely.core.loose_schemas import MarkScheme, Question

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "corpus" / "manifest.json"
SELECTION: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "exclusive_flags_fin4.json").read_text(encoding="utf-8")
)
FLAGGED = [entry for entry in SELECTION if entry["action"] == "flag"]
LEFT = [entry for entry in SELECTION if entry["action"] == "leave"]
FILES = sorted(
    name
    for addition in json.loads(MANIFEST.read_text(encoding="utf-8"))["additions"]
    if addition["method"] != "det"
    for name in addition["files"]
)

_SCRIPT = ROOT / "scripts" / "check_exclusive_flags.py"
_SPEC = importlib.util.spec_from_file_location("check_exclusive_flags_fin4", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
check_flags = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = check_flags
_SPEC.loader.exec_module(check_flags)


def _scheme(name: str) -> MarkScheme:
    """The corpus file, read through the manifest (so its digest is checked)."""
    return read_scheme(load_manifest(MANIFEST), name)


def _leaves(name: str) -> Iterator[Question]:
    yield from _scheme(name).all_questions_flat()


def _reach_groups(question: Question) -> Iterator[tuple[str, frozenset[int]]]:
    """``(kind, member indexes)`` of each either/or group whose lower rows reach its cap."""
    points = question.answer_points
    keys = group_points(points, total=question.marks, select_count=question.select_count)
    members: dict[str, list[int]] = {}
    for index, (key, _cap) in enumerate(keys):
        if key and key.startswith(("alt:", "best:")):
            members.setdefault(key, []).append(index)
    for key, rows in members.items():
        cap = keys[rows[0]][1] or 0
        top = max(points[i].marks for i in rows)
        lower = [points[i].marks for i in rows if 0 < points[i].marks < top]
        if lower and sum(lower) >= cap:
            yield key.split(":")[0], frozenset(rows)


def _head_id(question: Question, rows: frozenset[int]) -> str:
    """The id of a group's head: its first row (the answer row the alternatives hang off)."""
    return question.answer_points[min(rows)].id


def _subset_scores(
    question: Question, flagged_rows: frozenset[int] = frozenset()
) -> dict[frozenset[int], int]:
    """The leaf score of every awarded-point subset, with ``exclusive`` only on ``flagged_rows``."""
    points = [
        p.model_copy(update={"exclusive": i in flagged_rows})
        for i, p in enumerate(question.answer_points)
    ]
    assert len(points) <= 12
    keys = group_points(points, total=question.marks, select_count=question.select_count)
    scores: dict[frozenset[int], int] = {}
    for size in range(len(points) + 1):
        for subset in itertools.combinations(range(len(points)), size):
            scores[frozenset(subset)] = group_capped_points_total(
                [(points[i].marks, *keys[i]) for i in subset], total=question.marks
            )
    return scores


def test_the_selection_covers_the_expected_files_and_groups() -> None:
    # 45 fin4-offline schemes + the 23 ai_read schemes of launch wave 1 + the 14 of wave 2
    # + the 7 added in wave 3 + the 9 added in wave 4 (theory Biology/Chemistry)
    # + the 100 later 0620 ai_read additions already on develop (s23, w22-m25, extended papers)
    # + the 35 0620 2023+ papers 3 and 5 of ingest batch 1
    # + the 31 0610 2023+ papers 3, 4 and 5 of ingest batch 2.
    # The ai_read schemes join the scope on purpose (no exclusive rows, no unreviewed either/or
    # group reaching its cap), so the selection below is unchanged.
    assert len(FILES) == 264
    assert {entry["file"] for entry in SELECTION} <= set(FILES)
    assert len(SELECTION) == 166
    assert len(FLAGGED) == 138
    assert len(LEFT) == 28
    assert {entry["file"] for entry in LEFT} - {entry["file"] for entry in FLAGGED} == {
        "0580_s20_ms_21.json",
        "0625_s19_ms_41.json",
        "0625_s23_ms_41.json",
        "0625_s26_ms_42.json",
        "0625_s26_ms_43.json",
        "0625_w22_ms_42.json",
        "0625_s21_ms_41.json",
    }
    assert all(entry["reason"] for entry in SELECTION)
    keys = [(entry["file"], entry["question"], entry["head"]) for entry in SELECTION]
    assert len(keys) == len(set(keys))


def test_every_selected_row_carries_the_flag() -> None:
    for name in sorted({entry["file"] for entry in FLAGGED}):
        leaves = {q.id: q for q in _leaves(name)}
        for entry in (e for e in FLAGGED if e["file"] == name):
            points = leaves[entry["question"]].answer_points
            for index, point_id in entry["flagged"]:
                assert points[index].id == point_id, (name, entry["question"], point_id)
                assert points[index].exclusive, (name, entry["question"], point_id)


def test_no_other_row_of_the_twenty_files_is_exclusive() -> None:
    wanted = {
        (entry["file"], entry["question"], index)
        for entry in FLAGGED
        for index, _point_id in entry["flagged"]
    }
    carried = set()
    for name in FILES:
        for question in _leaves(name):
            carried |= {
                (name, question.id, i) for i, p in enumerate(question.answer_points) if p.exclusive
            }
    assert carried == wanted


def test_flagged_groups_are_best_groups_and_left_groups_stay_either_or() -> None:
    for entry in SELECTION:
        question = {q.id: q for q in _leaves(entry["file"])}[entry["question"]]
        members = frozenset(index for index, _pid, _marks in entry["members"])
        kinds = {kind for kind, rows in _reach_groups(question) if rows == members}
        assert kinds == ({"best"} if entry["action"] == "flag" else {"alt"}), (
            entry["file"],
            entry["question"],
        )


def test_every_group_that_reaches_its_cap_has_a_recorded_decision() -> None:
    """Keyed per group, ``(file, leaf, head point id)``: a leaf that gains a second group fails."""
    reviewed = {(e["file"], e["question"], e["head"]) for e in SELECTION}
    found = set()
    for name in FILES:
        for question in _leaves(name):
            found |= {
                (name, question.id, _head_id(question, rows))
                for _kind, rows in _reach_groups(question)
            }
    assert found == reviewed


def test_each_selection_entry_names_its_head_row() -> None:
    for entry in SELECTION:
        question = {q.id: q for q in _leaves(entry["file"])}[entry["question"]]
        members = [index for index, _pid, _marks in entry["members"]]
        assert question.answer_points[members[0]].id == entry["head"], entry
        assert not question.answer_points[members[0]].is_alternative or members[0] == 0


def test_a_flag_pays_the_best_row_and_never_costs_the_answer_row_its_mark() -> None:
    for entry in FLAGGED:
        question = {q.id: q for q in _leaves(entry["file"])}[entry["question"]]
        # One group at a time: a leaf can hold two groups (0625_m23_ms_42 1a), and each is judged
        # alone, with the leaf's other groups left as they were.
        before = _subset_scores(question)
        after = _subset_scores(question, frozenset(index for index, _pid in entry["flagged"]))
        top_tariff = max(marks for _i, _pid, marks in entry["members"])
        tops = {index for index, _pid, marks in entry["members"] if marks == top_tariff}
        for subset, score in after.items():
            where = (entry["file"], entry["question"], sorted(subset))
            assert score <= before[subset], where  # a flag never raises a mark
            if tops & subset:
                assert score == before[subset], where  # the answer row keeps the full mark
        assert any(after[s] < before[s] for s in after), (entry["file"], entry["question"])


def test_a_flag_changes_no_group_cap() -> None:
    for entry in FLAGGED:
        question = {q.id: q for q in _leaves(entry["file"])}[entry["question"]]
        flagged = group_points(
            question.answer_points, total=question.marks, select_count=question.select_count
        )
        plain = group_points(
            [p.model_copy(update={"exclusive": False}) for p in question.answer_points],
            total=question.marks,
            select_count=question.select_count,
        )
        assert [cap for _key, cap in flagged] == [cap for _key, cap in plain]


def test_the_flag_check_script_finds_only_the_reviewed_repeated_tariffs(tmp_path: Path) -> None:
    for name in FILES:
        shutil.copy(ROOT / "corpus" / "mark-schemes" / name, tmp_path / name)
    counts, mixed, no_effect = check_flags.check(tmp_path)
    assert no_effect == []
    assert counts["unreadable"] == 0
    assert counts["best_groups"] == len(FLAGGED)
    assert counts["flagged_leaves"] == len({(e["file"], e["question"]) for e in FLAGGED})
    # Every other finding is a lower-tariff repeat ("M1 or B1" is one either/or): none is an
    # unflagged alternative row, and each repeat was read against the printed scheme.
    assert all("lower rows repeat a tariff" in line for line in mixed)
    repeats = set()
    for line in mixed:
        name, leaf_and_group, _finding = line.split(": ", 2)
        repeats.add((name, leaf_and_group.split()[0]))
    assert repeats == {(e["file"], e["question"]) for e in FLAGGED if e["repeated_lower_tariff"]}


def test_every_fin4_file_still_matches_its_manifest_digest() -> None:
    manifest = load_manifest(MANIFEST)
    for name in FILES:
        read_scheme(manifest, name)  # raises on a digest mismatch
