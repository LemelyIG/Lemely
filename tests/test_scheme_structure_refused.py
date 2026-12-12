"""A scheme refused for its structure is tagged and never read by an AI parser at upload.

The structures are the ones a flat pool cannot score: "one mark from each section plus any
other N", a planning method with its own points, a "maximum of two" sub-cap, a best-of pair
and an alternative route. The deterministic parser refuses them with ``SchemeStructureRefused``;
the chain does not hand that refusal to the AI fallback; the web seam fails the run with the
fixed read error. Every other ``ParseError`` keeps falling back as before.
"""

from __future__ import annotations

import ast
import pickle
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from lemely.core.loose_schemas import MarkScheme
from lemely.io.parsers import ChainedMarkSchemeParser
from lemely.io.scheme_parse import SchemeReadFailedError
from lemely.runtime.config import Settings
from lemely.runtime.errors import ParseError, SchemeStructureRefused
from lemely.web.routers import student
from tests.test_bio_chem_schemes import (
    BIO_SECTIONED_CAPS,
    BIO_SECTIONS_WITH_UNPROVEN_HEADING,
    _cell,
    _parse,
    _parse_as,
    _parse_rules,
)

EACH_SECTION = "\n".join(
    [
        "One mark from each section and any other two marks:",
        "apparatus\nM1 uses a suitable named container",
        "method & measurements\nM2 weighs the container\nM3 adds a sample of B\nM4 heats\n"
        "M5 weighs",
        "accuracy\nM6 heats to constant mass\nM7 repeats and takes an average",
        "calculation\nM8 calculates percentage mass loss",
    ]
)
PLANNING_ROUTES = (
    "either \u2013 reducing sugar method\ntime to colour change\nBenedict's solution\n"
    "OR disappearance of starch method\ntime for iodine colour\niodine solution"
)


def _each_section() -> object:
    return _parse_as("5070_s24_ms_41", _cell("4", EACH_SECTION, "6"))


STRUCTURES = {
    "one mark from each section plus any other N": _each_section,
    "a planning method with its own points": lambda: _parse_rules(
        _cell("1(b)", PLANNING_ROUTES, "6")
    ),
    "a local maximum that is not the tariff": lambda: _parse(
        _cell("5(a)", "max 2\nidea A ;\nidea B ;\nidea C ;\nidea D ;", "3")
    ),
    "two stated caps in one point": lambda: _parse(
        _cell("1(c)", "total of six from:\nmax 3 from:\nA ;\nB ;\nC ;\nD ;\nE ;\nF ;\nG ;", "6")
    ),
    "an OR with no provable pairing": lambda: _parse_rules(
        _cell("1", "limewater ;\nmilky ;\nOR\nhydrogencarbonate ;", "2")
    ),
    "a multi-mark idea in a flat pool": lambda: _parse_rules(
        _cell("1", "any two from:\nfirst ;;\nsecond ;\nthird ;", "2")
    ),
    "a headed section that could be a wrapped idea": lambda: _parse_rules(
        BIO_SECTIONS_WITH_UNPROVEN_HEADING
    ),
    "a pool beside another pool": lambda: _parse_rules(
        [
            ["Question", "Answer", "Marks"],
            ["1(a)", "any two from:\nA ;\nB ;\nC ;", "2"],
            ["", "any two from:\nD ;\nE ;\nF ;", "2"],
        ]
    ),
    "section caps that cannot reach the tariff": lambda: _parse_rules(
        [row if row[0] != "4(a)(i)" else [row[0], row[1], "5", ""] for row in BIO_SECTIONED_CAPS]
    ),
    "routes worth different marks": lambda: _parse_rules(
        _cell("1", "M1 add excess sodium hydroxide\nM2 white precipitate\nOR\nM1 add ammonia", "2")
    ),
}


@pytest.mark.parametrize("name", sorted(STRUCTURES))
def test_a_structure_only_a_rule_can_express_is_tagged(name: str) -> None:
    with pytest.raises(SchemeStructureRefused):
        STRUCTURES[name]()


