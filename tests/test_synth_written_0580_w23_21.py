"""Official mark-scheme examples for the November 2023 mathematics paper."""

from scripts.synth_written import award, rubrics

STEM = "0580_w23_21"
# Leaves whose official scheme needs something the engine and renderers cannot express yet.
UNSUPPORTED = {
    "4": (3, "same-leaf follow-through between table cells"),
    "14b": (1, "shaded Venn region"),
    "15": (5, "dashed and solid boundary lines and inequality region"),
}


def test_question_one_awards_the_answer_and_partial_method():
    paper = rubrics.load_rubrics(STEM)
    question = next(leaf for leaf in paper if leaf.leaf_id == "1")
    answer = {"leaf_id": "1", "class": "test", "blocks": [{"region": "answer", "text": "98"}]}
    method = {
        "leaf_id": "1",
        "class": "test",
        "blocks": [{"region": "working", "lines": ["x + 41 + 41 = 180"]}],
    }
    assert award.evaluate(question, answer).official_marks == 2
    assert award.evaluate(question, method).official_marks == 1


def test_unsupported_leaves_are_stubs_with_their_tariff_and_a_named_gap():
    stubs = rubrics.unsupported_leaves(STEM)
    assert {leaf.leaf_id: (leaf.tariff, leaf.reason) for leaf in stubs} == UNSUPPORTED
    assert {leaf.paper_id for leaf in stubs} == {STEM}


def test_unsupported_leaves_never_feed_truth_rows():
    loaded = {leaf.leaf_id for leaf in rubrics.load_rubrics(STEM)}
    assert loaded.isdisjoint(UNSUPPORTED)
    assert {"1", "2a", "22"} <= loaded


def test_every_fidelity_mismatch_names_the_collapsed_partial_marks():
    paper = rubrics.load_rubrics(STEM)
    mismatched = [leaf for leaf in paper if leaf.scheme_fidelity == "mismatch"]
    assert mismatched
    assert all(
        (leaf.fidelity_note or "").startswith("collapsed partial marks:") for leaf in mismatched
    )


def test_supported_and_unsupported_marks_add_up_to_the_paper():
    supported = sum(leaf.tariff for leaf in rubrics.load_rubrics(STEM))
    excluded = sum(leaf.tariff for leaf in rubrics.unsupported_leaves(STEM))
    assert supported + excluded == 70


def test_the_checker_reports_each_stub_and_its_share_of_the_paper(capsys):
    assert rubrics.main(["check", STEM]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"{STEM}: ok",
        "  unsupported 4: 3 marks [table_follow_through] "
        "same-leaf follow-through between table cells",
        "  unsupported 14b: 1 mark [venn_shading] shaded Venn region",
        "  unsupported 15: 5 marks [inequality_region] "
        "dashed and solid boundary lines and inequality region",
        "coverage: 9 of 70 marks unsupported (12.9%) across 1 paper(s)",
        "  inequality_region: 1 leaf, 5 marks (7.1%)",
        "  table_follow_through: 1 leaf, 3 marks (4.3%)",
        "  venn_shading: 1 leaf, 1 mark (1.4%)",
    ]
