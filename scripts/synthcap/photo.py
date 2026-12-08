"""One photograph: scene, camera and channel glued together, with its truth.

``plan_photo`` draws the three plans (scene, camera, channel) for a tier and channel from one
seed; ``make_photo`` takes the rendered page and returns the channel's JPEG bytes plus a truth
dict holding every plan, what was measurably applied and whether the photo is readable at all.
Pages are rendered at a resolution chosen from the plan, so a small page in a big frame is not
rendered at 300 dpi for nothing (``page_dpi``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
import pymupdf
from PIL import Image

from . import camera, channels, scene
from .common import SCHEMA, canonical_json, rng, sha256_hex

if TYPE_CHECKING:
    from .params import Params

MIN_DPI = 30
MAX_DPI = 300
OVERSAMPLE = 1.15  # render a little above the pixels the page will occupy


@dataclass(frozen=True)
class PhotoPlan:
    tier: str
    channel: channels.ChannelPlan
    camera: camera.CameraPlan
    scene: scene.ScenePlan

    def record(self) -> dict[str, Any]:
        if self.channel.name == "flatbed":  # a scanner has no scene and no camera
            return {
                "tier": self.tier,
                "channel": self.channel.record(),
                "camera": None,
                "scene": None,
            }
        return {
            "tier": self.tier,
            "channel": self.channel.record(),
            "camera": self.camera.record(),
            "scene": self.scene.record(),
        }


@dataclass(frozen=True)
class Photo:
    data: bytes
    truth: dict[str, Any]


def plan_photo(
    params: Params,
    tier: str,
    channel_name: str,
    seed: object,
    *,
    scale: float = 1.0,
    scene_pins: dict[str, Any] | None = None,
    camera_pins: dict[str, Any] | None = None,
    channel_pins: dict[str, Any] | None = None,
) -> PhotoPlan:
    """Draw the scene, camera and channel plans of one photo; ``*_pins`` override fields."""
    channel = channels.plan_channel(
        params, channel_name, rng(seed, "channel"), scale=scale, overrides=channel_pins
    )
    cam = camera.plan_camera(params, tier, rng(seed, "camera"), overrides=camera_pins)
    scn = scene.plan_scene(params, tier, rng(seed, "scene-plan"), overrides=scene_pins)
    return PhotoPlan(tier, channel, cam, scn)


def page_dpi(plan: PhotoPlan, page_pt: tuple[float, float]) -> int:
    """The dpi to render the page at so it is about as sharp as the frame will show it."""
    pw, ph = page_pt
    if plan.channel.name == "flatbed":
        return int(min(MAX_DPI, max(MIN_DPI, round(plan.channel.frame_wh[1] / (ph / 72.0)))))
    ratio = (ph / (2 * pw)) if plan.scene.spread else (ph / pw)
    fw, fh = plan.channel.frame_wh
    height_px = math.sqrt(plan.camera.fill * fw * fh * ratio)
    dpi = OVERSAMPLE * height_px / (ph / 72.0)
    return int(min(MAX_DPI, max(MIN_DPI, round(dpi))))


def render_pdf_page(pdf: bytes, index: int, dpi: int) -> Image.Image:
    """Page ``index`` (0-based) of a PDF as an RGB picture."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        pix = doc.load_page(index).get_pixmap(dpi=dpi, alpha=False)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    finally:
        doc.close()


def make_photo(
    page: Image.Image,
    plan: PhotoPlan,
    params: Params,
    seed: object,
    *,
    reverse: Image.Image | None = None,
    facing: Image.Image | None = None,
) -> Photo:
    """Photograph ``page`` as the plan says; returns the bytes and the truth sidecar."""
    truth: dict[str, Any] = {"schema": SCHEMA, "seed": str(seed), "plan": plan.record()}
    if plan.channel.name == "flatbed":
        data, applied = channels.encode_flatbed(
            page, params, rng(seed, "flatbed"), quality=plan.channel.jpeg_q
        )
        truth.update(
            channel_applied=applied,
            scene={"unreadable": False, "unreadable_reasons": [], "footer_visible_share": 1.0,
                   "page_visible_share": 1.0},
        )  # fmt: skip
    else:
        res = scene.compose_scene(
            page,
            plan.scene,
            plan.camera,
            plan.channel.frame_wh,
            seed,
            reverse=reverse,
            facing=facing,
        )
        photo, cam_applied = camera.apply_photometrics(
            res.frame, res.prepared_quad, res.mask, plan.camera, seed
        )
        found = res.prepared_quad if plan.scene.spread else res.page_quad
        data, applied = channels.encode_capture(
            photo, plan.channel, plan.camera, found, rng(seed, "encode")
        )
        truth.update(channel_applied=applied, camera_applied=cam_applied, scene=res.truth)
    truth.update(bytes=len(data), sha256=sha256_hex(data))
    return Photo(data, truth)


def truth_bytes(photo: Photo) -> bytes:
    """The sidecar as canonical JSON bytes (sorted keys)."""
    return canonical_json(photo.truth)


def measured_fill(photo: Photo, frame_wh: tuple[int, int]) -> float:
    """Page area over frame area as recorded in the scene truth (0 when there was no scene)."""
    quad = photo.truth["scene"].get("page_quad")
    if not quad:
        return 1.0
    return camera.polygon_area(np.array(quad)) / float(frame_wh[0] * frame_wh[1])
