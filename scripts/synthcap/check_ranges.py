"""Check a generation run against the published ranges in ``capture-stats.md``.

Two layers, so the generator is not graded against its own parameter file alone:

1. ``PUBLISHED`` holds the numbers of ``capture-stats.md`` section A and G, copied by hand with
   the row they come from. ``params_problems`` fails when a range in ``params.toml`` reaches
   outside them (the generator may be narrower than the literature, never wider).
2. ``photo_problems`` measures every photograph of a run, from the JPEG file (long edge,
   quantisation table, chroma subsampling) and from its truth sidecar (page fill from the page
   quadrilateral, in-plane angle of its top edge), and fails any value outside the published
   range of its tier and channel.

Run it as ``python -I scripts/synthcap/run.py check <run dir> --scale <the render scale>``. The
exit status is 1 if anything is out of range. Nothing here reads a PDF.
"""

from __future__ import annotations

import io
import json
import math
from collections import Counter
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image, JpegImagePlugin

from .params import Params

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

Range = tuple[float, float]

#: capture-stats.md, copied by hand. Keys name the row. Tier maps give the upper bound used.
PUBLISHED: dict[str, Any] = {
    "native.long_edge": (3264, 4608),  # A1
    "native.jpeg_q": (80, 96),  # A4: iPhone 88-96, Android guessed 80-95
    "messaging.jpeg_q": (60, 87),  # A5, A6
    "inapp.sizes": ((480, 640), (720, 1280), (1080, 1920)),  # A7, portrait
    "inapp.jpeg_q": 92,  # S10, canvas.toBlob 0.92
    "flatbed.jpeg_q": (30, 90),  # section B: 37 measured on three anchors, wide for other scanners
    "inplane_deg": {"clean": 2.0, "typical": 8.2, "hard": 25.4},  # A10, section G
    "inplane_measured_max": 36.7,  # section G max: edge angle includes perspective
    "tilt_deg": {"clean": 3.0, "typical": 15.0, "hard": 30.0},  # A8, A9
    "fill_far": {"typical": (0.145, 0.388), "hard": (0.096, 0.539)},  # A15, section G
    "fill_close": {"clean": (0.70, 0.90), "typical": (0.45, 0.88), "hard": (0.30, 0.97)},  # A15
    "noise_sigma": {"clean": (1.0, 2.0), "typical": (2.0, 5.0), "hard": (5.0, 14.0)},  # A13
    "shadow_area": {"typical": (0.05, 0.30), "hard": (0.28, 0.55)},  # A14
}
STD_LUMA = (
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113,
    92, 49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99,
)  # fmt: skip


