"""Guards on the missing-pages copy that live on the Python side (owner decision 118).

The words are in one place, ``web/src/lib/missingPagesCopy.ts`` (the web test pins each line).
These tests keep the server and that file from drifting apart: the result line the stored report
carries must be the approved one, every code the server can return must be known to the copy file,
and nothing may say what v17 §3.5 item 4 forbids.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from lemely.core.missing_pages import MISSING_AS_ZERO_TEXT
from lemely.core.missing_pages.types import MissingListInvalid
from lemely.db.missing_pages_lifecycle import MISSING_FOUND_EARLIER, QUEUE_EXPIRED, WORKER_LOST

ROOT = Path(__file__).resolve().parent.parent
COPY_TS = ROOT / "web" / "src" / "lib" / "missingPagesCopy.ts"
CLAIM_PY = ROOT / "lemely" / "db" / "missing_pages_claim.py"

APPROVED_RESULT = "Missing page: scored 0."  # decision 118, "Result"

# What the words may never say (v17 §3.5 item 4), and any promise of a grade.
BANNED = (
    re.compile(r"left out of the total", re.IGNORECASE),
    re.compile(r"removed from the (?:score|total|mark)", re.IGNORECASE),
    re.compile(r"supplied marks? only", re.IGNORECASE),
    re.compile(r"\bgrades?\b", re.IGNORECASE),
)


def banned_in(text: str) -> list[str]:
    """Every banned pattern found in ``text``."""
    return [pattern.pattern for pattern in BANNED if pattern.search(text)]


def ts_result_line(source: str) -> str | None:
    """The string ``RESULT_MISSING`` is set to in the copy file, or ``None`` if it is not found."""
    match = re.search(r'export const RESULT_MISSING = "((?:[^"\\]|\\.)*)"', source)
    return match.group(1) if match else None


def ts_strings(source: str) -> list[str]:
    """Every quoted or template string of the copy file, comments left out (they name the bans)."""
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)
    code = re.sub(r"//[^\n]*", "", code)
    return [a or b for a, b in re.findall(r'"((?:[^"\\]|\\.)*)"|`([^`]*)`', code)]


def ts_codes(source: str) -> set[str]:
    """The codes listed in ``MISSING_PAGES_CODES`` of the copy file (empty if not found)."""
    match = re.search(r"export const MISSING_PAGES_CODES = \[(.*?)\] as const", source, re.DOTALL)
    return set(re.findall(r'"([a-z_]+)"', match.group(1))) if match else set()


def server_codes() -> set[str]:
    """Every code the missing-pages server can return or end a run with, read from the code."""
    refused = set(re.findall(r'_refused\(\s*"([a-z_]+)"', CLAIM_PY.read_text(encoding="utf-8")))
    return refused | {WORKER_LOST, QUEUE_EXPIRED, MISSING_FOUND_EARLIER, MissingListInvalid.code}


def unknown_to_copy(codes: set[str], source: str) -> set[str]:
    """The server codes the copy file does not list."""
    return codes - ts_codes(source)


@pytest.fixture(scope="module")
def copy_source() -> str:
    return COPY_TS.read_text(encoding="utf-8")


# --- the result line ---------------------------------------------------------------------------


def test_the_stored_report_carries_the_approved_result_line() -> None:
    assert MISSING_AS_ZERO_TEXT == APPROVED_RESULT


def test_the_web_copy_file_and_the_stored_report_say_the_same() -> None:
    source = COPY_TS.read_text(encoding="utf-8")
    assert ts_result_line(source) == MISSING_AS_ZERO_TEXT


def test_the_comparison_goes_red_when_the_two_drift() -> None:
    source = COPY_TS.read_text(encoding="utf-8").replace(APPROVED_RESULT, "Missing page: zero.")
    assert ts_result_line(source) != MISSING_AS_ZERO_TEXT


def test_the_result_line_is_found_not_assumed(copy_source: str) -> None:
    assert ts_result_line(copy_source) is not None
    assert ts_result_line("export const SOMETHING_ELSE = 1") is None


# --- the codes ---------------------------------------------------------------------------------


def test_the_scan_finds_the_codes_it_is_meant_to_guard(copy_source: str) -> None:
    # An empty scan would pass every drift test below, so it must find real codes.
    assert {"already_running", "try_later", "pages_changed", "consent_changed"} <= server_codes()
    assert {"worker_lost", "queue_expired", "missing_found_earlier"} <= server_codes()
    assert len(ts_codes(copy_source)) >= 10


def test_every_code_the_server_returns_is_known_to_the_copy_file(copy_source: str) -> None:
    assert unknown_to_copy(server_codes(), copy_source) == set()


def test_a_new_server_code_without_copy_is_caught(copy_source: str) -> None:
    assert unknown_to_copy(server_codes() | {"some_new_code"}, copy_source) == {"some_new_code"}


def test_a_code_dropped_from_the_copy_file_is_caught(copy_source: str) -> None:
    dropped = copy_source.replace('  "try_later",\n', "", 1)
    assert dropped != copy_source
    assert unknown_to_copy(server_codes(), dropped) == {"try_later"}


def test_the_copy_file_never_renames_a_code(copy_source: str) -> None:
    assert {
        "clearer_photos_needed",
        "answer_sheet_unsupported",
        "nothing_missing",
        "regrade_first",
    } <= ts_codes(copy_source)


def test_the_start_fault_has_its_own_code_apart_from_the_daily_limit(copy_source: str) -> None:
    # Decision 120: ``try_later`` is only the daily limit; the claim fault that cannot happen
    # under held locks is ``could_not_start``. The copy file lists both, so neither is unknown.
    assert {"try_later", "could_not_start"} <= ts_codes(copy_source)
    assert unknown_to_copy({"try_later", "could_not_start"}, copy_source) == set()
    assert unknown_to_copy(
        {"could_not_start"}, copy_source.replace('  "could_not_start",\n', "")
    ) == {"could_not_start"}


# --- what the words may never say --------------------------------------------------------------


def test_the_result_line_says_none_of_the_banned_things() -> None:
    assert banned_in(MISSING_AS_ZERO_TEXT) == []
    assert not re.search(r"[!\u2014\u2013]", MISSING_AS_ZERO_TEXT)


def test_the_copy_file_values_say_none_of_the_banned_things(copy_source: str) -> None:
    prose = [v for v in ts_strings(copy_source) if " " in v]  # sentences, not code names
    assert len(prose) >= 13
    assert [v for v in prose if banned_in(v)] == []


@pytest.mark.parametrize(
    "planted",
    [
        "Questions 4-6 are left out of the total.",
        "Removed from the score.",
        "Only supplied marks only count.",
        "Your grade is unchanged.",
    ],
)
def test_the_guard_goes_red_on_planted_wording(planted: str) -> None:
    assert banned_in(planted) != []


def test_planting_a_banned_phrase_in_the_consent_string_is_caught(copy_source: str) -> None:
    planted = copy_source.replace(
        "are on missing pages. They'll score 0.",
        "are left out of the total. They'll score 0.",
    )
    assert planted != copy_source
    assert [v for v in ts_strings(planted) if banned_in(v)] != []
