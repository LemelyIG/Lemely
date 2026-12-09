"""Render the boxed region of a stored scan as PNG bytes.

Lifted from ``lemely.web.routers.review.get_review_item_crop`` for lane L7's
student and parent crop route. The two must refuse the same way: 422 for a box
or page no renderer will accept, 404 (with the caller's own fixed body) for a
stored object that has gone, 503 when no worker could take the render.
Authorization is never decided here; the caller resolves the object path and
box through its own service first.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import structlog
from fastapi import HTTPException

from lemely.io.rasterise import looks_like_pdf
from lemely.io.scan_limits import ScanRejectedError
from lemely.io.scan_render import RenderRefused, require_page_in_range
from lemely.io.storage import StorageObjectNotFoundError
from lemely.runtime import sandbox
from lemely.web.upload_utils import SANDBOX_FAILED_DETAIL, sandbox_failure_to_http

if TYPE_CHECKING:
    from lemely.core.schemas import SourceBox
    from lemely.io.storage import StorageBackend

log = structlog.get_logger(__name__)

#: The renders, run in the interactive worker and named by dotted path (#260).
CROP_PDF_TARGET = "lemely.io.scan_render.crop_pdf_scan"
CROP_IMAGE_TARGET = "lemely.io.scan_render.crop_image_scan"
#: The whole page with the box outlined (the review route's "Whole page", L5).
PAGE_PDF_TARGET = "lemely.io.scan_render.page_pdf_scan"
PAGE_IMAGE_TARGET = "lemely.io.scan_render.page_image_scan"

#: Who may see a crop changes (a link removed, a sign-out on a shared device);
#: its URL does not. The browser cache is keyed by URL, so a crop is never stored.
NO_STORE_HEADERS: dict[str, str] = {"Cache-Control": "private, no-store"}


def require_renderable_box(box: SourceBox, *, event: str, **fields: object) -> None:
    """Fail closed on a box that would crop to an empty or wrong image.

    ``SourceBox``'s validator runs at construction only, and ``PIL.Image.crop``
    does not raise on an inverted rectangle; ``page=-1`` would load the last page.
    """
    ymin, xmin, ymax, xmax = box.box
    if box.page < 0 or not (0 <= ymin < ymax <= 1000 and 0 <= xmin < xmax <= 1000):
        log.warning(event, page=box.page, box=box.box, **fields)
        raise HTTPException(status_code=422, detail="Stored crop region is not renderable")


def render_scan_crop(
    storage: StorageBackend,
    bucket: str,
    object_path: str,
    box: SourceBox,
    *,
    event_prefix: str,
    absent_detail: str,
    pdf_target: str = CROP_PDF_TARGET,
    image_target: str = CROP_IMAGE_TARGET,
    **fields: object,
) -> bytes:
    """The PNG bytes of ``box`` on the scan at ``object_path``.

    ``pdf_target`` and ``image_target`` pick the render: the crop by default, or the
    ``PAGE_*`` pair for the whole page with ``box`` outlined. Both take the same
    arguments and refuse the same way, so every check here applies to either.

    ``fields`` are extra log fields (ids for correlation), never sent to the client.
    They must not use the names this helper and the helpers it calls log or pass
    themselves: ``reason``, ``error``, ``page``, ``event``, ``failed_detail`` and
    ``unavailable_detail``. A caller passing one gets a ``TypeError`` (duplicate
    keyword) on the failure path, not a log line.
    """
    require_renderable_box(box, event=f"{event_prefix}_box_unusable", **fields)
    try:
        data = storage.download(bucket, object_path)
    except StorageObjectNotFoundError:
        log.warning(f"{event_prefix}_object_missing", object_path=object_path, **fields)
        raise HTTPException(status_code=404, detail=absent_detail) from None

    target: str
    args: tuple[object, ...]
    try:
        timeout = sandbox.sandbox_settings().crop_timeout_seconds
        if looks_like_pdf(data):
            target, args = pdf_target, (data, box.page, list(box.box))
        else:
            require_page_in_range(box.page, 1)
            target, args = image_target, (data, list(box.box))
        crop: bytes = sandbox.INTERACTIVE_WORKER.call(
            target, *args, timeout=timeout, result_type=bytes
        )
    except RenderRefused as exc:
        log.warning(f"{event_prefix}_{exc.reason}", page=box.page, **exc.fields, **fields)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ScanRejectedError as exc:
        log.warning(f"{event_prefix}_scan_rejected", page=box.page, reason=exc.reason, **fields)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except sandbox.SandboxFailure as exc:
        # ``fields`` are log fields only; the cast stops the type checkers reading
        # ``**object`` as the helper's own ``failed_detail`` / ``unavailable_detail``.
        log_fields = cast("dict[str, str]", fields)
        raise sandbox_failure_to_http(
            exc, event=f"{event_prefix}_render_failed", **log_fields
        ) from exc
    except Exception as exc:
        # The in-process path (sandbox disabled): the renderer's own exceptions.
        # A scan that cannot be rendered is a stored-file problem, not a server fault.
        log.warning(f"{event_prefix}_render_failed", error=str(exc), **fields)
        raise HTTPException(status_code=422, detail=SANDBOX_FAILED_DETAIL) from exc
    return crop
