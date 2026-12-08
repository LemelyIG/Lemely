"""Synthetic PDF geometry must agree with marked scheme leaf IDs and tariffs."""

import json

import fitz
import pytest

from scripts.synth_written.geometry import GeometryError, Override, load_overrides, locate_leaves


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


def test_dot_leader_glued_to_a_prefix_and_a_unit_is_still_an_answer_line(tmp_path):
    path = tmp_path / "glued.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "2")
    page.insert_text((90, 60), "Calculate the angle.")
    page.insert_text((95, 200), "x")
    page.insert_text((106, 200), "=" + "." * 60 + "°")
    page.insert_text((530, 200), "[1]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"2": 1})
    (unit_line,) = [region for region in leaf.regions if region.kind == "unit_line"]
    assert unit_line.printed_unit == "°"
    assert unit_line.prefix == "x ="
    assert unit_line.lines[0][0] < 130 < unit_line.lines[0][2]


def test_leader_with_a_long_glued_word_is_not_split(tmp_path):
    path = tmp_path / "word.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "2")
    page.insert_text((90, 60), "Name it.")
    page.insert_text((95, 200), "answer" + "." * 60)
    page.insert_text((530, 200), "[1]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"2": 1})
    assert {region.kind for region in leaf.regions} == {"working"}


def _labelled_grid_page(path, *, x_labels, y_labels, extra_words=()):
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "6")
    page.insert_text((90, 60), "Plot the point on the grid.")
    for i in range(41):
        page.draw_line((100 + 6.5 * i, 120), (100 + 6.5 * i, 315))
    for j in range(31):
        page.draw_line((100, 120 + 6.5 * j), (360, 120 + 6.5 * j))
    for text, x, y in x_labels:
        page.insert_text((x, y), text)
    for text, x, y in y_labels:
        page.insert_text((x, y), text)
    for text, x, y in extra_words:
        page.insert_text((x, y), text)
    page.insert_text((530, 400), "[2]")
    doc.save(path)


def test_thousands_separated_axis_labels_are_read_as_one_tick(tmp_path):
    path = tmp_path / "thousands.pdf"
    _labelled_grid_page(
        path,
        x_labels=[("0", 97, 330), ("20", 223, 330), ("40", 353, 330)],
        y_labels=[("0", 80, 318), ("10 000", 52, 220.5), ("20 000", 52, 123)],
    )
    (leaf,) = locate_leaves(path, {"6": 2})
    axis = _grid_data(leaf.regions[0])["y_axis"]
    assert axis is not None
    assert axis["a"] == pytest.approx(-195 / 20_000, rel=0.05)
    assert axis["b"] == pytest.approx(315, abs=2.0)


def test_axis_title_exponent_is_not_taken_as_an_axis_tick(tmp_path):
    path = tmp_path / "title.pdf"
    _labelled_grid_page(
        path,
        x_labels=[("0", 97, 330), ("20", 223, 330), ("40", 353, 330)],
        y_labels=[("0", 80, 318), ("15", 78, 220), ("30", 78, 123)],
        extra_words=[("1020", 200, 352)],
    )
    (leaf,) = locate_leaves(path, {"6": 2})
    axis = _grid_data(leaf.regions[0])["x_axis"]
    assert axis is not None
    assert axis["a"] == pytest.approx(6.5, abs=0.2)


def test_origin_label_set_off_the_corner_does_not_break_the_axis(tmp_path):
    path = tmp_path / "origin.pdf"
    _labelled_grid_page(
        path,
        x_labels=[("20", 223, 330), ("40", 353, 330)],
        y_labels=[("0", 80, 325), ("10", 78, 253), ("20", 78, 188), ("30", 78, 123)],
    )
    (leaf,) = locate_leaves(path, {"6": 2})
    axis = _grid_data(leaf.regions[0])["y_axis"]
    assert axis is not None
    assert axis["a"] == pytest.approx(-6.5, abs=0.2)
    assert axis["b"] == pytest.approx(315, abs=1.5)


def test_graph_paper_with_a_few_annotations_is_still_a_grid(tmp_path):
    path = tmp_path / "annotated.pdf"
    _labelled_grid_page(
        path,
        x_labels=[("0", 97, 330), ("20", 223, 330), ("40", 353, 330)],
        y_labels=[("0", 80, 318), ("15", 78, 220), ("30", 78, 123)],
        extra_words=[("A", 150, 250), ("B", 200, 200), ("C", 250, 180), ("D", 300, 160)],
    )
    (leaf,) = locate_leaves(path, {"6": 2})
    assert [region.kind for region in leaf.regions] == ["grid"]


def test_fraction_bar_in_the_stem_is_not_vector_art(tmp_path):
    path = tmp_path / "fraction.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "4")
    page.insert_text((90, 60), "Average speed =")
    page.insert_text((200, 52), "distance travelled")
    page.draw_line((200, 56), (300, 56))
    page.insert_text((215, 68), "time taken")
    page.insert_text((530, 230), "[2]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"4": 2})
    assert [region.kind for region in leaf.regions] == ["working"]


def test_a_lone_short_stroke_is_still_vector_art(tmp_path):
    path = tmp_path / "lone.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "4")
    page.insert_text((90, 60), "Mark the point.")
    page.draw_line((200, 150), (260, 150))
    page.insert_text((530, 230), "[1]")
    doc.save(path)
    with pytest.raises(GeometryError, match="not flagged"):
        locate_leaves(path, {"4": 1})


def test_hyphen_leaders_and_two_part_answers_give_one_unit_per_line(tmp_path):
    path = tmp_path / "hyphen.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "2")
    page.insert_text((90, 60), "Find the time taken.")
    page.insert_text((200, 200), "-" * 20)
    page.insert_text((330, 200), "h")
    page.insert_text((350, 200), "-" * 12)
    page.insert_text((440, 200), "min")
    page.insert_text((530, 200), "[1]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"2": 1})
    units = [(r.printed_unit, r.lines[0][0]) for r in leaf.regions if r.kind == "unit_line"]
    assert [unit for unit, _ in units] == ["h", "min"]
    assert units[0][1] < 250 < 330 < units[1][1]


def test_margin_notice_words_do_not_chop_up_the_working_space(tmp_path):
    path = tmp_path / "margin.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "5")
    page.insert_text((90, 60), "Show that the efficiency is 55%.")
    for y in range(110, 330, 22):
        page.insert_text((7, y), "NOT")
        page.insert_text((581, y + 5), "MARGIN")
    page.insert_text((530, 350), "[2]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"5": 2})
    (working,) = [region for region in leaf.regions if region.kind == "working"]
    assert working.bbox[3] - working.bbox[1] > 200
    assert working.bbox[0] > 30


def _art_page(path, *, with_art):
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "7")
    page.insert_text((90, 60), "Shade the Venn region.")
    if with_art:
        page.draw_circle((300, 200), 40)
        page.draw_line((250, 260), (350, 330))
    page.insert_text((530, 350), "[2]")
    doc.save(path)


def test_soft_drawing_leaf_takes_art_when_present_and_never_requires_it(tmp_path):
    drawn, blank = tmp_path / "drawn.pdf", tmp_path / "blank.pdf"
    _art_page(drawn, with_art=True)
    _art_page(blank, with_art=False)
    (leaf,) = locate_leaves(drawn, {"7": 2}, soft_drawing_leaves={"7"})
    assert [region.kind for region in leaf.regions] == ["diagram"]
    (leaf,) = locate_leaves(blank, {"7": 2}, soft_drawing_leaves={"7"})
    assert [region.kind for region in leaf.regions] == ["working"]
    with pytest.raises(GeometryError, match="not flagged"):
        locate_leaves(drawn, {"7": 2})


def test_figure_on_the_first_page_of_a_leaf_with_an_answer_line_on_the_next_is_not_an_error(
    tmp_path,
):
    path = tmp_path / "spread.pdf"
    doc = fitz.open()
    first = doc.new_page(width=600, height=800)
    first.insert_text((40, 60), "1")
    first.insert_text((90, 60), "Record the distance d shown in the figure.")
    first.draw_circle((300, 400), 60)
    first.draw_line((240, 500), (360, 620))
    second = doc.new_page(width=600, height=800)
    second.insert_text((95, 120), "d =")
    second.insert_text((130, 120), "." * 40)
    second.insert_text((530, 120), "[1]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"1": 1})
    assert leaf.continued_to == 2
    assert any(region.kind in {"answer", "unit_line"} for region in leaf.regions)


def test_lettered_parts_nested_under_a_roman_numeral(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    labels = [
        ((40, 50), "4"),
        ((65, 65), "(a)"),
        ((90, 80), "(iii)"),
        ((118, 100), "(a)"),
        ((530, 130), "[3]"),
        ((118, 170), "(b)"),
        ((530, 200), "[4]"),
        ((90, 250), "(iv)"),
        ((530, 280), "[3]"),
        ((65, 330), "(b)"),
        ((530, 360), "[2]"),
    ]
    for point, text in labels:
        page.insert_text(point, text)
    for y in (125, 195, 275, 355):
        page.draw_line((140, y), (480, y))
    doc.save(path)
    found = locate_leaves(path, {"4a_iii_a": 3, "4a_iii_b": 4, "4a_iv": 3, "4b": 2})
    assert [leaf.leaf_id for leaf in found] == ["4a_iii_a", "4a_iii_b", "4a_iv", "4b"]


def test_graph_paper_with_a_few_off_pitch_lines_is_still_a_grid(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "6")
    page.insert_text((90, 60), "Draw the graph.")
    for i in range(41):
        page.draw_line((100 + 5.1 * i, 120), (100 + 5.1 * i, 275))
    for j in range(31):
        page.draw_line((100, 120 + 5.1 * j), (305, 120 + 5.1 * j))
    for i in range(3, 41, 3):  # stray strokes between the grid lines
        page.draw_line((100 + 5.1 * i + 2.1, 120), (100 + 5.1 * i + 2.1, 275))
    page.insert_text((530, 345), "[2]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"6": 2})
    assert {region.kind for region in leaf.regions} == {"grid"}


def test_minus_sign_printed_apart_from_its_axis_label_is_part_of_the_number(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "6")
    for i in range(41):
        page.draw_line((100 + 6.5 * i, 120), (100 + 6.5 * i, 315))
    for j in range(31):
        page.draw_line((100, 120 + 6.5 * j), (360, 120 + 6.5 * j))
    for value, x in ((0, 100), (20, 230), (40, 360)):
        page.insert_text((x - 2.8 * len(str(value)), 330), str(value))
    for text, y in (("15", 120), ("0", 217.5), ("15", 315)):
        page.insert_text((78, y + 3.6), text)
    page.insert_text((72, 315 + 3.6), "-")  # the minus is its own word, 2.3 pt before "15"
    page.insert_text((530, 345), "[2]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"6": 2})
    data = _grid_data(leaf.regions[0])
    assert data["y_axis"]["a"] == pytest.approx(-6.5, abs=0.2)
    assert data["y_axis"]["b"] == pytest.approx(217.5, abs=1.0)


def test_second_bracket_under_one_label_is_a_continuation_leaf(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    for point, text in (
        ((40, 50), "8"),
        ((65, 65), "(c)"),
        ((90, 80), "(iii)"),
        ((530, 130), "[1]"),
        ((530, 210), "[2]"),
    ):
        page.insert_text(point, text)
    for y in (125, 205):
        page.draw_line((140, y), (480, y))
    doc.save(path)
    found = locate_leaves(path, {"8c_iii": 1, "8c_iii+2": 2})
    assert [(leaf.leaf_id, leaf.tariff) for leaf in found] == [("8c_iii", 1), ("8c_iii+2", 2)]
    lines = [ln for region in found[1].regions for ln in region.lines]
    assert [ln[1] for ln in lines] == [pytest.approx(205, abs=1.0)]


def _write_overrides(path, entries):
    path.write_text(json.dumps({"stem": "x", "overrides": entries}))
    return load_overrides(path)


def test_override_without_a_reason_is_refused(tmp_path):
    with pytest.raises(GeometryError, match="no reason"):
        _write_overrides(tmp_path / "x.json", [{"leaf": "1a", "rename": "1a_i"}])
    with pytest.raises(GeometryError, match="not known"):
        _write_overrides(tmp_path / "x.json", [{"leaf": "1a", "reason": "r", "colour": "red"}])
    assert load_overrides(tmp_path / "missing.json") == []


def test_override_renames_and_merges_detected_leaves(tmp_path):
    path = tmp_path / "paper.pdf"
    make_pdf(path)
    overrides = _write_overrides(
        tmp_path / "x.json",
        [
            {"leaf": "1a_i", "reason": "parser folds (ii) into (i)", "merge": ["1a_ii"]},
            {"leaf": "1b", "reason": "scheme calls it 1c", "rename": "1c"},
        ],
    )
    found = locate_leaves(path, {"1a_i": 3, "1c": 1}, overrides=overrides)
    assert [(leaf.leaf_id, leaf.tariff) for leaf in found] == [("1a_i", 3), ("1c", 1)]
    assert len(found[0].regions) >= 2  # the regions of both parts


def test_override_for_a_leaf_that_was_not_detected_is_refused(tmp_path):
    path = tmp_path / "paper.pdf"
    make_pdf(path)
    stale = [Override("9z", "gone", rename="9y")]
    with pytest.raises(GeometryError, match="9z was not detected"):
        locate_leaves(path, {"1a_i": 2, "1a_ii": 1, "1b": 1}, overrides=stale)


def test_override_regions_replace_detected_ones_and_skip_the_art_check(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "5")
    page.insert_text((530, 400), "[2]")
    page.draw_circle((300, 200), 40)  # art with no rule: refused unless the leaf is overridden
    page.draw_rect(fitz.Rect(100, 500, 300, 560))
    doc.save(path)
    with pytest.raises(GeometryError, match="vector art"):
        locate_leaves(path, {"5": 2})
    overrides = _write_overrides(
        tmp_path / "x.json",
        [
            {
                "leaf": "5",
                "reason": "the candidate sketches on the circle",
                "regions": [{"kind": "diagram", "page": 1, "bbox": [260, 160, 340, 240]}],
                "add_regions": [{"kind": "answer", "page": 1, "bbox": [100, 500, 300, 560]}],
                "continued_to": 2,
            }
        ],
    )
    (leaf,) = locate_leaves(path, {"5": 2}, overrides=overrides)
    assert [(r.kind, r.bbox) for r in leaf.regions] == [
        ("diagram", (260, 160, 340, 240)),
        ("answer", (100, 500, 300, 560)),
    ]
    assert leaf.continued_to == 2


def test_override_copies_the_lattice_at_a_point(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "5")
    for r in range(3):
        for c in range(2):
            page.draw_rect(fitz.Rect(100 + 80 * c, 100 + 24 * r, 180 + 80 * c, 124 + 24 * r))
    page.insert_text((40, 300), "6")
    page.insert_text((530, 330), "[2]")
    page.insert_text((530, 190), "[2]")
    doc.save(path)
    overrides = _write_overrides(
        tmp_path / "x.json",
        [
            {
                "leaf": "6",
                "reason": "the table is in the stem of 5",
                "regions": [{"lattice": [1, 150, 110]}],
            }
        ],
    )
    leaves = locate_leaves(path, {"5": 2, "6": 2}, overrides=overrides)
    table = next(leaf for leaf in leaves if leaf.leaf_id == "6").regions[0]
    assert table.kind == "table"
    assert table.cells is not None
    with pytest.raises(GeometryError, match="no lattice"):
        locate_leaves(
            path,
            {"5": 2, "6": 2},
            overrides=[Override("6", "r", regions=({"lattice": [1, 500, 700]},))],
        )


def test_override_grows_a_lattice_region_to_hold_what_is_written_beside_it(tmp_path):
    # Axis labels go outside the graph paper. The region grows to hold them, and the grid keeps
    # its own box so a painter still plots on the paper, not on the margin.
    path = tmp_path / "paper.pdf"
    _grid_page(path, labels=False)
    overrides = _write_overrides(
        tmp_path / "x.json",
        [
            {
                "leaf": "6",
                "reason": "the axis labels are written outside the graph paper",
                "regions": [{"lattice": [1, 200, 200], "grow": [4, 36, 0, 40]}],
            }
        ],
    )
    (leaf,) = locate_leaves(path, {"6": 2}, overrides=overrides)
    (region,) = leaf.regions
    assert region.kind == "grid"
    assert region.bbox == pytest.approx((96, 84, 360, 355), abs=1.0)
    data = _grid_data(region)
    assert data["bbox"] == pytest.approx((100, 120, 360, 315), abs=1.0)
    assert data["columns"] == 40 and data["pitch_x"] == pytest.approx(6.5, abs=0.1)


def test_a_grow_that_is_not_four_margins_is_refused(tmp_path):
    path = tmp_path / "paper.pdf"
    _grid_page(path, labels=False)
    for grow in ([1, 2, 3], [0, 0, 0, -1], "wide"):
        overrides = [Override("6", "r", regions=({"lattice": [1, 200, 200], "grow": grow},))]
        with pytest.raises(GeometryError, match="grow"):
            locate_leaves(path, {"6": 2}, overrides=overrides)


def test_connected_wires_that_close_no_cells_are_art_not_a_table(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "3")
    page.insert_text((90, 60), "Complete the circuit.")
    page.draw_rect(fitz.Rect(100, 100, 300, 250))  # the loop of wire
    page.draw_rect(fitz.Rect(150, 150, 250, 200))  # a branch, joined to the loop by one wire
    page.draw_line((200, 200), (200, 250))
    page.insert_text((530, 300), "[2]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"3": 2}, drawing_leaves={"3"})
    assert [region.kind for region in leaf.regions] == ["diagram"]
    assert leaf.regions[0].bbox == pytest.approx((100, 100, 300, 250), abs=1.0)


def _stem_page(*, tariff_y=420):
    """A page with question 3: a stem line, a dot-leader answer line and the mark bracket."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "3")
    page.insert_text((90, 60), "Describe the sketch in Fig. 3.1.")
    page.insert_text((95, tariff_y), "." * 80)
    page.insert_text((530, tariff_y), "[2]")
    return doc, page


def _vertical_extent(regions, kind):
    return [(r.bbox[1], r.bbox[3]) for r in regions if r.kind == kind]


def test_working_region_keeps_clear_of_vector_art_in_an_unflagged_leaf(tmp_path):
    path = tmp_path / "paper.pdf"
    doc, page = _stem_page()
    page.draw_circle((300, 200), 40)  # a sketch printed in the stem: y 160 to 240
    doc.save(path)
    (leaf,) = locate_leaves(path, {"3": 2})
    assert not any(region.kind == "diagram" for region in leaf.regions)
    (top, bottom) = _vertical_extent(leaf.regions, "working")[0]
    assert top >= 239 or bottom <= 161


def test_working_region_keeps_clear_of_a_raster_image(tmp_path):
    path = tmp_path / "paper.pdf"
    doc, page = _stem_page()
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 60, 40), False)
    pixmap.clear_with(200)
    page.insert_image(fitz.Rect(150, 150, 450, 250), pixmap=pixmap)
    doc.save(path)
    (leaf,) = locate_leaves(path, {"3": 2})
    (top, bottom) = _vertical_extent(leaf.regions, "working")[0]
    assert top >= 249 or bottom <= 151


def test_long_stroke_that_meets_other_strokes_is_a_diagram_edge_not_an_answer_rule(tmp_path):
    path = tmp_path / "paper.pdf"
    doc, page = _stem_page()
    page.draw_line((120, 200), (480, 200))  # the surface line of a pond
    page.draw_line((300, 200), (340, 260))  # a pointer that starts on it
    page.draw_circle((300, 200), 6)
    doc.save(path)
    (leaf,) = locate_leaves(path, {"3": 2})
    rules = [line for region in leaf.regions for line in region.lines]
    assert rules
    assert all(abs(y - 420) < 5 for _x0, y, _x1 in rules)


def test_outline_of_a_printed_box_is_not_an_answer_rule(tmp_path):
    path = tmp_path / "paper.pdf"
    doc, page = _stem_page()
    corners = [(160, 90), (440, 90), (440, 112), (160, 112)]
    for start, end in zip(corners, [*corners[1:], corners[0]], strict=True):
        page.draw_line(start, end)  # a list of numbers printed in a box
    page.insert_text((200, 105), "61   62   63   64")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"3": 2})
    rules = [line for region in leaf.regions for line in region.lines]
    assert rules
    assert all(abs(y - 420) < 5 for _x0, y, _x1 in rules)


def test_isolated_vector_rule_is_still_an_answer_rule(tmp_path):
    path = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "3")
    page.insert_text((90, 60), "State the unit of power.")
    page.draw_line((120, 300), (480, 300))
    page.insert_text((530, 300), "[1]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"3": 1})
    rules = [line for region in leaf.regions for line in region.lines]
    assert [round(y) for _x0, y, _x1 in rules] == [300]


def test_label_of_the_next_rule_on_a_line_is_not_a_printed_unit(tmp_path):
    path = tmp_path / "two_rules.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "2")
    page.insert_text((90, 60), "Solve the equation.")
    page.insert_text((95, 200), "x =")
    page.insert_text((116, 200), "." * 30)
    page.insert_text((225, 200), "or x =")
    page.insert_text((262, 200), "." * 30)
    page.insert_text((530, 200), "[2]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"2": 2})
    answers = sorted((r for r in leaf.regions if r.kind != "working"), key=lambda r: r.bbox[0])
    assert [r.kind for r in answers] == ["answer", "answer"]
    assert [r.prefix for r in answers] == ["x =", "x ="]


def test_closing_brace_after_a_rule_is_not_a_printed_unit(tmp_path):
    path = tmp_path / "set.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((40, 60), "2")
    page.insert_text((90, 60), "Find the range.")
    page.insert_text((300, 200), "{")
    page.insert_text((312, 200), "." * 40)
    page.insert_text((440, 200), "}")
    page.insert_text((530, 200), "[2]")
    doc.save(path)
    (leaf,) = locate_leaves(path, {"2": 2})
    answers = [region for region in leaf.regions if region.kind != "working"]
    assert [(r.kind, r.printed_unit) for r in answers] == [("answer", None)]
