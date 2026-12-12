"""The frozen format table and the confirmed-paper key (design v17 §6.2, owner decision F).

A paper outside the closed table has no format (``None``). Nothing here may default.
"""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest

from lemely.core.binding_gate import all_multiple_choice
from lemely.core.loose_schemas import MarkScheme
from lemely.core.missing_pages import formats
from lemely.core.missing_pages.formats import (
    FORMAT_TABLE,
    FORMAT_TABLE_SHA256,
    FORMAT_TABLE_VERSION,
    ConfirmedPaper,
    InvalidConfirmedPaper,
    format_for,
    table_digest,
)

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus" / "mark-schemes"

# Decision F, written out here a second time on purpose: editing the module's table alone must
# fail this file, so every edit is deliberate (a version bump and a new pin, here and there).
PINNED_VERSION = 1
PINNED_DIGEST = "8df6b1b4b1adad2c426b65140b448d3421a1daa735bef490fe51680e8b5c8707"
EXPECTED_TABLE = {
    ("caie", "0625", 1): "mcq",
    ("caie", "0625", 2): "mcq",
    ("caie", "0625", 3): "theory",
    ("caie", "0625", 4): "theory",
    ("caie", "0625", 6): "theory",
    ("caie", "0580", 1): "theory",
    ("caie", "0580", 2): "theory",
    ("caie", "0580", 3): "theory",
    ("caie", "0580", 4): "theory",
    ("caie", "0606", 1): "theory",
    ("caie", "0606", 2): "theory",
    ("caie", "9709", 1): "theory",
    ("caie", "9709", 2): "theory",
    ("caie", "9709", 3): "theory",
    ("caie", "9709", 4): "theory",
    ("caie", "9709", 5): "theory",
    ("caie", "9709", 6): "theory",
}


def _paper(syllabus: str = "0625", component: int = 2, **over: object) -> ConfirmedPaper:
    fields: dict[str, object] = {
        "board": "caie",
        "syllabus": syllabus,
        "component": component,
        "variant": 2,
        "session": "s",
        "year": 2025,
    }
    fields.update(over)
    return ConfirmedPaper(**fields)  # type: ignore[arg-type]


# --- the table is pinned ---------------------------------------------------------------------


def test_the_table_is_exactly_the_approved_one() -> None:
    assert dict(FORMAT_TABLE) == EXPECTED_TABLE


def test_version_and_digest_are_pinned_in_two_places() -> None:
    assert FORMAT_TABLE_VERSION == PINNED_VERSION
    assert FORMAT_TABLE_SHA256 == PINNED_DIGEST
    assert table_digest() == PINNED_DIGEST


def test_the_digest_covers_every_row() -> None:
    rows = [[b, s, c, f] for (b, s, c), f in sorted(EXPECTED_TABLE.items())]
    body = json.dumps(rows, separators=(",", ":"))
    assert hashlib.sha256(body.encode()).hexdigest() == PINNED_DIGEST


def test_changing_one_entry_changes_the_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    flipped = {**EXPECTED_TABLE, ("caie", "0625", 2): "theory"}
    monkeypatch.setattr(formats, "FORMAT_TABLE", flipped)
    assert table_digest() != PINNED_DIGEST


def test_the_table_cannot_be_assigned_to() -> None:
    with pytest.raises(TypeError):
        FORMAT_TABLE[("caie", "0625", 5)] = "theory"  # type: ignore[index]
    with pytest.raises(TypeError):
        FORMAT_TABLE[("caie", "0625", 2)] = "theory"  # type: ignore[index]
    with pytest.raises(TypeError):
        del FORMAT_TABLE[("caie", "0625", 2)]  # type: ignore[attr-defined]


# --- no fallback ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "paper",
    [
        _paper(syllabus="9999", component=1),  # profiles.py would have said "mcq" for paper 1
        _paper(syllabus="9999", component=2),
        _paper(syllabus="0625", component=5),  # the practical paper is not offered
        _paper(syllabus="0625", component=7),
        _paper(syllabus="0580", component=5),
        _paper(syllabus="0606", component=3),
        _paper(syllabus="9709", component=7),
        _paper(board="edexcel", syllabus="0625", component=2),
    ],
)
def test_a_paper_outside_the_table_has_no_format(paper: ConfirmedPaper) -> None:
    assert format_for(paper) is None


def test_physics_papers_one_and_two_are_multiple_choice() -> None:
    # The historical THEORY_CORE default (profiles.py) called every 0625 core paper theory.
    assert format_for(_paper("0625", 1)) == "mcq"
    assert format_for(_paper("0625", 2)) == "mcq"


@pytest.mark.parametrize(("syllabus", "component"), [("0625", 3), ("0625", 4), ("0625", 6)])
def test_the_other_launch_papers_are_written(syllabus: str, component: int) -> None:
    assert format_for(_paper(syllabus, component)) == "theory"


def test_variant_session_and_year_never_change_the_format() -> None:
    for variant in (1, 2, 3):
        for session in ("m", "s", "w"):
            assert format_for(_paper("0625", 2, variant=variant, session=session, year=2019)) == (
                "mcq"
            )