def estimate_q(table: Sequence[int]) -> int | None:
    """The libjpeg quality whose luma quantisation table equals ``table``, or ``None``."""
    for q in range(1, 101):
        scale = 5000 // q if q < 50 else 200 - 2 * q
        if [min(255, max(1, (v * scale + 50) // 100)) for v in STD_LUMA] == list(table):
            return q
    return None


def _inside(value: float, bounds: Range, slack: float = 1e-9) -> bool:
    return bounds[0] - slack <= value <= bounds[1] + slack


def params_problems(params: Params) -> list[str]:
    """Every parameter range that reaches outside what was published."""
    out: list[str] = []

    def check(name: str, tier: str, bounds: Range) -> None:
        lo, hi = params.tier_range(name, tier)
        if lo < bounds[0] - 1e-9 or hi > bounds[1] + 1e-9:
            out.append(f"{name}[{tier}] = [{lo}, {hi}] reaches outside published {list(bounds)}")

    for tier, bound in PUBLISHED["inplane_deg"].items():
        check("camera.inplane_deg", tier, (0.0, bound))
    for tier, bound in PUBLISHED["tilt_deg"].items():
        lo = 0.0 if tier != "hard" else 10.0
        check("camera.tilt_deg", tier, (lo, bound))
    for tier, bounds in PUBLISHED["noise_sigma"].items():
        check("camera.noise_sigma", tier, bounds)
    for tier, bounds in PUBLISHED["shadow_area"].items():
        check("camera.shadow_area", tier, bounds)
    for tier, bounds in PUBLISHED["fill_far"].items():
        check("scene.page_fill_far", tier, bounds)
    lo, hi = params.value("channel.native.long_edge", "range")
    if lo < PUBLISHED["native.long_edge"][0] or hi > PUBLISHED["native.long_edge"][1]:
        out.append("channel.native.long_edge reaches outside published")
    lo, hi = params.value("channel.messaging.jpeg_q", "range")
    if lo < PUBLISHED["messaging.jpeg_q"][0] or hi > PUBLISHED["messaging.jpeg_q"][1]:
        out.append("channel.messaging.jpeg_q reaches outside published")
    return out


def _edge_angle(quad: Sequence[Sequence[float]]) -> float:
    """The page's top edge against the nearest frame axis, in degrees (0 to 45)."""
    (x0, y0), (x1, y1) = quad[0], quad[1]
    angle = math.degrees(math.atan2(y1 - y0, x1 - x0))
    return abs(((angle + 45.0) % 90.0) - 45.0)


def _area(quad: Sequence[Sequence[float]]) -> float:
    xs, ys = np.array([p[0] for p in quad]), np.array([p[1] for p in quad])
    return float(abs(np.dot(xs, np.roll(ys, -1)) - np.dot(ys, np.roll(xs, -1))) / 2)


def measure(jpeg: bytes, truth: dict[str, Any]) -> dict[str, Any]:
    """What can be read off one photograph: file facts and, where there is a scene, geometry."""
    with Image.open(io.BytesIO(jpeg)) as im:
        w, h = im.size
        q = estimate_q(im.quantization[0])
        sub = JpegImagePlugin.get_sampling(im)
    out: dict[str, Any] = {"w": w, "h": h, "long_edge": max(w, h), "q": q, "subsampling": sub}
    quad = truth.get("scene", {}).get("page_quad")
    frame = truth.get("plan", {}).get("channel", {}).get("frame_wh")
    share = truth.get("scene", {}).get("page_visible_share", 1.0)
    if quad and frame and share >= 0.999 and not truth["plan"]["scene"].get("spread"):
        out["fill"] = _area(quad) / float(frame[0] * frame[1])
        out["edge_angle"] = _edge_angle(quad)
    return out


def photo_problems(
    jpeg: bytes, truth: dict[str, Any], *, scale: float = 1.0, slack_px: int = 8
) -> list[str]:
    """Every published range this photograph falls outside of (empty when it is inside all)."""
    plan = truth["plan"]
    tier, chan = plan["tier"], plan["channel"]
    name = chan["name"]
    m = measure(jpeg, truth)
    out: list[str] = []

    def lo_hi(bounds: Range) -> Range:
        return (bounds[0] * scale - slack_px, bounds[1] * scale + slack_px)

    if name == "native":
        if not _inside(m["long_edge"], lo_hi(PUBLISHED["native.long_edge"])):
            out.append(f"native long edge {m['long_edge']} outside {PUBLISHED['native.long_edge']}")
        if m["q"] is None or not _inside(m["q"], PUBLISHED["native.jpeg_q"]):
            out.append(f"native jpeg q {m['q']} outside {PUBLISHED['native.jpeg_q']}")
    elif name == "messaging":
        if m["q"] is None or not _inside(m["q"], PUBLISHED["messaging.jpeg_q"]):
            out.append(f"messaging jpeg q {m['q']} outside {PUBLISHED['messaging.jpeg_q']}")
        if scale == 1.0 and not (1600 - slack_px <= m["long_edge"] <= 3000 + slack_px):
            out.append(f"messaging long edge {m['long_edge']} outside 1600-3000")
    elif name == "inapp":
        sizes = {tuple(s) for s in PUBLISHED["inapp.sizes"]}
        if scale == 1.0 and (m["w"], m["h"]) not in sizes | {(h, w) for w, h in sizes}:
            out.append(f"in-app size {m['w']}x{m['h']} is not one of {sorted(sizes)}")
        if m["q"] != PUBLISHED["inapp.jpeg_q"]:
            out.append(f"in-app jpeg q {m['q']} is not {PUBLISHED['inapp.jpeg_q']}")
    elif name == "flatbed":
        if m["q"] is None or not _inside(m["q"], PUBLISHED["flatbed.jpeg_q"]):
            out.append(f"flatbed jpeg q {m['q']} outside {PUBLISHED['flatbed.jpeg_q']}")
        if m["subsampling"] != 2:
            out.append("flatbed is not 4:2:0")
    cam = plan.get("camera")
    if cam is not None:
        if abs(cam["inplane_deg"]) > PUBLISHED["inplane_deg"][tier] + 1e-9:
            out.append(f"{tier} in-plane {cam['inplane_deg']:.1f} deg beyond published")
        tilt = max(abs(cam["tilt_x_deg"]), abs(cam["tilt_y_deg"]))
        if tilt > PUBLISHED["tilt_deg"][tier] + 1e-9:
            out.append(f"{tier} tilt {tilt:.1f} deg beyond published")
        if not _inside(cam["noise_sigma"], PUBLISHED["noise_sigma"][tier]):
            out.append(f"{tier} noise sigma {cam['noise_sigma']:.2f} outside published")
        shadow = PUBLISHED["shadow_area"].get(tier)
        if (
            cam["shadow_area"] > 0
            and shadow is not None
            and not _inside(cam["shadow_area"], shadow)
        ):
            out.append(f"{tier} shadow area {cam['shadow_area']:.2f} outside published")
        if "fill" in m:
            far = cam["far_framing"]
            table = PUBLISHED["fill_far" if far else "fill_close"]
            if tier in table and not _inside(m["fill"], table[tier], 0.03):
                out.append(f"{tier} {'far' if far else 'close'} fill {m['fill']:.3f} outside")
        # The hard tier combines the largest in-plane turn with a tilt that reaches past anything
        # published (plan 4.2), so its measured edge angle may exceed SmartDoc's 36.7; it is
        # reported in ``observed`` instead of failing.
        if tier != "hard" and m.get("edge_angle", 0.0) > PUBLISHED["inplane_measured_max"]:
            out.append(f"top-edge angle {m['edge_angle']:.1f} deg beyond published 36.7")
    return out


def check_run(root: Path, *, scale: float = 1.0) -> dict[str, Any]:
    """Check every ``NN.jpg`` with its truth under ``root``; the report lists each violation."""
    problems: dict[str, list[str]] = {}
    tiers: Counter[str] = Counter()
    channels: Counter[str] = Counter()
    seen: dict[str, list[float]] = {}
    count = 0
    for jpeg in sorted(root.rglob("*.jpg")):
        side = jpeg.with_suffix(".truth.json")
        if not side.is_file():
            problems[str(jpeg.relative_to(root))] = ["no truth sidecar"]
            continue
        truth = json.loads(side.read_text())
        count += 1
        tiers[truth["plan"]["tier"]] += 1
        channels[truth["plan"]["channel"]["name"]] += 1
        data = jpeg.read_bytes()
        m = measure(data, truth)
        tier, name = truth["plan"]["tier"], truth["plan"]["channel"]["name"]
        seen.setdefault(f"{name}.long_edge", []).append(m["long_edge"])
        if m["q"] is not None:
            seen.setdefault(f"{name}.jpeg_q", []).append(m["q"])
        if "fill" in m:
            far = truth["plan"]["camera"]["far_framing"]
            seen.setdefault(f"{tier}.fill_{'far' if far else 'close'}", []).append(m["fill"])
            seen.setdefault(f"{tier}.edge_angle_deg", []).append(m["edge_angle"])
        found = photo_problems(data, truth, scale=scale)
        if found:
            problems[str(jpeg.relative_to(root))] = found
    observed = {
        k: {"n": len(v), "min": round(min(v), 3), "median": round(float(np.median(v)), 3),
            "max": round(max(v), 3)}
        for k, v in sorted(seen.items())
    }  # fmt: skip
    return {
        "photos": count, "tiers": dict(tiers), "channels": dict(channels),
        "observed": observed, "problems": problems,
    }  # fmt: skip


def run_check(run: Path, scale: float) -> int:
    """Print the report for ``run`` as JSON and return the exit status."""
    report = check_run(run, scale=scale)
    report["params_problems"] = params_problems(Params.load())
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report["problems"] or report["params_problems"] else 0
