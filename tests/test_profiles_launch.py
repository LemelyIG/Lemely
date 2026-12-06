from lemely.core.loose_schemas import PaperType
from lemely.io.det.metadata import _SKIP_LINE_TOKENS
from lemely.io.det.profiles import exam_label, get_profile
from lemely.io.prompts.correction_ai import SCIENCE_SYLLABUS_CODES
from lemely.runtime.config import DetParserSettings

MCQ = PaperType.MCQ
THEORY_CORE = PaperType.THEORY_CORE
THEORY_EXTENDED = PaperType.THEORY_EXTENDED
PRACTICAL = PaperType.PRACTICAL
ALTERNATIVE_PRACTICAL = PaperType.ALTERNATIVE_PRACTICAL


def test_biology_paper_types() -> None:
    p = get_profile("0610")
    assert p.name == "Biology"
    assert [p.paper_type(n, "") for n in (1, 2, 3, 4, 5, 6)] == [
        MCQ,
        MCQ,
        THEORY_CORE,
        THEORY_EXTENDED,
        PRACTICAL,
        ALTERNATIVE_PRACTICAL,
    ]


def test_chemistry_o_level() -> None:
    p = get_profile("5070")
    assert p.name == "Chemistry" and p.level == "o_level"
    assert [p.paper_type(n, "") for n in (1, 2, 3, 4)] == [
        MCQ,
        THEORY_EXTENDED,
        PRACTICAL,
        ALTERNATIVE_PRACTICAL,
    ]


def test_exam_label() -> None:
    assert exam_label("5070") == "Cambridge O Level"
    assert exam_label("0610") == "Cambridge IGCSE"
    assert exam_label(None) == "Cambridge IGCSE"
    assert exam_label("9999") == "Cambridge IGCSE"


def test_5070_is_science() -> None:
    assert "5070" in SCIENCE_SYLLABUS_CODES


def test_o_level_header_skipped() -> None:
    assert "o level" in _SKIP_LINE_TOKENS


def test_skip_token_sets_identical() -> None:
    assert DetParserSettings().skip_line_tokens == _SKIP_LINE_TOKENS
