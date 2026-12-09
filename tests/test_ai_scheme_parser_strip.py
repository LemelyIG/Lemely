"""No AI scheme parser may hand on a scoring rule or paper selection a model wrote.

A rule is a question's arithmetic and a selection says which questions count. Both come only
from the deterministic parser or a human-checked read, never from a model reply, whichever AI
parser produced it. ``test_every_scheme_parser_is_listed`` finds every class that turns a PDF
path into a ``MarkScheme``; a new one fails it until it is sorted into AI or not, and an AI one
must then be added to the parametrised strip tests below.
"""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from lemely.core.loose_schemas import MarkScheme
from lemely.core.paper_selection import OptionalSection, PaperSelection
from lemely.core.point_groups import group_points
from lemely.io.parsers import ChainedMarkSchemeParser, GeminiMarkSchemeParser
from lemely.io.scheme_parse_post import (
    SchemeNormalizationError,
    normalize_scheme,
    require_answer_text,
    without_untrusted_fields,
)
from lemely.runtime.errors import ParseError
from tests.test_fin4_parser import _FakeClient, _parser, _pdf, _Reply

ROOT = Path(__file__).resolve().parents[1] / "lemely"

#: Every class whose instances turn a PDF path into a MarkScheme, by how it reads the PDF.
AI_PARSERS = {"GeminiMarkSchemeParser", "Fin4MarkSchemeParser"}
NOT_AI_PARSERS = {
    "DeterministicMarkSchemeParser",  # reads the printed tables, no model
    "WorkerSchemeParser",  # runs the deterministic parser in a worker process
    "ChainedMarkSchemeParser",  # returns what the first parser or the AI fallback returns
}

_METADATA: dict[str, Any] = {
    "subject": "Chemistry",
    "subject_code": "5070",
    "paper_number": 2,
    "paper_variant": 1,
    "session_month": "May/June",
    "session_year": 2019,
    "paper_type": "alternative_practical",
    "maximum_mark": 10,
    "scheme_format": "point_based",
    "assessment_objectives_weighting": {},
    "published": True,
}
_SELECTION = {"optional_sections": [{"question_ids": ["1", "2"], "answer_count": 1}]}


def _leaf(qid: str, marks: int, *, rule: bool = False) -> dict[str, Any]:
    leaf: dict[str, Any] = {
        "id": qid,
        "parent_id": None,
        "marks": marks,
        "type": "explanation",
        "answer_points": [{"id": "p1", "point": f"point {qid}", "marks": marks}],
    }
    if rule:
        leaf["scoring_rule"] = {
            "version": 1,
            "root": {"kind": "sum", "children": [{"kind": "point", "point_id": "p1"}]},
        }
    return leaf


def _reply(*, selection: bool = True) -> dict[str, Any]:
    """A reply that sets a rule on a question, on a nested part, and a paper selection."""
    parent = {
        "id": "2",
        "marks": 0,
        "type": "explanation",
        "parts": [_leaf("2a", 6, rule=True)],
    }
    reply: dict[str, Any] = {
        "metadata": _METADATA,
        "questions": [_leaf("1", 4, rule=True), parent],
    }
    if selection:
        reply["paper_selection"] = _SELECTION
    return reply


def _flags_cannot_carry() -> dict[str, Any]:
    """Three one-mark primary points on a two-mark question: only the rule's cap makes it valid."""
    leaf = {
        "id": "1",
        "marks": 2,
        "type": "explanation",
        "answer_points": [{"id": f"p{i}", "point": f"p{i}", "marks": 1} for i in (1, 2, 3)],
        "scoring_rule": {
            "version": 1,
            "root": {
                "kind": "sum",
                "children": [{"kind": "point", "point_id": f"p{i}"} for i in (1, 2, 3)],
                "cap": 2,
            },
        },
    }
    return {"metadata": {**_METADATA, "maximum_mark": 2}, "questions": [leaf]}


def _assert_untrusted_fields_gone(scheme: MarkScheme) -> None:
    assert scheme.paper_selection is None
    assert all(question.scoring_rule is None for question in scheme.all_questions_flat())
    dumped = scheme.model_dump_json()
    assert "scoring_rule" not in dumped
    assert "paper_selection" not in dumped


