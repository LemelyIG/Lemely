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
    with pytest.raises(to_mall.ConvertError, match="complete groups"):
        to_mall.plan_b10(mcq_pool, "dev", manifest.master_seed("dev"), 99, PARAMS)


def test_a_paper_can_have_fallback_groups_and_the_first_one_is_unchanged(
    mcq_pool: pool.Pool,
) -> None:
    master = manifest.master_seed("dev")
    one = to_mall.plan_b10(mcq_pool, "dev", master, 6, PARAMS)
    three = {g.claimed_paper for g in one[:3]}
    only_three = {"eligible": lambda p: p.code in three}
    two = to_mall.plan_b10(mcq_pool, "dev", master, 6, PARAMS, per_paper=2, **only_three)
    counts = {c: [g.claimed_paper for g in two].count(c) for c in three}
    assert counts == dict.fromkeys(three, 2) and len({g.group_id for g in two}) == 6
    with pytest.raises(
        to_mall.ConvertError, match=r"only 6 complete groups \(at most 2 per paper\)"
    ):
        to_mall.plan_b10(mcq_pool, "dev", master, 7, PARAMS, per_paper=2, **only_three)
    # the first group drawn for a paper is the one the one-per-paper plan gives it
    wide = to_mall.plan_b10(mcq_pool, "dev", master, 18, PARAMS, per_paper=2)
    assert {g.group_id for g in one} <= {g.group_id for g in wide}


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


def _shift_key(key: dict[str, str]) -> dict[str, str]:
    return {q: "ABCD"[("ABCD".index(letter) + 1) % 4] for q, letter in key.items()}


def test_marks_are_planned_against_the_key_so_p_correct_is_in_the_drawn_range(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    lo, hi = PARAMS.tier_range("marks.p_correct", "range")
    data = tmp_path / "data"
    summary = _convert(rendered, data, mcq_pool, planned, papers=4)
    for taken in summary["papers"]:
        record = _record(rendered, taken["group_id"])
        key = to_mall.load_key(taken["paper_id"])
        assert record["mcq_keyed"] is True
        assert marks.realised_p_correct(record["mcq_truth"], key) == record["mcq_p_correct"]
        assert lo - 0.02 <= taken["p_correct_realised"] <= hi + 0.02
    rows = _rows(data)
    assert any(r["chosen"] != [r["key"]] for r in rows)  # not a student who copied the key


def test_a_shifted_key_moves_only_the_answers_never_the_structure_or_p_correct(
    rendered: Path, planned: list[manifest.GroupSpec]
) -> None:
    for g in planned:
        record = _record(rendered, g.group_id)
        key = to_mall.load_key(to_mall.stem_of_code(record["group"]["paper"]))
        seed, split = int(g.seed, 16), g.split
        a = marks.plan_truth(seed, split, key=key)
        b = marks.plan_truth(seed, split, key=_shift_key(key))
        assert [(t["status"], t["style"], len(t["chosen"])) for t in a] == [
            (t["status"], t["style"], len(t["chosen"])) for t in b
        ]
        assert marks.realised_p_correct(a, key) == marks.realised_p_correct(b, _shift_key(key))
        assert a != b  # the answers follow the key


def test_converting_against_another_key_is_refused(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    shifted = tmp_path / "ms-shifted"
    shifted.mkdir()
    for g in planned:
        stem = to_mall.stem_of_code(g.claimed_paper)
        scheme = json.loads(to_mall.scheme_path(stem).read_text())
        for q in scheme["questions"]:
            q["mcq_answer"] = _shift_key({"x": q["mcq_answer"]})["x"]
        to_mall.scheme_path(stem, shifted).write_text(json.dumps(scheme))
    with pytest.raises(to_mall.ConvertError, match="not the keyed plan"):
        _convert(rendered, tmp_path / "data", mcq_pool, planned, ms_dir=shifted)


def _record(rendered: Path, group_id: str) -> dict[str, Any]:
    return json.loads((rendered / "dev" / group_id / "group.json").read_text())


def _key_of(record: dict[str, Any]) -> dict[str, str]:
    return to_mall.load_key(to_mall.stem_of_code(record["group"]["paper"]))


def test_truth_that_copies_the_key_or_does_not_replay_from_its_seed_is_refused(
    rendered: Path, planned: list[manifest.GroupSpec]
) -> None:
    record = _record(rendered, planned[0].group_id)
    key = _key_of(record)
    to_mall._check_truth_is_the_keyed_plan(record, key)  # the real thing passes
    copied = copy.deepcopy(record)
    for t in copied["mcq_truth"]:  # a student who circled the key everywhere
        t["chosen"], t["status"], t["style"] = [key[t["q"]]], "single", "circle_letter"
    with pytest.raises(to_mall.ConvertError, match="not the keyed plan"):
        to_mall._check_truth_is_the_keyed_plan(copied, key)
    keyed = copy.deepcopy(record)
    keyed["mcq_truth"][0]["key"] = key["1"]
    with pytest.raises(to_mall.ConvertError, match="carries an answer key"):
        to_mall._check_truth_is_the_keyed_plan(keyed, key)
    nudged = copy.deepcopy(record)
    nudged["mcq_truth"][3]["chosen"] = ["A"] if nudged["mcq_truth"][3]["chosen"] != ["A"] else ["B"]
    with pytest.raises(to_mall.ConvertError, match="not the keyed plan"):
        to_mall._check_truth_is_the_keyed_plan(nudged, key)
    with pytest.raises(to_mall.ConvertError, match="not the keyed plan"):  # another paper's key
        to_mall._check_truth_is_the_keyed_plan(record, _shift_key(key))


def _doctored_plan(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    """Make ``marks.plan_truth`` return a keyed plan ``change`` has bent; key-free stays real."""
    real = marks.plan_truth

    def bent(seed: int, split: str, *, key: Any = None, **kw: Any) -> list[dict[str, Any]]:
        truth = real(seed, split, key=key, **kw)
        if key is not None:
            change(truth, key)
        return truth

    monkeypatch.setattr(to_mall.marks, "plan_truth", bent)


def _wrong_to_other_wrong(truth: list[dict[str, Any]], key: dict[str, str]) -> None:
    """Move a wrong single answer to another wrong letter: a move p(correct) never needs."""
    for t in truth:
        if t["status"] == "single" and t["chosen"] != [key[t["q"]]]:
            others = [c for c in "ABCD" if c not in (key[t["q"]], t["chosen"][0])]
            t["chosen"] = [others[0]]
            return
    raise AssertionError("no wrong single answer to move")


def _status_changed(truth: list[dict[str, Any]], key: dict[str, str]) -> None:
    del key
    truth[0]["status"] = "double" if truth[0]["status"] != "double" else "single"


def _all_correct(truth: list[dict[str, Any]], key: dict[str, str]) -> None:
    for t in truth:
        if len(t["chosen"]) == 1:
            t["chosen"] = [key[t["q"]]]


def _ghost_letter_changed(truth: list[dict[str, Any]], key: dict[str, str]) -> None:
    """Re-letter a ghost without its answer moving: a change p(correct) never needs."""
    del key
    for t in truth:
        if t["status"] == "ghost":
            t["ghost"] = next(c for c in "ABCD" if c not in (*t["chosen"], t["ghost"]))
            return
    raise AssertionError("no ghost question in this plan")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_ghost_letter_changed, "without its answer moving"),
        (_wrong_to_other_wrong, "answers moved"),
        (_status_changed, "beyond its answer"),
        (_all_correct, "outside"),
    ],
)
def test_a_keyed_plan_that_moves_more_than_p_correct_needs_is_refused(
    rendered: Path,
    planned: list[manifest.GroupSpec],
    monkeypatch: pytest.MonkeyPatch,
    change: Any,
    message: str,
) -> None:
    record = _record(rendered, planned[0].group_id)
    key = _key_of(record)
    _doctored_plan(monkeypatch, change)
    record["mcq_truth"] = to_mall.marks.plan_truth(int(record["group"]["seed"], 16), "dev", key=key)
    with pytest.raises(to_mall.ConvertError, match=message):
        to_mall._check_truth_is_the_keyed_plan(record, key)


