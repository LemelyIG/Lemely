"""Scene (plan 2.3): what is around and on the page before the camera sees it.

``plan_scene`` draws a frozen ``ScenePlan`` from the tier's ranges. ``compose_scene`` then
builds the page for the camera (paper tint and grain, show-through of the real reverse page,
booklet curl, a fold line, the stapled spine with the facing page's edge, or a whole two-page
spread), places it in the frame on a procedural desk, and lays fingers over an edge. It returns
the frame, the page's own corners, the coverage mask and a truth dict that says whether the
photo is readable: a crop, a bite out of the page or a spread is an abstention case, not a
reading case (plan 2.3, "expected truth is unreadable").
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields, replace
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from .camera import homography_coeffs, place_quad, polygon_area, warp_page
from .common import rng

if TYPE_CHECKING:
    from .camera import CameraPlan
    from .params import Params

EDGES = ("left", "right", "top", "bottom")
FOOTER_BAND = 0.88  # the printed code sits below this fraction of the page height
BITE_FILL = 0.93  # locate_page refuses a page whose region is below this share of its quad
TEXTURE_WIDTH = 640  # procedural desks are built this wide, then upsampled


@dataclass(frozen=True)
class ScenePlan:
    """Every drawn number of the scene around one photographed page."""

    background: str
    background_seed: int
    paper_tint: int
    show_through: float
    curl: float
    curl_side: str
    fold: bool
    fold_axis: str
    fold_pos: float
    spine: bool
    spine_share: float
    spine_side: str
    spread: bool
    finger: bool
    finger_area: float
    finger_edge: str
    finger_footer: bool
    crop_edge: str
    crop_cut: float

    def record(self) -> dict[str, Any]:
        return asdict(self)

    def pinned(self, **overrides: Any) -> ScenePlan:  # noqa: ANN401  # numbers, strings, bools
        known = {f.name for f in fields(self)}
        bad = sorted(set(overrides) - known)
        if bad:
            raise KeyError(f"unknown ScenePlan field(s): {bad}")
        return replace(self, **overrides)


def plan_scene(
    params: Params, tier: str, gen: np.random.Generator, *, overrides: dict[str, Any] | None = None
) -> ScenePlan:
    """Draw one scene plan; ``overrides`` pins named fields (sweeps and unit tests)."""
    spread = params.chance("scene.spread_p", tier, gen)
    spine = (not spread) and params.chance("scene.spine_p", tier, gen)
    finger = params.chance("scene.finger_p", tier, gen)
    crop = params.chance("scene.crop_p", tier, gen)
    fold = params.chance("scene.fold_p", tier, gen)
    footer = finger and tier == "hard" and gen.random() < 0.4
    plan = ScenePlan(
        background=params.choice("scene.background", tier, gen),
        background_seed=int(gen.integers(0, 2**31)),
        paper_tint=round(params.draw("scene.paper_tint", tier, gen)),
        show_through=params.draw("scene.show_through", tier, gen),
        curl=params.draw("scene.curl", tier, gen),
        curl_side=str(gen.choice(["left", "right"])),
        fold=fold,
        fold_axis=str(gen.choice(["vertical", "horizontal"])),
        fold_pos=float(gen.uniform(0.25, 0.75)),
        spine=spine,
        spine_share=params.draw("scene.spine_frame_share", tier, gen) if spine else 0.0,
        spine_side=str(gen.choice(["left", "right"])),
        spread=spread,
        finger=finger,
        finger_area=params.draw("scene.finger_area", tier, gen) if finger else 0.0,
        finger_edge="bottom" if footer else str(gen.choice(EDGES)),
        finger_footer=footer,
        crop_edge=str(gen.choice(EDGES)) if crop else "",
        crop_cut=params.draw("scene.crop_cut", tier, gen) if crop else 0.0,
    )
    return plan.pinned(**overrides) if overrides else plan


# ------------------------------------------------------------------------------ the desk


def _smooth_noise(size: tuple[int, int], cell: float, gen: np.random.Generator) -> np.ndarray:
    """Low-frequency noise in 0..1 at ``size`` (w, h) with features about ``cell`` px wide."""
    w, h = size
    sw, sh = max(2, round(w / cell)), max(2, round(h / cell))
    small = Image.fromarray((gen.random((sh, sw)) * 255).astype(np.uint8))
    big = small.resize((w, h), Image.Resampling.BICUBIC)
    return np.asarray(big, dtype=np.float32) / 255.0


def make_background(kind: str, size: tuple[int, int], seed: int) -> Image.Image:
    """A procedural desk of the named kind at ``size`` (w, h). Plain, wood, cloth, notebook..."""
    gen = rng("desk", seed)
    scale = min(1.0, TEXTURE_WIDTH / size[0])
    w, h = max(16, round(size[0] * scale)), max(16, round(size[1] * scale))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    n1 = _smooth_noise((w, h), w / 5, gen)
    n2 = _smooth_noise((w, h), w / 25, gen)
    if kind == "dark_plain":
        base = np.array([48, 40, 36], np.float32) + 18 * (n1[..., None] - 0.5)
    elif kind == "wood":
        grain = 0.5 + 0.5 * np.sin(2 * math.pi * (yy / (h / 14.0) + 2.5 * n1 + 0.5 * n2))
        base = np.array([120, 82, 50], np.float32) * (0.75 + 0.25 * grain[..., None]) + 14 * (
            n2[..., None] - 0.5
        )
    elif kind == "cloth":
        weave = 0.5 + 0.25 * np.sin(xx * 2 * math.pi / 3.0) * np.sin(yy * 2 * math.pi / 3.0)
        tone = np.array([70, 90, 120], np.float32)
        base = tone * (0.7 + 0.3 * weave[..., None]) + 25 * (n1[..., None] - 0.5)
    elif kind == "notebook":
        base = np.array([226, 228, 222], np.float32) + 8 * (n2[..., None] - 0.5)
        lines = (yy % max(6.0, h / 28.0)) < 1.2
        base[lines] = [150, 170, 215]
    elif kind == "grey_desk":
        base = np.array([128, 128, 130], np.float32) + 22 * (n1[..., None] - 0.5)
    elif kind == "white_desk":  # low contrast against white paper: a locate_page stress
        base = np.array([238, 238, 236], np.float32) + 10 * (n1[..., None] - 0.5)
    elif kind == "cream_desk":
        base = np.array([240, 232, 212], np.float32) + 10 * (n1[..., None] - 0.5)
    elif kind == "patterned_cloth":
        period = w / 16.0
        check = (np.floor(xx / period) + np.floor(yy / period)) % 2
        base = np.where(
            check[..., None] > 0,
            np.array([150, 40, 45], np.float32),
            np.array([225, 210, 190], np.float32),
        ) + 12 * (n2[..., None] - 0.5)
    else:
        raise ValueError(f"unknown background {kind!r}")
    img = Image.fromarray(np.clip(base, 0, 255).astype(np.uint8))
    return img.resize(size, Image.Resampling.BICUBIC) if img.size != size else img


# ------------------------------------------------------------------------------ the page


def _smoothstep(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def curl_page(arr: np.ndarray, curl: float, side: str) -> tuple[np.ndarray, float]:
    """Bend the page near its spine: content slides sideways by up to ``curl`` x page width.

    Returns the new array and the largest displacement used, in pixels. A smooth cylinder over
    the 40% of the width nearest the spine, with a little shading where the surface turns.
    """
    _, w = arr.shape[:2]
    if curl <= 0 or w < 4:
        return arr, 0.0
    x = np.arange(w, dtype=np.float32)
    t = x / (w - 1) if side == "right" else 1.0 - x / (w - 1)
    profile = _smoothstep((t - 0.6) / 0.4)
    disp = curl * w * profile * (1 if side == "right" else -1)
    src = np.clip(x + disp, 0, w - 1)
    i0 = np.floor(src).astype(np.int64)
    i1 = np.minimum(i0 + 1, w - 1)
    frac = (src - i0)[None, :, None]
    out = arr[:, i0].astype(np.float32) * (1 - frac) + arr[:, i1].astype(np.float32) * frac
    shade = 1.0 - min(0.25, 4.0 * curl) * profile
    out *= shade[None, :, None]
    return np.clip(out + 0.5, 0, 255).astype(np.uint8), float(np.abs(disp).max())


def fold_line(arr: np.ndarray, axis: str, pos: float) -> np.ndarray:
    """A soft crease across the page: a dark ridge with a faint highlight beside it."""
    h, w = arr.shape[:2]
    n = w if axis == "vertical" else h
    c = pos * n
    sigma = max(1.5, 0.004 * n)
    x = np.arange(n, dtype=np.float32)
    ridge = -0.14 * np.exp(-((x - c) ** 2) / (2 * sigma**2)) + 0.05 * np.exp(
        -((x - c - 3 * sigma) ** 2) / (2 * sigma**2)
    )
    gain = (1.0 + ridge)[None, :, None] if axis == "vertical" else (1.0 + ridge)[:, None, None]
    return np.clip(arr.astype(np.float32) * gain, 0, 255).astype(np.uint8)


def _tint(img: Image.Image, tint: int, gen: np.random.Generator) -> np.ndarray:
    arr = np.asarray(img.convert("RGB"), dtype=np.float32) * (tint / 255.0)
    grain = gen.standard_normal(arr.shape[:2], dtype=np.float32)[..., None] * 1.2
    return np.clip(arr + grain, 0, 255)


def show_through(page: np.ndarray, reverse: Image.Image, alpha: float) -> np.ndarray:
    """Darken where the mirrored reverse page has ink, at ``alpha`` of its contrast."""
    if alpha <= 0:
        return page
    rev = reverse.convert("L").resize((page.shape[1], page.shape[0]), Image.Resampling.BILINEAR)
    ink = 1.0 - np.asarray(rev.transpose(Image.Transpose.FLIP_LEFT_RIGHT), dtype=np.float32) / 255.0
    return page * (1.0 - alpha * ink)[..., None]


def _gutter(strip: np.ndarray, side: str) -> np.ndarray:
    """Shade the strip's spine-side edge: the booklet curves down into the staple."""
    w = strip.shape[1]
    t = np.linspace(0, 1, w, dtype=np.float32)
    t = t if side == "right" else 1 - t  # 1 at the page edge that meets the spine
    shade = 1.0 - 0.55 * _smoothstep((t - 0.55) / 0.45)
    return strip * shade[None, :, None]


