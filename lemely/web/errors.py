"""Error details shared by web routers and helper modules."""

from __future__ import annotations

from typing import Final

#: The one body of every "not yours or not there" 404 on the parent routes: an id that is not
#: linked to the caller now answers exactly like an id nobody has.
NOT_FOUND_DETAIL: Final = "Not found"

__all__ = ["NOT_FOUND_DETAIL"]
