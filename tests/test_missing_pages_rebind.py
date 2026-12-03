"""Pruning the scheme and the contradiction check (v17 §3.2, §3.4 items 2, 4 and 5)."""

from __future__ import annotations

import pytest

from lemely.core.binding import SeenLabel, SeenWriting, StreamItem
from lemely.core.label_sequence import bind_stream
from lemely.core.loose_schemas import MarkScheme, Question
from lemely.core.missing_pages import CompletenessBasis, MissingListInvalid, ProvenMissing
from lemely.core.missing_pages.rebind import (
    contradicts_missing,
    prune_scheme,
    scored_ids,
)


def _leaf(qid: str, parent: str | None = None) -> Question:
    return Question.model_validate({"id": qid, "parent_id": parent, "marks": 1, "type": "recall"})


def _flat(count: int) -> MarkScheme:
    return MarkScheme.model_construct(questions=[_leaf(str(n)) for n in range(1, count + 1)])


def _stream(labels: list[int]) -> list[StreamItem]:
    items: list[StreamItem] = []
    for n in labels:
        items.append(SeenLabel(page=1, text=str(n), kind="printed"))
        items.append(SeenWriting(page=1, answer=f"a{n}"))
    return items


def _missing(scheme: MarkScheme, ids: list[str]) -> ProvenMissing:
    return ProvenMissing.from_committed(CompletenessBasis.KNOWN_MISSING_ZERO, ids, scheme)


def test_prune_removes_exactly_the_listed_leaves_in_paper_order() -> None:
    scheme = _flat(40)
    ids = [str(n) for n in range(31, 41)]
    pruned = prune_scheme(scheme, _missing(scheme, ids))
    assert scored_ids(pruned) == [str(n) for n in range(1, 31)]
    assert scored_ids(scheme) == [str(n) for n in range(1, 41)]  # the original is untouched


def test_prune_rejects_a_list_from_another_scheme() -> None:
    full = _flat(40)
    proof = _missing(full, [str(n) for n in range(31, 41)])
    with pytest.raises(MissingListInvalid):
        prune_scheme(_flat(30), proof)


def test_prune_drops_a_parent_only_when_every_part_is_listed() -> None:
    parent = Question.model_validate(
        {
            "id": "2",
            "marks": 2,
            "type": "recall",
            "parts": [_leaf("2a", "2").model_dump(), _leaf("2b", "2").model_dump()],
        }
    )
    scheme = MarkScheme.model_construct(questions=[_leaf("1"), parent, _leaf("3")])
    one = prune_scheme(scheme, _missing(scheme, ["2b"]))
    assert scored_ids(one) == ["1", "2a", "3"]
    assert [q.id for q in one.questions] == ["1", "2", "3"]
    both = prune_scheme(scheme, _missing(scheme, ["2a", "2b"]))
    assert scored_ids(both) == ["1", "3"]
    # A parent left with no part would otherwise become a marked leaf of its own.
    assert [q.id for q in both.questions] == ["1", "3"]


def test_a_read_that_aligns_a_listed_question_contradicts_the_proof() -> None:
    scheme = _flat(40)
    listed = _missing(scheme, [str(n) for n in range(31, 41)])
    clean = bind_stream(_stream(list(range(1, 31))), scheme)
    assert not contradicts_missing(clean, listed)
    # Labels 35-37 present: the full-scheme binding aligns 35 and 36.
    stray = bind_stream(_stream([*range(1, 31), 35, 36, 37]), scheme)
    assert contradicts_missing(stray, listed)


def test_a_placed_but_unbracketed_listed_label_contradicts_proof() -> None:
    scheme = _flat(40)
    listed = _missing(scheme, [str(n) for n in range(31, 41)])
    binding = bind_stream(_stream([*range(1, 31), 35]), scheme)
    assert binding.unaligned_reasons["35"] == "not_bracketed"
    assert contradicts_missing(binding, listed)


def test_a_page_pinned_to_an_excluded_page_contradicts_the_proof() -> None:
    scheme = _flat(40)
    listed = _missing(scheme, [str(n) for n in range(31, 41)])
    clean = bind_stream(_stream(list(range(1, 31))), scheme)
    assert not contradicts_missing(clean, listed, pinned_pages={1, 2}, excluded_pages={7, 8})
    assert contradicts_missing(clean, listed, pinned_pages={1, 7}, excluded_pages={7, 8})
