"""Camera model (plan 2.4): geometry of a page in a frame, then what a phone does to the light.

``plan_camera`` draws every number (one frozen ``CameraPlan``) from the tier's ranges in
``params.toml``; nothing random happens after that except the pixel noise, which is seeded
from the caller's labels. The plan is the truth record of the geometric and photometric part:
a sweep pins one field with ``overrides`` and leaves the rest alone.

Order applied to a frame (plan 2.4): page placed in the frame by a 3-D homography (tilt,
in-plane rotation, fill) -> lighting gradient and cast shadow -> exposure and white balance in
linear light (highlights clip) -> defocus -> motion blur -> sensor noise -> phone ISP (denoise,
then unsharp mask). Only numpy and Pillow; no cv2, no scipy.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields, replace
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image, ImageFilter

from .common import rng

if TYPE_CHECKING:
    from .params import Params

GAMMA = 2.2
_LIN_LUT = ((np.arange(256, dtype=np.float32) / 255.0) ** GAMMA).astype(np.float32)
_SRGB_STEPS = 4096
_SRGB_LUT = np.clip(
    np.linspace(0.0, 1.0, _SRGB_STEPS, dtype=np.float32) ** (1.0 / GAMMA) * 255.0 + 0.5, 0, 255
).astype(np.uint8)
FOCAL = 0.8  # focal length as a multiple of the frame's long edge (a main phone camera)
COARSE_DIV = 8  # lighting and shadow maps are built at 1/8 size and upsampled
_PAGE_PAD = 2  # replicated border (px) so the page edge never blends with black


@dataclass(frozen=True)
class CameraPlan:
    """Every drawn number of the geometric and photometric part of one photo."""

    fill: float
    far_framing: bool
    tilt_x_deg: float
    tilt_y_deg: float
    inplane_deg: float
    offset_u: float
    offset_v: float
    light_gradient: float
    light_angle_deg: float
    shadow_darkening: float
    shadow_penumbra: float
    shadow_area: float
    shadow_angle_deg: float
    exposure_ev: float
    wb_r: float
    wb_b: float
    defocus_sigma: float
    motion_len: float
    motion_angle_deg: float
    noise_sigma: float
    chroma_noise: float
    isp_unsharp: float
    turn_deg: int
    turn_exif: bool

    def record(self) -> dict[str, Any]:
        return asdict(self)

    def pinned(self, **overrides: Any) -> CameraPlan:  # noqa: ANN401  # one numeric or bool field
        known = {f.name for f in fields(self)}
        bad = sorted(set(overrides) - known)
        if bad:
            raise KeyError(f"unknown CameraPlan field(s): {bad}")
        return replace(self, **overrides)


def plan_camera(
    params: Params, tier: str, gen: np.random.Generator, *, overrides: dict[str, Any] | None = None
) -> CameraPlan:
    """Draw one camera plan; ``overrides`` pins named fields after the draw (sweeps)."""
    far = params.chance("scene.page_fill_far_p", tier, gen)
    fill = params.draw("scene.page_fill_far" if far else "scene.page_fill", tier, gen)
    lo, hi = params.tier_range("camera.tilt_deg", tier)
    if tier == "hard":
        tilt = [params.draw("camera.tilt_deg", tier, gen), float(gen.uniform(0, hi / 2))]
        if gen.random() < 0.5:
            tilt.reverse()
    elif tier == "typical" and gen.random() < float(
        params.value("camera.tilt_deg", "rare_typical_p")
    ):
        rlo, rhi = params.value("camera.tilt_deg", "rare_typical")
        tilt = [float(gen.uniform(rlo, rhi)), float(gen.uniform(lo, hi))]
    else:
        tilt = [float(gen.uniform(lo, hi)), float(gen.uniform(lo, hi))]
    signs = gen.choice([-1.0, 1.0], size=3)
    inplane = params.draw("camera.inplane_deg", tier, gen) * float(signs[2])
    shadowed = params.chance("camera.shadow_p", tier, gen)
    chroma = float(params.value("camera.chroma_noise_hard", "hard")) if tier == "hard" else 0.0
    noise = params.draw("camera.noise_sigma", tier, gen)
    turn_exif = params.chance("camera.turn_exif_p", tier, gen)
    turn_px = (not turn_exif) and params.chance("camera.turn_pixels_p", tier, gen)
    turn = int(gen.choice([90, 180, 270])) if (turn_exif or turn_px) else 0
    plan = CameraPlan(
        fill=fill,
        far_framing=far,
        tilt_x_deg=tilt[0] * float(signs[0]),
        tilt_y_deg=tilt[1] * float(signs[1]),
        inplane_deg=inplane,
        offset_u=float(gen.random()),
        offset_v=float(gen.random()),
        light_gradient=params.draw("camera.lighting_gradient", tier, gen),
        light_angle_deg=float(gen.uniform(0, 360)),
        shadow_darkening=params.draw("camera.shadow_darkening", tier, gen) if shadowed else 0.0,
        shadow_penumbra=params.draw("camera.shadow_penumbra", tier, gen) if shadowed else 0.0,
        shadow_area=params.draw("camera.shadow_area", tier, gen) if shadowed else 0.0,
        shadow_angle_deg=float(gen.uniform(0, 360)),
        exposure_ev=params.draw("camera.exposure_ev", tier, gen),
        wb_r=params.draw("camera.wb_gain_r", tier, gen),
        wb_b=params.draw("camera.wb_gain_b", tier, gen),
        defocus_sigma=params.draw("camera.defocus_sigma", tier, gen),
        motion_len=params.draw("camera.motion_len", tier, gen),
        motion_angle_deg=float(gen.uniform(0, 180)),
        noise_sigma=noise,
        chroma_noise=chroma * noise,
        isp_unsharp=params.draw("camera.isp_unsharp", tier, gen),
        turn_deg=turn if turn_exif or turn_px else 0,
        turn_exif=turn_exif,
    )
    return plan.pinned(**overrides) if overrides else plan


# --------------------------------------------------------------------------- geometry


def _rotation(tilt_x_deg: float, tilt_y_deg: float, inplane_deg: float) -> np.ndarray:
    ax, ay, az = (math.radians(a) for a in (tilt_x_deg, tilt_y_deg, inplane_deg))
    rx = np.array([[1, 0, 0], [0, math.cos(ax), -math.sin(ax)], [0, math.sin(ax), math.cos(ax)]])
    ry = np.array([[math.cos(ay), 0, math.sin(ay)], [0, 1, 0], [-math.sin(ay), 0, math.cos(ay)]])
    rz = np.array([[math.cos(az), -math.sin(az), 0], [math.sin(az), math.cos(az), 0], [0, 0, 1]])
    return rz @ rx @ ry


def _project(
    page_wh: tuple[int, int], plan: CameraPlan, distance: float, focal: float
) -> np.ndarray:
    """Page corners (tl, tr, br, bl) in centred frame coordinates for a camera ``distance`` away."""
    w, h = page_wh
    corners = np.array(
        [[-w / 2, -h / 2, 0], [w / 2, -h / 2, 0], [w / 2, h / 2, 0], [-w / 2, h / 2, 0]],
        dtype=float,
    )
    rot = _rotation(plan.tilt_x_deg, plan.tilt_y_deg, plan.inplane_deg)
    moved = corners @ rot.T
    return focal * moved[:, :2] / (moved[:, 2:3] + distance)


def polygon_area(quad: np.ndarray) -> float:
    x, y = quad[:, 0], quad[:, 1]
    return float(abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2)


def place_quad(
    page_wh: tuple[int, int],
    frame_wh: tuple[int, int],
    plan: CameraPlan,
    *,
    crop: tuple[str, float] | None = None,
) -> np.ndarray:
    """Where the page's four corners land in the frame, as a (4, 2) float array.

    The camera distance is solved so the quad's area is ``plan.fill`` of the frame (or the
    largest that fits, when the target is larger and no crop is asked for); the page is then
    slid to ``(offset_u, offset_v)`` within the slack. ``crop=(edge, cut)`` instead pushes
    ``cut`` of the page's extent past one frame edge.
    """
    fw, fh = frame_wh
    focal = FOCAL * max(fw, fh)
    target = plan.fill * fw * fh
    base = focal * math.sqrt(page_wh[0] * page_wh[1] / target)
    lo, hi = 0.05 * base, 20.0 * base
    for _ in range(60):  # area falls as the camera backs off
        mid = math.sqrt(lo * hi)
        if polygon_area(_project(page_wh, plan, mid, focal)) > target:
            lo = mid
        else:
            hi = mid
    quad = _project(page_wh, plan, math.sqrt(lo * hi), focal)
    box_w = float(quad[:, 0].max() - quad[:, 0].min())
    box_h = float(quad[:, 1].max() - quad[:, 1].min())
    if crop is None and (box_w > fw or box_h > fh):  # does not fit: back off until it does
        shrink = 0.97 * min(fw / box_w, fh / box_h)
        quad = quad * shrink
        box_w, box_h = box_w * shrink, box_h * shrink
    quad = quad - np.array([quad[:, 0].min(), quad[:, 1].min()])  # bbox at the origin
    slack_x, slack_y = max(0.0, fw - box_w), max(0.0, fh - box_h)
    tx, ty = plan.offset_u * slack_x, plan.offset_v * slack_y
    if crop is not None:
        edge, cut = crop
        if edge == "left":
            tx = -cut * box_w
        elif edge == "right":
            tx = fw - box_w + cut * box_w
        elif edge == "top":
            ty = -cut * box_h
        elif edge == "bottom":
            ty = fh - box_h + cut * box_h
        else:
            raise ValueError(f"unknown crop edge {edge!r}")
    return quad + np.array([tx, ty])


def homography_coeffs(frame_quad: np.ndarray, page_corners: np.ndarray) -> list[float]:
    """Pillow PERSPECTIVE coefficients mapping each frame pixel back into the page image."""
    rows, rhs = [], []
    for (x, y), (u, v) in zip(frame_quad, page_corners, strict=True):
        rows.append([x, y, 1, 0, 0, 0, -x * u, -y * u])
        rhs.append(u)
        rows.append([0, 0, 0, x, y, 1, -x * v, -y * v])
        rhs.append(v)
    return [float(c) for c in np.linalg.solve(np.array(rows, dtype=float), np.array(rhs))]


def warp_page(
    page: Image.Image, quad: np.ndarray, frame_wh: tuple[int, int], background: Image.Image
) -> tuple[Image.Image, np.ndarray]:
    """The page (RGB) warped onto ``background`` at ``quad``; also the page's coverage mask.

    The mask is float 0..1 at frame size (1 inside the page). The page is padded by a replicated
    border so its edge pixels do not blend with black.
    """
    w, h = page.size
    arr = np.asarray(page)
    padded = Image.fromarray(np.pad(arr, ((_PAGE_PAD,) * 2, (_PAGE_PAD,) * 2, (0, 0)), mode="edge"))
    inner = np.array(
        [
            [_PAGE_PAD, _PAGE_PAD],
            [_PAGE_PAD + w, _PAGE_PAD],
            [_PAGE_PAD + w, _PAGE_PAD + h],
            [_PAGE_PAD, _PAGE_PAD + h],
        ],
        dtype=float,
    )
    coeffs = homography_coeffs(quad, inner)
    warped = padded.transform(
        frame_wh, Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BICUBIC
    )
    cover = Image.new("L", padded.size, 0)
    cover.paste(255, (_PAGE_PAD, _PAGE_PAD, _PAGE_PAD + w, _PAGE_PAD + h))
    mask = cover.transform(frame_wh, Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BILINEAR)
    mask = mask.filter(ImageFilter.GaussianBlur(radius=0.7))  # Pillow leaves a hard, jagged edge
    out = Image.composite(warped, background.convert("RGB"), mask)
    return out, np.asarray(mask, dtype=np.float32) / 255.0


# --------------------------------------------------------------------------- photometrics


def _upsample(coarse: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    img = Image.fromarray(coarse.astype(np.float32), mode="F")
    return np.asarray(img.resize(size, Image.Resampling.BILINEAR), dtype=np.float32)


def _smoothstep(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def light_maps(
    frame_wh: tuple[int, int], quad: np.ndarray, mask: np.ndarray, plan: CameraPlan, seed: object
) -> tuple[np.ndarray, dict[str, float]]:
    """Multiplicative luminance map (lighting gradient x cast shadow) at frame size, and its truth.

    The gradient drops luminance by ``light_gradient`` from one side of the page to the other.
    The shadow covers ``shadow_area`` of the page from one side, with a wobbly soft edge.
    """
    fw, fh = frame_wh
    cw, ch = max(8, fw // COARSE_DIV), max(8, fh // COARSE_DIV)
    ys, xs = np.mgrid[0:ch, 0:cw].astype(np.float32)
    xs, ys = (xs + 0.5) * fw / cw, (ys + 0.5) * fh / ch
    cx, cy = float(quad[:, 0].mean()), float(quad[:, 1].mean())

    def project(angle_deg: float) -> tuple[np.ndarray, np.ndarray]:
        nx, ny = math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))
        return (xs - cx) * nx + (ys - cy) * ny, (quad[:, 0] - cx) * nx + (quad[:, 1] - cy) * ny

    s, corner_s = project(plan.light_angle_deg)
    span = float(corner_s.max() - corner_s.min()) or 1.0
    gain = 1.0 - plan.light_gradient * np.clip((s - corner_s.min()) / span, 0.0, 1.0)
    applied: dict[str, float] = {"light_gradient": float(plan.light_gradient)}
    if plan.shadow_darkening > 0 and plan.shadow_area > 0:
        gen = rng(seed, "shadow")
        s2, c2 = project(plan.shadow_angle_deg)
        extent = float(c2.max() - c2.min()) or 1.0
        for _ in range(3):  # a few low-frequency wobbles make the edge irregular
            kx, ky = gen.uniform(0.5, 2.5, size=2) * 2 * math.pi / extent
            s2 = s2 + 0.04 * extent * np.sin(kx * (xs - cx) + ky * (ys - cy) + gen.uniform(0, 6.28))
        page_coarse = _upsample(mask, (cw, ch)) > 0.5
        on_page = s2[page_coarse] if page_coarse.any() else s2.ravel()
        thr = float(np.quantile(on_page, 1.0 - plan.shadow_area))
        soft = max(1.0, plan.shadow_penumbra * float(np.hypot(*np.ptp(quad, axis=0))) / 1.4)
        strength = _smoothstep((s2 - thr) / soft + 0.5)
        gain = gain * (1.0 - plan.shadow_darkening * strength)
        covered = float(((strength > 0.5) & page_coarse).sum() / max(1, page_coarse.sum()))
        applied.update(shadow_area_measured=covered, shadow_darkening=float(plan.shadow_darkening))
    else:
        applied.update(shadow_area_measured=0.0, shadow_darkening=0.0)
    return _upsample(gain, frame_wh), applied


def tone(frame: np.ndarray, gain_map: np.ndarray, plan: CameraPlan) -> np.ndarray:
    """Lighting, exposure and white balance in linear light; highlights clip (uint8 in and out)."""
    lin = _LIN_LUT[frame]  # (H, W, 3) float32
    scale = float(2.0**plan.exposure_ev)
    lin *= gain_map[:, :, None]
    lin *= np.array([plan.wb_r, 1.0, plan.wb_b], dtype=np.float32) * np.float32(scale)
    np.clip(lin, 0.0, 1.0, out=lin)
    idx = (lin * (_SRGB_STEPS - 1) + 0.5).astype(np.int16)
    return _SRGB_LUT[idx]


def defocus(frame: np.ndarray, sigma_px: float) -> np.ndarray:
    if sigma_px < 0.05:
        return frame
    img = Image.fromarray(frame).filter(ImageFilter.GaussianBlur(radius=sigma_px))
    return np.asarray(img)


def motion_taps(
    length_px: float, angle_deg: float, gen: np.random.Generator
) -> list[tuple[int, int]]:
    """Integer pixel offsets along a shaky, slightly curved short path (the blur trajectory)."""
    n = int(min(16, max(3, math.ceil(length_px / 2.0))))
    t = np.linspace(-0.5, 0.5, n)
    a = math.radians(angle_deg)
    wobble = gen.normal(0.0, 0.12 * length_px, size=3)
    along = t * length_px
    across = wobble[0] * np.sin(2 * math.pi * (t + 0.5) * 1.0 + wobble[1]) + wobble[2] * t
    xs = along * math.cos(a) - across * math.sin(a)
    ys = along * math.sin(a) + across * math.cos(a)
    return [(round(x), round(y)) for x, y in zip(xs, ys, strict=True)]


def motion_blur(
    frame: np.ndarray, length_px: float, angle_deg: float, gen: np.random.Generator
) -> np.ndarray:
    """Average shifted copies along a shake-like trajectory, then close the gaps with a blur."""
    if length_px < 0.75:
        return frame
    taps = motion_taps(length_px, angle_deg, gen)
    h, w = frame.shape[:2]
    pad = int(max(max(abs(dx), abs(dy)) for dx, dy in taps)) + 1
    padded = np.pad(frame, ((pad, pad), (pad, pad), (0, 0)), mode="edge")
    acc = np.zeros(frame.shape, dtype=np.float32)
    for dx, dy in taps:
        acc += padded[pad + dy : pad + dy + h, pad + dx : pad + dx + w]
    acc /= len(taps)
    out = np.clip(acc + 0.5, 0, 255).astype(np.uint8)
    step = length_px / max(1, len(taps) - 1)
    return defocus(out, 0.4 * step)


def sensor_noise(
    frame: np.ndarray, sigma_mid: float, chroma: float, gen: np.random.Generator
) -> np.ndarray:
    """Poisson-Gaussian-like noise: half the variance signal dependent, half read noise.

    ``sigma_mid`` is the standard deviation at mid-grey (8-bit). ``chroma`` adds an independent
    per-channel component of that many grey levels.
    """
    if sigma_mid <= 0 and chroma <= 0:
        return frame
    x = frame.astype(np.float32) / 255.0
    sigma = sigma_mid * np.sqrt(0.5 + 0.5 * x / 0.5)  # equals sigma_mid at x = 0.5
    luma = gen.standard_normal(frame.shape[:2], dtype=np.float32)[:, :, None]
    noisy = frame.astype(np.float32) + sigma * luma
    if chroma > 0:
        noisy += chroma * gen.standard_normal(frame.shape, dtype=np.float32)
    return np.clip(noisy + 0.5, 0, 255).astype(np.uint8)


def isp(frame: np.ndarray, noise_sigma: float, unsharp: float, page_px_width: float) -> np.ndarray:
    """The phone's denoise (stronger with more noise), then an unsharp mask (halos at the top)."""
    img = Image.fromarray(frame)
    denoise = min(1.6, 0.35 + 0.08 * noise_sigma)
    img = img.filter(ImageFilter.GaussianBlur(radius=denoise))
    radius = max(0.6, 1.3 * page_px_width / 1000.0)
    img = img.filter(
        ImageFilter.UnsharpMask(radius=radius, percent=int(unsharp * 150), threshold=0)
    )
    return np.asarray(img)


