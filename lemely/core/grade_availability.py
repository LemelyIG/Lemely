"""Sessions for which no grade can be given, and the sentence a student reads instead.

Cambridge cancelled the June 2020 series and published no grade thresholds for it.
A paper from that series is still marked, and the mark is shown, but a grade worked
out from the boundaries of other sessions would be invented. The boundary resolver
falls back to those other sessions rather than failing, so this table, not the
resolver, says which sessions get no grade at all.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

#: Owner approval pending (see the PR body): the sentence shown in place of a grade
#: for a June 2020 paper. Change the wording here and nowhere else.
NO_GRADE_JUNE_2020_COPY = (
    "No grade thresholds were published for June 2020, so we show your mark without a grade."
)

#: ``(session month label, year)`` -> the sentence shown in place of the grade.
#: The labels are ``ExamMetadata.session_month`` values.
NO_GRADE_SESSIONS: Mapping[tuple[str, int], str] = {
    ("May/June", 2020): NO_GRADE_JUNE_2020_COPY,
}


def no_grade_note(session_month: str | None, session_year: int | None) -> str | None:
    """The sentence to show instead of a grade, or ``None`` when the session has grades.

    Total: an unknown or missing session has no note, so a caller never has to guard it.
    """
    if session_month is None or session_year is None:
        return None
    return NO_GRADE_SESSIONS.get((session_month, session_year))
