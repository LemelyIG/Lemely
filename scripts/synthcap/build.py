"""Render a planned manifest into photographs, scans and truth sidecars (plan T6, T10 inputs).

``plan`` writes a manifest (and prints its SHA-256); ``render`` turns the groups of a manifest
into ``out/<split>/<group>/NN.jpg`` plus ``NN.truth.json``, ``scan.pdf`` (the upload artefact,
one JPEG per page) and ``group.json``. Held-out work refuses to run unless ``frozen.json`` exists
and the working tree is clean at the commit it records (plan 3.1); the sealed seed is read only
then, and only its commitment is written.

Run with ``python -I scripts/synthcap/run.py <command>`` (see ``run.py``): the fetched PDFs are
untrusted data and ``-I`` keeps the current directory off the import path.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pymupdf
from PIL import Image

from . import (
    catalogue,
    check_ranges,
    keys,
    manifest,
    marks,
    pdfwrap,
    photo,
    pool,
    sheets,
    theory_ink,
)
from .common import canonical_json, rng
from .params import Params
from .vendor.mall_marks import locate_options

if TYPE_CHECKING:
    from collections.abc import Sequence

SCRATCH = Path.home() / ".cache" / "lemely-synth" / "scratch"
DEFAULT_POOLS = (SCRATCH / "launch-fetch" / "isolated", SCRATCH / "lead-fetch" / "files")
DEFAULT_OUT = SCRATCH / "synthcap" / "out"
BUDGET_BYTES = 30 * 1024**3  # the lead's stop-and-report line for generated images
A4_PT = (595.0, 842.0)


class HeldOutRefused(RuntimeError):
    """Held-out generation was asked for before the readers and prompts were frozen."""


def require_frozen(repo: Path, frozen_path: Path | None = None) -> dict[str, Any]:
    """The ``frozen.json`` record, or ``HeldOutRefused`` unless it exists and the tree is clean.

    The record must name the commit it froze; HEAD must be that commit and ``git status
    --porcelain`` must be empty, so no tuning edit sits between the freeze and the held-out run.
    """
    path = frozen_path or (repo / "frozen.json")
    if not path.is_file():
        raise HeldOutRefused(f"{path} does not exist: the readers are not frozen")
    record = json.loads(path.read_text())
    commit = record.get("commit")
    if not commit:
        raise HeldOutRefused("frozen.json does not name a commit")
    head = _git(repo, "rev-parse", "HEAD").strip()
    if head != commit:
        raise HeldOutRefused(f"HEAD is {head[:10]} but frozen.json froze {str(commit)[:10]}")
    if _git(repo, "status", "--porcelain").strip():
        raise HeldOutRefused("the working tree is not clean")
    return record


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603  # fixed argument list, no shell
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if done.returncode != 0:
        raise HeldOutRefused(f"git {' '.join(args)} failed: {done.stderr.strip()[:200]}")
    return done.stdout


# -------------------------------------------------------------------------------- eligibility


def mcq_eligible(paper: pool.PoolPaper) -> bool:
    """A 0625 paper 1 or 2 whose 40 questions the vendored locator finds options for."""
    if paper.subject != "0625" or paper.paper not in (1, 2):
        return False
    try:
        doc = pymupdf.open(str(paper.path))
    except Exception:  # an unreadable file is simply not eligible
        return False
    try:
        locate_options(doc)
    except ValueError:
        return False
    finally:
        doc.close()
    return True


def theory_eligible(paper: pool.PoolPaper) -> bool:
    return not (paper.subject == "0625" and paper.paper in (1, 2))


# ----------------------------------------------------------------------------------- rendering


@dataclass
class Spend:
    """Bytes written so far against the lead's stop line."""

    written: int = 0

    def add(self, n: int) -> None:
        self.written += n
        if self.written > BUDGET_BYTES:
            raise RuntimeError(
                f"generated {self.written} bytes, above the {BUDGET_BYTES} stop line"
            )


def split_scans(sizes: Sequence[int]) -> list[list[int]]:
    """Photo indices grouped into scans that each fit Lemely's 25 MB upload limit, in order.

    The product refuses a file over ``MAX_SCAN_BYTES`` and wraps picked photos as they are, so a
    student with many full-size photos uploads several scans. The first scan is ``scan.pdf``.
    """
    room = pdfwrap.MAX_SCAN_BYTES - pdfwrap.PDF_OVERHEAD
    out: list[list[int]] = []
    used = 0
    for i, size in enumerate(sizes):
        cost = size + pdfwrap.PDF_PER_PAGE
        if cost > room:
            raise RuntimeError(f"photo {i + 1} alone is {size} bytes: over the upload limit")
        if not out or used + cost > room:
            out.append([])
            used = 0
        out[-1].append(i)
        used += cost
    return out


