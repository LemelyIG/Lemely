"""Scoring for the M-ALL smoke run: what each reader returned, against ``truth.jsonl``.

One outcome per question. The denominator is every question of every paper the path was run
on, so a paper the reader failed, a paper the binding gate held, a question the binder could
not place and an answer that is not an option all count against the path. Papers not run at
all (the spend guard stopped the run first) are left out and listed.

Marks follow production's deterministic MCQ rule (``correction_ai._build_mcq_corrected``): no
answer is a missing answer, an answer that is not one of A to D is invalid, any other is
right exactly when it equals the key.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

    from lemely.core.schemas import ExtractedAnswers

LETTERS = "ABCD"
#: The label reader's explicit final choice for two or more options still standing (not a letter:
#: production marks it 0 and sends it to review, which is right for a student's double).
MULTIPLE = "multiple"
_SET = re.compile(r"\s*[A-D](?:\s*(?:,|;|/|&|\band\b|\s)\s*[A-D])+\s*", re.IGNORECASE)

#: Outcome names, in the order the report lists them.
CORRECT = "correct"
OUTCOMES = (
    CORRECT,
    "wrong_option",
    "missed_mark",
    "phantom_mark",
    "wrong_double",
    "extra_mark",
    "invalid_option",
    "held",
    "paper_failed",
)


def load_truth(path: Path) -> dict[str, list[dict[str, Any]]]:
    """``truth.jsonl`` grouped by paper id."""
    by_paper: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            by_paper[row["paper_id"]].append(row)
    return dict(by_paper)


def option_letters(answer: str | None) -> frozenset[str] | None:
    """The options an answer names, or ``None`` when it is not options at all.

    ``None`` and ``""`` name no option (an empty set). One letter, or letters joined by a
    comma, semicolon, slash, ampersand, ``and`` or space, are the options. Anything else
    (``"B)"``, ``"none"``, a sentence) is not an option answer.
    """
    if answer is None or answer == "":
        return frozenset()
    if answer.upper() in LETTERS and len(answer) == 1:
        return frozenset(answer.upper())
    if _SET.fullmatch(answer):
        return frozenset(re.findall(r"\b[A-D]\b", answer.upper()))
    return None


def expected_letters(row: Mapping[str, Any]) -> frozenset[str]:
    """The options the student's final marks name: none for a blank, two for a double."""
    return frozenset(row["chosen"])


@dataclass(frozen=True)
class Read:
    """What a path returned for one question."""

    answer: str | None
    #: "answered" | "absent" (the reader gave nothing) | "unbound" (no label lined up) | "failed"
    state: str
    #: What the reader said it saw (``working_out``): evidence for a person, never scored.
    evidence: str | None = None


def classify(row: Mapping[str, Any], read: Read) -> str:
    """The outcome of one question: one of :data:`OUTCOMES`."""
    if read.state == "failed":
        return "paper_failed"
    if read.state == "unbound":
        return "held"
    expected = expected_letters(row)
    if read.answer is not None and read.answer.strip().lower() == MULTIPLE:
        if not expected:
            return "phantom_mark"
        return CORRECT if len(expected) == 2 else "extra_mark"
    got = option_letters(read.answer)
    if got is None:
        return "invalid_option"
    if got == expected:
        return CORRECT
    if not expected:
        return "phantom_mark"
    if len(expected) == 2:
        return "wrong_double"
    if not got:
        return "missed_mark"
    if len(got) == 2:
        return "extra_mark"
    return "wrong_option"


def production_mark(key: str, answer: str | None) -> int:
    """1 when production's deterministic MCQ rule would award the mark."""
    if answer is None or answer == "":
        return 0
    return int(answer.upper() in LETTERS and answer.upper() == key)


def truth_mark(row: Mapping[str, Any]) -> int:
    """1 when the student's final single mark is the key; a blank or a double earns nothing."""
    chosen = list(row["chosen"])
    return int(len(chosen) == 1 and chosen[0] == row["key"])


def reads_from(result: ExtractedAnswers) -> dict[str, Read]:
    """The reads of one extraction result, by question id."""
    reads = {
        a.question_id: Read(a.answer, "answered", getattr(a, "working_out", None))
        for a in result.answers
        if a.question_id not in set(result.unbound_question_ids)
    }
    for qid in result.unbound_question_ids:
        reads[qid] = Read(None, "unbound")
    return reads