def test_every_scheme_parser_is_listed() -> None:
    found: set[str] = set()
    for path in sorted(ROOT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ClassDef):
                continue
            for member in node.body:
                if (
                    isinstance(member, ast.FunctionDef)
                    and member.name == "__call__"
                    and member.returns is not None
                    and "MarkScheme" in ast.unparse(member.returns)
                ):
                    found.add(node.name)
    assert found == AI_PARSERS | NOT_AI_PARSERS, (
        "a class that turns a PDF into a MarkScheme is not listed in "
        "tests/test_ai_scheme_parser_strip.py; sort it into AI_PARSERS or NOT_AI_PARSERS and, "
        "if it is AI, strip a model-written rule in it and test that below"
    )


def test_the_untrusted_fields_are_removed_at_every_depth() -> None:
    scheme = MarkScheme.model_validate(_reply())
    assert scheme.paper_selection == PaperSelection((OptionalSection(("1", "2"), 1),))
    assert sum(q.scoring_rule is not None for q in scheme.all_questions_flat()) == 2
    _assert_untrusted_fields_gone(without_untrusted_fields(scheme))


def _ladder(qid: str = "1") -> dict[str, Any]:
    """An A3 / C2 / C1 either/or ladder whose C rows a model flagged ``exclusive``."""
    points = [
        {"id": "p1", "point": "A3", "marks": 3},
        {"id": "p2", "point": "C2", "marks": 2, "is_alternative": True, "exclusive": True},
        {"id": "p3", "point": "C1", "marks": 1, "is_alternative": True, "exclusive": True},
    ]
    return {"id": qid, "marks": 3, "type": "explanation", "answer_points": points}


def _exclusive_points(scheme: MarkScheme) -> list[str]:
    return [
        point.id
        for question in scheme.all_questions_flat()
        for point in question.answer_points
        if point.exclusive
    ]


def test_a_model_written_exclusive_flag_is_removed_at_every_depth() -> None:
    """The flag turns an either/or group into a best-of group, so only det code may set it."""
    parent = {"id": "2", "marks": 0, "type": "explanation", "parts": [_ladder("2a")]}
    scheme = MarkScheme.model_validate(
        {"metadata": {**_METADATA, "maximum_mark": 6}, "questions": [_ladder(), parent]}
    )
    assert _exclusive_points(scheme) == ["p2", "p3", "p2", "p3"]
    stripped = without_untrusted_fields(scheme)
    assert _exclusive_points(stripped) == []
    assert "exclusive" not in stripped.model_dump_json()
    # The either/or flags stay: the group is still an alternative group, never a best-of one.
    keys = {
        key
        for question in stripped.all_questions_flat()
        for key, _cap in group_points(
            question.answer_points, total=question.marks, select_count=None
        )
        if key
    }
    assert keys == {"alt:1"}


def test_the_gemini_parser_strips_a_model_written_exclusive_flag(tmp_path: Path) -> None:
    client = MagicMock()
    client.generate_structured.return_value = MarkScheme.model_validate(
        {"metadata": {**_METADATA, "maximum_mark": 3}, "questions": [_ladder()]}
    )
    pdf = tmp_path / "ms.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    assert _exclusive_points(GeminiMarkSchemeParser(client)(pdf)) == []


def test_a_scheme_with_neither_field_is_returned_as_it_came() -> None:
    scheme = MarkScheme.model_validate({**_reply(selection=False), "questions": [_leaf("1", 10)]})
    assert without_untrusted_fields(scheme) is scheme


def test_a_candidate_that_stands_only_on_its_rule_is_rejected() -> None:
    scheme = MarkScheme.model_validate(_flags_cannot_carry())
    assert scheme.questions[0].scoring_rule is not None
    with pytest.raises(SchemeNormalizationError) as caught:
        without_untrusted_fields(scheme)
    assert caught.value.reason == "invalid_without_untrusted_fields"
    with pytest.raises(SchemeNormalizationError):
        normalize_scheme(scheme)


def test_the_gemini_parser_strips_what_a_model_wrote(tmp_path: Path) -> None:
    client = MagicMock()
    client.generate_structured.return_value = MarkScheme.model_validate(_reply())
    pdf = tmp_path / "ms.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    _assert_untrusted_fields_gone(GeminiMarkSchemeParser(client)(pdf))


def test_the_gemini_parser_fails_a_scheme_that_stands_only_on_its_rule(tmp_path: Path) -> None:
    client = MagicMock()
    client.generate_structured.return_value = MarkScheme.model_validate(_flags_cannot_carry())
    pdf = tmp_path / "ms.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    with pytest.raises(ParseError, match="invalid_without_untrusted_fields"):
        GeminiMarkSchemeParser(client)(pdf)


