"""Exception hierarchy and exit-code mapping for the Lemely CLI."""

from __future__ import annotations


class LemelyError(Exception):
    """Base class for all expected Lemely failures."""

    exit_code: int = 1


class UsageError(LemelyError):
    """Bad CLI arguments / wrong invocation."""

    exit_code = 2


class ConfigError(LemelyError):
    """Bad TOML / env / missing required setting."""

    exit_code = 3


class InputError(LemelyError):
    """Malformed user-supplied file (answers, weakness JSON, etc.)."""

    exit_code = 4


class NotFoundError(LemelyError):
    """Required file, mark scheme, or topic not found."""

    exit_code = 5


class ParseError(LemelyError):
    """PDF / JSON parse failure."""

    exit_code = 6


class SchemeStructureRefused(ParseError):
    """The deterministic parser refused a mark scheme for the structure it prints.

    A cap, an exclusive route or a section the scheme's flags cannot express and the parser
    cannot prove how to score ("one mark from each section plus any other N", a planning
    method with its own points, a "maximum of two" sub-cap, a best-of pair). Unlike any other
    ``ParseError`` this one is *never* handed to an AI parser at upload: the best a live parse
    can do is the flat pool this refusal exists to prevent. Such a scheme is read offline, with
    its scoring rule validated and checked by a person, and published before it is needed.
    The text is for logs, not for a user. ``reason`` is a code from
    :data:`lemely.io.det.refusals.REFUSAL_REASONS` naming the structure; it survives a
    pickle round trip through the parse worker.
    """

    def __init__(self, message: str, *, reason: str = "other") -> None:
        super().__init__(message)
        self.reason = reason


class ExternalServiceError(LemelyError):
    """Gemini API failure that did not recover after retry."""

    exit_code = 7


class RunStopError(LemelyError):
    """The whole marking run must stop: never a failure of one call or one question.

    A handler that absorbs per-call failures (``except Exception`` / ``except LemelyError`` around
    a model call) re-raises this first. Absorbing it would turn a stop into fabricated zeros.
    """


class PaidCallGuardError(RunStopError):
    """The check before a paid model call failed, so the call was not made and the run stops.

    The message is generic on purpose: the cause can hold SQL and host names, and messages reach
    review reasons, events and job rows. The cause is chained for the server log.
    """


class PauseInterruptedError(RunStopError):
    """A wait for the provider's rate limit ended because another group of the run had failed.

    It echoes that failure, it is never its cause: a handler that picks which failure to report
    ranks it last (:func:`lemely.io.marking_fanout.run_groups`). It is a ``RunStopError`` so that
    no handler around a model call absorbs it and sends one more paid request.
    """


class CostCeilingError(RunStopError, ExternalServiceError):
    """A per-run token or USD spend ceiling was exceeded.

    Distinct from a plain :class:`ExternalServiceError` (I1 review round 2,
    MUST-FIX 1) so a caller that legitimately absorbs a transient per-call
    transport failure (e.g. the crop-and-re-read step degrading to the
    primary answer on a 503) does not also absorb a budget-ceiling breach,
    which is a stop signal for the whole run, not a per-call failure. Stays
    a subclass of ``ExternalServiceError`` so existing ``except
    ExternalServiceError`` call sites and ``assertRaisesRegex(
    ExternalServiceError, ...)`` tests keep working; a caller that must tell
    the two apart catches ``CostCeilingError`` first and re-raises it.

    Its own ``exit_code`` (I1 review round 4, SHOULD-FIX D): inheriting
    ``ExternalServiceError``'s 7 made a budget-ceiling breach and a
    transient, genuinely-retryable 503 indistinguishable to a process-level
    caller (a CI job or retry wrapper keyed on "exit 7 -> retry"), which is
    exactly the distinction this class exists to make -- a ceiling breach is
    a stop signal, retrying into it is never correct.
    """

    exit_code = 10


class PartialFailureError(LemelyError):
    """Batch completed with one or more per-item errors. exit_code stays 1."""

    exit_code = 1


class AuthError(LemelyError):
    """Authentication / authorization failure (bad credentials, OTP, token)."""

    exit_code = 8


class AuthUnavailableError(AuthError):
    """The credential could not be checked: the auth service is unconfigured, throttled or failing.

    Says nothing about the password. An :class:`AuthError` so that callers which do not tell the
    two apart, login among them, behave exactly as before.
    """


class AccessRestrictedError(LemelyError):
    """The caller's email is not allowed in while access is restricted (``[access]``).

    Deliberately **not** an :class:`AuthError`: every auth route already turns an
    ``AuthError`` into a 400 or 401, and this must stay a 403 ``access_restricted`` wherever it
    is raised (signup, login, refresh, parent OTP, seat and invite account creation). The app's
    exception handler maps it; a route never has to remember to.

    ``reason`` is ``"domain"`` (the address is not on the allow-list) or ``"unverified"`` (it is,
    but the inbox was never proven). It names no domain, so the answer cannot be used to learn
    the allow-list.
    """

    exit_code = 8

    def __init__(self, reason: str = "domain") -> None:
        super().__init__(f"Access is restricted ({reason}).")
        self.reason = reason


class EmptyGradeBoundaryStoreError(LemelyError):
    """``component_thresholds`` has no verified rows.

    Raised by :class:`~lemely.io.grade_boundaries.GradeBoundaryStore` on a
    fresh or unseeded database, instead of silently grading against invented
    numbers. The remedy is always the same: run
    ``python scripts/ingest_thresholds.py``.
    """

    exit_code = 9
