"""Switching on 0610 and 5070 must not move a single byte of what 0580 and 0625 send a model.

The launch plumbing (subject profiles, an O Level label, 5070 as a science syllabus) is
keyed by subject code, so a slip in it would reach the two subjects already live. This
pins every subject-keyed prompt those two subjects use as a digest taken from develop at
29cda1a6, the commit before the launch plumbing: the marker's shared prefix and user
prompt (with and without the paper's own principles, for the paper numbers 0625 sends
conventions for and the ones it does not), and the question, validity-check and
flashcard system prompts.

A failure names the subject, paper and principles case that moved. If the change is a
deliberate, measured prompt change, recompute the digests with
``group_digests()`` on the new tree and update ``PINNED`` in the same commit, saying
which measurement allowed it.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from lemely.core.loose_schemas import MarkScheme
from lemely.io.prompts.correction_ai import (
    build_marker_user_prompt,
    build_shared_prefix,
    default_marking_rules,
    marker_system_prompt,
    printed_principles,
    syllabus_conventions,
)
from lemely.io.prompts.flashcard_generation import build_flashcard_gen_system_prompt
from lemely.io.prompts.question_generation import (
    build_question_gen_system_prompt,
    build_validity_check_system_prompt,
)

_CASES = (
    ("0580", "Mathematics", 4),
    ("0580", "Mathematics", 2),
    ("0625", "Physics", 4),
    ("0625", "Physics", 2),
)
_OWN_PRINCIPLES = ["Marks are awarded for the printed answer."]

#: ``"<code>/<paper>/<own|none>"`` -> SHA-256 of that case's prompts, taken from develop 29cda1a6.
PINNED: dict[str, str] = {
    "0580/2/none": ("cf0039b19dc21f81b8f2070d420269301efcff08df57c321e37e000c6d970146"),
    "0580/2/own": ("0962f4fc25294821df18816a538db502a7fa01e8924a4bf8d7f72cf63bdfb6cb"),
    "0580/4/none": ("be650014e22285d9b52980b7679a093db92a288aad4423c7af4ccea9d52ed9c2"),
    "0580/4/own": ("8cdc8f4177195109c24e0e7c7769e019a024761fb62db0e944ba972530db678e"),
    "0625/2/none": ("757d24db1ca67cd858e1a6c2114194f907c854a7d7fb3f53b119097fe67f3742"),
    "0625/2/own": ("73ece3e92bbc95f672f07417cbbcddb84005a27229cb6e9dfc09c9e13c525abf"),
    "0625/4/none": ("09c7b7686bb6712b6f7e87bae530b9e36caeaab02eb8aebee894a18ee3ab2b21"),
    "0625/4/own": ("819ef52e34df871cf2cf67d66f127003bbaf76cecb7168529250fe94b9886b7a"),
}


def _scheme(code: str, name: str, paper: int, principles: list[str]) -> MarkScheme:
    return MarkScheme.model_validate(
        {
            "metadata": {
                "subject": name,
                "subject_code": code,
                "paper_number": paper,
                "paper_variant": 1,
                "session_month": "Oct/Nov",
                "session_year": 2024,
                "paper_type": "theory_extended",
                "maximum_mark": 4,
                "scheme_format": "point_based",
                "generic_marking_principles": principles,
            },
            "questions": [
                {
                    "id": "1a",
                    "marks": 2,
                    "type": "calculation",
                    "answer_points": [
                        {"id": "A1", "point": "6 N", "marks": 2, "math_mark_type": "A"}
                    ],
                }
            ],
        }
    )


def group_digests() -> dict[str, str]:
    """The digest of every case's prompts, keyed ``"<code>/<paper>/<own|none>"``."""
    digests: dict[str, str] = {}
    for code, name, paper in _CASES:
        for principles in ([], _OWN_PRINCIPLES):
            scheme = _scheme(code, name, paper, principles)
            meta = scheme.metadata
            conventions = syllabus_conventions(meta)
            texts = {
                "prefix_plain": build_shared_prefix(
                    scheme, reader_describes_drawings=False, conventions=conventions
                ),
                "prefix_reader": build_shared_prefix(
                    scheme, reader_describes_drawings=True, conventions=conventions
                ),
                "system": marker_system_prompt(),
                "user": build_marker_user_prompt(
                    scheme.questions[0],
                    "answer",
                    principles=printed_principles(meta),
                    default_rules=default_marking_rules(meta),
                    conventions=conventions,
                ),
                "question_generation": build_question_gen_system_prompt(code),
                "validity_check": build_validity_check_system_prompt(code),
                "flashcards": build_flashcard_gen_system_prompt(code),
            }
            key = f"{code}/{paper}/{'own' if principles else 'none'}"
            digests[key] = hashlib.sha256(json.dumps(texts, sort_keys=True).encode()).hexdigest()
    return digests


@pytest.mark.parametrize("key", sorted(PINNED))
def test_prompts_of_the_live_subjects_are_byte_identical_to_develop(key: str) -> None:
    assert group_digests()[key] == PINNED[key], f"{key}: a prompt 0580/0625 send has changed"


def test_every_case_is_pinned() -> None:
    assert sorted(group_digests()) == sorted(PINNED)
