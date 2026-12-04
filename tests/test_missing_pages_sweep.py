"""The missing-pages sweep (``scripts/missing_pages_sweep.py``): statistics, rules and the checks'
own sensitivity.

No model call is made. The integration tests use the five recorded 0625/41 reads and the
mark scheme that are committed in the repository, so they run in CI. A page map built
from those reads is circular as evidence about page identity, which is fine here: these
tests pin how the sweep behaves, not what the design is worth.
"""

from __future__ import annotations

import importlib.util
import itertools
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import fitz
import pytest

from lemely.core.loose_schemas import MarkScheme

_SPEC = importlib.util.spec_from_file_location(
    "missing_pages_sweep",
    Path(__file__).resolve().parent.parent / "scripts" / "missing_pages_sweep.py",
)
assert _SPEC is not None and _SPEC.loader is not None
mps = importlib.util.module_from_spec(_SPEC)
sys.modules["missing_pages_sweep"] = mps
_SPEC.loader.exec_module(mps)

_SCHEME_PATH = mps.SCHEMES / "0625_w24_ms_41.json"
_HAVE_DATA = _SCHEME_PATH.exists() and (mps.FIXTURES / "A_run1.json").exists()
needs_data = pytest.mark.skipif(
    not _HAVE_DATA, reason="the committed 0625/41 scheme and reads are missing"
)


# ---- statistics


def test_upper_bound_with_no_events_is_the_rule_of_three() -> None:
    assert mps.upper_bound(0, 100) == pytest.approx(1 - 0.05 ** (1 / 100))
    assert 0.029 < mps.upper_bound(0, 100) < 0.030


def test_upper_bound_with_events_exceeds_the_point_rate_and_is_exact_at_one_of_ten() -> None:
    assert mps.upper_bound(1, 10) == pytest.approx(0.3942, abs=1e-3)
    assert mps.upper_bound(3, 50) > 3 / 50
    assert mps.upper_bound(5, 5) == 1.0


def test_wilson_interval_brackets_the_rate_and_stays_in_range() -> None:
    lo, hi = mps.wilson(0, 20)
    assert lo == 0.0 and 0.15 < hi < 0.17
    lo, hi = mps.wilson(50, 100)
    assert lo < 0.5 < hi and lo > 0.40 and hi < 0.60


def test_seed_is_stable_across_processes() -> None:
    # A fixed digest, not Python's per-process hash: a cell draws the same numbers everywhere.
    assert mps._seed("a", 1, "b") == 177_836_680_366_245
    assert mps._seed("a", 1, "b") != mps._seed("a", 2, "b")


# ---- identity rules


def _total(n: int) -> Any:
    return SimpleNamespace(total=n)


def test_solve_proves_a_page_absent_only_between_neighbours_with_no_unknown_page_between() -> None:
    sc = _total(10)
    gone, full = mps.solve(sc, {0: 1, 1: 2, 2: 5}, 3)
    assert gone == {3, 4, 6, 7, 8, 9, 10}
    assert full == {0: 1, 1: 2, 2: 5}
    # An unknown scan page between the neighbours: nothing is proven, and a forced page is filled.
    gone, full = mps.solve(sc, {0: 1, 2: 4}, 3)
    assert gone == {5, 6, 7, 8, 9, 10}
    assert 1 not in full  # two printed pages, one scan page: identity not forced


def test_consistent_rejects_numbers_that_do_not_increase_by_the_scan_gap() -> None:
    sc = _total(20)
    assert mps.consistent(sc, {0: 1, 1: 2, 4: 9}, 6)
    assert not mps.consistent(sc, {0: 3, 1: 2}, 3)  # backwards
    assert not mps.consistent(sc, {0: 1, 3: 3}, 4)  # printed gap smaller than the scan gap
    assert not mps.consistent(sc, {5: 3}, 6)  # not enough printed pages before it


# ---- the page-map checks, on a synthetic paper


def _paper() -> Any:
    doc = fitz.open()
    for n in range(1, 4):
        page = doc.new_page(width=595, height=842)
        if n > 1:
            page.insert_text((290, 40), str(n), fontsize=10)
    doc[1].insert_text((50, 100), "1", fontsize=10)
    doc[1].insert_text((70, 100), "(a)", fontsize=10)
    doc[2].insert_text((70, 100), "(b)", fontsize=10)
    return doc


