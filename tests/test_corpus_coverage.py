"""The corpus coverage check: green on a full corpus, red for each kind of hole."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

import pytest

from lemely.core.loose_schemas import MarkScheme
from scripts import corpus_coverage as cov
from tests.corpus_fixtures import build_corpus, march_2019, replace_scheme, scheme_bytes

if TYPE_CHECKING:
    from pathlib import Path


def run(corpus: Path, *extra: str) -> int:
    # The fixture corpus is March 2019; 0580's own window starts in 2016.
    args = ["-s", "0580", "--from-year", "2019", "--through", "m19", "--corpus-dir", str(corpus)]
    return cov.main([*args, *extra])


def test_series_rules_follow_decision_120() -> None:
    comps = cov.expected_components("0580", (1, 2, 3, 4), from_year=2019, through="s20")
    by_series: dict[str, set[int]] = {}
    for c in comps:
        by_series.setdefault(c.series, set()).add(c.variant)
    assert by_series == {
        "m19": {2},
        "s19": {1, 2, 3},
        "w19": {1, 2, 3},
        "m20": {2},
        "s20": {1, 2, 3},
    }
    assert len(comps) == 4 * (1 + 3 + 3 + 1 + 3)


LAUNCH_SPECS = ["-s", "0610:1,2,3,4,6", "-s", "5070:1,2,4"]


def test_the_default_from_year_is_each_subjects_first_year() -> None:
    bio = cov.expected_components("0610", (1, 2, 3, 4, 6), through="m26")
    chem = cov.expected_components("5070", (1, 2, 4), through="m26")
    maths = cov.expected_components("0580", (1, 2, 3, 4), through="m26")
    addmaths = cov.expected_components("0606", (1, 2), through="m26")
    # O Level Chemistry starts in 2023 (owner decision 149), sits no Feb/Mar and prints no
    # variant 3: 3 + 3 series of 2 variants.
    assert chem[0].series == "s23"
    assert len(chem) == 3 * 12
    # Biology and Mathematics start in 2016 (T0.3a): 11 Feb/Mar + 10 May/June + 10 Oct/Nov
    # series, 71 components a paper.
    assert bio[0].series == "m16"
    assert maths[0].series == "m16"
    assert len(bio) == 5 * 71
    assert len(maths) == 4 * 71
    # Every other subject keeps 2019: 8 Feb/Mar + 7 May/June + 7 Oct/Nov series.
    assert addmaths[0].series == "m19"
    assert len(addmaths) == 2 * (8 + 3 * 7 + 3 * 7)


def test_an_explicit_from_year_wins_over_the_subjects_first_year() -> None:
    comps = cov.expected_components("0610", (1,), from_year=2019, through="m26")
    assert comps[0].series == "m19"
    assert len(comps) == 8 + 3 * 7 + 3 * 7


def test_the_launch_grid_reports_391_components_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())  # another subject's files: none of ours exist
    assert cov.main([*LAUNCH_SPECS, "--through", "m26", "--corpus-dir", str(corpus)]) == 1
    # 0610 from 2016 (5 papers x 71) and 5070 from 2023 (3 papers x 12).
    assert "391 components, 0 covered, 0 excepted, 391 red" in capsys.readouterr().out


def test_the_launch_grid_from_2019_names_its_own_start(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    args = [*LAUNCH_SPECS, "--through", "m26", "--from-year", "2019", "--corpus-dir", str(corpus)]
    assert cov.main(args) == 1
    # 0610: 5 papers x (8 + 3 x 7 + 3 x 7); 5070: 3 papers x 2 x (7 + 7).
    assert "334 components, 0 covered, 0 excepted, 334 red" in capsys.readouterr().out


def test_subject_spec_names_its_own_papers() -> None:
    assert cov.parse_subject("0580") == ("0580", (1, 2, 3, 4))
    assert cov.parse_subject("5070:1,2") == ("5070", (1, 2))
    assert cov.parse_subject("4MA1") == ("4MA1", (1, 2))
    assert cov.parse_subject("4WM:1") == ("4WM", (1,))
    for bad in ("580", "4XMA1", "WMA11"):
        with pytest.raises(ValueError, match="four-digit"):
            cov.parse_subject(bad)


def variants_by_series(
    code: str, paper: int, *, from_year: int, through: str
) -> dict[str, set[int]]:
    out: dict[str, set[int]] = {}
    for c in cov.expected_components(code, (paper,), from_year=from_year, through=through):
        out.setdefault(c.series, set()).add(c.variant)
    return out


def test_5070_sits_no_feb_mar_and_no_variant_3() -> None:
    got = variants_by_series("5070", 1, from_year=2019, through="w20")
    assert got == {"s19": {1, 2}, "w19": {1, 2}, "s20": {1, 2}, "w20": {1, 2}}


def test_0620_oct_nov_practical_has_no_variant_1_from_2023() -> None:
    p5 = variants_by_series("0620", 5, from_year=2022, through="w23")
    assert p5 == {
        "m22": {2},
        "s22": {1, 2, 3},
        "w22": {1, 2, 3},
        "m23": {2},
        "s23": {1, 2, 3},
        "w23": {2, 3},
    }
    # Only paper 5 is narrowed; the other papers keep variants 1 to 3.
    assert variants_by_series("0620", 6, from_year=2023, through="w23")["w23"] == {1, 2, 3}


@pytest.mark.parametrize("code", ["0610", "0625"])
def test_biology_and_physics_keep_an_oct_nov_paper_51(code: str) -> None:
    assert variants_by_series(code, 5, from_year=2023, through="w25")["w25"] == {1, 2, 3}


@pytest.mark.parametrize("code", ["0610", "0620", "0625"])
def test_may_june_2026_science_mcq_papers_print_a_variant_7(code: str) -> None:
    for paper in (1, 2):
        got = variants_by_series(code, paper, from_year=2025, through="s26")
        assert got["s26"] == {1, 2, 3, 7}
        assert got["s25"] == {1, 2, 3}  # not before 2026
        assert got["m26"] == {2}
    for paper in (3, 4, 5, 6):  # only the multiple-choice papers
        assert variants_by_series(code, paper, from_year=2026, through="s26")["s26"] == {1, 2, 3}
    stems = [c.stem("ms") for c in cov.expected_components(code, (1,), through="s26")]
    assert f"{code}_s26_ms_17" in stems


def test_cambridge_subjects_without_an_entry_keep_decision_120() -> None:
    for code in ("0580", "0606"):
        assert code not in cov.SERIES_BY_SUBJECT
        assert cov.series_rule(code) is cov.CAIE_SERIES


def test_4ma1_series_follow_pearsons_documents() -> None:
    got = variants_by_series("4MA1", 1, from_year=2019, through="w24")
    every, plain = {1, 2, 3, 4}, {1, 2}
    assert got["j19"] == every
    assert got["s19"] == every
    assert got["w19"] == plain
    assert got["w20"] == every  # November 2020 printed R papers
    assert got["w21"] == plain
    assert got["j23"] == every
    assert "j24" not in got  # no January series after January 2023
    assert not any(series.startswith("m") for series in got)  # Pearson sits no Feb/Mar


def test_4wm_has_june_and_november_only() -> None:
    got = variants_by_series("4WM", 2, from_year=2025, through="w25")
    assert got == {"s25": {1, 2, 3, 4}, "w25": {1, 2}}


def test_pearson_stems_carry_the_printed_paper_label() -> None:
    comps = cov.expected_components("4MA1", (1, 2), from_year=2019, through="j19")
    assert [c.stem("ms") for c in comps] == [
        "4MA1_j19_ms_1F",
        "4MA1_j19_ms_1H",
        "4MA1_j19_ms_1FR",
        "4MA1_j19_ms_1HR",
        "4MA1_j19_ms_2F",
        "4MA1_j19_ms_2H",
        "4MA1_j19_ms_2FR",
        "4MA1_j19_ms_2HR",
    ]
    assert comps[0].session == "January"


def test_a_pearson_grid_runs_from_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    args = ["-s", "4MA1", "--from-year", "2023", "--through", "w23", "--corpus-dir", str(corpus)]
    assert cov.main(args) == 1
    out = capsys.readouterr().out
    # j23 and s23: 2 papers x 4; w23: 2 papers x 2.
    assert "20 components, 0 covered, 0 excepted, 20 red" in out
    assert "RED 4MA1_j23_*_1HR:" in out


def test_a_malformed_through_series_is_a_usage_error(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    assert cov.main(["-s", "0580", "--through", "2026", "--corpus-dir", str(corpus)]) == 2


def test_full_corpus_is_green(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    assert run(corpus) == 0
    assert "4 components, 4 covered, 0 excepted, 0 red" in capsys.readouterr().out


def test_deleting_one_scheme_file_turns_it_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    (corpus / "mark-schemes" / "0580_m19_ms_32.json").unlink()
    assert run(corpus) == 1
    out = capsys.readouterr().out
    assert "RED 0580_m19_*_32: ms: unreadable" in out
    assert "3 covered, 0 excepted, 1 red" in out


def test_a_scheme_missing_from_the_manifest_is_red(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    path = corpus / "manifest.json"
    body = json.loads(path.read_text())
    del body["file_sha256"]["0580_m19_ms_22.json"]
    path.write_text(json.dumps(body))
    assert run(corpus) == 1


def test_an_edited_scheme_fails_its_digest(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    target = corpus / "mark-schemes" / "0580_m19_ms_12.json"
    target.write_bytes(target.read_bytes() + b" ")
    assert run(corpus) == 1


def test_a_missing_question_paper_entry_is_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    path = corpus / "question-papers" / "manifest.json"
    body = json.loads(path.read_text())
    body["papers"] = [e for e in body["papers"] if e["filename"] != "0580_m19_qp_42.pdf"]
    path.write_text(json.dumps(body))
    assert run(corpus) == 1
    assert "RED 0580_m19_*_42: qp: not in corpus/question-papers/manifest.json" in (
        capsys.readouterr().out
    )


def test_a_missing_page_count_is_red(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    pages = tmp_path / "lemely" / "data" / "question_paper_pages.json"
    body = json.loads(pages.read_text())
    body["papers"] = body["papers"][1:]
    pages.write_text(json.dumps(body))
    assert run(corpus) == 1


def test_a_scheme_for_another_paper_is_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    # The 0580_m19_ms_22 slot holds the file of paper 4: hash fixed up so only metadata is wrong.
    wrong = (corpus / "mark-schemes" / "0580_m19_ms_42.json").read_bytes()
    (corpus / "mark-schemes" / "0580_m19_ms_22.json").write_bytes(wrong)
    manifest = corpus / "manifest.json"
    body = json.loads(manifest.read_text())
    body["file_sha256"]["0580_m19_ms_22.json"] = hashlib.sha256(wrong).hexdigest()
    manifest.write_text(json.dumps(body))
    assert run(corpus) == 1
    assert "does not match the filename" in capsys.readouterr().out


def test_an_exception_covers_exactly_the_named_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    (corpus / "mark-schemes" / "0580_m19_ms_32.json").unlink()
    exceptions = tmp_path / "exceptions.json"
    exceptions.write_text(
        json.dumps({"exceptions": [{"stem": "0580_m19_ms_32", "reason": "not published"}]})
    )
    assert run(corpus, "--exceptions", str(exceptions)) == 0
    assert "3 covered, 1 excepted, 0 red" in capsys.readouterr().out
    (corpus / "mark-schemes" / "0580_m19_ms_12.json").unlink()
    assert run(corpus, "--exceptions", str(exceptions)) == 1


def test_a_stale_or_unknown_exception_is_an_error(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    for stem in ("0580_m19_ms_32", "0580_m19_ms_99"):
        exceptions = tmp_path / "exceptions.json"
        exceptions.write_text(json.dumps({"exceptions": [{"stem": stem, "reason": "x"}]}))
        assert run(corpus, "--exceptions", str(exceptions)) == 1


def test_an_exception_needs_a_reason(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    exceptions = tmp_path / "exceptions.json"
    exceptions.write_text(json.dumps({"exceptions": [{"stem": "0580_m19_ms_32"}]}))
    assert run(corpus, "--exceptions", str(exceptions)) == 2


def test_the_grid_marks_each_component(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    (corpus / "mark-schemes" / "0580_m19_ms_32.json").unlink()
    run(corpus, "--grid")
    assert "0580 m19  12. 22. 32x 42." in capsys.readouterr().out


def problems_of(tree: dict[str, object]) -> list[str]:
    scheme = MarkScheme.model_validate_json(scheme_bytes("0580", "m19", 1, 2, tree))
    return cov.hierarchy_problems(scheme.questions)


def test_a_well_formed_hierarchy_has_no_problem() -> None:
    tree = {
        "1": {"1a": {"1a_i": None, "1a_ii": {"1a_ii_a": None}}, "1b": {"1b_cont": None}},
        "10": {"10a": None},
        "2": None,
    }
    assert problems_of(tree) == []


@pytest.mark.parametrize(
    ("tree", "expected"),
    [
        # A question filed under the wrong parent: "3" does not extend "2".
        ({"2": {"2a": None, "3": None}}, "'3' under '2' does not extend its id"),
        # "10" is a sibling of "1", not a part of it, even though it starts with it.
        ({"1": {"10": None}}, "'10' under '1' is an unprinted numbered piece"),
        # The same id as its parent is not a part of it.
        ({"2": {"2": None}}, "'2' under '2' does not extend its id"),
        # A part of another part: "7b_i" under "7a".
        ({"7": {"7a": {"7b_i": None}}}, "'7b_i' under '7a' does not extend its id"),
        # A missing container: "17a_i" straight under "17", no "17a".
        ({"17": {"17a_i": None}}, "'17a_i' under '17' skips a container ('a_i')"),
        # An unprinted numbered piece of a part.
        ({"2": {"2b": {"2b_1": None, "2b_2": None}}}, "'2b_1' under '2b' is an unprinted numbered"),
    ],
)
def test_each_hierarchy_fault_is_named(tree: dict[str, object], expected: str) -> None:
    assert any(expected in problem for problem in problems_of(tree))


def test_every_bad_part_is_counted_not_only_the_first() -> None:
    assert len(problems_of({"2": {"3": None, "4": None, "5": None}})) == 3


def test_a_broken_hierarchy_turns_the_component_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    broken = {"1": {"1a_i": None}, "2": {"3": None}}
    replace_scheme(corpus, "0580_m19_ms_22.json", scheme_bytes("0580", "m19", 2, 2, broken))
    assert run(corpus) == 1
    out = capsys.readouterr().out
    assert "RED 0580_m19_*_22: ms hierarchy: 2 bad part(s)" in out
    assert "3 covered, 0 excepted, 1 red" in out


def test_a_clean_nested_scheme_stays_green(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    clean = {"1": {"1a": {"1a_i": None}, "1b": None}, "2": None}
    replace_scheme(corpus, "0580_m19_ms_22.json", scheme_bytes("0580", "m19", 2, 2, clean))
    assert run(corpus) == 0
