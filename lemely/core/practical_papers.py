"""Which practical tests Lemely marks like a theory paper.

A paper the catalogue flags ``practical`` (``syllabus_papers.practical``) is refused, hidden from
every picker and left out of the coverage grid (owner decisions 71 and 80), except the ones named
here. These are marked like theory: their mark schemes are ingested, they are offered in the
pickers, a scan of one is marked and the coverage grid expects them. A marking rule that rests on
a candidate's own readings ("consistent with their readings") is encoded as printed.

Paper 5 (Practical Test) of the IGCSE sciences 0610, 0620 and 0625 is marked (owner, 2026-12-12
ingestion run, T0.3b). The table names papers, not subjects: 0625 also flags Paper 6 (Alternative
to Practical) ``practical``, and that paper stays refused until the owner decides otherwise.
"""

from __future__ import annotations

from typing import Final

#: ``(subject code, paper number)`` of each practical test that is marked like theory.
MARKED_PRACTICAL_PAPERS: Final[frozenset[tuple[str, int]]] = frozenset(
    {("0610", 5), ("0620", 5), ("0625", 5)}
)


def marked_practical_papers() -> frozenset[tuple[str, int]]:
    """Every ``(subject code, paper number)`` whose practical test is marked like theory."""
    return MARKED_PRACTICAL_PAPERS


def marks_practical_paper(subject_code: str, paper_number: int) -> bool:
    """True when this practical test is marked like a theory paper."""
    return (subject_code, paper_number) in marked_practical_papers()
