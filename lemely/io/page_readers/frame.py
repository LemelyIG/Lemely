"""Decode a photograph, find the page in it and register it to the paper's frame.

Local only: Pillow and numpy, no model, no network. Every function is deterministic and
refuses (returns ``None``) rather than guess: a page the frame cuts, a page that is not
paper-shaped and a picture with no clear page all mean "no page here", which the readers
turn into an abstention and the claim into a request for clearer photos.

The page is registered to ``PAGE_W`` x ``PAGE_H`` (A4 at about 120 dpi). Layout is
compared on the coarse ink map (``COARSE`` pixels per cell); footer text is read from the
full-size registered page.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt
from PIL import Image, ImageOps

from lemely.io.scan_limits import decode_pixel_cap, open_scan_image

Gray = npt.NDArray[np.uint8]
Ink = npt.NDArray[np.bool_]
Point = tuple[float, float]
Quad = tuple[Point, Point, Point, Point]
"""Top-left, top-right, bottom-right, bottom-left, in the picture's own pixels."""

PAGE_W = 1000
PAGE_H = 1414
FOOT_SCALE = 2  # the footer is read from a page registered at this multiple of the frame
COARSE = 5
COARSE_W = PAGE_W // COARSE
COARSE_H = PAGE_H // COARSE

_ASPECT_MIN = 1.20  # long side over short side: A4 is 1.414, US Letter 1.29
_ASPECT_MAX = 1.62
_MARGIN = 0.015  # a page corner closer to the frame than this fraction was cut by it
_FILL_MIN = 0.93  # the page's pixels over its quadrilateral's area: a whole page, no bite
_MIN_EDGE = 200
_WORK_EDGE = 960  # long edge the page is searched at: a corner is good to a few pixels of it
_WORK_BLUR = 9  # box window that melts the print into the paper before the page is cut out
_MIN_CONTRAST = 40.0
_EDGE_FROM, _EDGE_TO = 0.15, 0.85  # the stretch of each edge a line is fitted to
_EDGE_BAND = 0.02  # how far from the edge a boundary pixel may be and still count as on it
_EDGE_MOVE = 0.03  # a refined corner may not move further than this fraction of the frame
_MODES = frozenset({"1", "L", "P", "RGB", "RGBA", "CMYK", "LA"})
_INK_WINDOW = 41
_INK_DELTA = 28.0
_INK_HALF = 0.5  # ink is darker than the background by this fraction of the local contrast
_INK_LOW = 7  # window of the local darkest value
_COARSE_CELL = 0.08


def decode_gray(data: bytes, *, max_edge: int = 4096) -> Gray | None:
    """An upright 8-bit grayscale picture no larger than ``max_edge``, or ``None``.

    Only the scan path's allowed formats and pixel caps apply. Corrupt, truncated or
    oversized input returns ``None`` instead of raising: a hostile image must not stop
    the worker.
    """
    try:
        with open_scan_image(data) as opened:
            if opened.mode not in _MODES:
                return None
            if opened.width * opened.height > decode_pixel_cap(opened.mode, opened.format):
                return None
            upright = ImageOps.exif_transpose(opened)
            gray = upright.convert("L")
            gray.thumbnail((max_edge, max_edge), Image.Resampling.BOX)
            return np.asarray(gray, dtype=np.uint8).copy()
    except Exception:
        return None


def _otsu(values: Gray) -> int:
    hist = np.bincount(values.ravel(), minlength=256).astype(np.float64)
    total = hist.sum()
    levels = np.arange(256, dtype=np.float64)
    weight = np.cumsum(hist)
    mass = np.cumsum(hist * levels)
    w0, w1 = weight, total - weight
    with np.errstate(divide="ignore", invalid="ignore"):
        between = np.where((w0 > 0) & (w1 > 0), (mass[-1] * w0 - mass * total) ** 2 / (w0 * w1), 0)
    return int(np.argmax(between))


def _shrink(gray: Gray, long_edge: int) -> tuple[Gray, float]:
    h, w = gray.shape
    factor = max(h, w) / long_edge
    if factor <= 1:
        return gray, 1.0
    size = (max(1, round(w / factor)), max(1, round(h / factor)))
    small = np.asarray(Image.fromarray(gray).resize(size, Image.Resampling.BOX), dtype=np.uint8)
    return small, w / small.shape[1]


def _largest_component(mask: npt.NDArray[np.bool_]) -> npt.NDArray[np.bool_]:
    """The biggest 4-connected region of ``mask`` as a mask of its own (empty if none)."""
    parent: list[int] = []

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    runs: list[tuple[int, int, int]] = []  # y, x0, x1 (exclusive)
    previous: list[int] = []
    for y in range(mask.shape[0]):
        row = np.concatenate(([False], mask[y], [False]))
        edges = np.flatnonzero(row[1:] != row[:-1])
        current: list[int] = []
        for x0, x1 in zip(edges[0::2], edges[1::2], strict=True):
            index = len(runs)
            runs.append((y, int(x0), int(x1)))
            parent.append(index)
            for other in previous:
                _, ox0, ox1 = runs[other]
                if ox0 < x1 and x0 < ox1:
                    parent[find(index)] = find(other)
            current.append(index)
        previous = current
    region = np.zeros(mask.shape, dtype=np.bool_)
    if not runs:
        return region
    size: dict[int, int] = {}
    for i, (_, x0, x1) in enumerate(runs):
        root = find(i)
        size[root] = size.get(root, 0) + (x1 - x0)
    best = max(size, key=lambda root: (size[root], -root))
    for i, (y, x0, x1) in enumerate(runs):
        if find(i) == best:
            region[y, x0:x1] = True
    return region