def test_the_fin4_parser_strips_what_a_model_wrote(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(json.dumps(_reply()))])
    scheme = _parser(tmp_path, client, maximum=10)(_pdf(tmp_path))
    _assert_untrusted_fields_gone(scheme)
    assert [leaf.id for leaf in scheme.all_questions_flat()] == ["1", "2", "2a"]


def test_a_fin4_cache_hit_never_carries_them(tmp_path: Path) -> None:
    first = _parser(tmp_path, _FakeClient([_Reply(json.dumps(_reply()))]), maximum=10)
    first(_pdf(tmp_path))
    (cached,) = sorted((tmp_path / "cache").rglob("*.json"))
    entry = json.loads(cached.read_text(encoding="utf-8"))
    tainted = copy.deepcopy(entry)
    tainted["scheme"]["paper_selection"] = _SELECTION
    tainted["scheme"]["questions"][0]["scoring_rule"] = _reply()["questions"][0]["scoring_rule"]
    cached.write_text(json.dumps(tainted), encoding="utf-8")
    client = _FakeClient([])
    again = _parser(tmp_path, client, maximum=10)
    _assert_untrusted_fields_gone(again(_pdf(tmp_path)))
    assert client.requests == []


def test_the_chain_leaves_the_deterministic_result_alone(tmp_path: Path) -> None:
    """A rule the deterministic parser read from the printed scheme is kept."""
    ruled = MarkScheme.model_validate(_reply())

    def primary(_: Path) -> MarkScheme:
        return ruled

    def fallback(_: Path) -> MarkScheme:
        raise AssertionError("the fallback must not run")

    assert ChainedMarkSchemeParser(primary, fallback)(tmp_path / "x.pdf") is ruled


def _blank_point_reply() -> dict[str, Any]:
    reply = _reply(selection=False)
    reply["questions"] = [_leaf("1", 10)]
    reply["questions"][0]["answer_points"][0]["point"] = "  "
    return reply


def test_an_answer_point_with_no_text_is_rejected_when_a_scheme_is_parsed() -> None:
    scheme = MarkScheme.model_validate(_blank_point_reply())
    with pytest.raises(SchemeNormalizationError) as caught:
        require_answer_text(scheme)
    assert caught.value.reason == "blank_answer_text"
    assert caught.value.ids == ("1/p1",)
    with pytest.raises(SchemeNormalizationError):
        normalize_scheme(scheme)


def test_the_gemini_parser_refuses_a_point_with_no_text(tmp_path: Path) -> None:
    client = MagicMock()
    client.generate_structured.return_value = MarkScheme.model_validate(_blank_point_reply())
    pdf = tmp_path / "ms.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    with pytest.raises(ParseError, match="blank_answer_text"):
        GeminiMarkSchemeParser(client)(pdf)


def _discounted_reply() -> dict[str, Any]:
    """A reply in which the model marked question 2 as discounted, so nobody needs its letter."""
    from tests.test_discounted_question import discounted_scheme

    return discounted_scheme()


def test_a_model_written_discounted_flag_rejects_the_candidate() -> None:
    scheme = MarkScheme.model_validate(_discounted_reply())
    assert scheme.questions[1].discounted is True
    with pytest.raises(SchemeNormalizationError) as caught:
        without_untrusted_fields(scheme)
    assert caught.value.reason == "invalid_without_untrusted_fields"
    with pytest.raises(SchemeNormalizationError):
        normalize_scheme(scheme)


def test_the_gemini_parser_refuses_a_discounted_flag(tmp_path: Path) -> None:
    client = MagicMock()
    client.generate_structured.return_value = MarkScheme.model_validate(_discounted_reply())
    pdf = tmp_path / "ms.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    with pytest.raises(ParseError, match="invalid_without_untrusted_fields"):
        GeminiMarkSchemeParser(client)(pdf)


def test_the_chain_keeps_a_discounted_flag_the_deterministic_parser_read(tmp_path: Path) -> None:
    discounted = MarkScheme.model_validate(_discounted_reply())

    def primary(_: Path) -> MarkScheme:
        return discounted

    def fallback(_: Path) -> MarkScheme:
        raise AssertionError("the fallback must not run")

    kept = ChainedMarkSchemeParser(primary, fallback)(tmp_path / "x.pdf")
    assert kept.questions[1].discounted is True
