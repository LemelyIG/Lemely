"""The corpus scheme for 0580/43 Oct/Nov 2023 keeps 6(b) and 6(c) as two leaves.

The official scheme prints 6(b) for 3 marks and a separate ``6c`` row for 2 marks (page 6,
no brackets around the c); the parser once merged them into one 5-mark ``6b``.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from lemely.reference_admin.sources.scheme_corpus import load_manifest, read_scheme

MANIFEST = Path(__file__).resolve().parent.parent / "corpus" / "manifest.json"
NAME = "0580_w23_ms_43.json"

# Bracketed tariffs of each question on 0580_w23_qp_43.pdf, summed per question.
PRINTED_QUESTION_TOTALS = {
    "1": 12,
    "2": 11,
    "3": 9,
    "4": 7,
    "5": 14,
    "6": 12,
    "7": 11,
    "8": 17,
    "9": 14,
    "10": 14,
    "11": 9,
}


def _leaves() -> dict[str, int]:
    scheme = read_scheme(load_manifest(MANIFEST), NAME)
    return {q.id: q.marks for q in scheme.all_questions_flat() if not q.parts and q.marks > 0}


def test_question_six_leaves_match_the_printed_brackets() -> None:
    leaves = _leaves()
    six = {k: v for k, v in leaves.items() if k.startswith("6")}
    assert six == {"6a_i": 1, "6a_ii": 2, "6b": 3, "6c": 2, "6d": 4}


def test_every_question_total_matches_its_printed_tariffs() -> None:
    totals: Counter[str] = Counter()
    for leaf_id, marks in _leaves().items():
        match = re.match(r"\d+", leaf_id)
        assert match is not None
        totals[match.group()] += marks
    assert dict(totals) == PRINTED_QUESTION_TOTALS
    assert sum(totals.values()) == 130
