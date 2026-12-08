"""A small end-to-end generation run, checked against the published ranges and the plan."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from PIL import Image

from scripts.synthcap import build, manifest, pdfwrap, photo, pool
from scripts.synthcap.params import Params
from tests.test_synthcap_channels import estimate_q
from tests.test_synthcap_marks import make_mcq_pdf

PARAMS = Params.load()
SCALE = 0.08
LETTER = {"M/J": "s", "O/N": "w"}


@pytest.fixture(scope="module")
def mcq_pool(tmp_path_factory) -> pool.Pool:
    root = tmp_path_factory.mktemp("e2e-pool")
    pdf = make_mcq_pdf()  # 40 questions, four per page, locatable
    for year in range(15, 26):
        if manifest.split_of("0625", "M/J", f"{year:02d}") != "dev":
            continue
        for series in ("M/J", "O/N"):
            for v in (1, 2, 3):
                (root / f"0625_{LETTER[series]}{year:02d}_qp_2{v}.pdf").write_bytes(pdf)
    return pool.scan_pool([root])


@pytest.fixture(scope="module")
def planned(mcq_pool):
    master = manifest.master_seed("dev")
    groups = manifest.plan_groups(
        mcq_pool, "dev", master, 8, PARAMS, fmt="mcq", eligible=build.mcq_eligible
    )
    controls = manifest.plan_controls(
        mcq_pool, "dev", master, 1, PARAMS, fmt="mcq", eligible=build.mcq_eligible
    )
    return groups, controls


@pytest.fixture(scope="module")
def rendered(mcq_pool, planned, tmp_path_factory):
    out = tmp_path_factory.mktemp("e2e-out")
    spend = build.Spend()
    records = [
        build.render_group(g, mcq_pool, PARAMS, out, spend, scale=SCALE)
        for g in [*planned[0], *planned[1]]
    ]
    return out, records, spend


def _truths(out: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted(out.rglob("*.truth.json"))]


def test_every_photo_has_bytes_truth_and_a_scan_that_returns_them_untouched(rendered) -> None:
    out, records, spend = rendered
    assert spend.written > 0
    for rec in records:
        folder = out / rec["group"]["split"] / rec["group"]["group_id"]
        jpegs = sorted(folder.glob("*.jpg"))
        assert len(jpegs) == len(rec["group"]["pages"]) == len(rec["photos"])
        assert pdfwrap.extract_jpegs((folder / "scan.pdf").read_bytes()) == [
            j.read_bytes() for j in jpegs
        ]
        assert (
            pdfwrap.check_limits(
                [j.read_bytes() for j in jpegs], (folder / "scan.pdf").read_bytes()
            )
            == []
        )
        for jpeg in jpegs:
            truth = json.loads(jpeg.with_suffix(".truth.json").read_text())
            assert (
                truth["schema"] == "synthcap-truth-1"
                and truth["group_id"] == rec["group"]["group_id"]
            )
            assert truth["sha256"] and truth["bytes"] == jpeg.stat().st_size
            assert truth["spec"]["expected"] in {
                "identify",
                "cover",
                "not_claimed",
                "not_in_set",
                "not_exam",
                "sheet",
            }


def test_mcq_groups_carry_the_forty_question_truth_independent_of_any_key(
    rendered, planned
) -> None:
    _, records, _ = rendered
    for rec in records:
        assert rec["mcq_truth"] is not None and len(rec["mcq_truth"]) == 40
        assert {t["q"] for t in rec["mcq_truth"]} == {str(i) for i in range(1, 41)}
        assert all(set(t["chosen"]) <= set("ABCD") for t in rec["mcq_truth"])


def test_photos_match_their_plans_and_the_published_ranges(rendered) -> None:
    out, _, _ = rendered
    truths = _truths(out)
    assert len(truths) > 25
    seen_channels = set()
    for t in truths:
        plan = t["plan"]
        chan = plan["channel"]
        seen_channels.add(chan["name"])
        if plan["camera"] is not None:
            tier = plan["tier"]
            lo, hi = PARAMS.tier_range("camera.noise_sigma", tier)
            assert lo <= plan["camera"]["noise_sigma"] <= hi
            assert (
                abs(plan["camera"]["inplane_deg"])
                <= PARAMS.tier_range("camera.inplane_deg", tier)[1] + 1e-9
            )
            assert t["camera_applied"]["page_width_px"] > 0
        if chan["name"] == "flatbed":
            assert chan["jpeg_q"] == 37 and t["channel_applied"]["paper_grey"] == 252
        elif chan["name"] == "messaging":
            assert 60 <= chan["jpeg_q"] <= 85
        elif chan["name"] == "inapp":
            assert chan["jpeg_q"] == 92 and t["channel_applied"]["passes"] == 2
    assert "native" in seen_channels


def test_jpeg_files_carry_the_planned_quality_and_subsampling(rendered) -> None:
    out, _, _ = rendered
    checked = 0
    for jpeg in sorted(out.rglob("*.jpg"))[:80]:
        truth = json.loads(jpeg.with_suffix(".truth.json").read_text())
        chan = truth["plan"]["channel"]
        with Image.open(io.BytesIO(jpeg.read_bytes())) as im:
            assert estimate_q(im) == chan["jpeg_q"], (jpeg, chan["name"])
            if chan["name"] in ("inapp", "messaging"):
                assert not im.getexif()
        checked += 1
    assert checked >= 20


def test_planted_controls_carry_the_expected_scene_truth(rendered) -> None:
    out, records, _ = rendered
    by = {r["group"]["control"]: r for r in records if r["group"]["control"]}
    assert set(by) == set(manifest.CONTROL_TYPES)

    def truth(control: str) -> dict:
        folder = out / "dev" / by[control]["group"]["group_id"]
        return json.loads((folder / "01.truth.json").read_text())

    cut = truth("footer_cut_off")["scene"]
    if truth("footer_cut_off")["plan"]["scene"] is not None:
        assert "cropped" in cut["unreadable_reasons"] and cut["footer_visible_share"] < 0.7
    thumb = truth("footer_under_thumb")
    if thumb["plan"]["scene"] is not None:
        assert (
            thumb["scene"]["footer_visible_share"] < 0.97
            and thumb["scene"]["finger_area_measured"] > 0
        )
    spread = truth("two_page_spread")
    if spread["plan"]["scene"] is not None:
        assert spread["scene"]["unreadable_reasons"] == ["spread"]
    assert truth("sheet_as_question_page")["spec"]["expected"] == "sheet"
    assert truth("sibling_page_under_claim")["spec"]["expected"] == "not_claimed"
    assert truth("near_foreign_code")["spec"]["expected"] == "not_in_set"
    assert truth("blank_page")["spec"]["kind"] == "blank_page"


def test_rendering_twice_gives_identical_files(mcq_pool, planned, rendered, tmp_path) -> None:
    out, _, _ = rendered
    spend = build.Spend()
    group = planned[0][0]
    again = build.render_group(group, mcq_pool, PARAMS, tmp_path, spend, scale=SCALE)
    first = out / group.split / group.group_id
    second = tmp_path / group.split / group.group_id
    names = sorted(p.name for p in first.iterdir())
    assert names == sorted(p.name for p in second.iterdir())
    for name in names:
        assert (first / name).read_bytes() == (second / name).read_bytes(), name
    assert again["scan_bytes"] == (second / "scan.pdf").stat().st_size


def test_a_full_size_native_photo_respects_lemelys_limits_and_the_published_sizes(mcq_pool) -> None:
    code = sorted(mcq_pool.papers)[0]
    plan = photo.plan_photo(PARAMS, "typical", "native", ("full", 1), scale=1.0)
    w, h = plan.channel.frame_wh
    assert 3264 <= h <= 4608 + 8 and w < h  # the published 8-16 MP class, portrait
    assert w * h <= pdfwrap.MAX_PAGE_PX
    pdf = mcq_pool.read(code)
    dpi = photo.page_dpi(plan, (595.0, 842.0))
    page = photo.render_pdf_page(pdf, 1, dpi)
    result = photo.make_photo(page, plan, PARAMS, ("full", 1))
    assert len(result.data) < pdfwrap.MAX_SCAN_BYTES
    with Image.open(io.BytesIO(result.data)) as im:
        assert im.size in {(w, h), (h, w)}
        assert estimate_q(im) == plan.channel.jpeg_q
    assert pdfwrap.check_limits([result.data], pdfwrap.assemble_pdf([result.data])) == []
    assert result.truth["scene"]["page_visible_share"] > 0 and result.truth["sha256"]


# --- a full-size native group is more than one upload (found by the first real run) ---------


def test_scans_are_split_in_order_so_each_fits_the_upload_limit() -> None:
    assert build.split_scans([10_000_000] * 5) == [[0, 1], [2, 3], [4]]
    assert build.split_scans([100, 200, 300]) == [[0, 1, 2]]
    assert build.split_scans([]) == []
    big = pdfwrap.MAX_SCAN_BYTES
    with pytest.raises(RuntimeError, match="over the upload limit"):
        build.split_scans([100, big])


def test_the_overhead_constants_cover_what_a_real_scan_adds(mcq_pool) -> None:
    jpegs = [_tiny_jpeg(n) for n in range(7)]
    scan = pdfwrap.assemble_pdf(jpegs)
    extra = len(scan) - sum(len(j) for j in jpegs)
    assert extra <= pdfwrap.PDF_OVERHEAD + len(jpegs) * pdfwrap.PDF_PER_PAGE


def _tiny_jpeg(n: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40 + n, 60), (n * 20, 100, 200)).save(buf, format="JPEG")
    return buf.getvalue()


def test_a_group_over_the_limit_is_written_as_several_scans(
    mcq_pool, planned, tmp_path, monkeypatch
) -> None:
    group = planned[0][0]
    monkeypatch.setattr(pdfwrap, "MAX_SCAN_BYTES", 8_000)
    record = build.render_group(group, mcq_pool, PARAMS, tmp_path, build.Spend(), scale=SCALE)
    folder = tmp_path / group.split / group.group_id
    scans = record["scans"]
    assert len(scans) > 1 and scans[0]["file"] == "scan.pdf" and scans[1]["file"] == "scan.2.pdf"
    taken: list[bytes] = []
    for entry in scans:
        data = (folder / entry["file"]).read_bytes()
        assert len(data) <= 8_000 and entry["bytes"] == len(data)
        taken += pdfwrap.extract_jpegs(data)
    assert taken == [p.read_bytes() for p in sorted(folder.glob("*.jpg"))]  # every page, in order
    assert [n for e in scans for n in e["pages"]] == list(range(1, len(group.pages) + 1))
