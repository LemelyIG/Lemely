"""Exact observed-option and independent blank-evidence rules (v17 §3.3)."""

from __future__ import annotations

import pytest

import lemely.core.missing_pages_mcq as missing_pages


def _api():
    names = ("OptionRead", "OptionRegion", "InkEvidence", "check_exact_option")
    result = tuple(getattr(missing_pages, name, None) for name in names)
    assert all(item is not None for item in result), "MCQ exact-option API is not implemented"
    return result


def _case(first_option: str, second_option: str, *, ink: str = "unknown", **changes: object):
    OptionRead, OptionRegion, InkEvidence, check = _api()
    region = OptionRegion(
        question_id="7",
        page_id="photo-1",
        region_id="7-options",
        readable=True,
        uncropped=True,
        identified=True,
        writable_verified=True,
    )
    one = OptionRead(
        question_id="7",
        page_id="photo-1",
        region_id="7-options",
        option=first_option,
        read_id="read-1",
        readable=True,
        uncropped=True,
    )
    two = OptionRead(
        question_id="7",
        page_id="photo-1",
        region_id="7-options",
        option=second_option,
        read_id="read-2",
        readable=True,
        uncropped=True,
    )
    evidence = InkEvidence(
        question_id="7", page_id="photo-1", region_id="7-options", ink=ink, independent_local=True
    )
    return check(
        changes.get("region", region),
        changes.get("first", one),
        changes.get("second", two),
        changes.get("ink_evidence", evidence),
    )


@pytest.mark.parametrize("option", ["A", "B", "C", "D"])
def test_agreeing_exact_options_pass_even_if_the_option_is_wrong(option: str) -> None:
    result = _case(option, option)
    assert result.option == option
    assert result.resolved


def test_the_same_read_cannot_count_as_two_distinct_reads() -> None:
    OptionRead, _, _, _ = _api()
    assert "read_id" in OptionRead.__dataclass_fields__
    read = OptionRead(
        question_id="7",
        page_id="photo-1",
        region_id="7-options",
        option="A",
        read_id="one",
        readable=True,
        uncropped=True,
    )
    assert not _case("A", "A", first=read, second=read).resolved


def test_two_different_wrong_options_do_not_pass_as_equal_zero_marks() -> None:
    result = _case("A", "D")
    assert not result.resolved
    assert result.option is None


def test_blank_requires_both_readers_and_independent_absence_of_ink() -> None:
    assert _case("blank", "blank", ink="absent").resolved
    assert not _case("blank", "blank", ink="present").resolved
    assert not _case("blank", "blank", ink="unknown").resolved
    assert not _case("A", "blank", ink="absent").resolved


@pytest.mark.parametrize("state", ["multiple", "unreadable"])
def test_both_readers_agreeing_on_unresolved_state_does_not_pass(state: str) -> None:
    assert not _case(state, state, ink="present").resolved


@pytest.mark.parametrize("field", ["question_id", "page_id", "region_id"])
def test_either_read_must_match_the_pinned_question_image_and_region(field: str) -> None:
    OptionRead, _, _, _ = _api()
    data = {
        "question_id": "7",
        "page_id": "photo-1",
        "region_id": "7-options",
        "option": "A",
        "readable": True,
        "uncropped": True,
    }
    data[field] = "other"
    assert not _case("A", "A", first=OptionRead(**data, read_id="read-1")).resolved
    assert not _case("A", "A", second=OptionRead(**data, read_id="read-2")).resolved


def test_blank_ink_evidence_must_match_the_pinned_region() -> None:
    _, _, InkEvidence, _ = _api()
    evidence = InkEvidence(
        question_id="7",
        page_id="other",
        region_id="7-options",
        ink="absent",
        independent_local=True,
    )
    assert not _case("blank", "blank", ink_evidence=evidence).resolved


def test_cropped_or_unreadable_region_cannot_pass() -> None:
    _, OptionRegion, _, _ = _api()
    for values in ({"readable": False}, {"uncropped": False}, {"identified": False}):
        fields = {
            "readable": True,
            "uncropped": True,
            "identified": True,
            "writable_verified": True,
            **values,
        }
        region = OptionRegion(question_id="7", page_id="photo-1", region_id="7-options", **fields)
        assert not _case("A", "A", region=region).resolved


def test_blank_requires_verified_writable_page() -> None:
    _, OptionRegion, _, _ = _api()
    region = OptionRegion(
        question_id="7",
        page_id="photo-1",
        region_id="7-options",
        readable=True,
        uncropped=True,
        identified=True,
        writable_verified=False,
    )
    assert not _case("blank", "blank", ink="absent", region=region).resolved


@pytest.mark.parametrize("field", ["readable", "uncropped"])
def test_either_read_requires_a_readable_uncropped_region(field: str) -> None:
    OptionRead, _, _, _ = _api()
    fields = {
        "question_id": "7",
        "page_id": "photo-1",
        "region_id": "7-options",
        "option": "A",
        "readable": True,
        "uncropped": True,
        field: False,
    }
    assert not _case("A", "A", first=OptionRead(**fields, read_id="read-1")).resolved
    assert not _case("A", "A", second=OptionRead(**fields, read_id="read-2")).resolved


def test_blank_needs_local_independent_ink_evidence() -> None:
    _, _, InkEvidence, _ = _api()
    evidence = InkEvidence(
        question_id="7",
        page_id="photo-1",
        region_id="7-options",
        ink="absent",
        independent_local=False,
    )
    assert not _case("blank", "blank", ink_evidence=evidence).resolved