def test_a_group_rendered_without_a_scheme_is_planned_key_free_and_refused_by_convert(
    mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    out = tmp_path / "unkeyed"
    empty_ms = tmp_path / "no-schemes"
    empty_ms.mkdir()
    group = planned[0]
    build.render_group(group, mcq_pool, PARAMS, out, build.Spend(), scale=SCALE, ms_dir=empty_ms)
    record = _record(out, group.group_id)
    assert record["mcq_keyed"] is False and record["mcq_p_correct"] is None
    assert canonical_json(record["mcq_truth"]) == canonical_json(
        marks.plan_truth(int(group.seed, 16), group.split)
    )
    assert "without the answer key" in (to_mall.ineligible_reason(record, "dev") or "")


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
        (lambda r: r.update(mcq_keyed=False), "without the answer key"),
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


def test_the_first_usable_group_of_a_paper_wins_and_a_fallback_is_skipped(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    root = _copy_tree(rendered, tmp_path / "with-fallback")
    shutil.copytree(root / "dev" / planned[0].group_id, root / "dev" / "b9999")  # same paper again
    order = [planned[0].group_id, "b9999", planned[1].group_id]
    summary = to_mall.convert(root, tmp_path / "data", mcq_pool, split="dev", papers=2, order=order)
    assert [p["group_id"] for p in summary["papers"]] == [planned[0].group_id, planned[1].group_id]
    assert summary["skipped"] == [
        {"group_id": "b9999", "reason": "an earlier group already took this paper"}
    ]


def test_too_few_usable_groups_is_an_error_naming_every_skip(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    with pytest.raises(to_mall.ConvertError, match=r"only 4 usable groups of 4 rendered; 5 wanted"):
        # 5 is within the dev set (8) but more than were rendered
        _convert(rendered, tmp_path / "data", mcq_pool, planned, papers=5)


def test_the_dev_set_is_eight_papers_and_the_held_out_set_fourteen(
    rendered: Path, mcq_pool: pool.Pool, planned: list[manifest.GroupSpec], tmp_path: Path
) -> None:
    assert (to_mall.DEV_PAPERS, to_mall.HELDOUT_PAPERS) == (8, 14)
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
