#!/usr/bin/env python
"""Upload the cached question-paper and mark-scheme PDFs to a private GCS bucket.

Reads ``corpus/question-papers/manifest.json`` (written by
``scripts/fetch_question_papers.py``) and copies each cached PDF to::

    gs://<bucket>/question-papers/<syllabus>/<file>.pdf
    gs://<bucket>/mark-schemes/<syllabus>/<file>.pdf

Idempotent: the manifest's sha256 is stored on each object as custom metadata
``sha256``; an object already present with the same value is skipped, so re-runs
upload only new or changed files. A local file whose hash differs from the
manifest is refused (the cache changed after the manifest was written).

Dry run by default: nothing is uploaded without ``--apply``. The bucket must
already exist; this script never creates it or touches IAM.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = REPO_ROOT / "corpus" / "question-papers" / "manifest.json"
CACHE_DIRS = {
    "qp": (REPO_ROOT / "Sources" / "question-papers", "question-papers"),
    "ms": (REPO_ROOT / "Sources" / "mark-scheme-pdfs", "mark-schemes"),
}


def object_name(entry: dict[str, Any]) -> str:
    """``question-papers/0580/0580_s23_qp_22.pdf`` for one manifest entry."""
    _, prefix = CACHE_DIRS[entry.get("kind", "qp")]
    return f"{prefix}/{entry['subject_code']}/{entry['filename']}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--project", default=None)
    ap.add_argument("--apply", action="store_true", help="actually upload (default: dry run)")
    args = ap.parse_args()

    entries = json.loads(MANIFEST_PATH.read_text())["papers"]
    bucket = None
    if args.apply:
        from google.cloud import storage

        bucket = storage.Client(project=args.project).bucket(args.bucket)
    sent = skipped = bad = 0
    for e in entries:
        cache, _ = CACHE_DIRS[e.get("kind", "qp")]
        path = cache / e["filename"]
        name = object_name(e)
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != e["sha256"]:
            print(f"SKIP-BAD {name}: missing or hash differs from manifest", file=sys.stderr)
            bad += 1
            continue
        if bucket is None:
            print(f"would upload {path} -> gs://{args.bucket}/{name}")
            sent += 1
            continue
        blob = bucket.get_blob(name)
        if blob is not None and (blob.metadata or {}).get("sha256") == e["sha256"]:
            skipped += 1
            continue
        blob = bucket.blob(name)
        blob.metadata = {"sha256": e["sha256"], "source_url": e["url"]}
        blob.upload_from_filename(str(path), content_type="application/pdf")
        sent += 1
    verb = "uploaded" if bucket else "would upload"
    print(f"{verb} {sent}, unchanged {skipped}, refused {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