def test_the_module_does_not_import_the_profiles_map() -> None:
    tree = ast.parse(Path(formats.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            imported.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
    assert not [name for name in imported if "profiles" in name or ".io" in name]
    assert not [name for name in imported if name.startswith("lemely.io")]


def test_the_format_lookup_has_no_default_argument() -> None:
    tree = ast.parse(Path(formats.__file__).read_text(encoding="utf-8"))
    defaulted = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"get", "setdefault"}
        and (len(node.args) > 1 or node.keywords)
    ]
    assert defaulted == []  # the shape a silent fallback takes: ``table.get(key, "theory")``


# --- agreement with the real mark schemes -----------------------------------------------------


def _corpus_schemes() -> list[tuple[str, MarkScheme]]:
    found: list[tuple[str, MarkScheme]] = []
    for path in sorted(CORPUS.glob("*.json")):
        scheme = MarkScheme.model_validate(json.loads(path.read_text(encoding="utf-8")))
        found.append((path.name, scheme))
    return found


def test_the_table_agrees_with_the_binder_on_every_corpus_scheme_in_it() -> None:
    schemes = _corpus_schemes()
    assert len(schemes) > 100  # the corpus is committed; an empty glob must not pass vacuously
    checked = 0
    disagree: list[str] = []
    for name, scheme in schemes:
        meta = scheme.metadata
        paper = _paper(
            meta.subject_code, int(meta.paper_number), variant=int(meta.paper_variant or 1)
        )
        expected = format_for(paper)
        if expected is None:
            continue
        checked += 1
        if all_multiple_choice(scheme) != (expected == "mcq"):
            disagree.append(f"{name}: table says {expected}")
    assert checked > 100
    assert disagree == []


def test_the_corpus_has_physics_multiple_choice_and_written_papers_both() -> None:
    kinds = {
        format_for(_paper(s.metadata.subject_code, int(s.metadata.paper_number)))
        for _, s in _corpus_schemes()
        if s.metadata.subject_code == "0625"
    }
    assert {"mcq", "theory", None} <= kinds  # paper 5 gives None


# --- the confirmed-paper key ------------------------------------------------------------------


def test_canonical_form_is_stable_and_round_trips() -> None:
    paper = _paper()
    assert paper.canonical() == "caie:0625:2:2:s:2025"
    assert ConfirmedPaper.parse(paper.canonical()) == paper
    assert "\n" not in paper.canonical()


@pytest.mark.parametrize("session", ["m", "s", "w"])
def test_every_session_round_trips(session: str) -> None:
    paper = _paper(session=session)
    assert ConfirmedPaper.parse(paper.canonical()) == paper


def test_session_labels_match_the_page_table_names() -> None:
    assert _paper(session="m").session_label == "Feb/Mar"
    assert _paper(session="s").session_label == "May/June"
    assert _paper(session="w").session_label == "Oct/Nov"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "caie:0625:2:2:s",  # a part short
        "caie:0625:2:2:s:2025:x",  # a part over
        "caie:0625:2:2:s:2025\n",  # the claim identity's own separator
        "caie:0625:2:2:s:2025\nx",
        "\ncaie:0625:2:2:s:2025",
        "caie:0625:2:2:x:2025",  # unknown session code
        "caie:0625:2:2:S:2025",  # case matters
        "caie:0625:2:2:sp:2025",
        "caie:0625:0:2:s:2025",  # component out of range
        "caie:0625:10:2:s:2025",
        "caie:0625:2:0:s:2025",  # variant out of range
        "caie:0625:2:10:s:2025",
        "caie:0625:2:2:s:1999",  # year out of range
        "caie:0625:2:2:s:2100",
        "caie:0625:2:2:s:25",
        "caie:0625:02:2:s:2025",  # no leading zeros: one spelling per paper
        "caie:0625:2:2:s:+2025",
        "caie:0625:-2:2:s:2025",
        "caie:0625:2:2:s:2025 ",
        " caie:0625:2:2:s:2025",
        "CAIE:0625:2:2:s:2025",
        "caie:06 5:2:2:s:2025",
        "caie::2:2:s:2025",
        "caie:0625:٢:2:s:2025",  # Arabic-Indic digit: str.isdigit() accepts it, the key must not
    ],
)
def test_parse_rejects_anything_but_the_one_spelling(text: str) -> None:
    with pytest.raises(InvalidConfirmedPaper):
        ConfirmedPaper.parse(text)


def test_invalid_confirmed_paper_is_a_value_error() -> None:
    assert issubclass(InvalidConfirmedPaper, ValueError)


@pytest.mark.parametrize(
    "over",
    [
        {"session": "x"},
        {"component": 0},
        {"component": 10},
        {"variant": 0},
        {"year": 1999},
        {"year": 2100},
        {"board": "CAIE"},
        {"board": "ca\nie"},
        {"syllabus": "06\n5"},
        {"syllabus": ""},
        {"component": True},
        {"component": "2"},
        {"year": 2025.0},
    ],
)
def test_the_constructor_is_as_strict_as_parse(over: dict[str, object]) -> None:
    with pytest.raises(InvalidConfirmedPaper):
        _paper(**over)


def test_a_confirmed_paper_is_frozen() -> None:
    paper = _paper()
    with pytest.raises(AttributeError):
        paper.component = 3  # type: ignore[misc]


def test_the_canonical_text_can_be_pinned_in_a_claim_identity() -> None:
    from lemely.db.missing_pages_lifecycle import make_claim_identity

    identity = make_claim_identity("photos-part", _paper().canonical())
    assert identity.endswith("caie:0625:2:2:s:2025")
