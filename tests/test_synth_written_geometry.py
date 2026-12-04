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


def _grid_data(region):
    assert region.grid is not None
    return region.grid


def _cells_of(region):
    assert region.cells is not None
    return region.cells


def _grid_page(path, *, labels, skew=0.0):
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "6")
    page.insert_text((90, 60), "Plot the point on the grid.")
    for i in range(41):
        page.draw_line((100 + 6.5 * i, 120), (100 + 6.5 * i, 315))
    for j in range(31):
        page.draw_line((100, 120 + 6.5 * j), (360, 120 + 6.5 * j))
    if labels:
        for value, x in ((0, 100), (20, 230), (40, 360 - skew)):
            page.insert_text((x - 2.8 * len(str(value)), 330), str(value))
        for value, y in ((0, 315), (15, 217.5), (30, 120)):
            page.insert_text((78, y + 3.6), str(value))
    page.insert_text((530, 345), "[2]")
    doc.save(path)


def test_grid_with_printed_axes_gets_pitch_and_data_to_page_transform(tmp_path):
    path = tmp_path / "paper.pdf"
    _grid_page(path, labels=True)
    (leaf,) = locate_leaves(path, {"6": 2})
    assert {region.kind for region in leaf.regions} == {"grid"}
    grid = leaf.regions[0]
    data = _grid_data(grid)
    assert grid.bbox == pytest.approx((100, 120, 360, 315), abs=1.0)
    assert data["pitch_x"] == pytest.approx(6.5, abs=0.1)
    assert data["pitch_y"] == pytest.approx(6.5, abs=0.1)
    assert data["x_axis"]["a"] == pytest.approx(6.5, abs=0.2)
    assert data["x_axis"]["b"] == pytest.approx(100, abs=1.0)
    assert data["y_axis"]["a"] == pytest.approx(-6.5, abs=0.2)
    assert data["y_axis"]["b"] == pytest.approx(315, abs=1.0)


def test_blank_grid_has_no_axes(tmp_path):
    path = tmp_path / "paper.pdf"
    _grid_page(path, labels=False)
    (leaf,) = locate_leaves(path, {"6": 2})
    grid = leaf.regions[0]
    assert grid.kind == "grid"
    data = _grid_data(grid)
    assert data["x_axis"] is None
    assert data["y_axis"] is None


@pytest.mark.parametrize("as_rects", [False, True])
def test_table_cells_and_fillable_flags(tmp_path, as_rects):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "3")
    page.insert_text((90, 60), "Complete the table.")
    xs, ys = [100, 180, 260, 340], [100, 124, 148, 172, 196]
    if as_rects:
        for r in range(4):
            for c in range(3):
                page.draw_rect(fitz.Rect(xs[c], ys[r], xs[c + 1], ys[r + 1]))
    else:
        for y in ys:
            page.draw_line((xs[0], y), (xs[-1], y))
        for x in xs:
            page.draw_line((x, ys[0]), (x, ys[-1]))
    page.insert_text((105, 116), "Trial")
    page.insert_text((185, 116), "Time / s")
    for r, label in enumerate(("1", "2", "3"), start=1):
        page.insert_text((105, ys[r] + 16), label)
    page.insert_text((530, 215), "[3]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"3": 3})
    (table,) = [region for region in leaf.regions if region.kind == "table"]
    cells = _cells_of(table)
    assert len(cells) == 4
    assert all(len(row) == 3 for row in cells)
    assert table.header == ("Trial", "Time / s", "")
    assert cells[0][2].fillable
    assert not cells[1][0].fillable
    assert cells[1][1].fillable
    assert not any(region.kind == "answer" for region in leaf.regions)


def test_diagram_region_only_for_flagged_drawing_leaves(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "7")
    page.insert_text((90, 60), "Draw the normal.")
    page.draw_circle((300, 200), 40)
    page.draw_line((250, 260), (350, 330))
    page.insert_text((530, 350), "[2]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"7": 2}, drawing_leaves={"7"})
    (diagram,) = [region for region in leaf.regions if region.kind == "diagram"]
    assert diagram.bbox == pytest.approx((250, 160, 350, 330), abs=1.5)
    with pytest.raises(GeometryError, match="not flagged"):
        locate_leaves(path, {"7": 2})
    blank = tmp_path / "blank.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "7")
    page.insert_text((530, 350), "[2]")
    doc.save(blank)
    with pytest.raises(GeometryError, match="no vector art"):
        locate_leaves(blank, {"7": 2}, drawing_leaves={"7"})


def test_nonlinear_axis_labels_are_a_hard_failure(tmp_path):
    path = tmp_path / "skewed.pdf"
    _grid_page(path, labels=True, skew=30.0)
    with pytest.raises(GeometryError, match="not linear"):
        locate_leaves(path, {"6": 2})


def test_small_regular_lattice_is_a_table_not_graph_paper(tmp_path):
    path = tmp_path / "small.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "6")
    page.insert_text((90, 60), "Complete the table.")
    for i in range(7):
        page.draw_line((100 + 6.5 * i, 120), (100 + 6.5 * i, 159))
        page.draw_line((100, 120 + 6.5 * i), (139, 120 + 6.5 * i))
    page.insert_text((530, 345), "[2]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"6": 2})
    (table,) = [r for r in leaf.regions if r.kind in {"grid", "table"}]
    assert table.kind == "table"
    assert all(cell.fillable for row in _cells_of(table) for cell in row)
