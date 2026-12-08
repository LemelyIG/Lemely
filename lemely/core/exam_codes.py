"""Exam-board identifiers shared by every layer: subject codes and session labels.

A pure leaf module (it imports nothing from ``lemely``) so ``lemely.core.schemas``,
``lemely.db`` and the web layer can all read the same lists instead of restating them.
How a Pearson paper maps onto the ``papers`` identity lives in ``lemely.db.pearson_paper``.
"""

from __future__ import annotations

import re
from typing import Final, Literal, get_args

#: A session as a person reads it. ``January`` is Pearson Edexcel's only; Cambridge never
#: sits it. The four Cambridge labels keep their order, and ``January`` follows them.
SessionMonthLabel = Literal["May/June", "Oct/Nov", "Feb/Mar", "Specimen", "January"]

#: The labels a Cambridge paper can carry: ``SessionMonthLabel`` without ``January``.
CAMBRIDGE_SESSION_LABELS: Final[tuple[str, ...]] = get_args(SessionMonthLabel)[:4]

#: Pearson subject codes the platform accepts, exactly. ``4MA1`` is International GCSE
#: Mathematics A, ``4XMA1`` its modular cash-in, ``4WM`` the modular units (unit 1 or 2,
#: Foundation or Higher).
PEARSON_SUBJECT_CODES: Final[frozenset[str]] = frozenset({"4MA1", "4XMA1", "4WM"})

# Longest first, so alternation never stops on a prefix of a longer code.
_PEARSON_ALTERNATION: Final = "|".join(sorted(PEARSON_SUBJECT_CODES, key=len, reverse=True))

#: A subject code the platform stores: Cambridge's four digits, or exactly one Pearson code.
EXAM_SUBJECT_CODE_RE: Final = re.compile(rf"\d{{4}}|{_PEARSON_ALTERNATION}")

#: Message for a code that matches neither shape. Plain, no internals.
EXAM_SUBJECT_CODE_MESSAGE: Final = (
    "subject_code must be a four-digit CAIE syllabus code or a Pearson code "
    "(4MA1, 4XMA1, 4WM), got {code!r}."
)