@dataclass(frozen=True)
class Prepared:
    image: Image.Image
    page_box: tuple[int, int, int, int]  # the page itself inside ``image``: x0, y0, x1, y1
    applied: dict[str, Any]


def prepare_page(
    page: Image.Image,
    plan: ScenePlan,
    gen: np.random.Generator,
    *,
    reverse: Image.Image | None = None,
    facing: Image.Image | None = None,
) -> Prepared:
    """The page as the camera will see it: tinted, bled-through, curled, folded, with its spine."""
    w, h = page.size
    arr = _tint(page, plan.paper_tint, gen)
    applied: dict[str, Any] = {"paper_tint": plan.paper_tint}
    if reverse is not None and plan.show_through > 0:
        arr = show_through(arr, reverse, plan.show_through)
        applied["show_through"] = plan.show_through
    arr = np.clip(arr, 0, 255).astype(np.uint8)
    arr, displacement = curl_page(arr, plan.curl, plan.curl_side)
    applied["curl_displacement_px"] = displacement
    if plan.fold:
        arr = fold_line(arr, plan.fold_axis, plan.fold_pos)
    applied["fold"] = plan.fold
    side = plan.spine_side
    if plan.spread or plan.spine:
        other_img = facing if facing is not None else Image.new("RGB", page.size, (255, 255, 255))
        other = np.clip(_tint(other_img, plan.paper_tint, gen), 0, 255).astype(np.uint8)
        neighbour = np.asarray(Image.fromarray(other).resize((w, h)), dtype=np.float32)
        if not plan.spread:
            strip_w = max(4, round(plan.spine_share * w * 1.5))
            neighbour = neighbour[:, w - strip_w :] if side == "left" else neighbour[:, :strip_w]
        neighbour = _gutter(neighbour, "right" if side == "left" else "left")
        shaded = _gutter(arr.astype(np.float32), side)  # the page's own spine edge darkens too
        parts = (neighbour, shaded) if side == "left" else (shaded, neighbour)
        joined = np.concatenate(parts, axis=1).astype(np.uint8)
        nw = neighbour.shape[1]
        box = (nw, 0, nw + w, h) if side == "left" else (0, 0, w, h)
        applied.update(spine_side=side, strip_px=int(nw), spread=plan.spread)
        return Prepared(Image.fromarray(joined), box, applied)
    return Prepared(Image.fromarray(arr), (0, 0, w, h), applied)


