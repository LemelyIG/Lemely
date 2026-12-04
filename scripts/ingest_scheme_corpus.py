#!/usr/bin/env python3
"""Load the committed parsed mark-scheme corpus into the application database."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from lemely.core.loose_schemas import MarkScheme

if TYPE_CHECKING:
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository


@dataclass
class Report:
    planned: int = 0
    stored: int = 0
    skipped: int = 0
    invalid: int = 0


def ingest(manifest_path: Path, repo: SchemeCorpusRepository | None, *, dry_run: bool) -> Report:
    """Validate manifest entries and optionally store them, one transaction per scheme."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("file_sha256"), dict):
        raise ValueError("manifest must contain a file_sha256 mapping")
    if not manifest["file_sha256"]:
        raise ValueError("manifest file_sha256 mapping is empty")
    parser_sha = manifest.get("parser_sha")
    if not isinstance(parser_sha, str) or not parser_sha.strip():
        raise ValueError("manifest must contain parser_sha")
    if not dry_run and repo is None:
        raise ValueError("repository required when storing")

    report = Report()
    scheme_dir = (manifest_path.parent / "mark-schemes").resolve()
    validated: list[tuple[str, MarkScheme]] = []
    for filename, digest in sorted(manifest["file_sha256"].items()):
        try:
            if not isinstance(filename, str) or Path(filename).name != filename:
                raise ValueError("filename must be a basename")
            path = (scheme_dir / filename).resolve()
            if path.parent != scheme_dir:
                raise ValueError("file resolves outside corpus directory")
            data = path.read_bytes()
            if not isinstance(digest, str) or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("SHA-256 mismatch")
            scheme = MarkScheme.model_validate_json(data)
        except (OSError, ValueError, ValidationError) as exc:
            report.invalid += 1
            print(f"invalid {filename}: {exc}", file=sys.stderr)
            continue

        validated.append((filename, scheme))

    report.planned = len(validated)
    if dry_run or report.invalid:
        return report
    if repo is None:
        raise ValueError("repository required when storing")
    for filename, scheme in validated:
        if repo.store_corpus(scheme, provenance=f"corpus:{parser_sha}") is None:
            report.skipped += 1
            print(
                f"skipped {filename}: unresolved paper, existing non-corpus scheme, "
                "or removed by an admin"
            )
        else:
            report.stored += 1
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "corpus/manifest.json",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="validate without connecting to the database"
    )
    args = parser.parse_args()
    repo = None
    if not args.dry_run:
        from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
        from lemely.db.session import get_sessionmaker

        repo = SchemeCorpusRepository(get_sessionmaker())
    try:
        report = ingest(args.manifest, repo, dry_run=args.dry_run)
    except (OSError, ValueError) as exc:
        print(f"ingestion failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"planned={report.planned} stored={report.stored} "
        f"skipped={report.skipped} invalid={report.invalid}"
    )
    return 1 if report.invalid or report.skipped else 0


if __name__ == "__main__":
    raise SystemExit(main())
