"""Rubric loading and the per-paper checks that make every truth mark defensible.

A paper's rubric file is checked against its parsed scheme: the same leaves, the same
tariffs, a total that equals the paper, point ids that line up, and values that the
rubric's own ``compute`` reproduces.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
import yaml

from scripts.synth_written import rubrics, schemes

if TYPE_CHECKING:
    from pathlib import Path

STEM = "0625_s23_42"


def _point(pid: str, marks: int, kind: str | None = None) -> dict[str, Any]:
    return {"id": pid, "point": f"text of {pid}", "marks": marks, "math_mark_type": kind}


def _scheme(*leaves: schemes.ParsedLeaf, total: int | None = None) -> schemes.ParsedScheme:
    return schemes.ParsedScheme(
        STEM, total if total is not None else sum(leaf.marks for leaf in leaves), "0" * 64, leaves
    )


def _parsed() -> schemes.ParsedScheme:
    return _scheme(
        schemes.ParsedLeaf("1a", 2, (_point("p1", 1, "B"), _point("p2", 1, "B"))),
        schemes.ParsedLeaf("2b", 2, (_point("p1", 1), _point("p2", 1))),
        schemes.ParsedLeaf("3", 1, (_point("p1", 1, "B"),)),
    )


def _text_leaf() -> dict[str, Any]:
    return {
        "leaf_id": "1a",
        "tariff": 2,
        "answer_type": "text",
        "scheme_fidelity": "clean",
        "points": [
            {"id": "p1", "kind": "B", "value": 1, "evidence_any": ["no resultant force"]},
            {"id": "p2", "kind": "B", "value": 1, "evidence_any": ["no resultant moment"]},
        ],
    }


def _calc_leaf() -> dict[str, Any]:
    return {
        "leaf_id": "2b",
        "tariff": 2,
        "answer_type": "numeric_unit",
        "scheme_fidelity": "clean",
        "inputs": {"m": 0.16, "v": 18, "t": 0.12},
        "compute": "m*v/t",
        "points": [
            {
                "id": "p1",
                "kind": "A",
                "value": 2,
                "standalone": True,
                "implies": ["p2"],
                "target": {
                    "quantity": "force",
                    "value": 24,
                    "tol_abs": 0.5,
                    "unit": "N",
                    "unit_required": True,
                    "unit_aliases": ["newtons", "newton"],
                },
            },
            {"id": "p2", "kind": "C", "value": 1, "evidence_any": ["F = m a", "F t = m v"]},
        ],
    }


def _one_mark_leaf() -> dict[str, Any]:
    return {
        "leaf_id": "3",
        "tariff": 1,
        "answer_type": "short_text",
        "scheme_fidelity": "clean",
        "points": [{"id": "p1", "kind": "B", "value": 1, "evidence_any": ["gravity"]}],
    }


def _paper(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "paper_id": STEM,
        "leaves": [_text_leaf(), _calc_leaf(), _one_mark_leaf()],
    }
    data.update(changes)
    return data


def _check(tmp_path: Path, data: dict[str, Any], scheme: schemes.ParsedScheme | None = None):
    (tmp_path / f"{STEM}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True))
    return rubrics.check_paper(STEM, data_dir=tmp_path, scheme=scheme or _parsed())


def _leaf_of(data: dict[str, Any], leaf_id: str) -> dict[str, Any]:
    return next(leaf for leaf in data["leaves"] if leaf["leaf_id"] == leaf_id)


def test_a_well_formed_paper_has_no_problems(tmp_path):
    assert _check(tmp_path, _paper()) == []


def test_load_rubrics_injects_the_parsed_scheme_into_each_leaf(tmp_path):
    (tmp_path / f"{STEM}.yaml").write_text(yaml.safe_dump(_paper(), allow_unicode=True))
    loaded = rubrics.load_rubrics(STEM, data_dir=tmp_path, scheme=_parsed())
    assert [r.leaf_id for r in loaded] == ["1a", "2b", "3"]
    two_b = loaded[1]
    assert two_b.parsed_scheme is not None
    assert two_b.parsed_scheme.marks == 2
    assert [p.id for p in two_b.parsed_scheme.answer_points] == ["p1", "p2"]


def test_load_rubrics_refuses_a_paper_with_problems(tmp_path):
    data = _paper()
    _leaf_of(data, "3")["tariff"] = 2
    (tmp_path / f"{STEM}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True))
    with pytest.raises(rubrics.RubricError, match="tariff"):
        rubrics.load_rubrics(STEM, data_dir=tmp_path, scheme=_parsed())


def test_a_missing_rubric_file_is_a_problem(tmp_path):
    problems = rubrics.check_paper(STEM, data_dir=tmp_path, scheme=_parsed())
    assert len(problems) == 1
    assert "no rubric file" in problems[0]


def test_the_paper_id_must_match_the_stem(tmp_path):
    assert any(
        p.startswith(STEM) and "paper_id" in p
        for p in _check(tmp_path, _paper(paper_id="0625_w24_42"))
    )


def test_a_scheme_leaf_with_no_rubric_is_a_problem(tmp_path):
    data = _paper(leaves=[_text_leaf(), _calc_leaf()])
    problems = _check(tmp_path, data)
    assert any(p.startswith("3:") and "no rubric" in p for p in problems)


def test_a_rubric_for_a_leaf_the_scheme_lacks_is_a_problem(tmp_path):
    extra = {**_one_mark_leaf(), "leaf_id": "4"}
    problems = _check(tmp_path, _paper(leaves=[*_paper()["leaves"], extra]))
    assert any(p.startswith("4:") and "not in the parsed scheme" in p for p in problems)


def test_a_repeated_leaf_is_a_problem(tmp_path):
    problems = _check(tmp_path, _paper(leaves=[*_paper()["leaves"], _one_mark_leaf()]))
    assert any("twice" in p for p in problems)


def test_a_tariff_that_differs_from_the_parsed_leaf_is_a_problem(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["tariff"] = 2
    leaf["points"][0]["value"] = 2
    assert any(p.startswith("3:") and "tariff 2 differs" in p for p in _check(tmp_path, data))


def test_the_tariffs_must_add_up_to_the_paper_total(tmp_path):
    problems = _check(tmp_path, _paper(), _scheme(*_parsed().leaves, total=6))
    assert any("total" in p and "6" in p for p in problems)


def test_a_wrong_typed_answer_is_caught_by_the_leafs_compute(tmp_path):
    data = _paper()
    _leaf_of(data, "2b")["points"][0]["target"]["value"] = 28  # 0.16 * 18 / 0.12 is 24
    problems = _check(tmp_path, data)
    assert any(p.startswith("2b:") and "does not match computed" in p for p in problems)


def test_a_leaf_that_breaks_the_rubric_model_names_the_leaf(tmp_path):
    data = _paper()
    del _leaf_of(data, "1a")["points"][0]["evidence_any"]
    problems = _check(tmp_path, data)
    assert any(p.startswith("1a:") for p in problems)


def test_parsed_scheme_is_injected_never_written_by_hand(tmp_path):
    data = _paper()
    _leaf_of(data, "3")["parsed_scheme"] = {"marks": 1, "answer_points": []}
    assert any("parsed_scheme" in p and "injected" in p for p in _check(tmp_path, data))


def test_an_unverified_fidelity_is_a_problem(tmp_path):
    data = _paper()
    del _leaf_of(data, "3")["scheme_fidelity"]
    assert any(p.startswith("3:") and "scheme_fidelity" in p for p in _check(tmp_path, data))


def test_a_clean_label_on_a_leaf_with_a_point_the_scheme_lacks_is_refused(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["points"][0]["id"] = "p9"
    assert any(p.startswith("3:") and "p9" in p for p in _check(tmp_path, data))


def test_a_genuine_mismatch_is_accepted_with_its_note(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["points"][0]["id"] = "p9"
    leaf["scheme_fidelity"] = "mismatch"
    leaf["fidelity_note"] = "the official point is missing from the parsed scheme"
    assert _check(tmp_path, data) == []


def test_a_mismatch_label_on_a_clean_leaf_is_refused(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "1a")
    leaf["scheme_fidelity"] = "mismatch"
    leaf["fidelity_note"] = "no real difference"
    assert any(p.startswith("1a:") and "consistent" in p for p in _check(tmp_path, data))


def test_a_mismatch_without_a_note_is_refused(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["points"][0]["id"] = "p9"
    leaf["scheme_fidelity"] = "mismatch"
    assert any(p.startswith("3:") and "fidelity_note" in p for p in _check(tmp_path, data))


def test_an_unknown_answer_type_is_a_problem(tmp_path):
    data = _paper()
    _leaf_of(data, "3")["answer_type"] = "essay"
    assert any(
        p.startswith("3:") and "answer_type" in p and "essay" in p for p in _check(tmp_path, data)
    )


def test_a_missing_answer_type_is_a_problem(tmp_path):
    data = _paper()
    del _leaf_of(data, "3")["answer_type"]
    assert any(
        p.startswith("3:") and "answer_type is required" in p for p in _check(tmp_path, data)
    )


def test_a_follow_through_must_name_a_leaf_of_the_paper(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "2b")
    leaf["ft_from"] = {"leaf": "9z", "symbol": "v"}
    leaf["ft_guard"] = "v > 0"
    assert any(
        "ft_from" in p and "9z" in p and "not in the paper" in p for p in _check(tmp_path, data)
    )


def test_a_follow_through_cannot_name_its_own_leaf(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "2b")
    leaf["ft_from"] = {"leaf": "2b", "symbol": "v"}
    leaf["ft_guard"] = "v > 0"
    assert any(
        p.startswith("2b:") and "ft_from" in p and "itself" in p for p in _check(tmp_path, data)
    )


def test_a_follow_through_must_name_an_earlier_leaf(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "2b")
    leaf["ft_from"] = {"leaf": "3", "symbol": "v"}
    leaf["ft_guard"] = "v > 0"
    assert any(
        p.startswith("2b:") and "ft_from" in p and "earlier" in p for p in _check(tmp_path, data)
    )


def test_a_follow_through_on_an_earlier_leaf_is_accepted(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "2b")
    leaf["ft_from"] = {"leaf": "1a", "symbol": "v"}
    leaf["ft_guard"] = "v > 0"
    assert _check(tmp_path, data) == []


def test_an_unknown_criterion_measure_is_a_problem(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["answer_type"] = "drawing"
    leaf["points"] = [
        {"id": "p1", "kind": "B", "value": 1, "criteria": [{"measure": "prettiness", "min": 1}]}
    ]
    assert any(p.startswith("3:") and "prettiness" in p for p in _check(tmp_path, data))


def test_a_known_criterion_measure_is_accepted(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["answer_type"] = "drawing"
    leaf["points"] = [
        {
            "id": "p1",
            "kind": "B",
            "value": 1,
            "criteria": [{"measure": "angle_to_surface_deg", "min": 88, "max": 92}],
        }
    ]
    assert _check(tmp_path, data) == []


def test_a_unit_with_standard_spellings_needs_aliases(tmp_path):
    data = _paper()
    _leaf_of(data, "2b")["points"][0]["target"]["unit_aliases"] = []
    problems = _check(tmp_path, data)
    assert any(p.startswith("2b:") and "unit_aliases" in p and "N" in p for p in problems)


def test_a_unit_without_a_standard_table_entry_needs_no_aliases(tmp_path):
    data = _paper()
    target = _leaf_of(data, "2b")["points"][0]["target"]
    target["unit"] = "widgets"
    target["unit_aliases"] = []
    assert _check(tmp_path, data) == []


def test_every_problem_is_reported_not_just_the_first(tmp_path):
    data = _paper()
    _leaf_of(data, "3")["answer_type"] = "essay"
    _leaf_of(data, "2b")["points"][0]["target"]["value"] = 28
    del _leaf_of(data, "1a")["points"][0]["evidence_any"]
    assert len(_check(tmp_path, data)) >= 3


@pytest.mark.parametrize("stem", schemes.PAPERS)
def test_each_authored_paper_checks_clean_against_its_parsed_scheme(stem):
    if not (rubrics.DATA_DIR / f"{stem}.yaml").exists():
        pytest.skip("not authored yet")
    assert rubrics.check_paper(stem) == []
