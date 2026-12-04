"""The label binder's final multiple-choice choice: a validated letter, not a description.

On the M-ALL smoke run (12 synthetic all-MCQ papers, label path forced) the reader wrote
what it saw ("Ringed option D; option C crossed out.") in ``answer``. The MCQ marker takes
``answer`` as the choice and rejects anything that is not one letter, so 194 of 480 answers
were "invalid MCQ answer". The reader now also gives ``mcq_choice``: one of the option
letters, or an explicit ``"blank"`` or ``"multiple"``. Code validates it against the
question's options and marks from it; the description stays as evidence in ``working_out``.

The strings below are the reader's own, copied from that run's ``results.jsonl``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lemely.core.binding import SeenWriting
from lemely.core.binding_gate import mcq_option_letters
from lemely.core.label_sequence import BoundLeaf, BoundStream
from lemely.core.loose_schemas import MarkScheme, Question
from lemely.io.binding import StreamRead, parse_stream_items, to_bound_read
from lemely.io.binding.label_binder import MCQ_BLANK, MCQ_MULTIPLE, _StreamOutput
from lemely.io.correction_ai import _build_mcq_corrected
from lemely.io.gemini import _strip_schema
from lemely.io.prompts import LABEL_BINDING_SYSTEM_PROMPT

_SCHEMES = Path(__file__).resolve().parent.parent / "corpus" / "mark-schemes"
_ABCD = frozenset("ABCD")

# (what the reader wrote in ``answer``, the letter the student chose), all from live reads.
_REAL = [
    ("C (volume, ringed)", "C"),
    ("B (ringed); D struck through", "B"),
    ("Ringed option D; option C crossed out.", "D"),
    ("Tick next to option B.", "B"),
    ("Cross marked over option A", "A"),
    ("Drawing: ring around option B (a measuring cylinder containing water only).", "B"),
    ("Drawing: ring around row C (60 N, 15 m²).", "C"),
    ("Drawing: a tick mark next to option D (13 mm).", "D"),
    (
        "Drawing: ring around option A (chemical); a crossed-out scribble over option D (sound).",
        "A",
    ),
    (
        "Drawing: ring around option C (There is no resultant force and no resultant turning "
        "effect.).",
        "C",
    ),
]


def _scheme() -> MarkScheme:
    return MarkScheme.model_validate(
        json.loads((_SCHEMES / "0625_s19_ms_21.json").read_text(encoding="utf-8"))
    )


def _question(qid: str) -> Question:
    return next(q for q in _scheme().all_questions_flat() if q.id == qid)


def _writing(answer: str, **extra: Any) -> SeenWriting:
    return SeenWriting(page=0, answer=answer, confidence=0.9, **extra)


def _leaf(qid: str, *writings: SeenWriting) -> BoundLeaf:
    return BoundLeaf(
        question_id=qid,
        label_seen=qid,
        number_inferred=False,
        writings=list(writings),
        doubts=[],
    )


def _bound(*leaves: BoundLeaf) -> BoundStream:
    return BoundStream(
        leaves=list(leaves),
        unbound=[],
        unaligned_ids=[],
        unplaced_labels=[],
        inferred_numbers=[],
        listing_suspects=[],
    )


def _convert(*writings: SeenWriting, qid: str = "17", options: frozenset[str] = _ABCD) -> Any:
    read = to_bound_read(
        _bound(_leaf(qid, *writings)), page_count=1, drops={}, mcq_options={qid: options}
    )
    (answer,) = read.answers
    return answer, read


def _mark(answer: str | None, qid: str = "17") -> Any:
    return _build_mcq_corrected(_question(qid), answer)


def _item(answer: Any, **extra: Any) -> dict[str, Any]:
    return {
        "type": "answer",
        "page": 0,
        "box": [1, 1, 2, 2],
        "answer": answer,
        "working_out": None,
        "confidence": 0.9,
        "placed_by": "position",
        **extra,
    }


# --------------------------------------------------------------------------------------
# What the model is sent, and how its reply is read
# --------------------------------------------------------------------------------------
def test_reply_schema_offers_the_option_letters_blank_and_multiple() -> None:
    sent = _strip_schema(_StreamOutput.model_json_schema(), is_3x=True)
    props = sent["properties"]["items"]["items"]["properties"]
    assert {
        "type": "string",
        "enum": ["A", "B", "C", "D", MCQ_BLANK, MCQ_MULTIPLE],
    } in props["mcq_choice"]["anyOf"]
    assert {"type": "null"} in props["mcq_choice"]["anyOf"]
    assert MCQ_BLANK == "blank"
    assert MCQ_MULTIPLE == "multiple"


def test_prompt_asks_for_the_final_choice_and_calls_a_tick_or_cross_the_students() -> None:
    system = " ".join(LABEL_BINDING_SYSTEM_PROMPT.split())
    assert "`mcq_choice`" in system
    for word in ('"A", "B", "C" or "D"', '"multiple"', '"blank"'):
        assert word in system, word
    # The cause of 175 absent answers: on tick and cross papers the reader treated the
    # student's own mark as a marker's and wrote no answer.
    assert "a tick or a cross on an option is the student's own mark" in system.lower()


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("B", "B"),
        (" b ", "B"),
        ("blank", MCQ_BLANK),
        ("Multiple", MCQ_MULTIPLE),
        ("E", "E"),  # outside the options: kept as given, refused when it is checked
        ("ringed D", "ringed D"),
        (None, None),
        ("", None),
    ],
)
def test_the_reply_choice_is_kept_normalised_and_never_invented(raw: Any, kept: Any) -> None:
    read = parse_stream_items([_item("Ringed option B.", mcq_choice=raw)], page_count=1)
    (writing,) = read.items
    assert isinstance(writing, SeenWriting)
    assert writing.mcq_choice == kept


def test_a_choice_that_is_not_text_is_kept_as_unreadable_so_it_is_refused() -> None:
    read = parse_stream_items([_item("Ringed option B.", mcq_choice=["B"])], page_count=1)
    (writing,) = read.items
    assert isinstance(writing, SeenWriting)
    assert writing.mcq_choice not in {None, "B", *_ABCD}
    answer, _ = _convert(writing)
    assert answer.answer == "Ringed option B."
    assert _mark(answer.answer).awarded_marks == 0


def test_a_block_with_only_a_choice_is_writing_and_is_not_dropped() -> None:
    read = parse_stream_items([_item(None, mcq_choice="C")], page_count=1)
    assert isinstance(read, StreamRead)
    assert [type(i).__name__ for i in read.items] == ["SeenWriting"]
    assert "empty_answer" not in read.drops


# --------------------------------------------------------------------------------------
# What is marked
# --------------------------------------------------------------------------------------
@pytest.mark.parametrize(("described", "letter"), _REAL)
def test_a_validated_choice_is_the_answer_and_the_description_is_evidence(
    described: str, letter: str
) -> None:
    answer, _ = _convert(_writing(described, mcq_choice=letter))
    assert answer.answer == letter
    assert answer.working_out == described
    assert answer.binding_status == "verified"
    # And the marker accepts it: the key of question 17 is D.
    marked = _mark(answer.answer)
    assert marked.review_reason != "invalid MCQ answer"
    assert marked.awarded_marks == int(letter == "D")


@pytest.mark.parametrize(("described", "letter"), _REAL)
def test_a_description_without_a_choice_is_never_marked_and_goes_to_review(
    described: str, letter: str
) -> None:
    answer, read = _convert(_writing(described))
    assert answer.answer == described  # not guessed at, not parsed
    assert answer.binding_status == "verified"  # a binding fact, which this is not
    assert read.review_ids == []
    marked = _mark(answer.answer)
    assert (marked.awarded_marks, marked.review_reason) == (0, "invalid MCQ answer")
    assert marked.needs_teacher_review is True


def test_the_choice_wins_over_the_description_and_the_description_is_kept() -> None:
    answer, _ = _convert(_writing("Ringed option D; option C crossed out.", mcq_choice="D"))
    assert answer.answer == "D"
    assert "crossed out" in (answer.working_out or "")


def test_working_out_the_reader_gave_is_kept_beside_the_description() -> None:
    answer, _ = _convert(_writing("Tick next to option B.", working_out="B2", mcq_choice="B"))
    assert answer.working_out == "Tick next to option B.\nB2"


def test_a_bare_letter_with_no_choice_field_is_taken_as_the_choice() -> None:
    answer, _ = _convert(_writing("c"))
    assert answer.answer == "C"
    assert answer.working_out is None
    assert answer.binding_status == "verified"


@pytest.mark.parametrize("described", ["B)", "option B", "B (ringed)", "none"])
def test_nothing_but_a_bare_letter_is_taken_as_a_choice_without_the_field(described: str) -> None:
    answer, _ = _convert(_writing(described))
    assert answer.answer == described
    assert _mark(answer.answer).review_reason == "invalid MCQ answer"


def test_two_blocks_with_two_different_letters_are_a_multiple_choice() -> None:
    answer, _ = _convert(
        _writing("Ringed option B.", mcq_choice="B"),
        _writing("Ringed option D.", mcq_choice="D"),
    )
    assert answer.answer == MCQ_MULTIPLE
    assert answer.working_out == "Ringed option B.\nRinged option D."
    marked = _mark(answer.answer)
    assert (marked.awarded_marks, marked.needs_teacher_review) == (0, True)


def test_two_blocks_with_the_same_letter_are_that_letter() -> None:
    answer, _ = _convert(
        _writing("Ringed option B.", mcq_choice="B"), _writing("B", mcq_choice="B")
    )
    assert answer.answer == "B"


def test_an_explicit_multiple_is_a_multiple_choice_and_is_flagged_for_review() -> None:
    answer, _ = _convert(
        _writing(
            "Ringed option A; cross over option C; neither is struck out.", mcq_choice="multiple"
        )
    )
    assert answer.answer == MCQ_MULTIPLE
    marked = _mark(answer.answer)
    assert (marked.awarded_marks, marked.needs_teacher_review) == (0, True)


def test_a_choice_outside_the_options_is_refused_not_mapped() -> None:
    answer, _ = _convert(_writing("Ringed option E.", mcq_choice="E"))
    assert answer.answer == "Ringed option E."
    marked = _mark(answer.answer)
    assert (marked.awarded_marks, marked.review_reason) == (0, "invalid MCQ answer")


def test_a_letter_that_is_not_among_this_questions_options_is_refused() -> None:
    answer, _ = _convert(_writing("Ringed option D.", mcq_choice="D"), options=frozenset("ABC"))
    assert answer.answer == "Ringed option D."


def test_a_blank_choice_is_a_blank_answer_with_the_description_as_evidence() -> None:
    answer, _ = _convert(
        _writing("Ring drawn and then rubbed out; no option left.", mcq_choice="blank")
    )
    assert answer.answer == ""
    assert answer.working_out == "Ring drawn and then rubbed out; no option left."
    assert _mark(answer.answer).review_reason == "missing answer"


def test_a_blank_block_beside_a_lettered_one_is_not_guessed_at() -> None:
    answer, _ = _convert(
        _writing("Ringed option C.", mcq_choice="C"), _writing("a smudge", mcq_choice="blank")
    )
    assert answer.answer != "C"
    assert _mark(answer.answer).awarded_marks == 0


def test_one_refused_block_refuses_the_leaf() -> None:
    answer, _ = _convert(
        _writing("Ringed option C.", mcq_choice="C"), _writing("Ringed option E.", mcq_choice="E")
    )
    assert answer.answer not in {"C", "E", MCQ_MULTIPLE}
    assert _mark(answer.answer).review_reason == "invalid MCQ answer"


def test_a_written_question_is_left_as_the_reader_wrote_it() -> None:
    # No options for the id: it is not a multiple-choice leaf, so ``mcq_choice`` is not read.
    writing = _writing("The ball speeds up as it falls.", mcq_choice="B")
    read = to_bound_read(
        _bound(_leaf("1", writing)), page_count=1, drops={}, mcq_options={"17": _ABCD}
    )
    (answer,) = read.answers
    assert (answer.answer, answer.working_out) == ("The ball speeds up as it falls.", None)


def test_a_call_with_no_options_converts_as_it_always_did() -> None:
    read = to_bound_read(
        _bound(_leaf("17", _writing("Ringed option D.", mcq_choice="D"))), page_count=1, drops={}
    )
    (answer,) = read.answers
    assert answer.answer == "Ringed option D."


# --------------------------------------------------------------------------------------
# Which leaves are multiple choice, and their options
# --------------------------------------------------------------------------------------
def test_the_option_letters_are_found_for_every_multiple_choice_leaf() -> None:
    scheme = _scheme()
    options = mcq_option_letters(scheme)
    assert set(options) == {q.id for q in scheme.all_questions_flat() if not q.parts}
    assert set(options.values()) == {_ABCD}


def test_a_written_leaf_has_no_options() -> None:
    data = json.loads((_SCHEMES / "0625_m19_ms_12.json").read_text(encoding="utf-8"))
    for question in data["questions"]:
        if question["id"] == "17":
            question.update(type="recall", mcq_answer=None)
            question["answer_points"] = [{"id": "p1", "marks": 1, "point": "a written answer"}]
    options = mcq_option_letters(MarkScheme.model_validate(data))
    assert "17" not in options
    assert len(options) == 39
