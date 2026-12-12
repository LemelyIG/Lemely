"""Reading and repairing a fin4 reply: structural repair, coercion, patches, retry prompts, trust.

Samples under ``tests/fixtures/fin4/repair`` are real stored replies of the haiku-iter runs on
published CAIE mark schemes, reduced (long strings truncated; ids, marks and structure kept);
``manifest.json`` there records the source arm, paper, call and the ``how`` the experiment recorded
for each. No model is called: the parser's request loop is not under test here.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from lemely.core.loose_schemas import MarkScheme
from lemely.io.scheme_parse_post import scheme_total
from lemely.io.scheme_parse_repair import (
    COVERAGE_FLOOR,
    REPAIR_VERSION,
    ReplyCheck,
    apply_question_patch,
    check_reply,
    correction_user_text,
    failing_indexes,
    recovery_trusted,
    revalidate_object,
    strict_redo_reason,
    targeted_user_text,
)

FIXTURES = Path(__file__).parent / "fixtures" / "fin4" / "repair"
MANIFEST: dict[str, dict[str, Any]] = json.loads((FIXTURES / "manifest.json").read_text())[
    "fixtures"
]
PROMPTS: dict[str, Any] = json.loads((FIXTURES / "prompts.json").read_text())
PRINTED_0625_M22_32 = 80  # the paper's printed Maximum Mark: the junction reply read 40 of it


def text(name: str) -> str:
    return (FIXTURES / name).read_text()


def recorded_how(name: str) -> str:
    return str(MANIFEST[name]["recorded_how"])


class TestCheckReply:
    @pytest.mark.parametrize(
        ("name", "structural"),
        [
            ("retry_plain_0625_m22_32.txt", False),
            ("fence_0580_s25_42.txt", False),
            ("raw_decode_0606_w24_22.txt", True),
            ("closed_0580_s24_41.txt", True),
            ("junction_0625_m22_32.txt", True),
            ("prose_0606_s23_23.txt", False),
        ],
    )
    def test_reads_each_stored_reply_as_the_experiment_did(
        self, name: str, structural: bool
    ) -> None:
        check = check_reply(text(name))
        assert check.how == recorded_how(name)
        assert (
            check.structural is structural
            and (check.how in {"raw_decode", "closed", "junction"}) is structural
        )

    def test_a_plain_reply_is_typed_and_clean(self) -> None:
        check = check_reply(text("retry_plain_0625_m22_32.txt"))
        assert check.scheme is not None and check.error is None
        assert check.obj is not None and "metadata" in check.obj
        assert (check.coerced, check.marks_defaulted, check.prose, check.structural) == (
            False,
            False,
            False,
            False,
        )
        assert scheme_total(check.scheme) == PRINTED_0625_M22_32

    def test_a_fenced_reply_is_unwrapped_and_not_structural(self) -> None:
        check = check_reply(text("fence_0580_s25_42.txt"))
        assert check.how == "fence" and check.scheme is not None and not check.structural

    @pytest.mark.parametrize(
        "name", ["raw_decode_0606_w24_22.txt", "closed_0580_s24_41.txt", "junction_0625_m22_32.txt"]
    )
    def test_strict_mode_refuses_every_structural_repair(self, name: str) -> None:
        check = check_reply(text(name), structural=False)
        assert check.how == "unrepairable"
        assert check.scheme is None and check.obj is None and check.error
        assert not check.structural and not check.prose  # an object is there: no identical resend

    def test_strict_mode_still_reads_plain_and_fenced_json(self) -> None:
        assert check_reply(text("retry_plain_0625_m22_32.txt"), structural=False).scheme is not None
        assert check_reply(text("fence_0580_s25_42.txt"), structural=False).how == "fence"

    def test_chat_before_the_object_is_prose_and_unrepairable(self) -> None:
        check = check_reply(text("prose_0606_s23_23.txt"))
        assert check.how == "unrepairable" and check.prose
        assert check.scheme is None and check.obj is None and check.error

    def test_prose_is_judged_on_the_first_300_characters(self) -> None:
        late = "x" * 300 + ' {"a": 1}'
        assert check_reply(late).prose
        early = 'sure: {"a": 1'
        assert not check_reply(early + "x" * 400).prose

    def test_a_raw_decode_reply_keeps_the_first_object_only(self) -> None:
        good = text("retry_plain_0625_m22_32.txt")
        check = check_reply(good + "\nAnd here is some trailing chat.")
        assert check.how == "raw_decode" and check.structural and check.scheme is not None

    def test_a_json_value_that_is_not_an_object(self) -> None:
        check = check_reply("[1, 2]")
        assert check.scheme is None and check.obj is None and check.how == "plain"
        assert check.error == "reply is not a JSON object"

    def test_a_reply_nested_without_end_does_not_raise(self) -> None:
        check = check_reply("[" * 50_000)
        assert check.scheme is None

    def test_an_object_that_fails_the_schema_keeps_its_error_and_object(self) -> None:
        check = check_reply('{"metadata": {}, "questions": []}')
        assert (
            check.scheme is None and check.error and check.obj == {"metadata": {}, "questions": []}
        )
        assert check.how == "plain"


def point_text(check: ReplyCheck) -> dict[str, Any]:
    assert check.obj is not None
    return copy.deepcopy(check.obj)


def first_point(obj: dict[str, Any]) -> dict[str, Any]:
    """The first answer point of the reply in paper order."""

    def search(questions: list[dict[str, Any]]) -> dict[str, Any] | None:
        for question in questions:
            if question.get("answer_points"):
                return question["answer_points"][0]  # type: ignore[no-any-return]
            found = search(question.get("parts") or [])
            if found is not None:
                return found
        return None

    point = search(obj["questions"])
    assert point is not None
    return point


def first_typed_point(scheme: MarkScheme) -> Any:
    return next(q.answer_points[0] for q in scheme.all_questions_flat() if q.answer_points)


class TestCoercion:
    def reply_with(self, **changes: Any) -> tuple[str, dict[str, Any]]:
        obj = point_text(check_reply(text("retry_plain_0625_m22_32.txt")))
        first_point(obj).update(changes)
        return json.dumps(obj), obj

    def test_null_marks_become_zero_and_say_so(self) -> None:
        body, _ = self.reply_with(marks=None)
        check = check_reply(body)
        assert check.scheme is not None
        assert check.marks_defaulted and check.coerced
        found = first_typed_point(check.scheme)
        assert found is not None and found.marks == 0 and found.marks_defaulted is True

    def test_the_recovered_object_is_not_coerced(self) -> None:
        body, _ = self.reply_with(marks=None)
        check = check_reply(body)
        assert first_point(point_text(check))["marks"] is None

    @pytest.mark.parametrize(
        ("spelling", "expected"),
        [
            ("M/A", "M"),
            ("b, ft", "B"),
            ("cao oe", "cao"),
            ("M", "M"),  # already known: untouched
            (
                "M1",
                None,
            ),  # a mark code, not a type: no recognised token (measured: dropped to null)
            ("zzz", None),
        ],
    )
    def test_math_mark_type_spellings(self, spelling: str, expected: str | None) -> None:
        body, _ = self.reply_with(math_mark_type=spelling)
        check = check_reply(body)
        assert check.scheme is not None
        found = first_typed_point(check.scheme)
        assert found is not None
        assert (found.math_mark_type.value if found.math_mark_type else None) == expected
        assert check.coerced is (spelling != "M")
        assert not check.marks_defaulted

    def test_nothing_else_is_coerced(self) -> None:
        body, _ = self.reply_with(marks="two")
        check = check_reply(body)
        assert check.scheme is None and not check.coerced


class TestTargetedRetry:
    def test_the_junction_reply_names_the_question_the_experiment_patched(self) -> None:
        check = check_reply(text("junction_0625_m22_32.txt"))
        assert check.scheme is None  # one question fails typed validation
        assert failing_indexes(check.error) == [5]

    def test_failing_indexes_reads_every_question_once(self) -> None:
        error = (
            "3 validation errors for MarkScheme\nquestions.7.parts.0\n  Value error\n"
            "questions.2\n  Value error\nquestions.7\n  x"
        )
        assert failing_indexes(error) == [2, 7]
        assert failing_indexes(None) == []
        assert failing_indexes("no index here") == []

    def test_a_patch_replaces_the_requested_root_and_revalidates(self) -> None:
        obj = point_text(check_reply(text("junction_0625_m22_32.txt")))
        before = copy.deepcopy(obj)
        assert apply_question_patch(obj, 5, text("patch_q5_0625_m22_32.txt")) is True
        assert obj["questions"][5] != before["questions"][5]
        assert [q["id"] for q in obj["questions"]] == [q["id"] for q in before["questions"]]
        scheme, error = revalidate_object(obj)
        assert error is None and isinstance(scheme, MarkScheme)

    def test_revalidation_does_not_touch_the_object(self) -> None:
        obj = point_text(check_reply(text("junction_0625_m22_32.txt")))
        apply_question_patch(obj, 5, text("patch_q5_0625_m22_32.txt"))
        snapshot = copy.deepcopy(obj)
        revalidate_object(obj)
        assert obj == snapshot

    def test_a_still_invalid_object_returns_its_error(self) -> None:
        obj = point_text(check_reply(text("junction_0625_m22_32.txt")))
        scheme, error = revalidate_object(obj)
        assert scheme is None and failing_indexes(error) == [5]

    @staticmethod
    def small() -> dict[str, Any]:
        return {"questions": [{"id": "1"}, {"id": "2a", "marks": 1}, {"id": "3"}]}

    @pytest.mark.parametrize(
        "patch",
        [
            # more than the requested root
            '{"questions":[{"id":"2a","marks":2},{"id":"3","marks":1}]}',
            '{"questions":[{"id":"3","marks":2}]}',  # another question
            '{"questions":[]}',
            '{"questions":{"id":"2a"}}',
            "not json at all",
            '{"questions":[{"id":"2a","marks":2}',  # cut off: strict parse only
            '{"questions":[{"id":"2a","marks":2}]} and then some prose',
            '[{"id":"2a"},{"id":"2a"}]',
            '[{"marks":2}]',
            "[1]",
            '{"questions":[{"id":7}]}',
        ],
    )
    def test_a_patch_that_is_not_exactly_the_root_is_refused(self, patch: str) -> None:
        obj = self.small()
        before = copy.deepcopy(obj)
        assert apply_question_patch(obj, 1, patch) is False
        assert obj == before

    @pytest.mark.parametrize(
        "patch",
        [
            '{"questions":[{"id":"2a","marks":2}]}',
            '[{"id":"2a","marks":2}]',
            '```json\n{"questions":[{"id":"2a","marks":2}]}\n```',
            '{"questions":[{"id":"2(a)","marks":2}]}',  # the same id, spelt differently
        ],
    )
    def test_a_patch_with_the_requested_root_is_merged(self, patch: str) -> None:
        obj = self.small()
        assert apply_question_patch(obj, 1, patch) is True
        assert obj["questions"][1]["marks"] == 2
        assert obj["questions"][0] == {"id": "1"} and obj["questions"][2] == {"id": "3"}

    @pytest.mark.parametrize("index", [-1, 3, 99])
    def test_an_index_outside_the_questions_is_refused(self, index: int) -> None:
        obj = self.small()
        assert apply_question_patch(obj, index, '{"questions":[{"id":"2a"}]}') is False

    def test_an_object_without_questions_is_refused(self) -> None:
        assert apply_question_patch({}, 0, '{"questions":[{"id":"1"}]}') is False
        assert apply_question_patch({"questions": [5]}, 0, '{"questions":[{"id":"1"}]}') is False


class TestRetryPrompts:
    def test_the_full_correction_is_the_measured_wording(self) -> None:
        assert correction_user_text(PROMPTS["base_user"], PROMPTS["error"]) == PROMPTS["correction"]

    def test_the_targeted_wording_is_the_measured_wording(self) -> None:
        assert (
            targeted_user_text(
                PROMPTS["base_user"],
                PROMPTS["targeted_qid"],
                PROMPTS["targeted_error"],
                PROMPTS["targeted_index"],
            )
            == PROMPTS["targeted"]
        )

    def test_the_targeted_text_keeps_only_that_question_s_error_lines(self) -> None:
        error = (
            "2 validation errors\nquestions.1.parts.0\n  bad one\n"
            "questions.10.parts.0\n  bad ten\nquestions.1\n  also one"
        )
        shown = targeted_user_text("U", "1b", error, 1)
        assert "questions.1.parts.0" in shown and "questions.1\n" in shown
        assert "questions.10" not in shown  # index 1 is not index 10

    def test_the_targeted_error_is_bounded(self) -> None:
        error = "questions.0\n" + "x" * 5000
        shown = targeted_user_text("U", "1", error, 0)
        assert len(shown) < 1500 + 400

    def test_the_full_correction_error_is_bounded(self) -> None:
        assert len(correction_user_text("U", "e" * 50_000)) < 6000 + 400

    def test_the_question_id_is_quoted_as_the_measured_text_quoted_it(self) -> None:
        assert "top-level question '9'," in targeted_user_text("U", "9", "questions.0", 0)


JUNCTION = "junction_0625_m22_32.txt"


class TestTrustInARepairedReply:
    def junction_candidate(self) -> tuple[ReplyCheck, int]:
        """The stored junction reply, patched as the experiment did: valid, 40 of the 80 marks."""
        check = check_reply(text(JUNCTION))
        obj = point_text(check)
        assert apply_question_patch(obj, 5, text("patch_q5_0625_m22_32.txt"))
        scheme, error = revalidate_object(obj)
        assert error is None and scheme is not None
        return check, scheme_total(scheme)

    def test_a_repair_with_dropped_rows_is_typed_valid_but_not_trusted(self) -> None:
        """Proof mutation: trusting a repaired reply without the total turns this red."""
        check, total = self.junction_candidate()
        assert check.how == "junction" and check.structural
        assert total == 40  # half the printed maximum: rows after the stray closer are gone
        assert not recovery_trusted(check, printed_maximum=PRINTED_0625_M22_32, total=total)
        assert (
            strict_redo_reason(
                _with_scheme(check), printed_maximum=PRINTED_0625_M22_32, total=total
            )
            == "repair"
        )

    def test_a_repair_is_trusted_when_the_total_matches_the_printed_maximum(self) -> None:
        check, _ = self.junction_candidate()
        assert recovery_trusted(
            check, printed_maximum=PRINTED_0625_M22_32, total=PRINTED_0625_M22_32
        )

    def test_a_repair_cannot_be_trusted_without_a_printed_maximum(self) -> None:
        check, total = self.junction_candidate()
        assert not recovery_trusted(check, printed_maximum=None, total=total)

    def test_defaulted_marks_need_the_total_too(self) -> None:
        obj = point_text(check_reply(text("retry_plain_0625_m22_32.txt")))
        first_point(obj)["marks"] = None
        check = check_reply(json.dumps(obj))
        assert check.marks_defaulted and not check.structural
        assert not recovery_trusted(check, printed_maximum=None, total=79)
        assert not recovery_trusted(check, printed_maximum=80, total=79)
        assert recovery_trusted(check, printed_maximum=80, total=80)

    def test_a_clean_reply_with_no_discoverable_maximum_keeps_schema_only_behaviour(self) -> None:
        check = check_reply(text("retry_plain_0625_m22_32.txt"))
        assert recovery_trusted(check, printed_maximum=None, total=80)
        assert strict_redo_reason(check, printed_maximum=None, total=80) is None

    def test_a_fenced_reply_is_clean(self) -> None:
        check = check_reply(text("fence_0580_s25_42.txt"))
        assert recovery_trusted(check, printed_maximum=None, total=1)

    def test_a_short_clean_reply_earns_a_coverage_redo(self) -> None:
        check = check_reply(text("retry_plain_0625_m22_32.txt"))
        assert (
            strict_redo_reason(check, printed_maximum=100, total=int(COVERAGE_FLOOR * 100) - 1)
            == "coverage"
        )
        assert (
            strict_redo_reason(check, printed_maximum=100, total=int(COVERAGE_FLOOR * 100)) is None
        )
        assert (
            strict_redo_reason(check, printed_maximum=100, total=99) is None
        )  # a near miss is flagged, not redone

    def test_no_scheme_earns_no_redo(self) -> None:
        check = check_reply(text("prose_0606_s23_23.txt"))
        assert strict_redo_reason(check, printed_maximum=80, total=0) is None

    def test_a_matching_repair_does_not_earn_a_redo(self) -> None:
        check = check_reply(text("raw_decode_0606_w24_22.txt"))
        assert check.scheme is not None
        total = scheme_total(check.scheme)
        assert strict_redo_reason(check, printed_maximum=total, total=total) is None
        assert strict_redo_reason(check, printed_maximum=total + 5, total=total) == "repair"


def _with_scheme(check: ReplyCheck) -> ReplyCheck:
    """The check as the parser sees it after a valid patch merge: same repair, now with a scheme."""
    obj = copy.deepcopy(check.obj)
    assert obj is not None
    assert apply_question_patch(obj, 5, text("patch_q5_0625_m22_32.txt"))
    scheme, _ = revalidate_object(obj)
    assert scheme is not None
    return ReplyCheck(
        scheme, None, check.how, obj, check.structural, check.coerced, check.marks_defaulted, False
    )


def test_the_repair_version_is_a_non_empty_string() -> None:
    assert isinstance(REPAIR_VERSION, str) and REPAIR_VERSION
