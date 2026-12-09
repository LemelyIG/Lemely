"""Inventory parsed schemes without claiming they are official truth."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PAPERS = (
    "0625_s23_42",
    "0625_w24_42",
    "0625_s25_43",
    "0625_m21_62",
    "0625_s23_61",
    "0625_s25_63",
    "0580_w23_21",
    "0580_w24_23",
    "0580_s25_22",
    "0580_w23_43",
    "0580_w24_41",
    "0580_s25_42",
)


@dataclass(frozen=True)
class ParsedLeaf:
    id: str
    marks: int
    points: tuple[dict[str, Any], ...]
    scoring_rule: dict[str, Any] | None = None
    """The corpus question's explicit rule, kept as written for production's validator."""


@dataclass(frozen=True)
class ParsedScheme:
    paper: str
    maximum_mark: int
    sha256: str
    leaves: tuple[ParsedLeaf, ...]


def _leaves(questions: list[dict[str, Any]]) -> Iterator[ParsedLeaf]:
    for question in questions:
        parts = question.get("parts") or []
        marks = question["marks"]
        points = question.get("answer_points") or []
        if points or (marks and not parts):
            yield ParsedLeaf(question["id"], marks, tuple(points), question.get("scoring_rule"))
        yield from _leaves(parts)


def load_scheme(directory: Path, paper: str) -> ParsedScheme:
    """Load only an approved paper, preserve its point IDs and pin its bytes."""
    if paper not in PAPERS:
        raise ValueError("paper is not in the selected set")
    subject, session, variant = paper.split("_")
    raw = (directory / f"{subject}_{session}_ms_{variant}.json").read_bytes()
    data = json.loads(raw)
    leaves = tuple(_leaves(data["questions"]))
    ids = [leaf.id for leaf in leaves]
    maximum_mark = data["metadata"]["maximum_mark"]
    if len(ids) != len(set(ids)) or sum(leaf.marks for leaf in leaves) != maximum_mark:
        raise ValueError(f"inconsistent parsed scheme: {paper}")
    return ParsedScheme(paper, maximum_mark, hashlib.sha256(raw).hexdigest(), leaves)
