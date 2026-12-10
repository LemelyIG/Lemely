"""fin4 accepts a scheme only when its question ids form a hierarchy the label binders can follow.

Lane L1 found 15 of 75 fin4 schemes whose totals matched and whose tree was wrong: questions under
the wrong parent, a missing middle container, numbered pieces the paper never prints. The cases
below are reduced from three of them (ids and marks kept, text synthetic), plus the one whose parts
had no container at all. A broken candidate is rejected by normalisation, so it takes the existing
path: one strict redo, then fail closed.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from lemely.core.loose_schemas import MarkScheme
from lemely.io.fin4_scheme_parser import SchemeFallbackFailed, rejection_note
from lemely.io.scheme_parse_post import (
    SchemeNormalizationError,
    leaf_marks,
    normalize_scheme,
    require_hierarchy,
)
from lemely.io.scheme_parse_repair import apply_question_patch, check_reply, revalidate_object
from tests.test_fin4_parser import (
    _cached_files,
    _FakeClient,
    _parser,
    _pdf,
    _Reply,
)
from tests.test_fin4_post import METADATA, make, node


def _rejected(*questions: dict[str, Any]) -> SchemeNormalizationError:
    with pytest.raises(SchemeNormalizationError) as caught:
        require_hierarchy(normalize_scheme(make(*questions)))
    return caught.value


# 0580_s20_ms_21 question 17: 17a_i and 17a_ii sit directly under 17, and 17a is missing.
MISSING_CONTAINER = node(
    "17",
    0,
    parts=[
        node("17a_i", 1, parent="17"),
        node("17a_ii", 2, parent="17"),
        node("17b", 2, parent="17"),
    ],
)

# 0625_m19_ms_42 question 2: (b)(i) is printed as one [4]; the pieces 2b_i_1 and 2b_i_2 are not.
UNPRINTED_PIECES = node(
    "2",
    0,
    parts=[
        node("2a", 2, parent="2"),
        node(
            "2b",
            0,
            parent="2",
            parts=[
                node(
                    "2b_i",
                    0,
                    parent="2b",
                    parts=[node("2b_i_1", 2, parent="2b_i"), node("2b_i_2", 2, parent="2b_i")],
                ),
                node("2b_ii", 1, parent="2b"),
            ],
        ),
    ],
)

# 0580_s24_ms_41: question 5 is nested inside question 4.
QUESTION_INSIDE_QUESTION = node(
    "4", 0, parts=[node("4a", 2, parent="4"), node("5", 0, parts=[node("5a", 2, parent="5")])]
)

# 0625_w22_ms_43: 5a, 5b and 5c are top-level rows and no row 5 exists.
PARTS_WITHOUT_CONTAINER = (
    node("4", 0, parts=[node("4a", 1, parent="4")]),
    node("5a", 1),
    node("5b", 1),
    node("5c", 1),
)

# 0580_s23_ms_41: 5b is nested under 5a but says its parent is 5.
NESTING_DISAGREES_WITH_PARENT_ID = node(
    "5",
    0,
    parts=[
        node(
            "5a",
            0,
            parent="5",
            parts=[node("5a_i", 1, parent="5a"), node("5b", 1, parent="5")],
        )
    ],
)


def test_a_part_under_a_question_that_skips_its_container_is_rejected() -> None:
    error = _rejected(MISSING_CONTAINER)
    assert error.reason == "broken_hierarchy"
    assert error.ids == ("17a_i", "17a_ii")


def test_numbered_pieces_the_paper_does_not_print_are_rejected() -> None:
    error = _rejected(UNPRINTED_PIECES)
    assert error.reason == "broken_hierarchy"
    assert error.ids == ("2b_i_1", "2b_i_2")


def test_a_question_nested_inside_another_question_is_rejected() -> None:
    error = _rejected(QUESTION_INSIDE_QUESTION)
    assert error.reason == "broken_hierarchy"
    assert error.ids == ("5",)


def test_parts_with_no_container_row_are_rejected() -> None:
    error = _rejected(*PARTS_WITHOUT_CONTAINER)
    assert error.reason == "broken_hierarchy"
    assert error.ids == ("5a", "5b", "5c")


def test_a_parent_id_that_disagrees_with_the_nesting_is_rejected() -> None:
    error = _rejected(NESTING_DISAGREES_WITH_PARENT_ID)
    assert error.reason == "broken_hierarchy"
    assert error.ids == ("5b",)


def test_an_id_that_does_not_extend_its_parents_is_rejected() -> None:
    assert _rejected(node("1", 0, parts=[node("2b", 1, parent="1")])).ids == ("2b",)


def test_a_correct_hierarchy_is_accepted_in_every_representation() -> None:
    nested = node(
        "1",
        0,
        parts=[
            node(
                "1a",
                0,
                parent="1",
                parts=[
                    node(
                        "1a_i",
                        0,
                        parent="1a",
                        parts=[node("1a_i_a", 1, parent="1a_i"), node("1a_i_b", 1, parent="1a_i")],
                    ),
                    node("1a_ii", 1, parent="1a"),
                ],
            ),
            node("1b", 2, parent="1"),
            node("1b_cont", 1, parent="1"),
        ],
    )
    flat = (node("2", 0), node("2a", 3, parent="2"), node("2b", 1, parent="2"))
    punctuated = node(
        "3", 0, parts=[node("3(a)", 0, parent="3", parts=[node("3(a)(i)", 1, parent="3(a)")])]
    )
    scheme = require_hierarchy(normalize_scheme(make(nested, *flat, punctuated)))
    assert sum(leaf_marks(scheme).values()) == 1 + 1 + 1 + 2 + 1 + 3 + 1 + 1


def test_a_bare_number_with_roman_children_is_accepted() -> None:
    scheme = require_hierarchy(
        normalize_scheme(
            make(node("1", 0, parts=[node("1_i", 1, parent="1"), node("1_ii", 1, parent="1")]))
        )
    )
    assert leaf_marks(scheme) == {"1_i": 1, "1_ii": 1}


def test_an_id_that_is_not_a_question_number_is_left_alone() -> None:
    assert require_hierarchy(make(node("section_a", 2))).questions[0].id == "section_a"


# ------------------------------------------------------- the stored real replies

REPLAY = Path(__file__).parent / "fixtures" / "fin4" / "replay"


def _recorded(name: str) -> list[str]:
    replay = json.loads((REPLAY / f"{name}.json").read_text())
    return [reply["text"] for reply in replay["replies"]]


def test_the_recorded_0625_s25_43_retry_reply_is_rejected() -> None:
    """The reply fin4 once accepted: 3b_i, 3b_ii, 4b_i ... sit under their question, no 3b."""
    scheme = MarkScheme.model_validate_json(_recorded("0625_s25_43")[1])
    with pytest.raises(SchemeNormalizationError) as caught:
        require_hierarchy(normalize_scheme(scheme))
    assert caught.value.reason == "broken_hierarchy"
    assert {"3b_i", "3b_ii", "4b_i", "6c_i", "8a_i"} <= set(caught.value.ids)


def test_the_recorded_0625_m22_32_targeted_merge_is_rejected_and_its_redo_reply_accepted() -> None:
    replies = _recorded("0625_m22_32")
    check = check_reply(replies[0], structural=True)
    merged = copy.deepcopy(check.obj)
    apply_question_patch(merged, 5, replies[1])
    scheme, _ = revalidate_object(merged)
    assert scheme is not None
    with pytest.raises(SchemeNormalizationError) as caught:
        require_hierarchy(normalize_scheme(scheme))
    assert caught.value.ids == ("1b_i", "1b_ii", "2b_i", "2b_ii", "3b_i", "3b_ii")
    redo = MarkScheme.model_validate_json(replies[3])
    assert require_hierarchy(normalize_scheme(redo)) is not None


# ------------------------------------------------------------------ the fin4 acceptance


def _reply(*questions: dict[str, Any], maximum: int) -> _Reply:
    return _Reply(
        json.dumps(
            {"metadata": {**METADATA, "maximum_mark": maximum}, "questions": list(questions)}
        )
    )


def test_a_broken_hierarchy_goes_through_the_strict_redo_and_a_clean_redo_is_accepted(
    tmp_path: Path,
) -> None:
    clean = node(
        "17",
        0,
        parts=[
            node(
                "17a",
                0,
                parent="17",
                parts=[node("17a_i", 1, parent="17a"), node("17a_ii", 2, parent="17a")],
            ),
            node("17b", 2, parent="17"),
        ],
    )
    client = _FakeClient([_reply(MISSING_CONTAINER, maximum=5), _reply(clean, maximum=5)])
    with capture_logs() as logs:
        scheme = _parser(tmp_path, client, maximum=5)(_pdf(tmp_path))
    assert client.phases == ["full", "redo"]
    assert leaf_marks(scheme) == {"17a_i": 1, "17a_ii": 2, "17b": 2}
    assert [e["reason"] for e in logs if e["event"] == "fin4_scheme_rejected"] == [
        "broken_hierarchy"
    ]
    assert len(_cached_files(tmp_path)) == 1


def test_a_hierarchy_that_stays_broken_fails_closed_and_is_never_cached(tmp_path: Path) -> None:
    broken = _reply(UNPRINTED_PIECES, maximum=5)
    client = _FakeClient([broken, broken])
    with capture_logs() as logs, pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client, maximum=5)(_pdf(tmp_path))
    assert info.value.reason == "normalization"
    assert client.phases == ["full", "redo"]
    assert _cached_files(tmp_path) == []
    assert [e["reason"] for e in logs if e["event"] == "fin4_scheme_rejected"] == [
        "broken_hierarchy"
    ] * 2


def test_a_cached_scheme_with_a_broken_hierarchy_is_not_served(tmp_path: Path) -> None:
    """A stored accepted scheme must still pass acceptance, or it is read again."""
    from lemely.io.fin4_scheme_parser import _read_cached, _write_cached

    path = tmp_path / "entry.json"
    _write_cached(path, "k", MarkScheme.model_validate(make(MISSING_CONTAINER).model_dump()))
    assert _read_cached(path, "k") is None


def test_the_correction_after_a_rejected_retry_names_the_hierarchy_not_a_repeated_row() -> None:
    assert "parent" in rejection_note("broken_hierarchy")
    assert "repeated a row" not in rejection_note("broken_hierarchy")
    assert "repeated a row" in rejection_note("conflicting_duplicate")
    assert "repeated a row" in rejection_note(None)
