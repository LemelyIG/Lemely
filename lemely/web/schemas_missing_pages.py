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
    # The paper the person confirmed, in its one canonical spelling (``caie:0580:1:2:m:2019``), or
    # absent for none. Checked after the owner gate (a malformed one is a 422 ``confirmed_paper``);
    # the page check and the format are computed from it, never from a "flagged" the client sends.
    confirmedPaper: str | None = Field(default=None, max_length=64)


class ConsentReadDTO(ApiModel):
    """What the person is shown before they agree, and what the claim must send back unchanged.

    ``photos`` and ``listDigest`` go back in the claim body as they are (``listDigest`` may be
    left out when ``missing`` is empty). ``flagged`` is the server's own page check. ``missing`` is
    the questions the readers proved absent, sorted; empty means none was proven, so the screen
    says pages *may* be missing. ``refusal`` is the code the claim would be refused with before it
    writes anything, or ``null`` when it may go ahead.
    """

    photos: str
    listDigest: str
    flagged: bool
    missing: list[str]
    refusal: str | None


class ClaimAdmittedDTO(ApiModel):
    """An admitted claim. There is no lease token here: it never goes to a browser (§4.1.1)."""

    generationId: str
    generation: int
    lane: Literal["main", "side"]
