"""The backend image carries the corpus the mark-schemes automation reads (A12)."""

from __future__ import annotations

import fnmatch
from pathlib import Path

from lemely.reference_admin.automations.jobs.mark_schemes import DEFAULT_MANIFEST

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ("corpus/manifest.json", "corpus/mark-schemes/0580_m19_ms_12.json")


def _runtime_stage() -> list[list[str]]:
    """The runtime stage's COPY instructions, split into words."""
    lines = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("FROM") and "runtime" in line)
    return [line.split() for line in lines[start:] if line.startswith("COPY")]


def _ignored(path: str) -> bool:
    """Docker's last-match-wins reading of .dockerignore, enough for plain patterns."""
    ignored = False
    for raw in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines():
        pattern = raw.strip()
        if not pattern or pattern.startswith("#"):
            continue
        negate = pattern.startswith("!")
        pattern = pattern.lstrip("!").strip("/")
        parts = path.split("/")
        prefixes = ["/".join(parts[: n + 1]) for n in range(len(parts))]
        if any(fnmatch.fnmatch(prefix, pattern) for prefix in prefixes):
            ignored = not negate
    return ignored


def test_dockerfile_copies_the_corpus_and_dockerignore_keeps_it() -> None:
    copies = _runtime_stage()
    assert ["COPY", "corpus/manifest.json", "./corpus/"] in copies
    assert ["COPY", "corpus/mark-schemes", "./corpus/mark-schemes"] in copies
    # Only the manifest and the parsed schemes: no question papers, no parse log.
    assert [c for c in copies if any(part.startswith("corpus") for part in c[1:-1])] == [
        ["COPY", "corpus/manifest.json", "./corpus/"],
        ["COPY", "corpus/mark-schemes", "./corpus/mark-schemes"],
    ]
    assert not any(_ignored(path) for path in CORPUS)


def test_job_reads_the_corpus_where_the_image_puts_it() -> None:
    # The image's WORKDIR is /app with the package at /app/lemely: the same layout as the repo.
    assert DEFAULT_MANIFEST == ROOT / "corpus" / "manifest.json"
    assert DEFAULT_MANIFEST.is_file()