def score_paper(
    rows: Iterable[Mapping[str, Any]],
    *,
    path: str,
    result: ExtractedAnswers | None,
    error: str | None = None,
) -> list[dict[str, Any]]:
    """One outcome record per question of one paper on one path.

    ``result`` is ``None`` when the extraction raised (``error`` says what): every question
    is then ``paper_failed``. A result the binding gate held counts every question as
    ``held``, whatever answers it carries: a held paper is not marked.
    """
    reads: dict[str, Read] = {}
    verdict = None
    if result is not None:
        reads = reads_from(result)
        verdict = result.binding.verdict if result.binding is not None else None
    out: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda r: int(r["question_id"])):
        qid = str(row["question_id"])
        if result is None:
            read = Read(None, "failed")
        elif verdict is not None and verdict != "pass":
            read = Read(None, "unbound")
        else:
            read = reads.get(qid, Read(None, "absent"))
        outcome = classify(row, read)
        held_or_failed = read.state in {"failed", "unbound"}
        out.append(
            {
                "path": path,
                "paper_id": row["paper_id"],
                "question_id": qid,
                "key": row["key"],
                "chosen": list(row["chosen"]),
                "status": row["status"],
                "style": row["style"],
                "pen": row["pen"],
                "profile": row["profile"],
                "rotation_deg": row["rotation_deg"],
                "blur_px": row["blur_px"],
                "noise_sigma": row["noise_sigma"],
                "channel": row.get("channel", "n/a"),
                "got": read.answer,
                "evidence": read.evidence,
                "state": read.state,
                "outcome": outcome,
                "truth_mark": truth_mark(row),
                "reader_mark": 0 if held_or_failed else production_mark(row["key"], read.answer),
                "verdict": verdict,
                "error": error,
            }
        )
    return out


def wilson(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """The Wilson 95% interval for a proportion; (0, 0) for an empty denominator."""
    if total == 0:
        return 0.0, 0.0
    p = successes / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def _rotation_bucket(deg: float) -> str:
    a = abs(deg)
    if a < 0.5:
        return "rotation <0.5 deg"
    if a < 1.5:
        return "rotation 0.5-1.5 deg"
    return "rotation >=1.5 deg"


def _group(
    rows: list[dict[str, Any]], key: Callable[[dict[str, Any]], object]
) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[str(key(r))].append(r)
    return {name: summarise_rows(rs) for name, rs in sorted(groups.items())}


def summarise_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts, accuracy with its interval, and mark changes for a set of outcome records."""
    n = len(rows)
    counts = Counter(r["outcome"] for r in rows)
    ok = counts[CORRECT]
    lo, hi = wilson(ok, n)
    false_credit = sum(1 for r in rows if r["reader_mark"] > r["truth_mark"])
    lost_credit = sum(1 for r in rows if r["reader_mark"] < r["truth_mark"])
    return {
        "questions": n,
        "correct": ok,
        "accuracy": ok / n if n else 0.0,
        "ci95": [lo, hi],
        "outcomes": {name: counts[name] for name in OUTCOMES if counts[name]},
        "truth_marks": sum(r["truth_mark"] for r in rows),
        "reader_marks": sum(r["reader_mark"] for r in rows),
        "false_credit": false_credit,
        "lost_credit": lost_credit,
    }


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Everything the report prints for one path: overall, per paper and the cuts."""
    per_paper = _group(rows, lambda r: r["paper_id"])
    for name, summary in per_paper.items():
        verdicts = {r["verdict"] for r in rows if r["paper_id"] == name}
        summary["verdict"] = sorted(str(v) for v in verdicts)
        delta = summary["reader_marks"] - summary["truth_marks"]
        summary["mark_change"] = delta
        summary["direction"] = "up" if delta > 0 else "down" if delta < 0 else "none"
    return {
        "overall": summarise_rows(rows),
        "by_paper": per_paper,
        "by_status": _group(rows, lambda r: r["status"]),
        "by_style": _group(rows, lambda r: r["style"]),
        "by_profile": _group(rows, lambda r: r["profile"]),
        "by_channel": _group(rows, lambda r: r.get("channel", "n/a")),
        "by_pen": _group(rows, lambda r: r["pen"]),
        "by_rotation": _group(rows, lambda r: _rotation_bucket(float(r["rotation_deg"]))),
        "by_blur": _group(rows, lambda r: "blur" if float(r["blur_px"]) > 0 else "no blur"),
        "by_noise": _group(rows, lambda r: "noise" if float(r["noise_sigma"]) > 0 else "no noise"),
    }
