"""Run the T2 geometry step: ``python -m scripts.synth_written.geometry_cli [STEM ...]``.

For each paper it reads the question-paper PDF and the parsed scheme, takes the drawing leaves
from the rubric (``answer_type: drawing`` is strict, ``status: unsupported`` is soft), applies
``geometry_overrides/<stem>.json`` and writes ``<stem>.json`` plus an overlay contact sheet.
The rubric files are only read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fitz
import yaml
from PIL import Image, ImageDraw

from scripts.synth_written import schemes
from scripts.synth_written.geometry import GeometryError, load_overrides, locate_leaves
from scripts.synth_written.sources import qp_name

if TYPE_CHECKING:
    from collections.abc import Sequence

    from scripts.synth_written.geometry import LeafGeometry

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
OVERRIDES_DIR = HERE / "geometry_overrides"
RUBRIC_DIR = HERE / "rubric_data"
SCHEME_DIR = REPO / "corpus" / "mark-schemes"
SOURCES_DIR = Path.home() / ".cache" / "lemely-synth" / "sources"
OUT_DIR = REPO / ".superpowers" / "sdd" / "measure" / "synth-written" / "geometry"

_COLOURS = {
    "working": (30, 90, 220),
    "answer": (20, 150, 60),
    "unit_line": (0, 150, 150),
    "grid": (240, 130, 0),
    "table": (150, 40, 190),
    "diagram": (220, 30, 30),
}


def drawing_leaves(stem: str, rubric_dir: Path = RUBRIC_DIR) -> tuple[set[str], set[str]]:
    """Strict drawing leaves (``answer_type: drawing``) and soft ones (``status: unsupported``)."""
    data = yaml.safe_load((rubric_dir / f"{stem}.yaml").read_text())
    leaves = data["leaves"]
    strict = {lf["leaf_id"] for lf in leaves if lf.get("answer_type") == "drawing"}
    soft = {lf["leaf_id"] for lf in leaves if lf.get("status") == "unsupported"}
    return strict, soft - strict


def build(
    stem: str,
    *,
    sources: Path = SOURCES_DIR,
    scheme_dir: Path = SCHEME_DIR,
    rubric_dir: Path = RUBRIC_DIR,
    overrides_dir: Path = OVERRIDES_DIR,
) -> list[LeafGeometry]:
    scheme = schemes.load_scheme(scheme_dir, stem)
    strict, soft = drawing_leaves(stem, rubric_dir)
    return locate_leaves(
        sources / qp_name(stem),
        {leaf.id: leaf.marks for leaf in scheme.leaves},
        drawing_leaves=strict,
        soft_drawing_leaves=soft,
        overrides=load_overrides(overrides_dir / f"{stem}.json"),
    )


def to_json(stem: str, pdf: Path, leaves: Sequence[LeafGeometry]) -> dict[str, Any]:
    return {
        "stem": stem,
        "pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
        "leaves": [asdict(leaf) for leaf in leaves],
    }


def overlay_pages(
    pdf: Path, leaves: Sequence[LeafGeometry], dpi: int = 72
) -> dict[int, Image.Image]:
    """Every page that holds a region, with the regions drawn in colour and labelled."""
    scale = dpi / 72
    by_page: dict[int, list[tuple[str, Any]]] = {}
    for leaf in leaves:
        for region in leaf.regions:
            by_page.setdefault(region.page, []).append((leaf.leaf_id, region))
    pages: dict[int, Image.Image] = {}
    with fitz.open(pdf) as doc:
        for page_no in sorted(by_page):
            pix = doc[page_no - 1].get_pixmap(dpi=dpi)
            image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            draw = ImageDraw.Draw(image)
            for leaf_id, region in by_page[page_no]:
                colour = _COLOURS.get(region.kind, (0, 0, 0))
                box = [coord * scale for coord in region.bbox]
                draw.rectangle(box, outline=colour, width=2)
                draw.text((box[0] + 2, box[1] + 1), f"{leaf_id} {region.kind}", fill=colour)
                for x0, y, x1 in region.lines:
                    draw.line(
                        [(x0 * scale, y * scale), (x1 * scale, y * scale)], fill=colour, width=2
                    )
            draw.text((4, 2), f"page {page_no}", fill=(0, 0, 0))
            pages[page_no] = image
    return pages


def write_overlay(
    pdf: Path, leaves: Sequence[LeafGeometry], path: Path, *, dpi: int = 72, columns: int = 4
) -> None:
    pages = list(overlay_pages(pdf, leaves, dpi).values())
    if not pages:
        raise ValueError(f"{path.name}: no page holds a region")
    cell_w, cell_h = pages[0].size
    rows = -(-len(pages) // columns)
    sheet = Image.new("RGB", (cell_w * min(columns, len(pages)), cell_h * rows), "white")
    for index, image in enumerate(pages):
        sheet.paste(image, ((index % columns) * cell_w, (index // columns) * cell_h))
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path, quality=85)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stems", nargs="*", default=list(schemes.PAPERS))
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="where <stem>.json goes")
    parser.add_argument(
        "--overlays", type=Path, help="where <stem>_overlay.jpg goes (default: --out)"
    )
    parser.add_argument("--sources", type=Path, default=SOURCES_DIR)
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    failed: list[str] = []
    for stem in args.stems:
        pdf = args.sources / qp_name(stem)
        try:
            leaves = build(stem, sources=args.sources)
        except GeometryError as exc:
            failed.append(stem)
            print(f"{stem}: FAILED {exc}")
            continue
        (args.out / f"{stem}.json").write_text(json.dumps(to_json(stem, pdf, leaves), indent=1))
        write_overlay(pdf, leaves, (args.overlays or args.out) / f"{stem}_overlay.jpg")
        print(f"{stem}: {len(leaves)} leaves, tariff sum {sum(leaf.tariff for leaf in leaves)}")
    if failed:
        raise SystemExit(f"geometry failed for {', '.join(failed)}")


if __name__ == "__main__":
    main()
