"""DTOs of the missing-pages admin routes (B8 S6, ``.superpowers/sdd/s6-contract.md``).

camelCase on the wire. The two request bodies refuse unknown fields (``ApiModel``) and a reason
that is empty, blank, longer than 500 characters or carries a NUL (Postgres text cannot store
one). The reason is stored trimmed.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - pydantic resolves the annotation at runtime
from typing import Annotated, Literal
from uuid import UUID  # noqa: TC003 - pydantic resolves the annotation at runtime

from pydantic import AfterValidator, Field, field_serializer

from lemely.web.schemas import ApiModel

MAX_REASON_LENGTH = 500


def _clean_reason(value: str) -> str:
    if "\x00" in value:
        raise ValueError("reason must not contain NUL")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("reason must not be blank")
    return cleaned


Reason = Annotated[
    str, Field(min_length=1, max_length=MAX_REASON_LENGTH), AfterValidator(_clean_reason)
]


class SwitchChangeDTO(ApiModel):
    """``POST /switches/{name}``: the wanted state and why."""

    enabled: bool
    reason: Reason


class DrainRequestDTO(ApiModel):
    """``POST /switches/{name}/drain``: why, and the ``epoch`` the preview reported.

    A batch for another epoch is refused ``stale_drain``: the switch changed since the preview.
    """

    reason: Reason
    epoch: Annotated[int, Field(strict=True, ge=0)]


class AdminRefDTO(ApiModel):
    id: UUID
    name: str | None


class SwitchDTO(ApiModel):
    name: str
    enabled: bool
    draining: bool
    epoch: int
    changedAt: datetime | None
    changedBy: AdminRefDTO | None
    missing: bool = False


class SwitchStateDTO(ApiModel):
    enabled: bool
    draining: bool
    epoch: int


class SwitchAfterDTO(SwitchStateDTO):
    done: bool | None = None
    records: int | None = None


class HistoryRowDTO(ApiModel):
    """One switch change, or one whole drain call (its batches folded: ``at`` first, ``lastAt``)."""

    id: UUID
    at: datetime
    lastAt: datetime
    admin: AdminRefDTO | None
    switch: str
    action: Literal["switch_on", "switch_off", "drain"]
    before: SwitchStateDTO | None
    after: SwitchAfterDTO | None
    reason: str

    @field_serializer("after")
    def _after_without_absent_keys(
        self, after: SwitchAfterDTO | None
    ) -> dict[str, bool | int] | None:
        """``done`` and ``records`` appear only on a drain row."""
        return None if after is None else after.model_dump(exclude_none=True)


class HistoryPageDTO(ApiModel):
    rows: list[HistoryRowDTO]
    nextCursor: str | None


class OverviewDTO(ApiModel):
    switches: list[SwitchDTO]
    history: HistoryPageDTO


class DrainPreviewDTO(ApiModel):
    """``epoch`` goes back with every drain call; ``pending`` false: nothing is left to drain."""

    epoch: int
    pending: bool
    records: int
    livePublications: int
    restorablePublications: int
    generationsToWithdraw: int
    claimsToSupersede: int
    blockers: int
    notices: int
    owners: int
    students: int


class DrainResultDTO(ApiModel):
    epoch: int
    done: bool
    remaining: int
    records: int
    publicationsRetired: int
    restorableFinalised: int
    generationsWithdrawn: int
    claimsSuperseded: int
    runsReleased: int
    notices: int
