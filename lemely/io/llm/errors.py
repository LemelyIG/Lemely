"""The client's retry vocabulary, shared by every provider."""

from __future__ import annotations

from lemely.runtime.errors import ExternalServiceError


class TransientCallError(Exception):
    """A failure the client's retry policy retries (5xx, 429, overload, connection).

    ``retry_after`` is the seconds the provider asked callers to wait, when it said: the retry
    policy never retries sooner.
    """

    def __init__(self, message: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class CapTruncatedError(ExternalServiceError):
    """A reply cut off at an output cap: billed, recorded unparsed, retried once afresh."""
