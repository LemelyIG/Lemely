"""DTOs of the missing-pages claim routes (v17 §0.1, §4.1.1; build plan B5).

Machine-readable codes only: the words a person reads are the web's (B6), never a server string.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from lemely.web.schemas import ApiModel


class ClaimBodyDTO(ApiModel):
    """What the person agreed to, sent back exactly as the consent read showed it.

    ``photos`` is the identity of the pages they were shown. The server compares it with the
    record as it is now and refuses a mismatch (``pages_changed``): it never recomputes it and
    trusts that, or a change after consent could not be seen. ``listDigest`` is the SHA-256
    (lower-case hex) of the list of missing questions they were shown, or absent when they were
    shown none; a list that changed in between is refused (``consent_changed``). The list itself
    is never taken from the client.
    """

    photos: str = Field(min_length=1, max_length=256)
    listDigest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ClaimAdmittedDTO(ApiModel):
    """An admitted claim. There is no lease token here: it never goes to a browser (§4.1.1)."""

    generationId: str
    generation: int
    lane: Literal["main", "side"]
