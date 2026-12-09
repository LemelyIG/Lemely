"""The fin4 post-processing: canonical ids, duplicate rule, leaf totals, flag-only verifier.

Fixtures under ``tests/fixtures/fin4/post`` are reduced replies of published CAIE mark schemes from
the haiku-iter runs (see ``manifest.json`` there for source arm, paper and SHA-256). Each check was
proven able to fail: skipping the id canonicalisation, skipping the duplicate rule, or applying a
verifier suggestion each turns a named test below red.
"""

from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from lemely.core.loose_schemas import MarkScheme
from lemely.io.scheme_parse_post import (
    NORMALIZATION_VERSION,
    VERIFIER_SYSTEM_PROMPT,
    LeafSuggestion,
    SchemeNormalizationError,
    VerificationOutcome,
    VerificationReport,
    diagnose_totals,
    leaf_marks,
    normalize_scheme,
    normalize_scheme_detailed,
    parse_verifier_reply,
    printed_maximum_from_text,
    scheme_total,
    verifier_user_prompt,
)

FIXTURES = Path(__file__).parent / "fixtures" / "fin4" / "post"
MANIFEST: dict[str, dict[str, Any]] = json.loads((FIXTURES / "manifest.json").read_text())[
    "fixtures"
]


def raw(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def load(name: str) -> MarkScheme:
    return MarkScheme.model_validate(raw(name))


METADATA = raw("roman_0606_w19_12.json")["metadata"]


def node(
    qid: str,
    marks: int = 1,
    *,
    parent: str | None = None,
    parts: list[dict[str, Any]] | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"id": qid, "marks": marks, "type": "recall"}
    if parent is not None:
        out["parent_id"] = parent
    if parts:
        out["parts"] = parts
    elif marks:
        out["answer_points"] = [{"id": "p1", "point": text or f"point {qid}", "marks": marks}]
    return out


def make(*questions: dict[str, Any]) -> MarkScheme:
    return MarkScheme.model_validate({"metadata": METADATA, "questions": list(questions)})


def ids(scheme: MarkScheme) -> list[str]:
    return [q.id for q in scheme.all_questions_flat()]


def parent_of(scheme: MarkScheme, qid: str) -> str | None:
    found = scheme.get_question_by_id(qid)
    assert found is not None, qid
    return found.parent_id


class TestTotals:
    def test_nested_and_flat_leaves_are_counted_once_each(self) -> None:
        scheme = make(
            node("1", 0, parts=[node("1a", 2, parent="1")]),
            node("2", 0),
            node("2a", 3, parent="2"),
        )
        assert scheme_total(scheme) == 5
        assert leaf_marks(scheme) == {"1a": 2, "2a": 3}

    def test_a_container_with_marks_is_not_a_leaf(self) -> None:
        scheme = make(node("3", 4, parts=[node("3a", 2, parent="3"), node("3b", 2, parent="3")]))
        assert scheme_total(scheme) == 4

    def test_a_continuation_row_adds_to_its_leaf(self) -> None:
        scheme = make(
            node("1", 0, parts=[node("1a", 2, parent="1"), node("1a_cont", 1, parent="1")])
        )
        assert leaf_marks(scheme) == {"1a": 3}
        assert scheme_total(scheme) == 3

    def test_totals_of_the_stored_runs(self) -> None:
        assert (
            scheme_total(load("conflict_0606_w24_22.json")) == 86
        )  # 80 printed, 9a and 9b counted twice
        assert (
            scheme_total(load("discrepancy_0625_s19_62.json"))
            == MANIFEST["discrepancy_0625_s19_62.json"]["computed_total"]
        )
        assert (
            scheme_total(load("verifier_0580_w24_41.json"))
            == MANIFEST["verifier_0580_w24_41.json"]["computed_total"]
        )


class TestCanonicalIds:
    def test_grouped_roman_children_of_a_bare_number_get_an_underscore(self) -> None:
        scheme = load("roman_0606_w19_12.json")
        assert list(leaf_marks(scheme)) == [
            "1i",
            "1i_i",
            "1i_ii",
            "2",
            "3",
        ]  # what the unnormalised ids read as
        result = normalize_scheme_detailed(scheme)
        assert ids(result.scheme)[:4] == ["1", "1_i", "1_ii", "1_iii"]
        assert list(leaf_marks(result.scheme)) == ["1_i", "1_ii", "1_iii", "2", "3"]
        assert result.renamed == 3
        assert [parent_of(result.scheme, i) for i in ("1_i", "1_ii", "1_iii")] == ["1", "1", "1"]

    def test_renaming_keeps_marks_and_answer_points(self) -> None:
        scheme = load("roman_0606_w19_12.json")
        after = normalize_scheme(scheme)
        before_leaves = [
            (q.marks, q.model_dump(include={"answer_points"})) for q in scheme.all_questions_flat()
        ]
        after_leaves = [
            (q.marks, q.model_dump(include={"answer_points"})) for q in after.all_questions_flat()
        ]
        assert after_leaves == before_leaves

    def test_descendants_and_parent_references_follow_the_rename(self) -> None:
        scheme = make(
            node(
                "1",
                0,
                parts=[
                    node("1i", 1, parent="1"),
                    node("1ii", 0, parent="1", parts=[node("1ii_a", 2, parent="1ii")]),
                ],
            ),
            node("1ii_b", 3, parent="1ii"),
        )
        after = normalize_scheme(scheme)
        assert ids(after) == ["1", "1_i", "1_ii", "1_ii_a", "1_ii_b"]
        assert parent_of(after, "1_ii_a") == "1_ii"
        assert parent_of(after, "1_ii_b") == "1_ii"

    def test_flat_roman_siblings_are_renamed_too(self) -> None:
        scheme = make(
            node("1", 0),
            node("1i", 1, parent="1"),
            node("1ii", 2, parent="1"),
            node("1iii", 3, parent="1"),
        )
        after = normalize_scheme(scheme)
        assert ids(after) == ["1", "1_i", "1_ii", "1_iii"]
        assert [parent_of(after, i) for i in ("1_i", "1_ii", "1_iii")] == ["1", "1", "1"]

    def test_a_lone_alphabetic_i_is_left_alone(self) -> None:
        scheme = make(node("1", 0, parts=[node("1i", 1, parent="1")]))
        assert normalize_scheme(scheme).model_dump() == scheme.model_dump()

    def test_a_mixed_parent_shape_is_left_alone(self) -> None:
        scheme = make(
            node(
                "1",
                0,
                parts=[
                    node("1a", 1, parent="1"),
                    node("1ii", 1, parent="1"),
                    node("1iii", 1, parent="1"),
                ],
            )
        )
        assert normalize_scheme(scheme).model_dump() == scheme.model_dump()

    def test_a_non_numeric_parent_is_left_alone(self) -> None:
        scheme = make(
            node(
                "1",
                0,
                parts=[
                    node(
                        "1a",
                        0,
                        parent="1",
                        parts=[node("1ai", 1, parent="1a"), node("1aii", 1, parent="1a")],
                    )
                ],
            )
        )
        assert normalize_scheme(scheme).model_dump() == scheme.model_dump()

    def test_repeated_numerals_are_not_a_unique_sequence(self) -> None:
        scheme = make(node("1", 0, parts=[node("1ii", 1, parent="1"), node("1ii", 2, parent="1")]))
        with pytest.raises(
            SchemeNormalizationError
        ):  # the same id twice is a collision, not a sequence
            normalize_scheme(scheme)

    def test_a_taken_destination_blocks_the_rename(self) -> None:
        scheme = make(
            node("1", 0, parts=[node("1i", 1, parent="1"), node("1ii", 1, parent="1")]),
            node("1_ii", 2),
        )
        assert normalize_scheme(scheme).model_dump() == scheme.model_dump()

    def test_continuation_rows_follow_their_leaf_and_are_kept(self) -> None:
        scheme = make(
            node(
                "1",
                0,
                parts=[
                    node("1i", 1, parent="1"),
                    node("1ii", 1, parent="1"),
                    node("1ii_cont", 1, parent="1"),
                    node("1iii", 1, parent="1"),
                ],
            )
        )
        after = normalize_scheme(scheme)
        assert ids(after) == ["1", "1_i", "1_ii", "1_ii_cont", "1_iii"]
        assert leaf_marks(after) == {"1_i": 1, "1_ii": 2, "1_iii": 1}

    def test_a_foreign_row_among_the_siblings_blocks_the_rename(self) -> None:
        scheme = make(
            node(
                "1",
                0,
                parts=[
                    node("1i", 1, parent="1"),
                    node("1ii", 1, parent="1"),
                    node("1_x", 1, parent="1"),
                ],
            )
        )
        assert normalize_scheme(scheme).model_dump() == scheme.model_dump()


class TestDuplicates:
    def test_a_flat_copy_with_identical_marking_content_is_dropped(self) -> None:
        control = load("control_identical_0606_w24_22.json")
        assert scheme_total(control) == 86  # unnormalised: counted twice
        result = normalize_scheme_detailed(control)
        assert result.dropped_duplicates == 2
        assert (
            scheme_total(result.scheme)
            == MANIFEST["control_identical_0606_w24_22.json"]["printed_maximum"]
        )
        assert ids(result.scheme).count("9a") == 1
        nine = result.scheme.get_question_by_id("9")
        assert nine is not None and [p.id for p in nine.parts] == ["9a", "9b"]

    def test_normalised_control_total_equals_the_printed_maximum(self) -> None:
        """Proof mutation: with the duplicate rule skipped this reads 86."""
        after = normalize_scheme(load("control_identical_0606_w24_22.json"))
        assert scheme_total(after) == 80

    def test_a_conflicting_flat_copy_rejects_the_candidate(self) -> None:
        with pytest.raises(SchemeNormalizationError) as caught:
            normalize_scheme(load("conflict_0606_w24_22.json"))
        assert caught.value.reason == "conflicting_duplicate"
        assert caught.value.ids == ("9a", "9b")
        # the message carries no marking content, only the fixed reason
        assert "Horizontal" not in str(caught.value)

    def test_a_third_copy_of_an_id_is_a_collision(self) -> None:
        raw_control = raw("control_identical_0606_w24_22.json")
        extra = next(q for q in raw_control["questions"] if q["id"] == "9a")
        raw_control["questions"].append(copy.deepcopy(extra))
        with pytest.raises(SchemeNormalizationError) as caught:
            normalize_scheme(MarkScheme.model_validate(raw_control))
        assert caught.value.reason == "id_collision"
        assert "9a" in caught.value.ids

    def test_two_flat_rows_with_one_id_collide(self) -> None:
        scheme = make(node("1", 0), node("1a", 1, parent="1"), node("1a", 1, parent="1"))
        with pytest.raises(SchemeNormalizationError) as caught:
            normalize_scheme(scheme)
        assert caught.value.reason == "id_collision"

    def test_a_flat_copy_under_another_parent_is_a_collision(self) -> None:
        scheme = make(
            node("1", 0, parts=[node("1a", 1, parent="1")]),
            node("1a", 1, parent="2"),
        )
        with pytest.raises(SchemeNormalizationError) as caught:
            normalize_scheme(scheme)
        assert caught.value.reason == "id_collision"

    def test_continuation_rows_are_not_duplicates(self) -> None:
        raw_control = raw("control_identical_0606_w24_22.json")
        raw_control["questions"].append(node("9a_cont", 2, parent="9"))
        before_total = scheme_total(normalize_scheme(load("control_identical_0606_w24_22.json")))
        after = normalize_scheme(MarkScheme.model_validate(raw_control))
        assert "9a_cont" in ids(after)
        assert scheme_total(after) == before_total + 2

    def test_whitespace_and_bracket_spelling_do_not_hide_a_duplicate(self) -> None:
        scheme = make(
            node("1", 0, parts=[node("1a", 2, parent="1", text="same")]),
            node("1(a)", 2, parent="1", text="same"),
        )
        after = normalize_scheme(scheme)
        assert scheme_total(after) == 2

    def test_existing_dangling_parent_references_stay_as_they_are(self) -> None:
        """0625_s19_62 names a parent ``3d`` the reply never wrote: not this stage's to repair."""
        scheme = load("discrepancy_0625_s19_62.json")
        assert normalize_scheme(scheme).model_dump() == scheme.model_dump()


class TestNormalization:
    @pytest.mark.parametrize(
        "name",
        [
            "roman_0606_w19_12.json",
            "control_identical_0606_w24_22.json",
            "discrepancy_0625_s19_62.json",
            "verifier_0580_w24_41.json",
        ],
    )
    def test_is_idempotent(self, name: str) -> None:
        once = normalize_scheme(load(name))
        assert normalize_scheme(once).model_dump() == once.model_dump()

    @pytest.mark.parametrize(
        "name", ["roman_0606_w19_12.json", "control_identical_0606_w24_22.json"]
    )
    def test_does_not_touch_its_input(self, name: str) -> None:
        scheme = load(name)
        before = scheme.model_dump()
        normalize_scheme(scheme)
        assert scheme.model_dump() == before

    def test_returns_a_validated_scheme(self) -> None:
        after = normalize_scheme(load("roman_0606_w19_12.json"))
        assert isinstance(after, MarkScheme)
        assert MarkScheme.model_validate(after.model_dump()).model_dump() == after.model_dump()

    def test_version_is_a_non_empty_string(self) -> None:
        assert isinstance(NORMALIZATION_VERSION, str) and NORMALIZATION_VERSION


class TestPrintedMaximum:
    def test_reads_the_cover_text(self) -> None:
        assert printed_maximum_from_text("Mark Scheme\nMaximum Mark: 80\nPublished") == 80

    def test_tolerates_spacing_and_case(self) -> None:
        assert printed_maximum_from_text("MAXIMUM   MARK   100") == 100

    def test_absent_is_none(self) -> None:
        assert printed_maximum_from_text("no total printed here") is None

    def test_conflicting_values_are_none(self) -> None:
        assert printed_maximum_from_text("Maximum Mark: 80 ... Maximum Mark: 70") is None

    def test_the_same_value_twice_is_fine(self) -> None:
        assert printed_maximum_from_text("Maximum Mark: 80 and again Maximum Mark: 80") == 80

    def test_zero_is_not_a_maximum(self) -> None:
        assert printed_maximum_from_text("Maximum Mark: 0") is None


LEAVES = {"1a": 2, "1b": 3, "2": 5}


class TestVerifierReply:
    def test_valid_suggestions_are_typed(self) -> None:
        reply = '{"corrections":[{"id":"1b","marks":4}]}'
        assert parse_verifier_reply(reply, LEAVES) == (
            LeafSuggestion(id="1b", marks=4, current_marks=3),
        )

    def test_an_empty_list_is_empty_not_unavailable(self) -> None:
        assert parse_verifier_reply('{"corrections":[]}', LEAVES) == ()

    def test_json_inside_prose_or_a_fence_is_read(self) -> None:
        reply = 'Here you go:\n```json\n{"corrections":[{"id":"2","marks":4}]}\n```'
        assert parse_verifier_reply(reply, LEAVES) == (
            LeafSuggestion(id="2", marks=4, current_marks=5),
        )

    @pytest.mark.parametrize(
        "reply",
        [
            "I cannot tell.",
            "",
            "{not json}",
            '{"fixes":[]}',
            '{"corrections":"none"}',
            '{"corrections":[1]}',
            '{"corrections":[{"id":"9z","marks":4}]}',  # not a leaf of the scheme
            '{"corrections":[{"id":"1a","marks":-1}]}',
            '{"corrections":[{"id":"1a","marks":2.5}]}',
            '{"corrections":[{"id":"1a","marks":true}]}',
            '{"corrections":[{"id":"1a","marks":"3"}]}',
            '{"corrections":[{"marks":3}]}',
            '{"corrections":[{"id":"1a","marks":3},{"id":"1a","marks":4}]}',  # contradicts itself
            # one bad entry voids the reply
            '{"corrections":[{"id":"1a","marks":3},{"id":"nope","marks":1}]}',
        ],
    )
    def test_anything_unusable_is_unavailable(self, reply: str) -> None:
        assert parse_verifier_reply(reply, LEAVES) is None

    def test_an_id_is_matched_by_its_leaf_key(self) -> None:
        leaves = {"1c_i": 2}
        reply = '{"corrections":[{"id":"1(c)(i)","marks":3}]}'
        assert parse_verifier_reply(reply, leaves) == (
            LeafSuggestion(id="1c_i", marks=3, current_marks=2),
        )


class TestVerifierPrompt:
    def test_system_prompt_is_the_measured_one(self) -> None:
        assert VERIFIER_SYSTEM_PROMPT == (
            "You check a parsed CAIE IGCSE mark scheme against its source text. "
            "Answer with JSON only."
        )

    def test_user_prompt_states_totals_and_the_leaf_table(self) -> None:
        text = verifier_user_prompt({"1a": 2, "1b": 3, "2": 5}, 9)
        assert text == (
            "A parser extracted this mark scheme into the leaf totals below. "
            "The paper's printed maximum mark is 9, "
            "but the leaf totals sum to 10 (difference +1).\n\n"
            "Re-read the Marks column in the source pages. "
            "List ONLY the leaves whose marks value is wrong "
            "(use the exact leaf id from the table) with the correct marks. "
            'Reply with JSON only: {"corrections":[{"id":"9b","marks":4}]}\n\nLeaf table:\n'
            "1a=2\n1b=3\n2=5"
        )

    def test_negative_difference_is_signed(self) -> None:
        assert "(difference -2)" in verifier_user_prompt({"1": 3}, 5)


class TestDiagnosis:
    def test_a_matching_total(self) -> None:
        report = diagnose_totals(make(node("1", 2), node("2", 3)), 5)
        assert report == VerificationReport(
            outcome=VerificationOutcome.MATCH, printed_total=5, computed_total=5, suggestions=None
        )
        assert not report.fails_closed

    def test_a_known_mismatch_fails_closed(self) -> None:
        report = diagnose_totals(
            load("discrepancy_0625_s19_62.json"),
            MANIFEST["discrepancy_0625_s19_62.json"]["printed_maximum"],
        )
        assert report.outcome is VerificationOutcome.MISMATCH
        assert (report.printed_total, report.computed_total) == (40, 39)
        assert report.fails_closed
        assert report.suggestions is None  # no verifier call yet: unavailable, not empty

    def test_an_empty_verifier_answer_is_empty_not_unavailable(self) -> None:
        scheme = load("discrepancy_0625_s19_62.json")
        report = diagnose_totals(
            scheme, 40, MANIFEST["discrepancy_0625_s19_62.json"]["verifier_reply"]
        )
        assert report.suggestions == ()
        assert report.suspect_ids == ()

    def test_an_invalid_verifier_answer_is_unavailable(self) -> None:
        report = diagnose_totals(load("discrepancy_0625_s19_62.json"), 40, "no idea, sorry")
        assert report.suggestions is None
        assert report.suspect_ids is None
        assert report.outcome is VerificationOutcome.MISMATCH

    def test_no_printed_total_is_unavailable_not_a_failure(self) -> None:
        report = diagnose_totals(make(node("1", 2)), None)
        assert report.outcome is VerificationOutcome.TOTAL_UNAVAILABLE
        assert report.printed_total is None
        assert report.computed_total == 2
        assert not report.fails_closed

    def test_a_matching_total_does_not_vouch_for_the_leaves(self) -> None:
        """Offsetting leaf errors still sum right; a verifier flag on a matching total is kept."""
        report = diagnose_totals(
            make(node("1", 2), node("2", 2)), 4, '{"corrections":[{"id":"1","marks":3}]}'
        )
        assert report.outcome is VerificationOutcome.MATCH
        assert report.suspect_ids == ("1",)

    def test_verifier_suggestion_is_never_applied(self) -> None:
        """The stored 0580_w24_41 suggestion lowers 8a_v from 5 to 4 to hit the printed total.

        Proof mutation: applying it (in ``diagnose_totals`` or anywhere it can reach the scheme)
        turns this red.
        """
        entry = MANIFEST["verifier_0580_w24_41.json"]
        scheme = load("verifier_0580_w24_41.json")
        before = scheme.model_dump()
        leaves_before = {
            q.id: (
                q.marks,
                sum(p.marks for p in q.answer_points if not p.is_alternative and not p.is_optional),
            )
            for q in scheme.all_questions_flat()
            if not q.parts
        }

        report = diagnose_totals(scheme, entry["printed_maximum"], entry["verifier_reply"])

        assert report.outcome is VerificationOutcome.MISMATCH
        assert (report.printed_total, report.computed_total) == (130, 131)
        assert report.suggestions == (LeafSuggestion(id="8a_v", marks=4, current_marks=5),)
        assert report.suspect_ids == ("8a_v",)
        assert scheme.model_dump() == before
        leaves_after = {
            q.id: (
                q.marks,
                sum(p.marks for p in q.answer_points if not p.is_alternative and not p.is_optional),
            )
            for q in scheme.all_questions_flat()
            if not q.parts
        }
        assert leaves_after == leaves_before
        assert leaves_after["8a_v"] == (5, 5)
        assert scheme_total(scheme) == 131

    def test_the_report_has_no_apply_surface_and_is_frozen(self) -> None:
        report = diagnose_totals(make(node("1", 2)), 2)
        for name in ("apply", "apply_to", "apply_to_scheme", "corrected", "corrected_scheme"):
            assert not hasattr(report, name)
        assert not any(f.name == "scheme" for f in dataclasses.fields(VerificationReport))
        with pytest.raises(dataclasses.FrozenInstanceError):
            report.computed_total = 99  # type: ignore[misc]

    def test_with_suggestions_returns_a_new_report(self) -> None:
        report = diagnose_totals(make(node("1", 2)), 3)
        suggestion = LeafSuggestion(id="1", marks=3, current_marks=2)
        updated = report.with_suggestions((suggestion,))
        assert updated.suggestions == (suggestion,)
        assert report.suggestions is None