def page_width_px(quad: np.ndarray) -> float:
    """Mean length of the page's top and bottom edges."""
    return float((np.linalg.norm(quad[1] - quad[0]) + np.linalg.norm(quad[2] - quad[3])) / 2)


def apply_photometrics(
    frame: Image.Image, quad: np.ndarray, mask: np.ndarray, plan: CameraPlan, seed: object
) -> tuple[Image.Image, dict[str, Any]]:
    """Everything after the geometry: light, exposure, blur, noise, ISP. Returns image and truth."""
    arr = np.asarray(frame.convert("RGB")).copy()
    gain_map, applied = light_maps(frame.size, quad, mask, plan, seed)
    arr = tone(arr, gain_map, plan)
    pw = page_width_px(quad)
    scale = pw / 1000.0
    sigma_px = plan.defocus_sigma * scale
    arr = defocus(arr, sigma_px)
    arr = motion_blur(arr, plan.motion_len * pw, plan.motion_angle_deg, rng(seed, "motion"))
    arr = sensor_noise(arr, plan.noise_sigma, plan.chroma_noise, rng(seed, "noise"))
    arr = isp(arr, plan.noise_sigma, plan.isp_unsharp, pw)
    applied.update(
        defocus_sigma_px=float(sigma_px),
        motion_len_px=float(plan.motion_len * pw),
        page_width_px=float(pw),
        noise_sigma=float(plan.noise_sigma),
        exposure_ev=float(plan.exposure_ev),
        wb=[float(plan.wb_r), 1.0, float(plan.wb_b)],
    )
    return Image.fromarray(arr), applied
