"""Pure object-key derivations shared by the paper purge and the account purge."""

from __future__ import annotations

from pathlib import PurePosixPath

#: The one object name an upload's own mark scheme is stored under, beside its scan. Reserved: a
#: scan is never stored under it (see ``lemely.web.upload_utils.scan_object_name``), because
#: replacing a scheme deletes the object at this name first.
SCHEME_OBJECT_NAME = "mark_scheme.pdf"


def sibling_scheme_key(storage_path: str) -> str:
    """Where a student's own mark-scheme scan sits beside ``storage_path``.

    The same derivation the marking run reads it from (``lemely.web.routers.student``). It equals
    ``storage_path`` for an upload made before the name was reserved whose scan was named
    ``mark_scheme.pdf``: such an upload has no scheme of its own (nothing can be attached to it
    without overwriting the scan).
    """
    return f"{PurePosixPath(storage_path).parent.as_posix()}/{SCHEME_OBJECT_NAME}"


def holds_own_scheme_key(storage_path: str) -> bool:
    """Whether the scan itself sits at the key its mark scheme would use (an upload from before)."""
    return sibling_scheme_key(storage_path) == storage_path


__all__ = ["SCHEME_OBJECT_NAME", "holds_own_scheme_key", "sibling_scheme_key"]
