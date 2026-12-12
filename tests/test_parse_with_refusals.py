"""``parse_with_refusals``: the rest of a scheme plus the leaves det refused for structure.

The offline AI read (lane L6) reads only the refused leaves and splices them back into
the parsed rest, so the refused leaf must be left out of the tree with its parent kept,
described exactly once, and every other failure must still raise.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from lemely.core.loose_schemas import (
    MarkSchemeMetadata,
    PaperType,
    Question,
    QuestionType,
    SchemeFormat,
)
from lemely.core.loose_schemas import SessionMonth as LooseSessionMonth
from lemely.io.det import parser as det_parser
from lemely.io.det.parser import DeterministicMarkSchemeParser, parse_with_refusals
from lemely.io.det.refusals import StructureRefusal, locate_pages
from lemely.io.det.tables import ExtractedTable, select_tables_with_pages
from lemely.runtime.errors import ParseError, SchemeStructureRefused
from tests.test_bio_chem_schemes import _cell
from tests.test_parsers_det import _fake_page, _fake_pdf

HEAD = ["Question", "Answer", "Marks"]
EACH_SECTION = "\n".join(
    [
        "One mark from each section and any other two marks:",
        "apparatus\nM1 uses a suitable named container",
        "method & measurements\nM2 weighs the container\nM3 adds a sample of B\nM4 heats\n"
        "M5 weighs",
        "accuracy\nM6 heats to constant mass\nM7 repeats and takes an average",
        "calculation\nM8 calculates percentage mass loss",
    ]
)
PLANNING = (
    "either \u2013 reducing sugar method\ntime to colour change\nBenedict's solution\n"
    "OR disappearance of starch method\ntime for iodine colour\niodine solution"
)


def _ids(questions: list[Question]) -> list[str]:
    out: list[str] = []
    for q in questions:
        out.append(q.id)
        out.extend(_ids(q.parts))
    return out


def _parse(rows: list[list[str]]) -> tuple[list[Question], list[StructureRefusal]]:
    refusals: list[StructureRefusal] = []
    questions = DeterministicMarkSchemeParser()._parse_theory_tables(
        [[HEAD, *rows]], refusals=refusals
    )
    return questions, refusals


def test_a_refused_leaf_is_left_out_with_its_parent_and_described_once() -> None:
    questions, refusals = _parse(
        [
            ["1(a)", "first idea ;", "1"],
            ["1(b)", EACH_SECTION, "6"],
            ["1(c)", "last idea ;", "1"],
        ]
    )
    assert _ids(questions) == ["1", "1a", "1c"]
    [refusal] = refusals
    assert (refusal.question_id, refusal.parent_id) == ("1b", "1")
    assert refusal.marks == 6
    assert refusal.question_type is QuestionType.RECALL
    assert refusal.reason == "section_coverage"
    assert "One mark from each section" in refusal.text
    assert "M8 calculates percentage mass loss" in refusal.text
    assert refusal.guidance is None


def test_a_top_level_leaf_is_refused_without_a_parent() -> None:
    questions, refusals = _parse([["4", EACH_SECTION, "6"], ["5", "idea ;", "1"]])
    assert _ids(questions) == ["5"]
    assert [(r.question_id, r.parent_id) for r in refusals] == [("4", None)]


def test_a_parent_whose_only_part_is_refused_is_kept() -> None:
    questions, refusals = _parse([["1(a)", PLANNING, "6"], ["2", "idea ;", "1"]])
    assert _ids(questions) == ["1", "2"]
    assert refusals[0].reason == "planning_routes"


@pytest.mark.parametrize(
    ("text", "marks", "reason"),
    [
        (EACH_SECTION, "6", "section_coverage"),
        (PLANNING, "6", "planning_routes"),
        ("max 2\nidea A ;\nidea B ;\nidea C ;\nidea D ;", "3", "local_max"),
        ("limewater ;\nmilky ;\nOR\nhydrogencarbonate ;", "2", "bare_or"),
        ("any two from:\nfirst ;;\nsecond ;\nthird ;", "2", "multi_mark_pool"),
    ],
)
def test_every_refusal_carries_a_reason_code(text: str, marks: str, reason: str) -> None:
    _, refusals = _parse([["1", text, marks]])
    assert [r.reason for r in refusals] == [reason]


def test_a_refusal_in_the_middle_of_a_leaf_drops_the_rest_of_that_leaf() -> None:
    questions, refusals = _parse(
        [
            ["1(a)", "first idea ;", "1"],
            ["1(b)", "method one", "1"],
            ["", "Alternative approach for the final step", ""],
            ["", "more text that must not become a point", "1"],
            ["1(c)", "last idea ;", "1"],
        ]
    )
    assert _ids(questions) == ["1", "1a", "1c"]
    assert [r.question_id for r in refusals] == ["1b"]
    assert refusals[0].reason == "planning_routes"
    leaf = {q.id: q for q in questions[0].parts}["1c"]
    assert [p.point for p in leaf.answer_points] == ["last idea ;"]


def test_guidance_is_kept_with_the_refusal() -> None:
    parser = DeterministicMarkSchemeParser()
    refusals: list[StructureRefusal] = []
    table = [
        ["Question", "Answer", "Marks", "Guidance"],
        ["1", EACH_SECTION, "6", "accept any order"],
    ]
    parser._parse_theory_tables([table], refusals=refusals)
    assert [r.guidance for r in refusals] == ["accept any order"]


def test_a_failure_that_is_not_about_structure_still_raises() -> None:
    rows = [
        ["1(a)", "white precipitate", "4"],
        ["", "dissolves in excess", ""],
        ["1(b)", "blue", "1"],
    ]
    with pytest.raises(ParseError) as caught:
        _parse(rows)
    assert not isinstance(caught.value, SchemeStructureRefused)


def test_without_a_collector_a_structure_refusal_still_raises() -> None:
    with pytest.raises(SchemeStructureRefused):
        DeterministicMarkSchemeParser()._parse_theory_tables([[HEAD, ["4", EACH_SECTION, "6"]]])


def test_the_reason_survives_the_worker_pipe() -> None:
    import pickle

    error = SchemeStructureRefused("Question 4: sections", reason="section_coverage")
    restored = pickle.loads(pickle.dumps(error))  # noqa: S301 - our own bytes
    assert (str(restored), restored.reason) == ("Question 4: sections", "section_coverage")
    assert SchemeStructureRefused("x").reason == "other"


# --- pages ----------------------------------------------------------------


def _table(*rows: list[str]) -> list[list[str | None]]:
    return [list(HEAD), *[list(r) for r in rows]]


def test_select_tables_with_pages_numbers_each_table_by_its_one_based_page() -> None:
    first = _table(["1", "first answer", "1"], ["", "continuation", "1"])
    second = _table(["2", "second answer", "1"], ["", "continuation", "1"])
    third = _table(["3", "third answer", "1"], ["", "continuation", "1"])
    pdf = _fake_pdf(
        [_fake_page(), _fake_page(), _fake_page(tables=[first]), _fake_page(tables=[second, third])]
    )
    pairs = select_tables_with_pages(pdf, page_start=2, max_mark=40)
    assert [(page, table) for page, table in pairs] == [(3, first), (4, second), (4, third)]


def _cells(*texts: str) -> list[list[str | None]]:
    return [[text, None] for text in texts]


def test_locate_pages_finds_a_leaf_whose_lines_sit_in_separate_rows() -> None:
    tables = [
        (2, _cells("any two from:", "red dye ;")),  # a look-alike leaf on an earlier page
        (4, _cells("any two from:", "lactic acid made ;", "oxygen debt repaid ;")),
        (5, _cells("heart rate rises ;", "next question")),
    ]
    text = "any two from:\nlactic acid made ;\noxygen debt repaid ;\nheart rate rises ;"
    assert locate_pages(text, tables) == (4, 5)


def test_locate_pages_names_one_page_for_a_leaf_inside_one_cell() -> None:
    tables = [
        (3, _cells("first answer here")),
        (6, _cells("one mark from each\nsection and the rest")),
    ]
    assert locate_pages("one mark from each\nsection and the rest", tables) == (6,)


def test_locate_pages_ignores_a_line_that_was_rewritten_and_gives_up_when_none_is_found() -> None:
    tables = [(3, _cells("an unchanged line of the answer"))]
    assert locate_pages("an unchanged line of the answer\nrewritten by the parser", tables) == (3,)
    assert locate_pages("nothing of this is printed", tables) == ()
    assert locate_pages("", tables) == ()


# --- the public function --------------------------------------------------


def _scheme_pdf(
    monkeypatch: pytest.MonkeyPatch, pages: list[MagicMock], subject_code: str = "5070"
) -> Path:
    metadata = MarkSchemeMetadata(
        subject="Chemistry",
        subject_code=subject_code,
        paper_number=4,
        paper_variant=1,
        session_month=LooseSessionMonth.MAY_JUNE,
        session_year=2024,
        paper_type=PaperType.THEORY_EXTENDED,
        maximum_mark=8,
        source_document="5070_s24_ms_41.pdf",
        scheme_format=SchemeFormat.POINT_BASED,
    )
    monkeypatch.setattr(det_parser._meta, "extract_metadata", lambda *a, **k: metadata)
    monkeypatch.setattr(det_parser._gmp, "extract_gmp", lambda *a, **k: None)
    import pdfplumber

    monkeypatch.setattr(pdfplumber, "open", lambda *a, **k: _fake_pdf(pages))
    # 0610 and 5070 rebuild their cells from the page's characters, which a fake page has not:
    # hand them the tables the fake page lists (the rebuild itself: test_det_extraction_bio_chem).
    monkeypatch.setattr(
        det_parser,
        "select_tables_with_emphasis",
        lambda pdf, page_start, max_mark=40: [
            ExtractedTable(page=number, rows=rows)
            for number, rows in select_tables_with_pages(pdf, page_start, max_mark)
        ],
    )
    return Path("5070_s24_ms_41.pdf")


def test_parse_with_refusals_returns_the_rest_the_refused_leaves_and_their_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = [
        _fake_page(),
        _fake_page(),
        _fake_page(tables=[_table(["1", "first idea ;", "1"], ["2", "second idea ;", "1"])]),
        _fake_page(tables=[_table(*_cell("4", EACH_SECTION, "6")[1:])]),
    ]
    path = _scheme_pdf(monkeypatch, pages)
    metadata, questions, refusals = parse_with_refusals(path)
    assert metadata.subject_code == "5070"
    assert _ids(questions) == ["1", "2"]
    [refusal] = refusals
    assert (refusal.question_id, refusal.marks, refusal.reason) == ("4", 6, "section_coverage")
    assert refusal.pages == (4,)


def test_parse_with_refusals_does_not_reconcile_the_total(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2 marks parsed against a printed 8: the refused marks are missing until the splice.
    pages = [
        _fake_page(),
        _fake_page(),
        _fake_page(
            tables=[
                _table(
                    ["1", "first idea ;", "1"],
                    ["2", "second idea ;", "1"],
                    ["4", EACH_SECTION, "6"],
                )
            ]
        ),
    ]
    path = _scheme_pdf(monkeypatch, pages)
    _, questions, refusals = parse_with_refusals(path)
    assert sum(q.marks for q in questions) == 2
    assert [r.question_id for r in refusals] == ["4"]


def test_the_ordinary_parser_still_refuses_the_whole_scheme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = [
        _fake_page(),
        _fake_page(),
        _fake_page(tables=[_table(["1", "first idea ;", "1"], ["4", EACH_SECTION, "6"])]),
    ]
    path = _scheme_pdf(monkeypatch, pages)
    with pytest.raises(SchemeStructureRefused):
        DeterministicMarkSchemeParser()(path)
