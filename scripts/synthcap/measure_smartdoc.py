"""Page fill and in-plane tilt from the SmartDoc 2015 Challenge 1 ground-truth quadrilaterals.

Input: ``metadata.csv.gz`` of the repackaged dataset (jchazalon/smartdoc15-ch1-dataset v2.0.0,
24,889 frames, one ground-truth page quadrilateral per frame; the original is CC BY 4.0 on
Zenodo record 1230218). Frames are 1920x1080 (landscape) video frames of A4-like documents
(model 2100x2970, portrait).

Run with ``python -I scripts/synthcap/measure_smartdoc.py <metadata.csv.gz> [out.json]``: the
file is untrusted data, so nothing is imported from its directory. Only numpy and the stdlib.

Measures (per frame, frames with all four corners inside the frame unless said otherwise):

* ``fill_area``: quadrilateral area / frame area, the plan's definition. It is capped near 0.40
  here because a portrait page in a 16:9 frame cannot fill it.
* ``lin_fill``: the larger of (bounding-box width / frame width) and (bounding-box height /
  frame height). Frame-aspect free: 1.0 means the page touches the frame on its limiting side.
* ``fill_34``: ``fill_area`` a portrait 3:4 phone frame would show for the same ``lin_fill``,
  with an A4 page whose long axis runs along the frame's long axis: ``0.943 * lin_fill ** 2``.
  This is the number comparable to the plan's "page area / frame area".
* ``inplane_abs``: absolute angle, degrees, of the page's top edge from the nearest frame axis
  (angle of tl->tr, wrapped to [-45, 45]). Perspective tilt also moves it a little.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import math
import sys
from pathlib import Path

import numpy as np

FRAME_W = 1920.0
FRAME_H = 1080.0
A4_ASPECT = 1.414
# a page of aspect 1:1.414 whose long side fills the long side of a 3:4 frame
_FILL_34_AT_FULL_LIN = (1 / A4_ASPECT) / 0.75
PERCENTILES = (0.5, 5, 25, 50, 75, 95, 99, 99.5)


def _corners(row: dict[str, str]) -> np.ndarray:
    return np.array(
        [
            [float(row["tl_x"]), float(row["tl_y"])],
            [float(row["tr_x"]), float(row["tr_y"])],
            [float(row["br_x"]), float(row["br_y"])],
            [float(row["bl_x"]), float(row["bl_y"])],
        ]
    )


def polygon_area(quad: np.ndarray) -> float:
    """Shoelace area of a (4, 2) quadrilateral in pixels squared."""
    x, y = quad[:, 0], quad[:, 1]
    return float(abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2)


def inplane_angle_deg(quad: np.ndarray) -> float:
    """Angle of the top edge (tl -> tr) from the nearest frame axis, in [-45, 45] degrees."""
    dx, dy = quad[1] - quad[0]
    angle = math.degrees(math.atan2(dy, dx))
    return (angle + 45.0) % 90.0 - 45.0


def frame_metrics(quad: np.ndarray, frame_w: float = FRAME_W, frame_h: float = FRAME_H) -> dict:
    """The per-frame numbers for one quadrilateral."""
    lin = max(
        (quad[:, 0].max() - quad[:, 0].min()) / frame_w,
        (quad[:, 1].max() - quad[:, 1].min()) / frame_h,
    )
    inside = bool(
        (quad[:, 0] >= 0).all()
        and (quad[:, 0] <= frame_w).all()
        and (quad[:, 1] >= 0).all()
        and (quad[:, 1] <= frame_h).all()
    )
    return {
        "fill_area": polygon_area(quad) / (frame_w * frame_h),
        "lin_fill": float(lin),
        "fill_34": float(_FILL_34_AT_FULL_LIN * min(lin, 1.0) ** 2),
        "inplane_abs": abs(inplane_angle_deg(quad)),
        "inside": inside,
    }


def summarise(values: list[float]) -> dict:
    arr = np.asarray(values, dtype=float)
    out = {f"p{p:g}": float(np.percentile(arr, p)) for p in PERCENTILES}
    out.update(min=float(arr.min()), max=float(arr.max()), mean=float(arr.mean()), n=int(arr.size))
    return out


def measure(rows: list[dict[str, str]]) -> dict:
    """Distributions over all rows; ``inside`` only counts frames with every corner in frame."""
    metrics = [frame_metrics(_corners(r)) for r in rows]
    inside = [m for m in metrics if m["inside"]]
    if not inside:
        raise ValueError("no frame has all four corners inside the frame")
    by_bg: dict[str, list[float]] = {}
    for row, m in zip(rows, metrics, strict=True):
        if m["inside"]:
            by_bg.setdefault(row["bg_name"], []).append(m["fill_34"])
    return {
        "frames": len(rows),
        "frames_inside": len(inside),
        "share_partly_outside": 1 - len(inside) / len(rows),
        "videos": len({(r["bg_name"], r["model_name"]) for r in rows}),
        "frame_size": [FRAME_W, FRAME_H],
        "fill_area": summarise([m["fill_area"] for m in inside]),
        "lin_fill": summarise([m["lin_fill"] for m in inside]),
        "fill_34": summarise([m["fill_34"] for m in inside]),
        "inplane_abs": summarise([m["inplane_abs"] for m in inside]),
        "fill_34_by_background": {k: summarise(v) for k, v in sorted(by_bg.items())},
    }


def load(path: Path) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(gzip.decompress(path.read_bytes()).decode())))


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    result = measure(load(Path(argv[0])))
    text = json.dumps(result, indent=2, sort_keys=True)
    if len(argv) > 1:
        Path(argv[1]).write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
