"""Service refusals shared with the HTTP layer."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lemely.reference_admin.types import Issue


class AdminError(Exception):
    """A stable error code and its JSON response fields."""

    def __init__(self, code: str, status: int = 409, **detail: object) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.detail = {"code": code, **detail}


def invalid(issues: Sequence[Issue]) -> AdminError:
    return AdminError("invalid", 422, issues=[asdict(issue) for issue in issues])
