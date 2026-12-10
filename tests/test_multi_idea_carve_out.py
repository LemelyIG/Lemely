"""0580 and 0625 keep a multi-mark point whole instead of being refused for its ideas.

c6568508 refuses a multi-mark point whose ideas cannot each carry a mark ("any N from" with
no marker between the ideas, a stated cap, a bare OR, a pool idea worth several marks, text
after the last marked idea): a flat point is all or nothing. The published 0580 and 0625
schemes keep each as one point of its tariff, and owner decision 129 keeps that for those two
subjects. The subject profile says so (``keeps_multi_idea_points_whole``), never a list of
paper stems; every other subject, 0606 included, is refused as before. The first three cells
are the real ones of 0625_s21_ms_63 1(a), 0625_w19_ms_53 3(a)(ii) and 0625_m21_ms_62 2(e).
"""

from __future__ import annotations

import pytest

from lemely.io.det import profiles
from lemely.io.det.parser import parse_with_refusals
from lemely.io.det.profiles import SubjectProfile, get_profile
from lemely.runtime.errors import ParseError
from tests.test_parse_with_refusals import EACH_SECTION, PLANNING, _fake_page, _scheme_pdf, _table

ANY_N_NO_MARKER = (
    "any 2 valid precautions e.g:\nrule close\nrule parallel to spring\n"
    "eye perpendicular to reading\nuse set square\nclamp rule"
)
TEXT_AFTER_LAST_IDEA = (
    "any two from:\n\u2022 rule close / parallel to spring ;\n"
    "\u2022 eye perpendicular to reading / use set square ;\n\u2022 clamp rule"
)
ANY_N_CONTROLS = (
    "any 2 suitable control:\nsame volume of water,\nsame initial temperature,\n"
    "same diameter / height of cup,\nsame room temp / named appropriate environmental condition"
)
# (cell text, its tariff, the reason code it is refused with): every Ambiguous reason there is.
CELLS = {
    "any_n_no_marker": (ANY_N_NO_MARKER, 2, "local_max"),
    "text_after_last_idea": (TEXT_AFTER_LAST_IDEA, 2, "other"),
    "any_n_controls": (ANY_N_CONTROLS, 2, "local_max"),
    "stated_cap": ("max 2\nidea A ;\nidea B ;\nidea C ;\nidea D ;", 3, "local_max"),
    "bare_or": ("limewater ;\nmilky ;\nOR\nhydrogencarbonate ;", 2, "bare_or"),
    "multi_mark_pool": ("any two from:\nfirst ;;\nsecond ;\nthird ;", 2, "multi_mark_pool"),
    "two_pools": ("any two from:\nA ;\nB ;\nC ;\nany two from:\nD ;\nE ;\nF ;", 2, "local_max"),
    "each_section": (EACH_SECTION, 6, "section_coverage"),
    "planning": (PLANNING, 6, "planning_routes"),
}
KEPT = ("0580", "0625")
REFUSED = ("0606", "0610", "5070", "0500", "9999")


def _read(monkeypatch: pytest.MonkeyPatch, code: str, *rows: list[str]):
    pages = [
        _fake_page(),
        _fake_page(),
        _fake_page(tables=[_table(["1", "an ordinary idea ;", "1"], *rows)]),
    ]
    return parse_with_refusals(_scheme_pdf(monkeypatch, pages, subject_code=code))


@pytest.mark.parametrize("code", KEPT)
@pytest.mark.parametrize("cell", sorted(CELLS))
def test_0580_and_0625_keep_the_point_whole(
    monkeypatch: pytest.MonkeyPatch, code: str, cell: str
) -> None:
    text, marks, _ = CELLS[cell]
    _, questions, refusals = _read(monkeypatch, code, ["2", text, str(marks)])
    assert refusals == []
    leaf = {q.id: q for q in questions}["2"]
    assert leaf.marks == marks
    assert [(p.marks, p.point) for p in leaf.answer_points] == [(marks, text)]
    assert sum(q.marks for q in questions) == 1 + marks


@pytest.mark.parametrize("code", REFUSED)
@pytest.mark.parametrize("cell", sorted(CELLS))
def test_every_other_subject_is_still_refused(
    monkeypatch: pytest.MonkeyPatch, code: str, cell: str
) -> None:
    text, marks, reason = CELLS[cell]
    _, questions, refusals = _read(monkeypatch, code, ["2", text, str(marks)])
    assert [q.id for q in questions] == ["1"]
    assert [(r.question_id, r.marks, r.reason) for r in refusals] == [("2", marks, reason)]


POOL = "any two from:\nA ;\nB ;\nC ;"


def test_two_pools_in_one_leaf_are_kept_whole_for_0625_and_refused_for_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each cell splits on its own; it is the pair that cannot be capped (the second check)."""
    rows = (["2", POOL, "2"], ["", POOL.replace("A", "D").replace("B", "E"), "2"])
    _, questions, refusals = _read(monkeypatch, "0625", *rows)
    assert refusals == []
    leaf = {q.id: q for q in questions}["2"]
    assert [(p.id, p.marks) for p in leaf.answer_points] == [("p1", 2), ("p2", 2)]
    _, questions, refusals = _read(monkeypatch, "0610", *rows)
    assert [(q.id, r.question_id) for q in questions for r in refusals] == [("1", "2")]


def test_a_failure_that_is_not_about_ideas_still_raises_for_0625(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = (["2", "white precipitate", "4"], ["", "dissolves in excess", ""], ["3", "blue", "1"])
    with pytest.raises(ParseError, match="covers several rows"):
        _read(monkeypatch, "0625", *rows)


def test_the_subject_profile_decides_not_a_list_of_papers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        profiles._REGISTRY,
        "0999",
        SubjectProfile(code="0999", name="A new subject", keeps_multi_idea_points_whole=True),
    )
    text, marks, _ = CELLS["any_n_no_marker"]
    _, _, refusals = _read(monkeypatch, "0999", ["2", text, str(marks)])
    assert refusals == []


def test_the_flag_is_set_on_0580_and_0625_only() -> None:
    codes = (*KEPT, *REFUSED)
    assert {c for c in codes if get_profile(c).keeps_multi_idea_points_whole} == set(KEPT)
