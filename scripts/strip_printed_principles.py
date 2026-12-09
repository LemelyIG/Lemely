#!/usr/bin/env python3
r"""Copy parsed mark schemes into the corpus with their printed marking principles emptied.

Why. Every scheme the deterministic parser produced carries no marking principles, and every
marking measurement so far was taken on those. A scheme read by the fin4 LLM parse does carry the
printed "Generic marking principles" and "Science-specific marking principles" (74 of the first 75
did). For a science scheme, ``lemely.io.prompts.correction_ai.default_marking_rules`` sends the
project's own restated rules only when the scheme carries none, so keeping the printed text would
mark those papers with a different, unmeasured prompt from the 143 deterministic ones.
``tests/test_marker_default_rules.py`` pins that "no corpus scheme carries principles". Owner
decision of 2026-12-09 (launch lane L1, option 1): empty them when the scheme enters the corpus.

What. For each stem, read ``<src>/<stem>.json``, empty ``metadata.generic_marking_principles`` and
``metadata.subject_specific_principles``, and write ``<dst>/<stem>.json`` in the parser's own
format (``model_dump_json(indent=2)``, one trailing newline, so the manifest digest matches the
committed bytes). Nothing else changes. The source files are not touched, so the originals stay
wherever they came from (scratch, for L1) and the step can be undone by copying them back.

It never overwrites: an existing file in ``<dst>`` stops the whole run before anything is written.
Afterwards run ``scripts/sync_scheme_manifest.py ... --postprocess strip_printed_principles`` so
the manifest records the step.

Example::

    PYTHONPATH=. .venv/bin/python scripts/strip_printed_principles.py \
        --src <scratch>/fin4 --dst corpus/mark-schemes --stems-file <approved-stems.txt>
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

from lemely.core.loose_schemas import MarkScheme

if TYPE_CHECKING:
    from collections.abc import Sequence

NAME: Final = "strip_printed_principles"
FIELDS: Final = ("generic_marking_principles", "subject_specific_principles")


@dataclass(frozen=True)
class Stripped:
    """What one scheme lost: the number of principles emptied from each field."""

    stem: str
    generic: int
    subject_specific: int


def strip(scheme: MarkScheme) -> tuple[MarkScheme, int, int]:
    """A copy of ``scheme`` with both principle lists empty, and how many each held."""
    meta = scheme.metadata
    counts = (len(meta.generic_marking_principles), len(meta.subject_specific_principles))
    out = scheme.model_copy(deep=True)
    for field in FIELDS:
        setattr(out.metadata, field, [])
    return out, *counts


def prepare(src: Path, dst: Path, stems: Sequence[str]) -> list[Stripped]:
    """Write the stripped copy of every stem; on any fault raise ``ValueError``, write nothing."""
    problems: list[str] = []
    ready: list[tuple[str, MarkScheme, int, int]] = []
    for stem in stems:
        source, target = src / f"{stem}.json", dst / f"{stem}.json"
        if target.exists():
            problems.append(f"{stem}: already in {dst} (an existing scheme is never replaced)")
            continue
        try:
            scheme = MarkScheme.model_validate_json(source.read_bytes())
        except OSError as exc:
            problems.append(f"{stem}: cannot read {source} ({exc.strerror})")
            continue
        except ValidationError as exc:
            problems.append(f"{stem}: not a MarkScheme ({exc.error_count()} errors)")
            continue
        stripped, generic, specific = strip(scheme)
        ready.append((stem, stripped, generic, specific))
    if problems:
        msg = "refusing to copy:\n  " + "\n  ".join(problems)
        raise ValueError(msg)
    report: list[Stripped] = []
    for stem, stripped, generic, specific in ready:
        text = stripped.model_dump_json(indent=2).rstrip("\n") + "\n"
        (dst / f"{stem}.json").write_text(text, encoding="utf-8")
        report.append(Stripped(stem, generic, specific))
    return report


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--src", type=Path, required=True, help="folder holding <stem>.json")
    ap.add_argument("--dst", type=Path, required=True, help="usually corpus/mark-schemes")
    ap.add_argument("--stems-file", type=Path, required=True, help="one stem per line")
    args = ap.parse_args(argv)
    try:
        stems = [
            line.strip()
            for line in args.stems_file.read_text().splitlines()
            if line.strip() and not line.startswith("#")
        ]
        report = prepare(args.src, args.dst, stems)
    except (OSError, ValueError) as exc:
        print(f"{NAME}: {exc}", file=sys.stderr)
        return 2
    for item in report:
        print(f"{item.stem}: emptied {item.generic} generic, {item.subject_specific} specific")
    print(f"copied {len(report)} schemes with their printed principles emptied")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
