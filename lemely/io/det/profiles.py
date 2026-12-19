"""Subject profiles: code → name and paper-number → PaperType mappings.

Profiles replace the hard-coded heuristics in the old ``_detect_paper_type``
and ``_extract_subject_name`` methods, making the parser configurable on a
per-subject basis without code changes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from lemely.core.loose_schemas import PaperType
from lemely.io.det.pearson import canonical_subject_code, pearson_paper_type

if TYPE_CHECKING:
    from collections.abc import Callable


def _paper_type_from_cover(cover_text: str) -> PaperType | None:
    """Read a PaperType off the cover page, or ``None`` if it says nothing.

    ``None`` is the point of this helper: "the cover carries no paper-type
    keyword" has to be distinguishable from "the cover says THEORY_EXTENDED",
    or an unmodelled cover page would outrank the number map and silently
    demote every such paper to the default.

    Order matters. "Multiple Choice (Extended)" contains *both* "multiple
    choice" and "extended", and "Alternative to Practical" contains
    "practical", so the more specific phrase is tested first in each pair.
    """
    lower = cover_text.lower()
    if "multiple choice" in lower:
        return PaperType.MCQ
    if "alternative to practical" in lower:
        return PaperType.ALTERNATIVE_PRACTICAL
    if "practical" in lower:
        return PaperType.PRACTICAL
    if "core" in lower:
        return PaperType.THEORY_CORE
    if "extended" in lower:
        return PaperType.THEORY_EXTENDED
    return None


@dataclass
class SubjectProfile:
    """Per-subject metadata for the deterministic parser."""

    code: str
    name: str
    paper_type_by_number: dict[int, PaperType] = field(default_factory=dict)
    #: A multi-mark point whose ideas cannot each carry a mark stays one point of its tariff
    #: instead of refusing the leaf. The published 0580 and 0625 schemes read that way (owner
    #: decision 129); a newer subject is refused until its keys are read with a rule.
    keeps_multi_idea_points_whole: bool = False
    #: Refuse, rather than parse, a leaf whose printed shape the parser reads silently wrong: an
    #: answer grid or tick table, a cap or a penalty stated beside the points, one tariff over
    #: several unmarked rows, a heading sliding into the next idea. Also reads each leaf's
    #: guidance from every row and the glyphs, sub/superscripts and emphasis of the science
    #: tables with the font-aware readers. Set for 0610 and 5070 only (L8 repair, class C1-C11),
    #: so the other subjects' output cannot change.
    strict_science_shapes: bool = False
    #: The scheme prints "(n)" after the text each mark is for ("M1 random arrangement (1)"), which
    #: is notation, not answer text: it is dropped from the point. 5070 and 0620 (whose 2023+
    #: schemes print "M1 (high) density (1)"); 0610 prints figure labels in the same form
    #: ("... of stomach (3)"), which an answer refers to.
    strips_printed_mark_markers: bool = False
    level: Literal["igcse", "o_level", "pearson", "pearson_ial", "pearson_gce"] = "igcse"
    #: Reads the paper type off the cover in place of the Cambridge keyword rules.
    cover_paper_type: Callable[[str], PaperType | None] | None = None

    def paper_type(self, paper_number: int, cover_text: str = "") -> PaperType:
        """Resolve PaperType from the cover text, falling back to paper number.

        **The cover text wins.** It is evidence read off the document being
        parsed; ``paper_type_by_number`` is a hard-coded table maintained by
        hand, and a syllabus can change a component's type without anyone
        editing it here.

        This order is deliberate and was a bug fix. The table used to be
        consulted first and returned immediately, so a wrong constant silently
        overrode a cover page that plainly contradicted it: ``0625`` mapped
        paper 2 to ``THEORY_CORE`` while every 0625 Paper 2 cover reads
        "Paper 2 Multiple Choice (Extended)". The wrong entry was not just
        wrong, it was *unfalsifiable by the document*, and the next wrong
        constant would have behaved the same way.

        The table is still the fallback, and it still matters: most callers
        pass no ``cover_text`` at all, and a cover page carrying no paper-type
        keyword must not demote a known paper to the default.
        """
        from_cover = (self.cover_paper_type or _paper_type_from_cover)(cover_text)
        if from_cover is not None:
            return from_cover
        if paper_number in self.paper_type_by_number:
            return self.paper_type_by_number[paper_number]
        return PaperType.THEORY_EXTENDED


# ---------------------------------------------------------------------------
# Built-in profiles
# ---------------------------------------------------------------------------

_PHYSICS_PROFILE = SubjectProfile(
    code="0625",
    name="Physics",
    keeps_multi_idea_points_whole=True,
    paper_type_by_number={
        1: PaperType.MCQ,
        # 0625 Paper 2 is "Multiple Choice (Extended)". This read THEORY_CORE
        # from the file's creation (810ac08) until 2026-08-25; confirmed wrong
        # against the real 0625_s23_ms_22.pdf cover page.
        2: PaperType.MCQ,
        # CAIE 0625 Paper 3 is Theory (Core). This read THEORY_EXTENDED from
        # the file's creation (810ac08) until 2026-08-26; confirmed wrong
        # against a real cover page — 0625_m19_ms_32.pdf reads "Paper 3 Core
        # Theory".
        #
        # An earlier revision of this branch left it wrong on purpose, on the
        # grounds that it would be an unmeasured second change riding on the
        # lookup-order fix. The human ruled otherwise (ask B7, 2026-08-26):
        # fold it in here — same file, same bug class, same waived sweep.
        #
        # Correcting it is safe without its own measurement, and that is a
        # measured claim rather than an assumption: the cover text already
        # outranks this table, so every Paper 3 scheme parsed from a real PDF
        # resolved to THEORY_CORE regardless. Over the 489-scheme corpus 40
        # schemes move theory_extended -> theory_core, and the move is
        # CAUSALLY INERT for parsing — scheme_format is POINT_BASED either
        # way, so the parse path is byte-identical and only the metadata
        # label changes. What the constant actually governs is the FALLBACK:
        # a scheme whose cover text is missing or unreadable no longer
        # defaults to the wrong tier.
        #
        # "Only the metadata label" is inert for PARSING, not everywhere, and
        # the difference is worth naming rather than leaving a reader to infer
        # it: the label is interpolated verbatim into the Gemini extractor
        # user prompt at lemely/io/prompts/answer_extraction.py:131, so a
        # changed label would change the prompt string. It is unexercised
        # today — a census over all 39 distinct local 0625 p3 mark schemes
        # resolved 39/39 from cover text, i.e. ZERO take the fallback — so no
        # extractor prompt actually moves. Note the prompt hash key
        # (build_question_manifest_hash_key) does not include paper_type, so
        # the coupling runs through the prompt body, not the cache key.
        #
        # What must NOT happen is someone "tidying" this line while also
        # reverting the lookup order, which would silently reinstate the
        # wrong answer.
        3: PaperType.THEORY_CORE,
        4: PaperType.THEORY_EXTENDED,
        5: PaperType.PRACTICAL,
        6: PaperType.ALTERNATIVE_PRACTICAL,
        61: PaperType.ALTERNATIVE_PRACTICAL,
        62: PaperType.ALTERNATIVE_PRACTICAL,
    },
)

_MATHEMATICS_PROFILE = SubjectProfile(
    code="0580",
    name="Mathematics",
    keeps_multi_idea_points_whole=True,
    paper_type_by_number={
        # 0580 has no MCQ component: 1/3 are non-calculator/calculator Core,
        # 2/4 are non-calculator/calculator Extended.
        1: PaperType.THEORY_CORE,
        2: PaperType.THEORY_EXTENDED,
        3: PaperType.THEORY_CORE,
        4: PaperType.THEORY_EXTENDED,
    },
)

_ADDITIONAL_MATHEMATICS_PROFILE = SubjectProfile(
    code="0606",
    name="Additional Mathematics",
    paper_type_by_number={
        # 0606 has no MCQ component either — both papers are structured/written.
        1: PaperType.THEORY_EXTENDED,
        2: PaperType.THEORY_EXTENDED,
    },
)

_BIOLOGY_PROFILE = SubjectProfile(
    code="0610",
    name="Biology",
    strict_science_shapes=True,
    paper_type_by_number={
        1: PaperType.MCQ,
        2: PaperType.MCQ,
        3: PaperType.THEORY_CORE,
        4: PaperType.THEORY_EXTENDED,
        5: PaperType.PRACTICAL,
        6: PaperType.ALTERNATIVE_PRACTICAL,
    },
)

_CHEMISTRY_PROFILE = SubjectProfile(
    code="0620",
    name="Chemistry",
    keeps_multi_idea_points_whole=True,
    strict_science_shapes=True,
    strips_printed_mark_markers=True,
    paper_type_by_number={
        1: PaperType.MCQ,
        2: PaperType.MCQ,
        3: PaperType.THEORY_CORE,
        4: PaperType.THEORY_EXTENDED,
        5: PaperType.PRACTICAL,
        6: PaperType.ALTERNATIVE_PRACTICAL,
    },
)

_CHEMISTRY_O_LEVEL_PROFILE = SubjectProfile(
    code="5070",
    name="Chemistry",
    level="o_level",
    strict_science_shapes=True,
    strips_printed_mark_markers=True,
    paper_type_by_number={
        1: PaperType.MCQ,
        2: PaperType.THEORY_EXTENDED,
        3: PaperType.PRACTICAL,
        4: PaperType.ALTERNATIVE_PRACTICAL,
    },
)

# Pearson Edexcel International GCSE Mathematics A (4MA1) and its modular sibling (4WM).
# The default profile below says paper 1 is multiple choice, which is true of no Pearson
# mathematics paper, so no spelling of a Pearson code may fall through to it (get_profile
# below). Every component is written; the tier (Foundation or Higher) is not a paper
# number, so the table stays empty and the cover decides (see lemely/io/det/pearson.py,
# which also holds the tier and R encoding). Without a cover a paper resolves to the
# written fallback.
_PEARSON_MATHEMATICS_A_PROFILE = SubjectProfile(
    code="4MA1",
    name="Mathematics A",
    level="pearson",
    cover_paper_type=pearson_paper_type,
)


def _written_paper(cover_text: str) -> PaperType:
    """Every Pearson Advanced Level paper is written: no cover makes one multiple choice.

    The Cambridge keyword rules would misread these covers. A GCE Further Mathematics paper
    is "Core Pure Mathematics", which holds "core", and no Advanced Level paper is tiered.
    """
    del cover_text
    return PaperType.THEORY_EXTENDED


def _advanced(code: str, name: str, level: Literal["pearson_ial", "pearson_gce"]) -> SubjectProfile:
    return SubjectProfile(code=code, name=name, level=level, cover_paper_type=_written_paper)


# Pearson Edexcel International Advanced Level Mathematics, Further Mathematics and Pure
# Mathematics (specification first taught 2018, Issue 3). Each unit is its own entry with
# its own paper reference ("WMA11/01") and grade boundaries, so each unit is a subject here.
# The names match reference/catalogue/<code>.json. Codes, titles and the 2013 specification's
# units below were read off Pearson's specifications; work/T0.4b/unit-codes.md has the map.
_IAL_UNITS: dict[str, str] = {
    "WMA11": "IAL Pure Mathematics 1 (P1)",
    "WMA12": "IAL Pure Mathematics 2 (P2)",
    "WMA13": "IAL Pure Mathematics 3 (P3)",
    "WMA14": "IAL Pure Mathematics 4 (P4)",
    "WFM01": "IAL Further Pure Mathematics 1 (FP1)",
    "WFM02": "IAL Further Pure Mathematics 2 (FP2)",
    "WFM03": "IAL Further Pure Mathematics 3 (FP3)",
    "WME01": "IAL Mechanics 1 (M1)",
    "WME02": "IAL Mechanics 2 (M2)",
    "WME03": "IAL Mechanics 3 (M3)",
    "WST01": "IAL Statistics 1 (S1)",
    "WST02": "IAL Statistics 2 (S2)",
    "WST03": "IAL Statistics 3 (S3)",
    "WDM11": "IAL Decision Mathematics 1 (D1)",
    # The 2013 specification's units with no unit of the same code today (last sat November
    # 2020). C12 covers what P1 and P2 now do, C34 what P3 and P4 do, and WDM01 was D1 before
    # its content changed and it became WDM11. F1-F3, M1-M3 and S1-S3 kept their codes.
    "WMA01": "IAL Core Mathematics 12 (C12)",
    "WMA02": "IAL Core Mathematics 34 (C34)",
    "WDM01": "IAL Decision Mathematics 1 (D1)",
}

# Pearson Edexcel AS and A level Mathematics and Further Mathematics (first taught 2017).
_GCE_SUBJECTS: dict[str, str] = {
    "8MA0": "AS Mathematics",
    "9MA0": "A Level Mathematics",
    "8FM0": "AS Further Mathematics",
    "9FM0": "A Level Further Mathematics",
}

#: A unit or subject code as printed with its paper ("WMA11/01", "WMA11/01R", "9FM0/3A").
_ADVANCED_CODE_RE = re.compile(r"(W[A-Z]{2}\d{2}|[89](?:MA|FM)0)(?:/\w+)?")

_DEFAULT_PROFILE = SubjectProfile(
    code="0000",
    name="",
    paper_type_by_number={
        1: PaperType.MCQ,
        6: PaperType.ALTERNATIVE_PRACTICAL,
    },
)

_REGISTRY: dict[str, SubjectProfile] = {
    "0625": _PHYSICS_PROFILE,
    "0580": _MATHEMATICS_PROFILE,
    "0606": _ADDITIONAL_MATHEMATICS_PROFILE,
    "0610": _BIOLOGY_PROFILE,
    "0620": _CHEMISTRY_PROFILE,
    "5070": _CHEMISTRY_O_LEVEL_PROFILE,
    "4MA1": _PEARSON_MATHEMATICS_A_PROFILE,
    "4WM": _PEARSON_MATHEMATICS_A_PROFILE,
    **{code: _advanced(code, name, "pearson_ial") for code, name in _IAL_UNITS.items()},
    **{code: _advanced(code, name, "pearson_gce") for code, name in _GCE_SUBJECTS.items()},
}


def _registry_code(subject_code: str) -> str:
    """The registry key for any spelling of a code: Pearson's printed forms reduce to the code."""
    pearson = canonical_subject_code(subject_code)
    if pearson is not None:
        return pearson
    match = _ADVANCED_CODE_RE.fullmatch(re.sub(r"\s+", "", subject_code).upper())
    if match is not None and match.group(1) in _REGISTRY:
        return match.group(1)
    return subject_code


def get_profile(subject_code: str) -> SubjectProfile:
    """Return the profile for *subject_code*, or the default profile if unknown."""
    return _REGISTRY.get(_registry_code(subject_code), _DEFAULT_PROFILE)


def exam_label(subject_code: str | None) -> str:
    """Qualification name for prompts: O Level, a Pearson one or Cambridge IGCSE (the default)."""
    level = get_profile(subject_code).level if subject_code is not None else "igcse"
    if level == "o_level":
        return "Cambridge O Level"
    if level == "pearson":
        return "Pearson Edexcel International GCSE"
    if level == "pearson_ial":
        return "Pearson Edexcel International Advanced Level"
    if level == "pearson_gce":
        return "Pearson Edexcel AS and A level"
    return "Cambridge IGCSE"


def register_profile(profile: SubjectProfile) -> None:
    """Register a custom subject profile (useful for testing / user extensions)."""
    _REGISTRY[profile.code] = profile