def test_printed_number_is_read_from_the_top_centre_and_the_cover_has_none() -> None:
    doc = _paper()
    assert mps.header_number(doc[0]) is None
    assert [mps.header_number(doc[i]) for i in (1, 2)] == [2, 3]


def test_label_check_passes_on_the_right_page_and_fails_on_the_wrong_one() -> None:
    doc = _paper()
    assert mps.label_on_page(doc, 2, "1a")
    assert mps.label_on_page(doc, 3, "1b")
    # The check can go red: a leaf mapped one page off is caught.
    assert not mps.label_on_page(doc, 3, "1a")
    assert not mps.label_on_page(doc, 2, "1b")


# ---- the rule on the recorded reads


def _script() -> Any:
    scheme = MarkScheme.model_validate_json(_SCHEME_PATH.read_text())
    reads = {f"A_run{i}": mps.load_proto(mps.FIXTURES / f"A_run{i}.json") for i in range(1, 6)}
    derived, agree, shaky = mps.derive_map(scheme, list(reads.values()), 19)
    assert agree == 1.0 and not shaky
    page_of = {q: mps.W24_41_PRINT(p - 1) for q, p in derived.items()}
    return mps.Script(
        "0625_w24_41", scheme, mps.leaves_of(scheme), page_of, 20, 19, mps.W24_41_PRINT, reads
    )


@pytest.fixture(scope="module")
def script() -> Any:
    return _script()


@needs_data
def test_with_no_page_absent_the_rule_decides_as_the_gate_does(script: Any) -> None:
    """M2 on the recorded reads: same verdict, read and answers for every ordered pair."""
    ident = {p: script.printed(p) for p in range(script.n)}
    for i, j in itertools.permutations(script.reads, 2):
        ra, _ = script.read(*script.items_for(i, (), ident, (), False, tag=True), script.scheme)
        rb, _ = script.read(*script.items_for(j, (), ident, (), False, tag=True), script.scheme)
        assert mps.decide_current(ra, rb, script.scheme, single=False) == mps.rule_decision(
            mps.rule_empty_absent(script, i, j)
        ), (i, j)


@needs_data
def test_the_rule_releases_a_script_the_gate_holds_when_pages_are_absent(script: Any) -> None:
    drop = (5, 6)
    held = mps.run_today(script, "A_run1", "A_run2", drop, ())
    kept = [p for p in range(script.n) if p not in drop]
    truth = {k: script.printed(p) for k, p in enumerate(kept)}
    rule = mps.run_rule(script, "A_run1", "A_run2", drop, (), truth, r7=False)
    assert held.verdict == "hold" and "G5" in held.why
    assert rule.released and not rule.false_release


@needs_data
def test_r4_is_what_keeps_wrong_text_from_a_released_leaf(script: Any) -> None:
    """The check goes red without R4: page 17 missing, reads 3 and 1, leaf 8b takes its writing."""
    drop = (17,)
    kept = [p for p in range(script.n) if p not in drop]
    truth = {k: script.printed(p) for k, p in enumerate(kept)}
    try:
        mps.RULES["r4"] = False
        off = mps.run_rule(script, "A_run3", "A_run1", drop, (), truth, r7=False)
        mps.RULES["r4"] = True
        on = mps.run_rule(script, "A_run3", "A_run1", drop, (), truth, r7=False)
    finally:
        mps.RULES["r4"] = True
    assert off.released and off.wrong == ["8b"]
    assert on.released and on.wrong == [] and on.edge_unbound > 0


@needs_data
def test_a_wrong_agreed_page_number_is_caught_by_the_cross_check_or_reported_as_a_false_release(
    script: Any,
) -> None:
    """With one number off by one, nearly every trial is held; any release is counted."""
    import random

    cell = mps.Cell(
        "t",
        "run of 2",
        ((8, 9), (9, 10)),
        "bad1+x",
        0,
        False,
        (("A_run1", "A_run2"), ("A_run2", "A_run1")),
        4,
        True,
        (),
    )
    mps.SCRIPTS["t"] = script
    try:
        r = mps.run_cell(cell)
    finally:
        del mps.SCRIPTS["t"]
    c = r["counts"]
    assert c["n"] == 16 and c["pass"] + c["hold"] == 16
    assert c["pass"] < c["n"] / 2  # the cross-check holds most
    assert c.get("false_release", 0) <= c["pass"]
    assert random.Random(0) is not None  # the draw is seeded inside the cell, not here