def test_no_rule_or_route_refusal_in_the_row_builder_is_a_plain_parse_error() -> None:
    """Every refusal raised from an Ambiguous / UnprovenRouteError / rule ValueError handler."""
    source = Path(__file__).resolve().parents[1] / "lemely" / "io" / "det" / "rows.py"
    handlers = {"Ambiguous", "UnprovenRouteError", "ValueError"}
    plain: list[int] = []
    tagged = 0
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.ExceptHandler) or node.type is None:
            continue
        caught = {
            n.attr if isinstance(n, ast.Attribute) else getattr(n, "id", "")
            for n in ast.walk(node.type)
        }
        if not caught & handlers:
            continue
        for raised in ast.walk(node):
            if (
                isinstance(raised, ast.Raise)
                and isinstance(raised.exc, ast.Call)
                and getattr(raised.exc.func, "id", "") == "ParseError"
            ):
                plain.append(raised.lineno)
            # The tag may be built and raised later (``failure = SchemeStructureRefused(...)``
            # when a collector is given), so a call counts as much as a raise.
            if isinstance(raised, ast.Call) and getattr(raised.func, "id", "") == (
                "SchemeStructureRefused"
            ):
                tagged += 1
    assert not plain, f"rows.py raises a plain ParseError for a structure refusal at lines {plain}"
    assert tagged >= 4


def test_a_refusal_that_is_not_about_structure_is_not_tagged() -> None:
    """A layout or arithmetic failure may still be read by the AI fallback."""
    table = [
        ["Question", "Answer", "Marks"],
        ["1(a)", "white precipitate", "4"],
        ["", "dissolves in excess", ""],
        ["", "colourless solution", ""],
        ["1(b)", "blue", "1"],
    ]
    with pytest.raises(ParseError) as caught:
        _parse(table)
    assert not isinstance(caught.value, SchemeStructureRefused)


def test_the_tag_is_a_parse_error_that_survives_the_worker_pipe() -> None:
    error = SchemeStructureRefused("Question 4: planning methods cannot be scored")
    assert isinstance(error, ParseError)
    restored = pickle.loads(pickle.dumps(error))  # noqa: S301 - our own bytes
    assert type(restored) is SchemeStructureRefused
    assert str(restored) == str(error)


def _scheme() -> MarkScheme:
    from tests.conftest import _scheme as conftest_scheme

    return conftest_scheme()


def test_the_chain_never_hands_a_structure_refusal_to_the_ai_parser() -> None:
    refusal = SchemeStructureRefused("planning methods cannot be scored")
    primary = MagicMock(side_effect=refusal)
    fallback = MagicMock()
    with pytest.raises(SchemeStructureRefused) as caught:
        ChainedMarkSchemeParser(primary, fallback)(Path("0610_s23_ms_61.pdf"))
    assert caught.value is refusal
    fallback.assert_not_called()


def test_the_chain_still_hands_every_other_parse_error_to_the_ai_parser() -> None:
    expected = _scheme()
    primary = MagicMock(side_effect=ParseError("levels-based marking"))
    fallback = MagicMock(return_value=expected)
    assert ChainedMarkSchemeParser(primary, fallback)(Path("x.pdf")) is expected
    fallback.assert_called_once_with(Path("x.pdf"))


def test_an_uploaded_scheme_with_such_a_structure_fails_with_the_fixed_error_and_no_ai_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Deterministic:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __call__(self, path: Path) -> object:
            raise SchemeStructureRefused("Question 4: planning methods cannot be scored")

    built: list[object] = []

    class Fallback:
        def __init__(self, *args: object, **kwargs: object) -> None:
            built.append(self)

        def __call__(self, path: Path) -> object:
            raise AssertionError("the AI parser must not read a structure-refused scheme")

    monkeypatch.setattr(student, "WorkerSchemeParser", Deterministic)
    monkeypatch.setattr(student, "Fin4MarkSchemeParser", Fallback)
    settings = Settings(gemini={"mark_scheme_fallback_enabled": True})
    with pytest.raises(SchemeReadFailedError) as caught:
        student.resolve_mark_scheme(
            tmp_path / "s.pdf", MagicMock(), settings, MagicMock(), metadata=None
        )
    assert "planning" not in str(caught.value)
    assert isinstance(caught.value.__cause__, SchemeStructureRefused)
