"""Capture channels (plan 2.5): the bytes Lemely actually receives for one photographed page.

Each channel turns the camera frame (``camera.py``) into JPEG bytes the way its path does:

* ``native``: the phone's own JPEG, 12 MP class, 4:2:0, EXIF orientation when the photo is a
  whole turn (or the turn baked into the pixels).
* ``inapp``: ``ScannerCamera`` grabs a portrait video frame, finds the page quad with a corner
  error, warps the page into the full frame (stretched to the frame's aspect) and saves
  JPEG 0.92, twice, no EXIF.
* ``scanapp``: a scanner app's dewarped, auto-cropped page with a JPEG q 70-90, half with a
  "document" filter (contrast stretch or binarisation).
* ``messaging``: the native JPEG re-sent through a chat app: EXIF applied and dropped,
  long edge 1600 (10% of sends 1920-3000), progressive JPEG q 60-85.
* ``flatbed``: no camera. 300 dpi page, background removed (paper pinned at grey 252), JPEG
  q about 37 at 4:2:0, which is what the three real Epson Scan 2 anchors carry.
"""

from __future__ import annotations

import io
from dataclasses import asdict, dataclass, fields, replace
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image, ImageFilter

from .camera import homography_coeffs

if TYPE_CHECKING:
    from .camera import CameraPlan
    from .params import Params

CHANNELS = ("native", "inapp", "scanapp", "messaging", "flatbed")
A4_ASPECT = 297 / 210
_EXIF_TAG = 0x0112
_TURN_TO_EXIF = {90: 8, 180: 3, 270: 6}  # content turned cw by N: tag that turns it back
SUBSAMPLING_420 = 2
SUBSAMPLING_444 = 0


@dataclass(frozen=True)
class ChannelPlan:
    """The drawn numbers of one channel: frame size, JPEG settings, resize target."""

    name: str
    frame_wh: tuple[int, int]  # portrait capture frame the camera model renders into
    jpeg_q: int
    subsampling: int
    progressive: bool
    out_long_edge: int | None
    first_q: int | None  # native JPEG quality before a re-send or a double encode
    doc_filter: str | None
    corner_error: float  # fraction of the frame, in-app and scanner-app page finding
    device: str

    def record(self) -> dict[str, Any]:
        return asdict(self)

    def pinned(self, **overrides: Any) -> ChannelPlan:  # noqa: ANN401  # numeric/str fields
        known = {f.name for f in fields(self)}
        bad = sorted(set(overrides) - known)
        if bad:
            raise KeyError(f"unknown ChannelPlan field(s): {bad}")
        return replace(self, **overrides)


def choose_channel(params: Params, gen: np.random.Generator) -> str:
    """A channel by ``channel_share``."""
    shares = [float(params.value("channel_share", name)) for name in CHANNELS]
    return str(CHANNELS[int(gen.choice(len(CHANNELS), p=np.array(shares) / sum(shares)))])