def _own_page(
    group: manifest.GroupSpec, spec: manifest.PageSpec, pdfs: dict[str, bytes], dpi: int,
    params: Params, marked: bytes | None,
) -> Image.Image:  # fmt: skip
    """The page picture with the student's ink on it, when it is one of the student's own pages."""
    pdf = pdfs[spec.paper]
    own = spec.paper == group.claimed_paper and spec.role in ("question", "cover", "duplicate")
    if own and group.format == "mcq" and marked is not None:
        return photo.render_pdf_page(marked, spec.ordinal - 1, dpi)
    page = photo.render_pdf_page(pdf, spec.ordinal - 1, dpi)
    if not own:
        return page
    seed = int(group.persona_seed, 16)
    if spec.ordinal == 1:
        return theory_ink.composite(
            page, theory_ink.cover_ink(pdf, dpi=dpi, split=group.split, seed=seed)
        )
    density = float(
        rng(group.seed, "density", spec.ordinal).uniform(
            *params.tier_range("ink.theory_density", "value")
        )
    )
    layer = theory_ink.ink_layer(
        pdf, spec.ordinal - 1, dpi=dpi, density=density, split=group.split,
        seed=seed, tier=group.tier,
    )  # fmt: skip
    return theory_ink.composite(page, layer)


def render_group(
    group: manifest.GroupSpec,
    pl: pool.Pool,
    params: Params,
    out_dir: Path,
    spend: Spend,
    *,
    scale: float = 1.0,
    ms_dir: Path = keys.MS_DIR,
) -> dict[str, Any]:
    """Photograph every page of ``group`` into ``out_dir/<group_id>/`` and return its summary.

    A multiple-choice group's marks are planned against the paper's answer key when the corpus has
    one (``ms_dir``): ``marks.plan_truth`` then fixes the share of single answers equal to the key
    at a drawn p(correct) of 0.55 to 0.80 (plan 2.2). Without a scheme the plan is key-free; the
    record says which (``mcq_keyed``) and B10's ``to_mall`` refuses a key-free group.
    """
    folder = out_dir / group.split / group.group_id
    folder.mkdir(parents=True, exist_ok=True)
    codes = {s.paper for s in group.pages if s.kind == "pdf_page"} | {group.claimed_paper}
    pdfs = {code: pl.read(code) for code in sorted(codes)}
    marked: bytes | None = None
    mcq_truth: list[dict[str, Any]] | None = None
    key = keys.key_for_code(group.claimed_paper, ms_dir) if group.format == "mcq" else None
    if group.format == "mcq":
        mcq_truth = marks.plan_truth(int(group.seed, 16), group.split, key=key)
        marked, _ = marks.draw(pdfs[group.claimed_paper], mcq_truth, int(group.seed, 16))
    jpegs: list[bytes] = []
    summaries: list[dict[str, Any]] = []
    for n, spec in enumerate(group.pages, start=1):
        seed = (group.seed, spec.seed)
        plan = photo.plan_photo(params, group.tier, group.channel, seed, scale=scale,
                                scene_pins=spec.scene_pins or None)  # fmt: skip
        reverse = facing = None
        if spec.kind == "pdf_page":
            doc = pymupdf.open(stream=pdfs[spec.paper], filetype="pdf")
            size = (float(doc[0].rect.width), float(doc[0].rect.height))
            count = doc.page_count
            doc.close()
            dpi = photo.page_dpi(plan, size)
            page = _own_page(group, spec, pdfs, dpi, params, marked)
            low = max(photo.MIN_DPI, dpi // 2)
            if spec.ordinal < count:
                reverse = photo.render_pdf_page(pdfs[spec.paper], spec.ordinal, low)
            if spec.ordinal > 1:
                facing = photo.render_pdf_page(pdfs[spec.paper], spec.ordinal - 2, low)
        elif spec.kind == "sheet":
            dpi = photo.page_dpi(plan, sheets.page_size_pt(spec.detail["family"]))
            page = sheets.render_sheet(
                spec.detail["family"],
                spec.detail["fill"],
                spec.detail["pen"],
                int(spec.seed, 16),
                dpi=dpi,
            ).image
        elif spec.kind == "hard_negative":
            dpi = photo.page_dpi(plan, A4_PT)
            page = sheets.hard_negative(spec.detail["negative"], int(spec.seed, 16), dpi=dpi).image
        else:  # blank_page
            dpi = photo.page_dpi(plan, A4_PT)
            page = Image.new(
                "RGB", (round(A4_PT[0] * dpi / 72), round(A4_PT[1] * dpi / 72)), (255, 255, 255)
            )
        result = photo.make_photo(page, plan, params, seed, reverse=reverse, facing=facing)
        (folder / f"{n:02d}.jpg").write_bytes(result.data)
        truth = {**result.truth, "spec": spec.record(), "group_id": group.group_id}
        (folder / f"{n:02d}.truth.json").write_bytes(canonical_json(truth))
        spend.add(len(result.data))
        jpegs.append(result.data)
        summaries.append({"n": n, "role": spec.role, "expected": spec.expected,
                          "unreadable": result.truth["scene"]["unreadable"],
                          "bytes": len(result.data)})  # fmt: skip
    scans: list[dict[str, Any]] = []
    for k, pages in enumerate(split_scans([len(j) for j in jpegs])):
        chunk = [jpegs[i] for i in pages]
        scan = pdfwrap.assemble_pdf(chunk)
        problems = pdfwrap.check_limits(chunk, scan)
        if problems:
            raise RuntimeError(f"{group.group_id}: scan breaks Lemely's limits: {problems}")
        name = "scan.pdf" if k == 0 else f"scan.{k + 1}.pdf"
        (folder / name).write_bytes(scan)
        spend.add(len(scan))
        scans.append({"file": name, "pages": [i + 1 for i in pages], "bytes": len(scan)})
    record = {"group": group.record(), "photos": summaries, "mcq_truth": mcq_truth,
              "mcq_keyed": key is not None,
              "mcq_p_correct": (marks.realised_p_correct(mcq_truth, key)
                                if key is not None and mcq_truth is not None else None),
              "scan_bytes": sum(s["bytes"] for s in scans), "scans": scans}  # fmt: skip
    (folder / "group.json").write_bytes(canonical_json(record))
    return record


# ------------------------------------------------------------------------------------- CLI


def _params_and_pool(args: argparse.Namespace) -> tuple[Params, pool.Pool]:
    roots = [Path(p) for p in (args.pool or DEFAULT_POOLS)]
    return Params.load(), pool.scan_pool(roots)


def cmd_plan(args: argparse.Namespace) -> int:
    params, pl = _params_and_pool(args)
    if args.split == "heldout":
        require_frozen(Path(args.repo))
    master = manifest.master_seed(args.split)
    format_ok = mcq_eligible if args.format == "mcq" else theory_eligible

    def eligible(paper: pool.PoolPaper) -> bool:
        return format_ok(paper) and catalogue.is_closed(pl, paper.code)

    groups = manifest.plan_groups(
        pl, args.split, master, args.groups, params, fmt=args.format, eligible=eligible
    )
    if args.controls:
        groups += manifest.plan_controls(
            pl, args.split, master, args.controls, params, fmt=args.format, eligible=eligible
        )
    lines = manifest.manifest_lines(groups, args.split, master, params, pl)
    digest = manifest.write_manifest(Path(args.out), lines)
    print(f"{len(groups)} groups -> {args.out}\nsha256 {digest}")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    params, pl = _params_and_pool(args)
    header, rows = manifest.read_manifest(Path(args.manifest))
    if header["split"] == "heldout":
        require_frozen(Path(args.repo))
    spend = Spend()
    start = time.time()
    for row in rows[: args.limit or None]:
        group = manifest.GroupSpec.from_record(row)
        render_group(group, pl, params, Path(args.out), spend, scale=args.scale)
        print(
            f"{group.group_id} {len(group.pages)} pages, {spend.written / 1e6:.1f} MB, "
            f"{time.time() - start:.0f}s",
            flush=True,
        )
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    return check_ranges.run_check(Path(args.run), args.scale)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="synthcap")
    sub = parser.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("check", help="check a run against the published ranges")
    check.add_argument("run")
    check.add_argument("--scale", type=float, default=1.0)
    check.set_defaults(func=cmd_check)
    for name in ("plan", "render"):
        p = sub.add_parser(name)
        p.add_argument("--pool", action="append", help="a directory of blank papers (repeatable)")
        p.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
        p.add_argument("--out", required=True)
    plan = sub.choices["plan"]
    plan.add_argument("--split", choices=["dev", "heldout"], required=True)
    plan.add_argument("--format", choices=["mcq", "theory"], required=True)
    plan.add_argument("--groups", type=int, required=True)
    plan.add_argument("--controls", type=int, default=0, help="planted controls per type")
    plan.set_defaults(func=cmd_plan)
    render = sub.choices["render"]
    render.add_argument("--manifest", required=True)
    render.add_argument("--scale", type=float, default=1.0)
    render.add_argument("--limit", type=int, default=0)
    render.set_defaults(func=cmd_render)
    args = parser.parse_args(argv)
    return int(args.func(args))