def _area(quad: Quad) -> float:
    xs = [p[0] for p in quad]
    ys = [p[1] for p in quad]
    return 0.5 * abs(sum(xs[i] * ys[(i + 1) % 4] - xs[(i + 1) % 4] * ys[i] for i in range(4)))


def _dist(a: Point, b: Point) -> float:
    return float(np.hypot(a[0] - b[0], a[1] - b[1]))


def _upright(quad: Quad) -> Quad | None:
    """Relabel the corners so the quad is portrait, or ``None`` if it is not paper-shaped."""
    tl, tr, br, bl = quad
    width = (_dist(tl, tr) + _dist(bl, br)) / 2
    height = (_dist(tl, bl) + _dist(tr, br)) / 2
    if min(width, height) <= 0:
        return None
    if not _ASPECT_MIN <= max(width, height) / min(width, height) <= _ASPECT_MAX:
        return None
    return quad if height >= width else (bl, tl, tr, br)


def _corners_from_edges(region: npt.NDArray[np.bool_], quad: Quad) -> Quad:
    """Find corners from the four straight edges, which a rounded corner cannot bias.

    Keep the extreme-point ``quad`` if any edge cannot be fitted.
    """
    inner = np.zeros_like(region)
    inner[1:-1, 1:-1] = (
        region[1:-1, 1:-1]
        & region[:-2, 1:-1]
        & region[2:, 1:-1]
        & region[1:-1, :-2]
        & region[1:-1, 2:]
    )
    ys, xs = np.nonzero(region & ~inner)
    boundary = np.stack((xs, ys), axis=1).astype(np.float64)
    lines: list[tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]] = []
    for a, b in zip(quad, (*quad[1:], quad[0]), strict=True):
        start, end = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
        span = float(np.hypot(*(end - start)))
        if span <= 0:
            return quad
        along = (end - start) / span
        rel = boundary - start
        t = (rel @ along) / span
        off = np.abs(rel @ np.array([-along[1], along[0]]))
        near = boundary[(t > _EDGE_FROM) & (t < _EDGE_TO) & (off < _EDGE_BAND * span + 3)]
        if len(near) < 10:
            return quad
        centre = near.mean(axis=0)
        direction = np.linalg.svd(near - centre, full_matrices=False)[2][0]
        lines.append((centre, direction))
    corners: list[Point] = []
    for i, (original) in enumerate(quad):
        (c1, d1), (c2, d2) = lines[i - 1], lines[i]
        matrix = np.array([d1, -d2]).T
        if abs(float(np.linalg.det(matrix))) < 1e-3:
            return quad
        s = np.linalg.solve(matrix, c2 - c1)
        x, y = c1 + s[0] * d1
        reach = _EDGE_MOVE * max(region.shape)
        if abs(x - original[0]) > reach or abs(y - original[1]) > reach:
            return quad
        corners.append((float(x), float(y)))
    return (corners[0], corners[1], corners[2], corners[3])


def locate_page(gray: Gray) -> Quad | None:
    """The page's four corners in the picture, or ``None`` when there is no clear page.

    A picture that is nearly all page (a scan or a tight crop) is taken as the page; a page
    on a darker surface is found as its brightest large region and must be a whole,
    paper-shaped quadrilateral clear of the frame's edge.
    """
    h, w = gray.shape
    if min(h, w) < _MIN_EDGE:
        return None
    shrunk, up = _shrink(gray, _WORK_EDGE)
    small = np.clip(_box_mean(shrunk.astype(np.float32), _WORK_BLUR), 0, 255).astype(np.uint8)
    threshold = _otsu(small)
    bright = small > threshold
    if bright.all() or not bright.any():
        return None
    if float(small[bright].mean()) - float(small[~bright].mean()) < _MIN_CONTRAST:
        return None
    sh, sw = small.shape
    border = np.concatenate((bright[0], bright[-1], bright[:, 0], bright[:, -1]))
    if bright.mean() >= 0.7 and border.mean() >= 0.9:
        return _upright(((0.0, 0.0), (w - 1.0, 0.0), (w - 1.0, h - 1.0), (0.0, h - 1.0)))
    region = _largest_component(bright)
    area = int(region.sum())
    if area < 0.15 * sh * sw:
        return None
    ys, xs = np.nonzero(region)
    x, y = xs.astype(np.float64), ys.astype(np.float64)
    quad: Quad = (
        (float(x[np.argmin(x + y)]), float(y[np.argmin(x + y)])),
        (float(x[np.argmax(x - y)]), float(y[np.argmax(x - y)])),
        (float(x[np.argmax(x + y)]), float(y[np.argmax(x + y)])),
        (float(x[np.argmin(x - y)]), float(y[np.argmin(x - y)])),
    )
    quad_area = _area(quad)
    if quad_area <= 0 or area / quad_area < _FILL_MIN:
        return None
    mx, my = _MARGIN * sw, _MARGIN * sh
    if any(px < mx or px > sw - 1 - mx or py < my or py > sh - 1 - my for px, py in quad):
        return None
    quad = _corners_from_edges(region, quad)
    scaled: Quad = tuple((px * up, py * up) for px, py in quad)  # type: ignore[assignment]
    return _upright(scaled)