# ---------------------------------------------------------------------------------- fingers


def _apply_coeffs(coeffs: list[float], pts: np.ndarray) -> np.ndarray:
    a, b, c, d, e, f, g, hh = coeffs
    x, y = pts[:, 0], pts[:, 1]
    den = g * x + hh * y + 1.0
    return np.stack([(a * x + b * y + c) / den, (d * x + e * y + f) / den], axis=1)


def add_fingers(
    frame: Image.Image, quad: np.ndarray, plan: ScenePlan, gen: np.random.Generator
) -> tuple[Image.Image, np.ndarray]:
    """A thumb pressing in from one edge of the page quad. Returns the image and a 0..1 mask.

    The thumb is an ellipse with a soft edge that intrudes from ``finger_edge`` far enough to
    cover about ``finger_area`` of the page, in a skin tone, with a faint shadow under it.
    """
    size = frame.size
    if not plan.finger or plan.finger_area <= 0:
        return frame, np.zeros((size[1], size[0]), np.float32)
    edge = {"left": (3, 0), "right": (1, 2), "top": (0, 1), "bottom": (2, 3)}[plan.finger_edge]
    p0, p1 = quad[edge[0]], quad[edge[1]]
    along = p1 - p0
    length = float(np.linalg.norm(along)) or 1.0
    along = along / length
    inward = np.array([along[1], -along[0]])
    centre = quad.mean(axis=0)
    if float(np.dot(centre - (p0 + p1) / 2, inward)) < 0:
        inward = -inward
    area = plan.finger_area * polygon_area(quad)
    # an ellipse centred on the page edge: half of it (its area) presses into the page
    semi_in = math.sqrt(2.0 * area / (math.pi * 1.4))
    semi_along = 1.4 * semi_in
    pos = float(gen.uniform(0.25, 0.75))
    mid = p0 + along * length * pos
    angle = math.atan2(along[1], along[0])
    t = np.linspace(0, 2 * math.pi, 64)
    pts = np.stack([semi_along * np.cos(t), semi_in * np.sin(t)], axis=1)
    rot = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
    poly = pts @ rot.T + mid
    skin = np.array([205, 150, 120], np.float32) + gen.normal(0, 8, size=3).astype(np.float32)
    mask_img = Image.new("L", size, 0)
    ImageDraw.Draw(mask_img).polygon([tuple(map(float, p)) for p in poly], fill=255)
    soft = max(1.0, 0.04 * semi_in)
    mask = np.asarray(mask_img.filter(ImageFilter.GaussianBlur(radius=soft)), np.float32) / 255.0
    shadow = (
        np.asarray(mask_img.filter(ImageFilter.GaussianBlur(radius=3 * soft)), np.float32) / 255.0
    )
    arr = np.asarray(frame.convert("RGB"), dtype=np.float32)
    arr *= (1.0 - 0.25 * shadow)[..., None]
    tone = skin[None, None, :] * (
        0.9
        + 0.2
        * _smooth_noise(size, max(8.0, semi_in), rng("finger", plan.background_seed))[..., None]
    )
    arr = arr * (1.0 - mask[..., None]) + tone * mask[..., None]
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)), mask