@needs_data
def test_the_r1_simulation_holds_when_too_few_pages_are_known(script: Any) -> None:
    cell = mps.Cell(
        "t",
        "run of 1",
        ((3,),),
        "r1",
        0,
        False,
        (("A_run1", "A_run2"),),
        5,
        True,
        (("p_err", 0.0), ("p_abs", 0.6), ("rho", 0.0)),
    )
    mps.SCRIPTS["t"] = script
    try:
        r = mps.run_cell(cell)
    finally:
        del mps.SCRIPTS["t"]
    assert r["counts"].get("pass", 0) == 0
    assert set(r["holds"]) <= {"unknown(coverage)", "unknown(order)", "cross"}
    assert r["counts"]["abstained_pages"] > 0


def test_false_placement_count_collapses_repeated_trials(monkeypatch: Any) -> None:
    monkeypatch.setitem(mps.SCRIPTS, "synthetic", SimpleNamespace())
    monkeypatch.setattr(mps, "lost_labels", lambda *args: ())
    monkeypatch.setattr(mps, "trial", lambda *args, **kwargs: mps.Outcome("pass", ["x"], [], []))
    cell = mps.Cell(
        "synthetic", "duplicate", ((1,), (1,), (2,)), "synthetic", 0, False, (("a", "b"),)
    )
    result = mps.run_cell(cell)
    assert result["counts"]["false_release"] == 3
    assert result["false_placements"] == result["placements"] == 2


def test_cell_report_shows_the_funnel_and_both_bounds() -> None:
    row = {
        "script": "s",
        "name": "run of 1",
        "mode": "num+x",
        "lost": 0,
        "r4": True,
        "r7": False,
        "params": {},
        "placements": 18,
        "false_placements": 2,
        "pairs": 20,
        "counts": {"n": 360, "pass": 318, "hold": 42, "abstained_pages": 0},
        "holds": {"G5": 42},
        "r4_to_review": 100,
        "examples": [],
    }
    line = mps.fmt_cell(row)
    assert "360" in line and "318" in line and "{'G5': 42}" in line
    assert "2/18 placements" in line and "n=360" in line
    assert f"{mps.upper_bound(2, 18):.1%}" in line


# ---- where the script finds the main checkout and the question papers


def _linked_worktree(tmp_path: Path, pointer: str) -> tuple[Path, Path]:
    """A main checkout with one linked worktree whose ``.git`` file holds ``pointer``."""
    main = tmp_path / "main"
    (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    worktree = main / ".claude" / "worktrees" / "wt"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text(pointer.format(main=main) + "\n")
    return main, worktree


def test_a_plain_clone_is_its_own_main_checkout(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    assert mps._main_checkout(tmp_path) == tmp_path
    assert mps._main_checkout(tmp_path / "no-git-here") == tmp_path / "no-git-here"


def test_a_worktree_with_an_absolute_gitdir_finds_the_main_checkout(tmp_path: Path) -> None:
    main, worktree = _linked_worktree(tmp_path, "gitdir: {main}/.git/worktrees/wt")
    assert mps._main_checkout(worktree) == main


def test_a_worktree_with_a_relative_gitdir_finds_the_main_checkout_from_any_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ``worktree.useRelativePaths``: the pointer is relative to the ``.git`` file, not the cwd.
    main, worktree = _linked_worktree(tmp_path, "gitdir: ../../../.git/worktrees/wt")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert mps._main_checkout(worktree) == main


@pytest.mark.parametrize(
    "pointer",
    [
        "gitdir: ../.git/modules/sub",  # a submodule
        "gitdir: /srv/repos/separate.git",  # --separate-git-dir
        "gitdir: ../../.git/other/wt",  # under a .git, but not a worktrees entry
        "not a gitdir line",
    ],
)
def test_a_git_file_that_names_no_main_checkout_leaves_the_root_alone(
    tmp_path: Path, pointer: str
) -> None:
    root = tmp_path / "a" / "b" / "c"
    root.mkdir(parents=True)
    (root / ".git").write_text(pointer + "\n")
    assert mps._main_checkout(root) == root


def test_the_map_stage_stops_when_there_are_no_question_papers(tmp_path: Path) -> None:
    # corpus/question-papers commits none: an empty folder must not read as "exact 0 of 0".
    with pytest.raises(FileNotFoundError, match="MPS_QP_ROOT"):
        mps.build_all_maps(tmp_path)
