"""``to_mall``: rendered synthcap groups into the input the B10 harness reads (plan T9).

Free: pure numpy/Pillow/PyMuPDF on a synthetic 40-question paper, no network, no database. The
pool holds copies of one locatable paper under real session names, so the real corpus mark
schemes (``corpus/mark-schemes``) supply the answer keys.
"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.synthcap import build, manifest, marks, pool, to_mall
from scripts.synthcap.common import canonical_json
from scripts.synthcap.mall import run_smoke
from scripts.synthcap.params import Params
from tests.test_synthcap_marks import make_mcq_pdf

PARAMS = Params.load()
SCALE = 0.08
#: Dev sessions that have det-parsed 0625 schemes in the corpus (s19, w19 and s20 are all dev).
SESSIONS = (("s", "19"), ("w", "19"), ("s", "20"))
SESSION_NAME = {("s", "19"): "M/J", ("w", "19"): "O/N", ("s", "20"): "M/J"}


@pytest.fixture(scope="module")
def mcq_pool(tmp_path_factory: pytest.TempPathFactory) -> pool.Pool:
    root = tmp_path_factory.mktemp("to-mall-pool")
    pdf = make_mcq_pdf()
    for letter, year in SESSIONS:
        assert manifest.split_of("0625", SESSION_NAME[(letter, year)], year) == "dev"
        for paper in (1, 2):
            for variant in (1, 2, 3):
                (root / f"0625_{letter}{year}_qp_{paper}{variant}.pdf").write_bytes(pdf)
    return pool.scan_pool([root])


@pytest.fixture(scope="module")
def planned(mcq_pool: pool.Pool) -> list[manifest.GroupSpec]:
    return to_mall.plan_b10(mcq_pool, "dev", manifest.master_seed("dev"), 4, PARAMS)


@pytest.fixture(scope="module")
def rendered(mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path_factory: Any) -> Path:
    out = tmp_path_factory.mktemp("to-mall-render")
    spend = build.Spend()
    for group in planned:
        build.render_group(group, mcq_pool, PARAMS, out, spend, scale=SCALE)
    return out


def _convert(
    rendered: Path,
    out: Path,
    mcq_pool: pool.Pool,
    planned: list[manifest.GroupSpec],
    *,
    papers: int = 2,
    ms_dir: Path = to_mall.MS_DIR,
) -> dict[str, Any]:
    return to_mall.convert(
        rendered, out, mcq_pool, split="dev", papers=papers,
        order=[g.group_id for g in planned], ms_dir=ms_dir,
    )  # fmt: skip


def _copy_tree(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst)
    return dst


def _rows(data: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in (data / "truth.jsonl").read_text().splitlines() if x]


# --------------------------------------------------------------------------------------
# Names and schemes
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "stem", "scheme"),
    [
        ("0625/22/M/J/23", "0625_s23_22", "0625_s23_ms_22.json"),
        ("0625/12/O/N/19", "0625_w19_12", "0625_w19_ms_12.json"),
        ("0625/22/F/M/23", "0625_m23_22", "0625_m23_ms_22.json"),
    ],
)
def test_stems_follow_the_corpus_names(code: str, stem: str, scheme: str) -> None:
    assert to_mall.stem_of_code(code) == stem
    assert to_mall.scheme_path(stem).name == scheme


def test_a_scheme_is_a_forty_question_lettered_key() -> None:
    key = to_mall.load_key("0625_s23_22")
    assert sorted(key, key=int) == [str(i) for i in range(1, 41)] and set(key.values()) <= set(
        "ABCD"
    )
    assert to_mall.has_scheme("0625_s23_22") and not to_mall.has_scheme("0625_s15_11")
    assert not to_mall.has_scheme("0625_s23_32")  # a theory paper has no lettered key


# --------------------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------------------


def test_planned_groups_are_complete_distinct_papers_pinned_against_occlusion(
    planned: list[manifest.GroupSpec],
) -> None:
    assert len(planned) == 4 and len({g.claimed_paper for g in planned}) == 4
    for g in planned:
        assert to_mall.is_complete(g) and g.format == "mcq" and g.split == "dev"
        assert [p.ordinal for p in g.pages] == list(range(1, g.total_pages + 1))
        assert g.pages[0].role == "cover" and {p.role for p in g.pages[1:]} == {"question"}
        assert all(p.scene_pins == to_mall.NO_OCCLUSION for p in g.pages)


def test_planning_is_deterministic_and_asks_for_no_more_than_the_pool_has(
    mcq_pool: pool.Pool, planned: list[manifest.GroupSpec]
) -> None:
    again = to_mall.plan_b10(mcq_pool, "dev", manifest.master_seed("dev"), 4, PARAMS)
    assert [canonical_json(g.record()) for g in again] == [
        canonical_json(g.record()) for g in planned
    ]
    with pytest.raises(to_mall.ConvertError, match="complete groups for distinct papers"):
        to_mall.plan_b10(mcq_pool, "dev", manifest.master_seed("dev"), 99, PARAMS)


def test_a_paper_without_a_scheme_is_never_planned(mcq_pool: pool.Pool, tmp_path: Path) -> None:
    with pytest.raises(to_mall.ConvertError, match="no multiple-choice paper with a mark scheme"):
        to_mall.plan_b10(mcq_pool, "dev", manifest.master_seed("dev"), 1, PARAMS, ms_dir=tmp_path)


def _spec(group: manifest.GroupSpec, **changes: Any) -> manifest.GroupSpec:
    return replace(group, **changes)


def test_is_complete_goes_red_on_every_way_a_pile_can_be_incomplete(
    planned: list[manifest.GroupSpec],
) -> None:
    g = planned[0]
    pages = list(g.pages)
    assert to_mall.is_complete(g)
    assert not to_mall.is_complete(_spec(g, pages=tuple(pages[1:])))  # the cover is missing
    assert not to_mall.is_complete(_spec(g, pages=tuple([*pages[:3], *pages[4:]])))  # a gap
    assert not to_mall.is_complete(_spec(g, pages=tuple([pages[1], pages[0], *pages[2:]])))
    assert not to_mall.is_complete(_spec(g, pages=(*pages, pages[-1])))  # a duplicate photo
    sibling = replace(pages[-1], paper="0625/11/M/J/19")
    assert not to_mall.is_complete(_spec(g, pages=(*pages[:-1], sibling)))  # another paper's page
    assert not to_mall.is_complete(_spec(g, shuffled=True))
    assert not to_mall.is_complete(_spec(g, control="blank_page"))
    assert not to_mall.is_complete(_spec(g, pages_missing=1))
    assert not to_mall.is_complete(_spec(g, format="theory"))


# --------------------------------------------------------------------------------------
# Converting
# --------------------------------------------------------------------------------------


def test_convert_writes_the_scan_untouched_and_a_truth_row_per_question(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    data = tmp_path / "data"
    summary = _convert(rendered, data, mcq_pool, planned)
    assert [p["group_id"] for p in summary["papers"]] == [g.group_id for g in planned[:2]]
    rows = _rows(data)
    assert len(rows) == 80 and summary["questions"] == 80 and summary["skipped"] == []
    for taken in summary["papers"]:
        group_dir = rendered / "dev" / taken["group_id"]
        scan = group_dir / "scan.pdf"
        assert (data / f"{taken['paper_id']}.pdf").read_bytes() == scan.read_bytes()
        assert taken["scan_sha256"] == hashlib.sha256(scan.read_bytes()).hexdigest()
        mine = [r for r in rows if r["paper_id"] == taken["paper_id"]]
        assert [r["question_id"] for r in mine] == [str(i) for i in range(1, 41)]
        record = json.loads((group_dir / "group.json").read_text())
        key = to_mall.load_key(taken["paper_id"])
        for r, t in zip(mine, record["mcq_truth"], strict=True):
            assert (r["chosen"], r["status"], r["style"], r["deleted"]) == (
                t["chosen"], t["status"], t["style"], t["deleted"],
            )  # fmt: skip
            assert r["eliminated"] == t["eliminated"] and r["ghost"] == t["ghost"]
            assert r["key"] == key[r["question_id"]]
            assert 1 <= r["page"] <= record["group"]["total_pages"]
            assert r["tier"] == record["group"]["tier"] == r["profile"]
            assert r["channel"] == record["group"]["channel"] and r["split"] == "dev"
        assert {r["pen"] for r in mine} == {to_mall.pen_of(record["group"]["seed"])}
    assert json.loads((data / "papers.json").read_text())["papers"] == summary["papers"]


def test_a_question_is_on_the_scan_page_that_shows_it(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    data = tmp_path / "data"
    summary = _convert(rendered, data, mcq_pool, planned)
    for taken in summary["papers"]:
        group = next(g for g in planned if g.group_id == taken["group_id"])
        pages_of = to_mall.question_pages(mcq_pool.read(group.claimed_paper))
        for r in (x for x in _rows(data) if x["paper_id"] == taken["paper_id"]):
            # the pile is pages 1..N in order, so a PDF page is its own scan page
            assert r["page"] == pages_of[r["question_id"]]
    assert {r["page"] for r in _rows(data)} > {2}  # several pages carry questions (the fixture)


def test_the_truth_never_saw_the_key(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    data = tmp_path / "data"
    summary = _convert(rendered, data, mcq_pool, planned)
    rows = _rows(data)
    # (1) the chosen options are not the key: a student who copied the key would score 1.0
    for taken in summary["papers"]:
        assert taken["p_correct_realised"] is not None and taken["p_correct_realised"] < 0.6
    assert any(r["chosen"] != [r["key"]] for r in rows)
    # (2) the marks do not depend on the key: a rotated key moves only the key column
    shifted = tmp_path / "ms-shifted"
    shifted.mkdir()
    for taken in summary["papers"]:
        src = to_mall.scheme_path(taken["paper_id"])
        scheme = json.loads(src.read_text())
        for q in scheme["questions"]:
            q["mcq_answer"] = "ABCD"[("ABCD".index(q["mcq_answer"]) + 1) % 4]
        to_mall.scheme_path(taken["paper_id"], shifted).write_text(json.dumps(scheme))
    other = tmp_path / "data-shifted"
    _convert(rendered, other, mcq_pool, planned, ms_dir=shifted)
    moved = _rows(other)
    assert len(moved) == len(rows)
    for a, b in zip(rows, moved, strict=True):
        assert a["chosen"] == b["chosen"] and a["status"] == b["status"] and a["page"] == b["page"]
        assert a["key"] != b["key"]  # only the key moved


def _record(rendered: Path, group_id: str) -> dict[str, Any]:
    return json.loads((rendered / "dev" / group_id / "group.json").read_text())


def test_truth_that_copies_the_key_or_does_not_replay_from_its_seed_is_refused(
    rendered: Path, planned: list[manifest.GroupSpec]
) -> None:
    record = _record(rendered, planned[0].group_id)
    to_mall._check_truth_never_saw_the_key(record)  # the real thing passes
    key = to_mall.load_key(to_mall.stem_of_code(record["group"]["paper"]))
    copied = copy.deepcopy(record)
    for t in copied["mcq_truth"]:  # a student who circled the key everywhere
        t["chosen"], t["status"], t["style"] = [key[t["q"]]], "single", "circle_letter"
    with pytest.raises(to_mall.ConvertError, match="not the key-free plan"):
        to_mall._check_truth_never_saw_the_key(copied)
    keyed = copy.deepcopy(record)
    keyed["mcq_truth"][0]["key"] = key["1"]
    with pytest.raises(to_mall.ConvertError, match="carries an answer key"):
        to_mall._check_truth_never_saw_the_key(keyed)
    nudged = copy.deepcopy(record)
    nudged["mcq_truth"][3]["chosen"] = ["A"] if nudged["mcq_truth"][3]["chosen"] != ["A"] else ["B"]
    with pytest.raises(to_mall.ConvertError, match="not the key-free plan"):
        to_mall._check_truth_never_saw_the_key(nudged)


def test_the_pen_is_the_one_marks_draw_chose(
    mcq_pool: pool.Pool, planned: list[manifest.GroupSpec]
) -> None:
    for g in planned:
        truth = marks.plan_truth(int(g.seed, 16), g.split)
        _, record = marks.draw(mcq_pool.read(g.claimed_paper), truth, int(g.seed, 16))
        assert to_mall.pen_of(g.seed) == record["pen"]


def _damaged(rendered: Path, tmp_path: Path, group_id: str, change: Any) -> Path:
    root = _copy_tree(rendered, tmp_path / "damaged")
    path = root / "dev" / group_id / "group.json"
    record = json.loads(path.read_text())
    change(record)
    path.write_bytes(canonical_json(record))
    return root


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda r: r["group"].update(pages_missing=1), "pages missing"),
        (lambda r: r["group"].update(order_shuffled=True), "pages missing or out of order"),
        (lambda r: r["group"].update(control="blank_page"), "not a plain multiple-choice"),
        (lambda r: r["photos"][2].update(unreadable=True), "photographs [3] are unreadable"),
        (lambda r: r["scans"].append(r["scans"][0]), "over the upload limit"),
        (lambda r: r["group"]["pages"][1].update(role="sibling_page"), "another paper's page"),
        (lambda r: r.update(mcq_truth=None), "no marks truth"),
        (lambda r: r["group"].update(split="heldout"), "split heldout"),
    ],
)
def test_a_group_that_is_not_a_clean_full_submission_is_skipped_with_its_reason(
    rendered: Path,
    mcq_pool: pool.Pool,
    planned: list[manifest.GroupSpec],
    tmp_path: Path,
    change: Any,
    reason: str,
) -> None:
    first = planned[0].group_id
    root = _damaged(rendered, tmp_path, first, change)
    summary = _convert(root, tmp_path / "data", mcq_pool, planned, papers=2)
    assert first not in {p["group_id"] for p in summary["papers"]}
    assert summary["skipped"][0]["group_id"] == first and reason in summary["skipped"][0]["reason"]
    assert len(summary["papers"]) == 2  # the next usable groups were taken instead


def test_too_few_usable_groups_is_an_error_naming_every_skip(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    with pytest.raises(to_mall.ConvertError, match=r"only 4 usable groups of 4 rendered; 5 wanted"):
        # 5 is within the dev set (8) but more than were rendered
        _convert(rendered, tmp_path / "data", mcq_pool, planned, papers=5)


def test_the_dev_set_is_eight_papers_and_the_held_out_set_twenty(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    assert (to_mall.DEV_PAPERS, to_mall.HELDOUT_PAPERS) == (8, 20)
    with pytest.raises(to_mall.ConvertError, match="dev set is 8 papers, not 9"):
        _convert(rendered, tmp_path / "data", mcq_pool, planned, papers=9)


def test_the_converted_data_runs_end_to_end_through_the_harness_in_fake_mode(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    data = tmp_path / "data"
    summary = _convert(rendered, data, mcq_pool, planned, papers=1)
    stem = summary["papers"][0]["paper_id"]
    out = tmp_path / "out"
    argv = ["run", "--mode", "fake", "--data", str(data), "--out", str(out), "--only", stem]
    assert run_smoke.main(argv) == 0
    results = [json.loads(x) for x in (out / "results.jsonl").read_text().splitlines()]
    meta = json.loads((out / "meta.json").read_text())
    assert (
        meta["stopped"] is None and meta["pdf_sha256"][stem] == summary["papers"][0]["scan_sha256"]
    )
    for path in ("legacy", "label"):
        mine = [r for r in results if r["path"] == path]
        assert len(mine) == 40 and {r["paper_id"] for r in mine} == {stem}
        assert {r["channel"] for r in mine} == {summary["papers"][0]["channel"]}
    legacy = [r for r in results if r["path"] == "legacy"]
    assert {r["outcome"] for r in legacy} == {"correct"}  # the fake reads the truth back exactly
    assert run_smoke.main(["report", "--out", str(out)]) == 0
    assert "By capture channel" in (out / "report.md").read_text()
