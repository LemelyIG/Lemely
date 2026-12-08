"""Whole-question arithmetic for papers with optional sections."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


@dataclass(frozen=True)
class OptionalSection:
    """Top-level questions, in paper order, of which only ``answer_count`` count."""

    question_ids: tuple[str, ...]
    answer_count: int

    def __post_init__(self) -> None:
        """Store members as a tuple and reject malformed sections."""
        question_ids = tuple(self.question_ids)
        object.__setattr__(self, "question_ids", question_ids)
        if not all(isinstance(qid, str) and qid for qid in question_ids):
            raise ValueError("optional section question IDs must be nonempty strings")
        if len(set(question_ids)) != len(question_ids):
            raise ValueError("optional section question IDs must be unique")
        if type(self.answer_count) is not int or self.answer_count < 1:
            raise ValueError("optional section answer count must be a positive integer")
        if self.answer_count >= len(question_ids):
            raise ValueError("optional section must offer more questions than it requires")


@dataclass(frozen=True)
class PaperSelection:
    """The optional sections of a paper; every other top-level question is compulsory."""

    optional_sections: tuple[OptionalSection, ...]

    def __post_init__(self) -> None:
        """Store sections as a tuple and reject overlapping sections."""
        sections = tuple(self.optional_sections)
        object.__setattr__(self, "optional_sections", sections)
        if not sections:
            raise ValueError("paper selection needs at least one optional section")
        seen: set[str] = set()
        for section in sections:
            repeated = seen.intersection(section.question_ids)
            if repeated:
                raise ValueError(f"questions in more than one optional section: {sorted(repeated)}")
            seen.update(section.question_ids)


@dataclass(frozen=True)
class PaperScore:
    awarded: int
    available: int
    counted_question_ids: tuple[str, ...]


def _best(section: OptionalSection, values: Mapping[str, int]) -> list[str]:
    """Members with the highest values, earlier members winning ties, in paper order."""
    present = [qid for qid in section.question_ids if qid in values]
    counted = set(sorted(present, key=lambda qid: -values[qid])[: section.answer_count])
    return [qid for qid in present if qid in counted]


def _require_members(selection: PaperSelection, question_marks: Mapping[str, int]) -> None:
    missing = [
        qid
        for section in selection.optional_sections
        for qid in section.question_ids
        if qid not in question_marks
    ]
    if missing:
        raise ValueError(f"optional section questions are not on the paper: {missing}")


def available_marks(selection: PaperSelection, question_marks: Mapping[str, int]) -> int:
    """Highest total a candidate who follows the rubric can reach."""
    _require_members(selection, question_marks)
    total = sum(question_marks.values())
    for section in selection.optional_sections:
        total -= sum(question_marks[qid] for qid in section.question_ids)
        total += sum(question_marks[qid] for qid in _best(section, question_marks))
    return total


def score_paper(
    selection: PaperSelection,
    question_marks: Mapping[str, int],
    question_scores: Mapping[str, int],
) -> PaperScore:
    """Count compulsory scores plus the best ``answer_count`` scored members of each section."""
    available = available_marks(selection, question_marks)
    for qid, score in question_scores.items():
        if qid not in question_marks:
            raise ValueError(f"scored question is not on the paper: {qid}")
        if not 0 <= score <= question_marks[qid]:
            raise ValueError(f"score for question {qid} is outside 0..{question_marks[qid]}")
    awarded = sum(question_scores.values())
    counted: list[str] = []
    for section in selection.optional_sections:
        awarded -= sum(question_scores.get(qid, 0) for qid in section.question_ids)
        counted += _best(section, question_scores)
    awarded += sum(question_scores[qid] for qid in counted)
    return PaperScore(awarded=awarded, available=available, counted_question_ids=tuple(counted))


# Papers whose rubric lets the candidate leave questions out, so the mark scheme
# prints more marks than the paper is out of. The scheme does not print the
# rubric; it is read off the question paper. (syllabus, paper number, maximum
# mark) -> (compulsory marks, optional questions printed last, how many of them
# are answered, marks each). 5070 Paper 2 until 2022: "Section A ... The total
# mark for this section is 45", "Section B Answer three questions ... The total
# mark for this section is 30", four 10-mark questions (5070_s19_qp_21).
_OPTIONAL_SECTION_RUBRICS: dict[tuple[str, int, int], tuple[int, int, int, int]] = {
    ("5070", 2, 75): (45, 4, 3, 10),
}


def rubric_selection(
    subject_code: str,
    paper_number: int,
    maximum_mark: int,
    question_totals: Sequence[tuple[str, int]],
) -> PaperSelection | None:
    """The optional section of this paper, when its questions fit the paper's rubric.

    ``question_totals`` lists the top-level questions in paper order with the
    marks each one carries. The rubric holds only when the paper has exactly the
    shape the question paper states: the compulsory questions add up to the
    compulsory total and each optional question carries the stated marks. Any
    other shape, or a paper with no optional section, returns ``None`` and the
    plain total applies.
    """
    rubric = _OPTIONAL_SECTION_RUBRICS.get((subject_code, paper_number, maximum_mark))
    if rubric is None:
        return None
    compulsory_marks, offered, answered, marks_each = rubric
    ids = [qid for qid, _ in question_totals]
    totals = [marks for _, marks in question_totals]
    if len(ids) <= offered or len(set(ids)) != len(ids):
        return None
    if sum(totals[:-offered]) != compulsory_marks or set(totals[-offered:]) != {marks_each}:
        return None
    return PaperSelection((OptionalSection(tuple(ids[-offered:]), answered),))
