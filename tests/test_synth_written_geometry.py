"""Synthetic PDF geometry must agree with marked scheme leaf IDs and tariffs."""

import fitz
import pytest

from scripts.synth_written.geometry import GeometryError, locate_leaves


def make_pdf(path, tariff=2):
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    labels = [
        ((40, 50), "1"),
        ((65, 65), "(a)"),
        ((90, 80), "(i)"),
        ((530, 110), f"[{tariff}]"),
        ((90, 155), "(ii)"),
        ((530, 185), "[1]"),
        ((65, 230), "(b)"),
        ((530, 260), "[1]"),
    ]
    for point, text in labels:
        page.insert_text(point, text)
    for y in (105, 180, 255):
        page.draw_line((120, y), (480, y))
    doc.save(path)
    doc.close()


def test_detect_roman_subparts_lines_and_mark_tariffs(tmp_path):
    path = tmp_path / "paper.pdf"
    make_pdf(path)
    found = locate_leaves(path, {"1a_i": 2, "1a_ii": 1, "1b": 1})
    assert [leaf.leaf_id for leaf in found] == ["1a_i", "1a_ii", "1b"]
    assert [leaf.tariff for leaf in found] == [2, 1, 1]
    assert all(leaf.regions for leaf in found)


def test_incorrect_tariff_is_rejected(tmp_path):
    path = tmp_path / "paper.pdf"
    make_pdf(path, tariff=3)
    with pytest.raises(GeometryError, match="tariff"):
        locate_leaves(path, {"1a_i": 2, "1a_ii": 1, "1b": 1})


def test_unit_line_prefix_and_working_band(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 50), "2")
    page.insert_text((90, 50), "Calculate the acceleration.")
    page.insert_text((95, 200), "a =")
    page.insert_text((120, 200), "." * 80)
    page.insert_text((380, 200), "m / s2")
    page.insert_text((530, 200), "[3]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"2": 3})
    by_kind = {region.kind: region for region in leaf.regions}
    assert set(by_kind) == {"working", "unit_line"}
    assert by_kind["unit_line"].printed_unit == "m / s2"
    assert by_kind["unit_line"].prefix == "a ="
    working = by_kind["working"].bbox
    assert working[3] - working[1] >= 100
    assert working[3] <= by_kind["unit_line"].lines[0][1]


def test_no_working_region_when_the_gap_is_small(tmp_path):
    path = tmp_path / "paper.pdf"
    make_pdf(path)
    found = locate_leaves(path, {"1a_i": 2, "1a_ii": 1, "1b": 1})
    assert all(region.kind == "answer" for leaf in found for region in leaf.regions)


def test_leaf_continued_on_the_next_page(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    first = doc.new_page(width=600, height=800)
    first.insert_text((40, 700), "3")
    first.draw_line((120, 760), (480, 760))
    second = doc.new_page(width=600, height=800)
    second.draw_line((120, 100), (480, 100))
    second.insert_text((530, 105), "[2]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"3": 2})
    assert leaf.page == 1
    assert leaf.continued_to == 2
    assert {region.page for region in leaf.regions} == {1, 2}


def test_scheme_disagreements_are_hard_failures(tmp_path):
    path = tmp_path / "paper.pdf"
    make_pdf(path)
    with pytest.raises(GeometryError, match="not in the scheme"):
        locate_leaves(path, {"1a_i": 2, "1a_ii": 1})
    with pytest.raises(GeometryError, match="no mark bracket"):
        locate_leaves(path, {"1a_i": 2, "1a_ii": 1, "1b": 1, "9": 4})