def _homography(source: Quad, scale: int) -> tuple[float, ...]:
    """PIL perspective coefficients mapping the page frame's corners onto ``source``."""
    w, h = PAGE_W * scale, PAGE_H * scale
    target = ((0.0, 0.0), (w, 0.0), (w, h), (0.0, h))
    rows: list[list[float]] = []
    rhs: list[float] = []
    for (x, y), (u, v) in zip(target, source, strict=True):
        rows.append([x, y, 1, 0, 0, 0, -x * u, -y * u])
        rhs.append(u)
        rows.append([0, 0, 0, x, y, 1, -x * v, -y * v])
        rhs.append(v)
    solved = np.linalg.solve(np.asarray(rows, dtype=np.float64), np.asarray(rhs, dtype=np.float64))
    return tuple(float(c) for c in solved)


def register(gray: Gray, quad: Quad, scale: int = 1) -> Gray:
    """The page inside ``quad`` warped to the frame, ``scale`` times ``PAGE_W`` x ``PAGE_H``."""
    span = min(
        (_dist(quad[0], quad[1]) + _dist(quad[3], quad[2])) / 2 / (PAGE_W * scale),
        (_dist(quad[0], quad[3]) + _dist(quad[1], quad[2])) / 2 / (PAGE_H * scale),
    )
    if span >= 1.5:  # shrink first so the warp does not alias thin print
        old_h, old_w = gray.shape
        size = (round(old_w / span), round(old_h / span))
        gray = np.asarray(Image.fromarray(gray).resize(size, Image.Resampling.BOX), dtype=np.uint8)
        sx, sy = size[0] / old_w, size[1] / old_h
        quad = tuple((px * sx, py * sy) for px, py in quad)  # type: ignore[assignment]
    warped = Image.fromarray(gray).transform(
        (PAGE_W * scale, PAGE_H * scale),
        Image.Transform.PERSPECTIVE,
        _homography(quad, scale),
        Image.Resampling.BILINEAR,
        fillcolor=255,
    )
    return np.asarray(warped, dtype=np.uint8).copy()


def _box_mean(values: npt.NDArray[np.float32], window: int) -> npt.NDArray[np.float32]:
    half = window // 2
    padded = np.pad(values, half, mode="edge").astype(np.float64)
    total = np.cumsum(np.cumsum(padded, axis=0), axis=1)
    total = np.pad(total, ((1, 0), (1, 0)))
    h, w = values.shape
    s = total[window : window + h, window : window + w]
    s = s - total[:h, window : window + w] - total[window : window + h, :w] + total[:h, :w]
    return (s / (window * window)).astype(np.float32)


def _box_min(values: Gray, window: int) -> Gray:
    """The smallest value in each ``window`` x ``window`` neighbourhood (edges repeated)."""
    half = window // 2
    h, w = values.shape
    padded = np.pad(values, half, mode="edge")
    across = padded[:, 0:w].copy()
    for k in range(1, window):
        np.minimum(across, padded[:, k : k + w], out=across)
    down = across[0:h].copy()
    for k in range(1, window):
        np.minimum(down, across[k : k + h], out=down)
    return down


def ink_map(page: Gray) -> Ink:
    """Print and ink as ``True``: darker than the local background by half the local contrast.

    The cut-off is half way between the background and the darkest value nearby, so a stroke
    keeps the same width whether the picture is crisp or blurred, and a printed template and
    a photograph of it can be compared. A smooth lighting gradient or shadow moves the
    background with the page, so it does not count as ink, and a fixed floor keeps noise out.
    """
    smooth = _box_mean(page.astype(np.float32), 3)
    background = _box_mean(smooth, _INK_WINDOW)
    low = _box_min(np.clip(smooth, 0, 255).astype(np.uint8), _INK_LOW).astype(np.float32)
    threshold = np.maximum(_INK_DELTA, _INK_HALF * (background - low))
    return np.asarray((background - smooth) > threshold, dtype=np.bool_)


def coarsen(ink: Ink) -> Ink:
    """The ink map pooled to ``COARSE_H`` x ``COARSE_W`` cells; a thin rule survives."""
    h, w = COARSE_H * COARSE, COARSE_W * COARSE
    cells = ink[:h, :w].reshape(COARSE_H, COARSE, COARSE_W, COARSE).mean(axis=(1, 3))
    return np.asarray(cells >= _COARSE_CELL, dtype=np.bool_)
