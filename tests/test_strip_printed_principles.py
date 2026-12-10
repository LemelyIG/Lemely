"""``strip_printed_principles`` empties the two principle lists and changes nothing else."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from lemely.core.loose_schemas import MarkScheme
from lemely.io.prompts.correction_ai import (
    SCIENCE_DEFAULT_RULES,
    default_marking_rules,
    printed_principles,
)
from scripts.strip_printed_principles import main, prepare, strip
from tests.corpus_fixtures import scheme_bytes

if TYPE_CHECKING:
    from pathlib import Path


def with_principles(code: str = "0625") -> bytes:
    body = json.loads(scheme_bytes(code, "s19", 4, 1))
    body["metadata"]["generic_marking_principles"] = ["GENERIC 1.", "GENERIC 2."]
    body["metadata"]["subject_specific_principles"] = ["SCIENCE 1.", " "]
    body["metadata"]["notation_key_text"] = "A key that stays."
    # Written the way the parser writes its output, so a copy differs from it only by the strip.
    scheme = MarkScheme.model_validate_json(json.dumps(body))
    return (scheme.model_dump_json(indent=2) + "\n").encode()


def folders(tmp_path: Path, names: dict[str, bytes]) -> tuple[Path, Path]:
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    for stem, data in names.items():
        (src / f"{stem}.json").write_bytes(data)
    return src, dst


def test_both_lists_are_emptied_and_counted() -> None:
    scheme = MarkScheme.model_validate_json(with_principles())
    assert printed_principles(scheme.metadata) is not None
    out, generic, specific = strip(scheme)
    assert (generic, specific) == (2, 2)
    assert out.metadata.generic_marking_principles == []
    assert out.metadata.subject_specific_principles == []
    assert printed_principles(out.metadata) is None
    # The source object is not touched.
    assert scheme.metadata.generic_marking_principles == ["GENERIC 1.", "GENERIC 2."]


def test_only_the_two_lists_change(tmp_path: Path) -> None:
    src, dst = folders(tmp_path, {"0625_s19_ms_41": with_principles()})
    prepare(src, dst, ["0625_s19_ms_41"])
    before = json.loads((src / "0625_s19_ms_41.json").read_text())
    after = json.loads((dst / "0625_s19_ms_41.json").read_text())
    assert after["metadata"]["generic_marking_principles"] == []
    assert after["metadata"]["subject_specific_principles"] == []
    assert after["metadata"]["notation_key_text"] == "A key that stays."
    for body in (before, after):
        body["metadata"]["generic_marking_principles"] = []
        body["metadata"]["subject_specific_principles"] = []
    assert before == after


def test_the_science_default_applies_to_the_copy(tmp_path: Path) -> None:
    src, dst = folders(tmp_path, {"0625_s19_ms_41": with_principles()})
    prepare(src, dst, ["0625_s19_ms_41"])
    copy = MarkScheme.model_validate_json((dst / "0625_s19_ms_41.json").read_bytes())
    assert default_marking_rules(copy.metadata) == SCIENCE_DEFAULT_RULES
    original = MarkScheme.model_validate_json((src / "0625_s19_ms_41.json").read_bytes())
    assert default_marking_rules(original.metadata) is None


def test_the_copy_ends_in_exactly_one_newline_and_the_source_is_untouched(tmp_path: Path) -> None:
    data = with_principles()
    src, dst = folders(tmp_path, {"0625_s19_ms_41": data})
    prepare(src, dst, ["0625_s19_ms_41"])
    written = (dst / "0625_s19_ms_41.json").read_bytes()
    assert written.endswith(b"}\n")
    assert not written.endswith(b"\n\n")
    assert (src / "0625_s19_ms_41.json").read_bytes() == data


def test_the_report_counts_each_scheme(tmp_path: Path) -> None:
    src, dst = folders(tmp_path, {"0625_s19_ms_41": with_principles()})
    (report,) = prepare(src, dst, ["0625_s19_ms_41"])
    assert (report.stem, report.generic, report.subject_specific) == ("0625_s19_ms_41", 2, 2)


def test_an_existing_scheme_is_never_replaced_and_nothing_is_written(tmp_path: Path) -> None:
    src, dst = folders(
        tmp_path, {"0625_s19_ms_41": with_principles(), "0625_s19_ms_42": with_principles()}
    )
    (dst / "0625_s19_ms_42.json").write_bytes(b"existing\n")
    with pytest.raises(ValueError, match="0625_s19_ms_42: already in"):
        prepare(src, dst, ["0625_s19_ms_41", "0625_s19_ms_42"])
    assert not (dst / "0625_s19_ms_41.json").exists()
    assert (dst / "0625_s19_ms_42.json").read_bytes() == b"existing\n"


def test_a_missing_or_invalid_source_stops_everything(tmp_path: Path) -> None:
    src, dst = folders(tmp_path, {"0625_s19_ms_41": with_principles(), "0625_s19_ms_43": b"{}\n"})
    with pytest.raises(ValueError, match="0625_s19_ms_42: cannot read"):
        prepare(src, dst, ["0625_s19_ms_41", "0625_s19_ms_42"])
    with pytest.raises(ValueError, match="0625_s19_ms_43: not a MarkScheme"):
        prepare(src, dst, ["0625_s19_ms_41", "0625_s19_ms_43"])
    assert list(dst.iterdir()) == []


def test_cli_reads_the_stem_list_and_exits_2_on_a_fault(tmp_path: Path) -> None:
    src, dst = folders(tmp_path, {"0625_s19_ms_41": with_principles()})
    stems = tmp_path / "stems.txt"
    stems.write_text("# approved\n0625_s19_ms_41\n\n")
    argv = ["--src", str(src), "--dst", str(dst), "--stems-file", str(stems)]
    assert main(argv) == 0
    assert (dst / "0625_s19_ms_41.json").is_file()
    assert main(argv) == 2
