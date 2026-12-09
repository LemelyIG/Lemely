"""A tiny stand-in corpus on disk, for the scripts that read or extend ``corpus/``."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = REPO_ROOT / "corpus" / "mark-schemes" / "0580_m19_ms_12.json"
SESSION = {"m": "Feb/Mar", "s": "May/June", "w": "Oct/Nov"}


def question_tree(tree: dict[str, Any]) -> list[dict[str, Any]]:
    """Question nodes for ``{id: subtree or None}``: a leaf scores 1, a container nothing."""
    leaf = json.loads(TEMPLATE.read_text())["questions"][0]

    def node(
        question_id: str, children: dict[str, Any] | None, parent: str | None
    ) -> dict[str, Any]:
        out = json.loads(json.dumps(leaf))
        out.update(id=question_id, parent_id=parent)
        if children is not None:
            out.update(marks=0, answer_points=[])
            out["parts"] = [node(k, v, question_id) for k, v in children.items()]
        return out

    return [node(k, v, None) for k, v in tree.items()]


def scheme_bytes(
    code: str,
    series: str,
    paper: int,
    variant: int,
    tree: dict[str, Any] | None = None,
) -> bytes:
    """A valid scheme file naming the given paper, with the single trailing newline."""
    body = json.loads(TEMPLATE.read_text())
    if tree is not None:
        body["questions"] = question_tree(tree)
    body["metadata"].update(
        subject_code=code,
        paper_number=paper,
        paper_variant=variant,
        session_month=SESSION[series[0]],
        session_year=2000 + int(series[1:]),
    )
    return (json.dumps(body, indent=2, ensure_ascii=False) + "\n").encode()


def qp_entry(
    code: str, series: str, paper: int, variant: int, kind: str = "qp"
) -> dict[str, object]:
    stem = f"{code}_{series}_{kind}_{paper}{variant}"
    return {
        "kind": kind,
        "subject_code": code,
        "paper_number": paper,
        "variant": variant,
        "session": SESSION[series[0]],
        "year": 2000 + int(series[1:]),
        "filename": f"{stem}.pdf",
        "url": f"https://example.invalid/{stem}.pdf",
        "sha256": hashlib.sha256(stem.encode()).hexdigest(),
        "bytes": 1000,
        "fetched_at": "2026-01-01T00:00:00+00:00",
        "pages": 12,
        "blank_pages": 1,
    }


def build_corpus(
    root: Path,
    papers: Iterable[tuple[str, str, int, int]],
    *,
    with_qp: bool = True,
) -> Path:
    """Write ``root/corpus`` plus ``root/lemely/data`` for ``(code, series, paper, variant)``."""
    corpus = root / "corpus"
    (corpus / "mark-schemes").mkdir(parents=True)
    (corpus / "question-papers").mkdir()
    (root / "lemely" / "data").mkdir(parents=True)
    hashes: dict[str, str] = {}
    entries: list[dict[str, object]] = []
    rows: list[dict[str, object]] = []
    for code, series, paper, variant in papers:
        data = scheme_bytes(code, series, paper, variant)
        name = f"{code}_{series}_ms_{paper}{variant}.json"
        (corpus / "mark-schemes" / name).write_bytes(data)
        hashes[name] = hashlib.sha256(data).hexdigest()
        if with_qp:
            entries += [
                qp_entry(code, series, paper, variant),
                qp_entry(code, series, paper, variant, "ms"),
            ]
            rows.append(
                {
                    "subject_code": code,
                    "paper_number": paper,
                    "variant": variant,
                    "session": SESSION[series[0]],
                    "year": 2000 + int(series[1:]),
                    "total_pages": 12,
                    "blank_pages": 1,
                }
            )
    (corpus / "manifest.json").write_text(
        json.dumps(
            {"parser_sha": "abc123", "totals": {"parsed": len(hashes)}, "file_sha256": hashes}
        )
        + "\n"
    )
    (corpus / "question-papers" / "manifest.json").write_text(
        json.dumps({"papers": entries, "failures": []}, indent=1) + "\n"
    )
    (root / "lemely" / "data" / "question_paper_pages.json").write_text(
        json.dumps({"papers": rows}, indent=1) + "\n"
    )
    return corpus


def march_2019() -> list[tuple[str, str, int, int]]:
    """The four Feb/Mar 2019 papers of 0580 (variant 2 only)."""
    return [("0580", "m19", paper, 2) for paper in (1, 2, 3, 4)]


def replace_scheme(corpus: Path, name: str, data: bytes) -> None:
    """Swap one scheme file and keep its manifest digest right."""
    (corpus / "mark-schemes" / name).write_bytes(data)
    manifest = corpus / "manifest.json"
    body = json.loads(manifest.read_text())
    body["file_sha256"][name] = hashlib.sha256(data).hexdigest()
    manifest.write_text(json.dumps(body) + "\n")