def _native_frame(params: Params, gen: np.random.Generator, scale: float) -> tuple[int, int]:
    lo, hi = params.value("channel.native.long_edge", "range")
    mode = int(params.value("channel.native.long_edge", "mode"))
    long_edge = (
        int(gen.integers(mode - 32, mode + 1))
        if gen.random() < 0.6
        else int(gen.integers(lo, hi + 1))
    )
    long_edge = round(long_edge * scale / 8) * 8
    return (long_edge * 3 // 4 // 8 * 8, long_edge)


def plan_channel(
    params: Params,
    name: str,
    gen: np.random.Generator,
    *,
    scale: float = 1.0,
    overrides: dict[str, Any] | None = None,
) -> ChannelPlan:
    """Draw one channel plan. ``scale`` shrinks frames; ``overrides`` pins fields."""
    if name not in CHANNELS:
        raise ValueError(f"unknown channel {name!r}")
    device, first_q, doc_filter, out_long, progressive = "", None, None, None, False
    subsampling, corner = SUBSAMPLING_420, 0.0
    if name in ("native", "messaging", "scanapp"):
        iphone = gen.random() < float(params.value("channel.native.jpeg_q", "iphone_share"))
        device = "iphone" if iphone else "android"
        q_range = params.value("channel.native.jpeg_q", "iphone")
        if not iphone and gen.random() < float(
            params.value("channel.native.jpeg_q", "android_share")
        ):
            q_range = params.value("channel.native.jpeg_q", "android")
        native_q = int(gen.integers(q_range[0], q_range[1] + 1))
    else:
        native_q = 0
    if name == "native":
        frame, quality = _native_frame(params, gen, scale), native_q
    elif name == "inapp":
        sizes = params.value("channel.inapp.size", "portrait")
        w, h = sizes[int(gen.integers(len(sizes)))]
        frame = (max(16, round(w * scale)), max(16, round(h * scale)))
        quality = round(float(params.value("channel.inapp.jpeg_q", "value")) * 100)
        lo, hi = params.value("channel.inapp.corner_error", "range")
        corner = float(gen.uniform(lo, hi))
    elif name == "scanapp":
        lo, hi = params.value("channel.scanapp.long_edge", "range")
        out_long = max(32, round(int(gen.integers(lo, hi + 1)) * scale))
        qlo, qhi = params.value("channel.scanapp.jpeg_q", "range")
        quality = int(gen.integers(qlo, qhi + 1))
        if gen.random() < float(params.value("channel.scanapp.jpeg_q", "document_filter_p")):
            doc_filter = str(gen.choice(["stretch", "binarise"]))
        corner = float(gen.uniform(0.001, 0.004))
        frame = _native_like(gen, scale)  # the page is photographed first, then dewarped
    elif name == "messaging":
        frame, first_q = _native_frame(params, gen, scale), native_q
        qlo, qhi = params.value("channel.messaging.jpeg_q", "range")
        quality = int(gen.integers(qlo, qhi + 1))
        big = gen.random() < float(params.value("channel.messaging.long_edge", "big_p"))
        if big:
            blo, bhi = params.value("channel.messaging.long_edge", "big")
            out_long = int(gen.integers(blo, bhi + 1))
        else:
            out_long = int(params.value("channel.messaging.long_edge", "mode"))
        out_long = max(32, round(out_long * scale))
        progressive = bool(params.value("channel.messaging.jpeg_q", "progressive"))
    else:  # flatbed
        quality = int(params.value("channel.flatbed", "jpeg_q"))
        frame = (max(16, round(2481 * scale)), max(16, round(3508 * scale)))  # A4 at 300 dpi
        device = "flatbed"
    plan = ChannelPlan(
        name=name,
        frame_wh=frame,
        jpeg_q=quality,
        subsampling=subsampling,
        progressive=progressive,
        out_long_edge=out_long,
        first_q=first_q,
        doc_filter=doc_filter,
        corner_error=corner,
        device=device,
    )
    return plan.pinned(**overrides) if overrides else plan


def _native_like(gen: np.random.Generator, scale: float) -> tuple[int, int]:
    """A scanner app photographs at a mid resolution (it downsizes after dewarping)."""
    long_edge = int(gen.integers(2800, 4001) * scale)
    return (max(16, long_edge * 3 // 4 // 8 * 8), max(16, long_edge // 8 * 8))


# ------------------------------------------------------------------------------ JPEG helpers


def jpeg_bytes(
    img: Image.Image,
    quality: int,
    *,
    subsampling: int = SUBSAMPLING_420,
    progressive: bool = False,
    exif_orientation: int | None = None,
) -> bytes:
    """Encode with libjpeg's standard tables (Pillow), optionally with an EXIF orientation tag."""
    exif = None
    if exif_orientation:
        tags = Image.Exif()
        tags[_EXIF_TAG] = exif_orientation
        exif = tags.tobytes()
    buf = io.BytesIO()
    img.convert("RGB").save(
        buf,
        "JPEG",
        quality=int(quality),
        subsampling=subsampling,
        progressive=progressive,
        optimize=False,
        exif=exif or b"",
    )
    return buf.getvalue()


def decode(data: bytes) -> Image.Image:
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        return im.convert("RGB")


def turn_pixels(img: Image.Image, turn_cw_deg: int) -> Image.Image:
    """Rotate the picture's content clockwise by a whole turn."""
    if turn_cw_deg % 360 == 0:
        return img
    return img.rotate(-turn_cw_deg, expand=True, resample=Image.Resampling.NEAREST)


def _warp_to_rect(img: Image.Image, quad: np.ndarray, out_wh: tuple[int, int]) -> Image.Image:
    """The region inside ``quad`` stretched to fill ``out_wh`` (perspective correction)."""
    w, h = out_wh
    rect = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=float)
    coeffs = homography_coeffs(rect, quad)  # output pixel -> source pixel
    return img.transform(out_wh, Image.Transform.PERSPECTIVE, coeffs, Image.Resampling.BICUBIC)


def _document_filter(img: Image.Image, kind: str) -> Image.Image:
    arr = np.asarray(img.convert("RGB")).astype(np.float32)
    if kind == "stretch":
        lo = np.percentile(arr, 2, axis=(0, 1))
        hi = np.percentile(arr, 80, axis=(0, 1))  # the paper level, not the brightest speck
        out = np.clip((arr - lo) / np.maximum(hi - lo, 1.0), 0, 1) ** 0.9 * 255.0
        return Image.fromarray(out.astype(np.uint8))
    gray = Image.fromarray(arr.mean(axis=2).astype(np.uint8))
    local = np.asarray(
        gray.filter(ImageFilter.GaussianBlur(radius=max(4, img.width // 40))), np.float32
    )
    bw = np.where(np.asarray(gray, np.float32) > local - 12.0, 255, 0).astype(np.uint8)
    return Image.fromarray(bw).convert("RGB")


# ------------------------------------------------------------------------------- the channels


def encode_capture(
    frame: Image.Image,
    channel: ChannelPlan,
    camera: CameraPlan,
    quad: np.ndarray,
    gen: np.random.Generator,
) -> tuple[bytes, dict[str, Any]]:
    """Turn a camera frame into the channel's bytes. Returns the JPEG and what was applied."""
    applied: dict[str, Any] = {"channel": channel.name, "jpeg_q": channel.jpeg_q}
    turn = camera.turn_deg if channel.name in ("native", "messaging") else 0
    if channel.name == "native":
        img = turn_pixels(frame, turn)
        tag = _TURN_TO_EXIF[turn] if (turn and camera.turn_exif) else None
        data = jpeg_bytes(
            img, channel.jpeg_q, subsampling=channel.subsampling, exif_orientation=tag
        )
        applied.update(exif_orientation=tag, turned_cw=turn, size=list(img.size))
        return data, applied
    if channel.name == "inapp":
        first = decode(jpeg_bytes(frame, channel.jpeg_q, subsampling=channel.subsampling))
        err = channel.corner_error * np.array(frame.size, dtype=float)
        found = quad + gen.normal(0.0, 1.0, size=quad.shape) * err / 2.0
        found = np.clip(found, 0, np.array(frame.size, dtype=float) - 1)
        warped = _warp_to_rect(first, found, frame.size)
        data = jpeg_bytes(warped, channel.jpeg_q, subsampling=channel.subsampling)
        applied.update(found_quad=found.round(2).tolist(), passes=2, size=list(frame.size))
        return data, applied
    if channel.name == "scanapp":
        err = channel.corner_error * np.array(frame.size, dtype=float)
        found = quad + gen.normal(0.0, 1.0, size=quad.shape) * err / 2.0
        long_edge = channel.out_long_edge or frame.size[1]
        out_wh = (max(16, round(long_edge / A4_ASPECT)), long_edge)
        page = _warp_to_rect(frame, found, out_wh)
        if channel.doc_filter:
            page = _document_filter(page, channel.doc_filter)
        data = jpeg_bytes(page, channel.jpeg_q, subsampling=channel.subsampling)
        applied.update(doc_filter=channel.doc_filter, size=list(out_wh))
        return data, applied
    if channel.name == "messaging":
        first = decode(
            jpeg_bytes(
                turn_pixels(frame, turn),
                channel.first_q or 92,
                exif_orientation=_TURN_TO_EXIF[turn] if (turn and camera.turn_exif) else None,
            )
        )
        if turn and camera.turn_exif:  # the chat app applies the tag, then drops it
            first = turn_pixels(first, -turn)
        long_edge = channel.out_long_edge or 1600
        k = long_edge / max(first.size)
        small = first.resize(
            (max(1, round(first.width * k)), max(1, round(first.height * k))),
            Image.Resampling.LANCZOS,
        )
        data = jpeg_bytes(
            small, channel.jpeg_q, subsampling=channel.subsampling, progressive=channel.progressive
        )
        applied.update(
            first_q=channel.first_q, size=list(small.size), progressive=channel.progressive
        )
        return data, applied
    raise ValueError(f"{channel.name!r} is not a camera channel")


def encode_flatbed(
    page: Image.Image, params: Params, gen: np.random.Generator, *, quality: int | None = None
) -> tuple[bytes, dict[str, Any]]:
    """A flatbed scan of an upright page: paper pinned at one grey, JPEG ringing, no noise."""
    grey = int(params.value("channel.flatbed", "paper_grey"))
    arr = np.asarray(page.convert("RGB"), dtype=np.uint8).copy()
    paper = (
        arr.min(axis=2) >= 235
    )  # white paper (pure white in a render); ink and anti-aliasing stay
    arr[paper] = grey
    q = int(quality if quality is not None else params.value("channel.flatbed", "jpeg_q"))
    data = jpeg_bytes(Image.fromarray(arr), q, subsampling=SUBSAMPLING_420)
    return data, {
        "channel": "flatbed",
        "jpeg_q": q,
        "paper_grey": grey,
        "flat_share": float(paper.mean()),
        "size": list(page.size),
    }
