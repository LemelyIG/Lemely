#!/usr/bin/env python3
r"""Add the new files of ``corpus/mark-schemes/`` to ``corpus/manifest.json``, and only those.

The manifest holds one SHA-256 per scheme so a later reader can prove no scheme was edited
after it was generated (corpus/README.md). This script keeps that promise while the corpus
grows. It refuses when:

* a scheme the manifest already lists is missing or no longer matches its digest (an
  existing file was edited, which is never allowed here);
* a new file's name is not ``<code>_<series>_ms_<pv>.json``, it is not a valid
  ``MarkScheme``, its metadata names another paper than its filename, or it lacks the
  single trailing newline pre-commit would add (the digest must match the committed bytes).

Existing digests and every other manifest key stay byte-identical. Each run that adds files
appends one record to ``additions``, with the parser state, the method (``det`` or
``fin4-offline``), any ``--postprocess`` steps and the file list. The top-level ``parser_sha``
still describes the original run, so read ``additions`` for a newer file's provenance. A run
with nothing new changes nothing.

Example::

    PYTHONPATH=. .venv/bin/python scripts/sync_scheme_manifest.py \
        --parser-sha "$(git rev-parse origin/develop)" --method det
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

from lemely.core.loose_schemas import MarkScheme

if TYPE_CHECKING:
    from collections.abc import Sequence

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
_NAME: Final = re.compile(
    r"^(?P<code>\d{4})_(?P<sess>[msw])(?P<yy>\d{2})_ms_(?P<p>\d)(?P<v>\d)\.json$"
)
_MONTHS: Final = {"m": "Feb/Mar", "s": "May/June", "w": "Oct/Nov"}
METHODS: Final = ("det", "fin4-offline")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _new_file_problem(path: Path) -> str | None:
    m = _NAME.match(path.name)
    if m is None:
        return "name is not <code>_<series>_ms_<pv>.json"
    data = path.read_bytes()
    if not data.endswith(b"\n") or data.endswith(b"\n\n"):
        return "must end with exactly one newline"
    try:
        meta = MarkScheme.model_validate_json(data).metadata
    except ValidationError as exc:
        return f"not a MarkScheme ({exc.error_count()} errors)"
    got = (
        meta.subject_code,
        meta.paper_number,
        meta.paper_variant,
        str(meta.session_month.value),
        meta.session_year,
    )
    want = (m["code"], int(m["p"]), int(m["v"]), _MONTHS[m["sess"]], 2000 + int(m["yy"]))
    return None if got == want else f"metadata {got} does not match the filename {want}"


def sync(
    corpus_dir: Path,
    *,
    parser_sha: str,
    method: str,
    added_on: str,
    postprocess: Sequence[str] = (),
) -> list[str]:
    """Add the unlisted files; returns their names (empty when there is nothing to add)."""
    manifest_path = corpus_dir / "manifest.json"
    schemes = corpus_dir / "mark-schemes"
    body = json.loads(manifest_path.read_text(encoding="utf-8"))
    listed: dict[str, str] = body["file_sha256"]
    problems: list[str] = []
    for name, digest in listed.items():
        path = schemes / name
        if not path.is_file():
            problems.append(f"{name}: listed but missing")
        elif _sha(path) != digest:
            problems.append(f"{name}: changed since it was listed")
    new = sorted({p.name for p in schemes.glob("*.json")} - set(listed))
    for name in new:
        if (problem := _new_file_problem(schemes / name)) is not None:
            problems.append(f"{name}: {problem}")
    if problems:
        msg = "refusing to update the manifest:\n  " + "\n  ".join(problems)
        raise ValueError(msg)
    if not new:
        return []
    kinds = collections.Counter(
        MarkScheme.model_validate_json((schemes / n).read_bytes()).metadata.paper_type.value
        for n in new
    )
    body["file_sha256"] = dict(sorted({**listed, **{n: _sha(schemes / n) for n in new}}.items()))
    body.setdefault("additions", []).append(
        {
            "added_on": added_on,
            "parser_sha": parser_sha,
            "method": method,
            "count": len(new),
            "paper_type_counts": dict(sorted(kinds.items())),
            **({"postprocess": list(postprocess)} if postprocess else {}),
            "files": new,
        }
    )
    manifest_path.write_text(
        json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return new


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--corpus-dir", type=Path, default=REPO_ROOT / "corpus")
    ap.add_argument("--parser-sha", required=True, help="the parser state that wrote the files")
    ap.add_argument("--method", choices=METHODS, required=True)
    ap.add_argument("--date", default=datetime.now(UTC).date().isoformat())
    ap.add_argument(
        "--postprocess",
        action="append",
        default=[],
        metavar="STEP",
        help="a step applied to the files after the parse, e.g. strip_printed_principles",
    )
    args = ap.parse_args(argv)
    try:
        added = sync(
            args.corpus_dir,
            parser_sha=args.parser_sha,
            method=args.method,
            added_on=args.date,
            postprocess=args.postprocess,
        )
    except (OSError, ValueError) as exc:
        print(f"sync_scheme_manifest: {exc}", file=sys.stderr)
        return 2
    print(f"added {len(added)} schemes to the manifest")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