# ------------------------------------------------------------------------------- composing


@dataclass(frozen=True)
class SceneResult:
    frame: Image.Image
    page_quad: np.ndarray  # the page's own four corners (tl, tr, br, bl) in the frame
    prepared_quad: np.ndarray  # the whole prepared image (page plus spine strip or spread)
    mask: np.ndarray  # 0..1, where the prepared image is in the frame
    truth: dict[str, Any]


def _band_mask(
    prep_size: tuple[int, int],
    box: tuple[int, int, int, int],
    quad: np.ndarray,
    frame_wh: tuple[int, int],
    top_frac: float,
) -> np.ndarray:
    """Where the page's bottom band (from ``top_frac`` of its height) lands in the frame."""
    x0, y0, x1, y1 = box
    band = Image.new("L", prep_size, 0)
    band.paste(255, (x0, round(y0 + top_frac * (y1 - y0)), x1, y1))
    rect = np.array(
        [[0, 0], [prep_size[0], 0], [prep_size[0], prep_size[1]], [0, prep_size[1]]], float
    )
    coeffs = homography_coeffs(quad, rect)
    out = band.transform(frame_wh, Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BILINEAR)
    return np.asarray(out, np.float32) / 255.0


def compose_scene(
    page: Image.Image,
    plan: ScenePlan,
    cam: CameraPlan,
    frame_wh: tuple[int, int],
    seed: object,
    *,
    reverse: Image.Image | None = None,
    facing: Image.Image | None = None,
) -> SceneResult:
    """Page prepared, placed on its desk in the frame, fingers laid over; plus the truth."""
    gen = rng(seed, "scene")
    prep = prepare_page(page, plan, gen, reverse=reverse, facing=facing)
    crop = (plan.crop_edge, plan.crop_cut) if plan.crop_edge else None
    quad = place_quad(prep.image.size, frame_wh, cam, crop=crop)
    background = make_background(plan.background, frame_wh, plan.background_seed)
    frame, mask = warp_page(prep.image, quad, frame_wh, background)
    rect = np.array(
        [
            [0, 0],
            [prep.image.width, 0],
            [prep.image.width, prep.image.height],
            [0, prep.image.height],
        ],
        dtype=float,
    )
    to_frame = homography_coeffs(rect, quad)
    x0, y0, x1, y1 = prep.page_box
    page_quad = _apply_coeffs(to_frame, np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], float))
    frame, finger_mask = add_fingers(frame, page_quad, plan, gen)
    fw, fh = frame_wh
    page_area = polygon_area(page_quad)
    page_in_frame = _band_mask(prep.image.size, (x0, y0, x1, y1), quad, frame_wh, 0.0)
    visible = float((page_in_frame * (1 - finger_mask)).sum())
    footer = _band_mask(prep.image.size, (x0, y0, x1, y1), quad, frame_wh, FOOTER_BAND)
    footer_quad = np.array(
        [
            page_quad[0] + (page_quad[3] - page_quad[0]) * FOOTER_BAND,
            page_quad[1] + (page_quad[2] - page_quad[1]) * FOOTER_BAND,
            page_quad[2],
            page_quad[3],
        ]
    )
    footer_full = polygon_area(footer_quad)
    footer_visible = float((footer * (1 - finger_mask)).sum() / footer_full) if footer_full else 0.0
    page_share = min(1.0, visible / page_area) if page_area else 0.0
    corners_out = bool(
        (page_quad[:, 0] < 0).any() or (page_quad[:, 0] > fw).any()
        or (page_quad[:, 1] < 0).any() or (page_quad[:, 1] > fh).any()
    )  # fmt: skip
    bitten = (finger_mask * page_in_frame).sum() > 0 and page_share < BITE_FILL
    reasons = []
    if plan.spread:
        reasons.append("spread")
    if corners_out or (page_share < BITE_FILL and plan.crop_edge):
        reasons.append("cropped")
    if bitten:
        reasons.append("bitten")
    truth = {
        "scene": plan.record(),
        "scene_applied": prep.applied,
        "page_quad": page_quad.round(2).tolist(),
        "prepared_quad": quad.round(2).tolist(),
        "page_visible_share": round(page_share, 4),
        "footer_visible_share": round(min(1.0, footer_visible), 4),
        "finger_area_measured": round(
            float((finger_mask * page_in_frame).sum() / max(page_area, 1.0)), 4
        ),
        "unreadable": bool(reasons),
        "unreadable_reasons": reasons,
    }
    return SceneResult(frame, page_quad, quad, mask, truth)
