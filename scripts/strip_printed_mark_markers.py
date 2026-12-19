#!/usr/bin/env python3
r"""Re-read stored mark schemes with the parser's "(n)" mark-marker strip, in place.

Why. Cambridge 0620 (2023+) prints "(1)" after the text of each mark ("M1 (high) density (1)"),
as 5070 does. The parser drops that notation for subjects whose profile sets
``SubjectProfile.strips_printed_mark_markers``; 0620 did not set it until #559, so its stored
schemes keep the marker in their point text. A student who writes the point is then read as
giving a bare number, and the binding gate held a correct paper (0620_w23_ms_42).

What. For each 0620 scheme in ``corpus/mark-schemes``, apply
``lemely.io.det.tables.strip_trailing_mark_marker`` (the function the parser runs on such a
subject's cells) to every answer point's text; nothing else changes. A changed file is written in
the corpus's JSON format (two-space indent, one trailing newline) and its digest in
``corpus/manifest.json`` is updated. The source PDFs, AI-read runs and overlays are not needed:
the strip reads only the point text, so its output is what a re-parse would store. No model call.

Example::

    PYTHONPATH=. .venv/bin/python scripts/strip_printed_mark_markers.py --code 0620
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from lemely.core.loose_schemas import MarkScheme
from lemely.io.det.profiles import get_profile
from lemely.io.det.tables import strip_trailing_mark_marker

if TYPE_CHECKING:
    from collections.abc import Sequence

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
NAME: Final = "strip_printed_mark_markers"


def _strip_points(questions: list[dict[str, Any]]) -> int:  # type: ignore[explicit-any]
    changed = 0
    for question in questions:
        for point in question.get("answer_points", []):
            text = strip_trailing_mark_marker(point["point"])
            changed += text != point["point"]
            point["point"] = text
        changed += _strip_points(question.get("parts", []))
    return changed


def run(corpus: Path, manifest: Path, code: str) -> list[tuple[str, int]]:
    """Strip every ``code`` scheme in ``corpus``; the changed stems and their point counts."""
    if not get_profile(code).strips_printed_mark_markers:
        msg = f"{code}: its profile does not strip printed mark markers"
        raise ValueError(msg)
    body = json.loads(manifest.read_text(encoding="utf-8"))
    report: list[tuple[str, int]] = []
    for path in sorted(corpus.glob(f"{code}_*.json")):
        if hashlib.sha256(path.read_bytes()).hexdigest() != body["file_sha256"].get(path.name):
            msg = f"{path.name}: does not match its manifest digest"
            raise ValueError(msg)
        # Edited as JSON, not re-dumped from the model, so no other byte of the file moves.
        scheme = json.loads(path.read_text(encoding="utf-8"))
        changed = _strip_points(scheme["questions"])
        if not changed:
            continue
        text = json.dumps(scheme, indent=2, ensure_ascii=False) + "\n"
        MarkScheme.model_validate_json(text)
        path.write_text(text, encoding="utf-8")
        body["file_sha256"][path.name] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        report.append((path.stem, changed))
    if report:
        manifest.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--code", required=True, help="subject code, e.g. 0620")
    ap.add_argument("--corpus", type=Path, default=REPO_ROOT / "corpus" / "mark-schemes")
    ap.add_argument("--manifest", type=Path, default=REPO_ROOT / "corpus" / "manifest.json")
    args = ap.parse_args(argv)
    report = run(args.corpus, args.manifest, args.code)
    for stem, changed in report:
        print(f"{stem}: {changed} points")
    print(f"{NAME}: {len(report)} schemes, {sum(n for _, n in report)} points")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
