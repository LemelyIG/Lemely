#!/usr/bin/env python3
"""Load the committed parsed mark-scheme corpus into the application database."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from lemely.reference_admin.sources.scheme_corpus import load_manifest, read_scheme

if TYPE_CHECKING:
    from lemely.core.loose_schemas import MarkScheme
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository


@dataclass
class Report:
    planned: int = 0
    stored: int = 0
    skipped: int = 0
    invalid: int = 0


def ingest(manifest_path: Path, repo: SchemeCorpusRepository | None, *, dry_run: bool) -> Report:
    """Validate manifest entries and optionally store them, one transaction per scheme."""
    manifest = load_manifest(manifest_path)
    if not dry_run and repo is None:
        raise ValueError("repository required when storing")

    report = Report()
    validated: list[tuple[str, MarkScheme]] = []
    for filename in manifest.names:
        try:
            scheme = read_scheme(manifest, filename)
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
        if repo.store_corpus(scheme, provenance=manifest.provenance) is None:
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
