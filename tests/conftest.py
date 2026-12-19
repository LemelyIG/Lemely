"""Shared pytest fixtures and test-environment isolation.

The test suite assumes a clean configuration environment: many tests exercise
"no API key" / "defaults only" code paths and construct :class:`Settings`
directly. Pydantic-settings, however, reads a repo-root ``.env`` file
(``env_file=".env"``) at every instantiation. A developer who keeps a real
``.env`` (with ``GEMINI_API_KEY`` / ``LEMELY_GEMINI_API_KEY``) for local runs
would otherwise see those secrets leak into the suite and flip "without key"
assertions. CI has no ``.env`` and is unaffected either way.

This autouse fixture neutralises that single source for the whole session by
disabling ``.env`` file discovery in ``Settings.model_config``. It does NOT
touch ``os.environ`` — tests that need specific env vars still set them, and the
shell's exported vars (if any) still apply, exactly as in CI.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import structlog

import lemely.runtime.config as config_module
from lemely.core.loose_schemas import (
    AnswerPoint,
    MarkScheme,
    MarkSchemeMetadata,
    MathMarkType,
    PaperType,
    SchemeFormat,
)
from lemely.core.loose_schemas import Question as SchemeQuestion
from lemely.core.loose_schemas import QuestionType as SchemeQuestionType
from lemely.core.loose_schemas import SessionMonth as LooseSessionMonth
from lemely.runtime.config import Settings
from lemely.web import usage

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

# The post-settle hooks registered before any test module is collected. Captured here, at
# conftest import, because pytest imports conftest before it imports a test module: a module that
# calls ``create_app()`` at import (the authz route tables do, to parametrize over the routes)
# registers the auto top-up hook during collection, after this line. A per-test snapshot taken
# later would treat that hook as the starting state and never remove it.
_BASELINE_POST_SETTLE_HOOKS: tuple[usage.PostSettleHook, ...] = tuple(usage._POST_SETTLE_HOOKS)


# US-036: `sys.flags.optimize != 0` (CPython `-O`/`-OO`, or `PYTHONOPTIMIZE`
# set in the environment) strips every bare `assert` statement in the
# process running this hook. A pytest test file built on bare `assert`s (the
# convention this whole suite uses; pytest's own assertion-rewriting import
# hook is what lets `assert x == y` still produce a readable failure -- but
# rewriting only applies to files pytest itself imports as test modules, not
# to arbitrary `assert`s a fixture or the code under test executes) then
# "passes" having asserted nothing. This is not hypothetical on this branch:
# `impl-us038`'s very first run of this suite reported a clean PASSED with
# zero real assertions, because this session exports `PYTHONOPTIMIZE=2` on
# shell entry -- an ambient setting outside the repo (not in
# ~/.claude/settings.json, not in pyproject.toml, not in any shell profile
# under version control here) that no per-agent warning can reliably survive.
#
# `env -u PYTHONOPTIMIZE .venv/bin/python -m pytest ...` is the correct
# invocation and is documented everywhere in this repo that runs tests, but
# a human or agent forgetting the flag must not get a silent, meaningless
# PASSED -- they must get a loud, immediate refusal instead. Hence this hook,
# not a fixture: `pytest_configure` runs before collection, so the whole
# session is refused before a single (possibly vacuous) test executes,
# rather than after some tests have already reported false confidence.
#
# No escape hatch: nothing in this suite legitimately needs the *pytest
# process itself* to run under `-O`/`-OO`. The one place this branch
# deliberately exercises `-OO` behaviour
# (`tests/test_answer_extraction.py::WireSchemaSurvivesPythonOptimizeTests`)
# does so by spawning `sys.executable -OO -c ...` as a SEPARATE subprocess --
# that subprocess's optimize level is independent of this (the parent pytest
# process's) `sys.flags.optimize`, so this guard and that test do not
# conflict at any optimize level the parent process might be run under.
def pytest_configure(config: pytest.Config) -> None:
    if sys.flags.optimize != 0:
        raise pytest.UsageError(
            f"Refusing to run: sys.flags.optimize == {sys.flags.optimize} "
            "(PYTHONOPTIMIZE is set, or python was launched with -O/-OO). "
            "CPython strips every bare `assert` statement under -O/-OO, and "
            "this suite's tests are ordinary `assert`-based pytest tests -- "
            "so a run under this flag can report PASSED having checked "
            "nothing, which already happened once on this branch. Re-run as: "
            "  env -u PYTHONOPTIMIZE .venv/bin/python -m pytest ...\n"
            "Do not add PYTHONDONTWRITEBYTECODE alongside it -- combined "
            "with -O that forces a sympy recompile per subprocess and has "
            "already broken a timeout-bounded test on this branch."
        )


# CI splits the suite across parallel jobs with `LEMELY_TEST_SHARD=<i>/<n>`
# (1-based, see .github/workflows/ci.yml). Each test FILE lands in exactly one
# shard, chosen to balance the per-file run times in tests/shard_durations.json
# (regenerate with scripts/ci_shard_durations.py), so the n shards together run
# every test exactly once and a file's module/class fixtures are never split
# across jobs. Unset (every local run) keeps the whole suite.
#
# A malformed value is refused rather than ignored: a shard that silently ran
# everything would only be slow, but one that silently ran nothing would be a
# green job that checked nothing.
def _shard_from_env() -> tuple[int, int] | None:
    raw = os.environ.get("LEMELY_TEST_SHARD")
    if not raw:
        return None
    index, _, total = raw.partition("/")
    if not (index.isdigit() and total.isdigit() and 1 <= int(index) <= int(total)):
        raise pytest.UsageError(
            f"LEMELY_TEST_SHARD must be '<i>/<n>' with 1 <= i <= n, got {raw!r}"
        )
    return int(index), int(total)


_SHARD_DURATIONS = Path(__file__).with_name("shard_durations.json")
# Shard 1 also runs the static gates before pytest (ruff, mypy, pyright, import-linter and the
# review-rate gate, about 3.5 minutes of wall clock), so it starts this many summed test seconds
# behind: it takes that much less test time than the others and all jobs finish together.
_SHARD_ONE_HEAD_START = 430.0


def _assign_files_to_shards(
    files: list[str], total: int, durations: dict[str, float]
) -> dict[str, int]:
    """Map every file to a 0-based shard, balancing the summed ``durations``.

    Longest-processing-time greedy: heaviest file first onto the lightest shard. A file
    missing from ``durations`` (new since the file was last regenerated) weighs the mean
    of the known ones, so new files spread out rather than pile onto one shard. The result
    depends only on the file list and the durations, so every shard process computes the
    same assignment and each file lands in exactly one shard. With no durations at all
    every file weighs the same, i.e. an even file count per shard.
    """
    known = [durations[f] for f in files if f in durations]
    default = sum(known) / len(known) if known else 1.0
    weight = {f: durations.get(f, default) for f in files}
    loads = [0.0] * total
    loads[0] = _SHARD_ONE_HEAD_START if total > 1 else 0.0
    assignment: dict[str, int] = {}
    for file in sorted(files, key=lambda f: (-weight[f], f)):
        lightest = min(range(total), key=lambda i: (loads[i], i))
        assignment[file] = lightest
        loads[lightest] += weight[file]
    return assignment


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    shard = _shard_from_env()
    if shard is None:
        return
    index, total = shard
    durations: dict[str, float] = (
        json.loads(_SHARD_DURATIONS.read_text()) if _SHARD_DURATIONS.exists() else {}
    )
    relative_of = {id(item): item.path.relative_to(config.rootpath).as_posix() for item in items}
    assignment = _assign_files_to_shards(sorted(set(relative_of.values())), total, durations)
    kept: list[pytest.Item] = []
    dropped: list[pytest.Item] = []
    for item in items:
        mine = assignment[relative_of[id(item)]] == index - 1
        (kept if mine else dropped).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = kept


def _scheme() -> MarkScheme:
    """A one-question scheme with three points: p1 (M, 1), p2 (A, 1), p3 (B, 1).

    Shared by ``tests/test_question_points.py`` and ``tests/test_attempt_repo.py``
    (moved here so neither imports a private helper out of the other's test
    module). Field names here are verified against the real schema, not
    guessed: ``Question`` takes ``type=`` (not ``question_type=``), every enum
    member is UPPERCASE, and ``MarkSchemeMetadata`` requires ``subject`` and
    ``maximum_mark`` as well as the obvious fields.
    """
    question = SchemeQuestion(
        id="1a",
        marks=3,
        type=SchemeQuestionType.CALCULATION,
        answer_points=[
            AnswerPoint(id="p1", point="Correct method", marks=1, math_mark_type=MathMarkType.M),
            AnswerPoint(id="p2", point="Answer to 3sf", marks=1, math_mark_type=MathMarkType.A),
            AnswerPoint(id="p3", point="Units stated", marks=1, math_mark_type=MathMarkType.B),
        ],
    )
    return MarkScheme(
        metadata=MarkSchemeMetadata(
            subject="Mathematics",
            subject_code="0580",
            paper_number=2,
            paper_variant=1,
            session_month=LooseSessionMonth.MAY_JUNE,
            session_year=2024,
            paper_type=PaperType.THEORY_EXTENDED,
            maximum_mark=3,
            scheme_format=SchemeFormat.POINT_BASED,
        ),
        questions=[question],
    )


@pytest.fixture(scope="session", autouse=True)
def _disable_dotenv_file() -> Iterator[None]:
    original = Settings.model_config.get("env_file")
    Settings.model_config["env_file"] = None
    try:
        yield
    finally:
        Settings.model_config["env_file"] = original


def _drop_cached_settings() -> None:
    """Forget the process-wide ``get_settings()`` so the next read sees the current environment.

    A module that calls ``create_app()`` at import (``test_authz_matrix_complete`` does, and
    ``test_team_permission_adoption`` imports it) fills that ``lru_cache`` during collection,
    before the session fixtures below patch the environment. Without this the cached
    ``Settings`` keeps ``usage.enforce`` / ``team.enforce_teacher_seats`` at their defaults for
    every later test in the process, whatever the patched variables say.
    """
    deps = sys.modules.get("lemely.web.deps")
    if deps is not None:
        deps.get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def _disable_usage_enforcement() -> Iterator[None]:
    """Route tests run without the usage ledger (paymob billing phase 04, deviation 11).

    Every metered route reads ``settings.usage.enforce`` through ``get_usage_meter``; with
    it off, ``UsageMeter`` returns exempt contexts and never touches the ledger. The
    metering tests override ``get_usage_meter`` with an enforcing meter on their own DB.
    """
    patch = pytest.MonkeyPatch()
    patch.setenv("LEMELY_USAGE__ENFORCE", "0")
    _drop_cached_settings()
    try:
        yield
    finally:
        patch.undo()
        _drop_cached_settings()


@pytest.fixture(scope="session", autouse=True)
def _disable_teacher_seat_enforcement() -> Iterator[None]:
    """Class joins in the suite need no teacher plan (paymob billing Phase 03, index R5).

    ``ClassService`` reads ``settings.team.enforce_teacher_seats``; with it off, a join
    with no free seat enrols without one. The seat tests build an enforcing
    ``ClassService(sm, enforce_teacher_seats=True)`` themselves.
    """
    patch = pytest.MonkeyPatch()
    patch.setenv("LEMELY_TEAM__ENFORCE_TEACHER_SEATS", "0")
    _drop_cached_settings()
    try:
        yield
    finally:
        patch.undo()
        _drop_cached_settings()


@pytest.fixture(autouse=True)
def _reset_llm_price_overrides() -> Iterator[None]:
    """No admin AI price override leaks between tests (UD13-D).

    The registry is process-global, and the app lifespan installs one at startup, so a test that
    ran a lifespan or installed a snapshot would otherwise price every later test in the worker.
    """
    from lemely.io.llm import price_overrides

    price_overrides.install(None)
    yield
    price_overrides.install(None)


@pytest.fixture(autouse=True)
def _reset_billing_process_wiring() -> Iterator[None]:
    """No amount pusher or post-settle hook leaks between tests (paymob billing Phase 06 T10).

    ``create_app`` registers both in process globals. A pusher left behind resolves the default
    sessionmaker and Paymob client itself, so a later test that settles a payment would reach the
    environment's database instead of its own throwaway one. Every test starts from, and the
    registry is restored to, the hooks held at conftest import (``_BASELINE_POST_SETTLE_HOOKS``),
    not a snapshot taken at test start. A hook added during collection, by a module that builds
    the app at import, is therefore dropped before the first test rather than inherited by all.
    """
    from lemely.db.merchant_charge_repo import register_amount_pusher

    usage._POST_SETTLE_HOOKS[:] = _BASELINE_POST_SETTLE_HOOKS
    register_amount_pusher(None)
    yield
    register_amount_pusher(None)
    usage._POST_SETTLE_HOOKS[:] = _BASELINE_POST_SETTLE_HOOKS


@pytest.fixture(autouse=True)
def _reset_structlog_config() -> Iterator[None]:
    """Undo any real ``configure_logging()`` call so ``capture_logs()`` stays reliable.

    ``lemely.runtime.logging.configure_logging`` — invoked for real by every
    CLI test via ``CliRunner().invoke(cli, ...)`` — sets
    ``cache_logger_on_first_use=True`` and hands structlog a brand-new
    ``processors`` list on each call. The codebase's convention is a
    module-level ``log = structlog.get_logger(__name__)``; the first time such
    a logger is used, it freezes onto whichever processors list is current at
    that moment. If a *later* real ``configure_logging()`` call swaps in a new
    list before some other test enters ``structlog.testing.capture_logs()``,
    that already-frozen logger keeps writing through the stale list —
    ``capture_logs()`` relies on mutating the *current* list in place, so it
    captures nothing. This is what made
    ``tests/test_teacher_paper_deletion.py``'s purge log assertions fail only
    in full-suite runs, never alone: resetting after every test keeps
    ``cache_logger_on_first_use`` false for everyone except the one test that
    turned it on, so no other test's module logger ever freezes onto a
    soon-to-be-stale list.
    """
    yield
    structlog.reset_defaults()


#: How long one test's teardown waits for the bounded computations it abandoned.
_ABANDONED_COMPUTATION_WAIT = 60.0


@pytest.fixture(autouse=True)
def _wait_out_abandoned_bounded_computations() -> Iterator[None]:
    """No test inherits the CPU-bound work another test abandoned (#467).

    ``lemely.core.equivalence._run_bounded`` gives up on a ``simplify`` or numeric
    fallback past its timeout but leaves the daemon thread running to finish on its
    own, and several tests in ``tests/test_equivalence.py`` abandon multi-second
    computations on purpose. Under xdist the next test in the worker is whatever the
    scheduler sends, not the next one in the file, so a trivial proof could start
    behind five of those threads, lose the GIL long enough to miss its 2 s bound and
    come back ``equal_sampled`` instead of ``equal_proven``
    (``test_bracketed_lost_base_log_is_one_grouped_term[a/log2 (8)]``, 3.12 shard 2).
    Waiting here for the threads a test started keeps each test's timing its own.
    Only threads running ``_run_bounded``'s worker are waited for, so other daemon
    threads (servers, pools) are left alone, and the wait is capped.
    """
    yield
    import threading
    import time

    deadline = time.monotonic() + _ABANDONED_COMPUTATION_WAIT
    for thread in threading.enumerate():
        target = getattr(thread, "_target", None)
        if (
            thread.is_alive()
            and getattr(target, "__module__", None) == "lemely.core.equivalence"
            and "_run_bounded" in getattr(target, "__qualname__", "")
        ):
            thread.join(max(0.0, deadline - time.monotonic()))


@pytest.fixture(scope="session", autouse=True)
def _shut_down_sandbox_workers() -> Iterator[None]:
    """Stop both scan-render children once the session ends (#260).

    A test that renders or checks a scan without a sandbox fixture (the
    upload and grading routes, the extractor) starts a real worker child
    and leaves it for the next test. The fixtures in
    ``tests/sandbox_fixtures.py`` shut the workers down around their own
    tests; this stops whatever is left at the end, so no child outlives the
    run.
    """
    yield
    from lemely.runtime import sandbox

    sandbox.EXTRACTION_WORKER.shutdown()
    sandbox.INTERACTIVE_WORKER.shutdown()


@pytest.fixture(scope="session", autouse=True)
def _disable_notification_sweeper() -> Iterator[None]:
    """Never race a background task under test (push-delivery spec §4).

    ``create_app`` starts the notification sweeper from its lifespan when
    ``settings.notifications.sweeper_enabled`` is true, which is the shipped
    default. The env var wins over every other settings source, so setting it
    once here covers every ``TestClient`` in the suite; the one test that
    needs the sweeper on sets the var back itself and clears the settings
    singleton.
    """
    patch = pytest.MonkeyPatch()
    patch.setenv("LEMELY_NOTIFICATIONS__SWEEPER_ENABLED", "0")
    try:
        yield
    finally:
        patch.undo()


@pytest.fixture(scope="session", autouse=True)
def _forbid_live_gemini_calls() -> Iterator[None]:
    """Make a real Gemini API call impossible for the whole suite.

    MISSION §8 requires every automated test to mock Gemini; live calls are
    permitted only for controlled accuracy validation under the budget
    protocol. Nothing enforced that, and the ``.env``-neutralising fixture
    above deliberately leaves ``os.environ`` alone — so running the gates the
    documented way (``set -a && . ./.env``) put a real key in the environment
    and a study-plan narration test in ``tests/test_web_student.py`` made a
    **billed** ``gemini-2.5-flash`` call against the hard $8 cap, then failed
    on the 200 it got back instead of the expected 503. (That test and the
    route it covered were retired in P4.10 chunk D — D4.22 — but the guard is
    suite-wide and protects every unmocked path, so it stays.)

    Guarding at client *construction* rather than at the key is deliberate:
    tests that legitimately exercise "a key is configured" inject a fake
    client (``_genai_client=...``) or a ``MagicMock`` and never reach here, so
    they keep working. Only an unmocked path that would actually open a
    socket trips this — and it trips loudly rather than spending money.
    """
    import lemely.io.gemini as gemini_module

    original = gemini_module.GeminiClient._client.fget  # type: ignore[attr-defined]

    def _guarded(self: object) -> object:
        if getattr(self, "_raw_client", None) is None:
            raise RuntimeError(
                "A test tried to construct a real google-genai client. Automated "
                "tests must mock Gemini (MISSION §8) — inject _genai_client=... or "
                "patch the call site. Live calls belong in the accuracy harness."
            )
        return original(self)

    gemini_module.GeminiClient._client = property(_guarded)  # type: ignore[method-assign]
    try:
        yield
    finally:
        gemini_module.GeminiClient._client = property(original)  # type: ignore[method-assign]


@pytest.fixture(scope="session", autouse=True)
def _stub_live_fx_feed() -> Iterator[None]:
    """Keep the market hint offline, including in tests of unrelated settings fields.

    Stub the real HTTPX transport so tests can still exercise the fetch with
    MockTransport and unrelated HTTP requests keep their existing behavior.
    """
    import httpx

    sync = httpx.HTTPTransport.handle_request
    async_ = httpx.AsyncHTTPTransport.handle_async_request

    def handle_request(transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        if request.url.host == "open.er-api.com":
            return httpx.Response(503)
        return sync(transport, request)

    async def handle_async_request(
        transport: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        if request.url.host == "open.er-api.com":
            return httpx.Response(503)
        return await async_(transport, request)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(httpx.HTTPTransport, "handle_request", handle_request)
        patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
        yield


class RepoLedgerWriteAttempted(BaseException):
    """Raised when a test tries to write the repo's real spend ledger.

    Derives from :class:`BaseException`, not :class:`Exception`, so that broad
    ``except Exception`` handlers in production code cannot swallow it and turn
    a blocked write into a silently-passing test. See
    :func:`_forbid_repo_ledger_writes` for the incident that forced this.
    """


@pytest.fixture(scope="session", autouse=True)
def _forbid_repo_ledger_writes() -> Iterator[None]:
    """Make it impossible for a test to write the real ``outputs/gemini_spend.json``.

    :class:`~lemely.io.cost_ledger.CostLedger` is a plain read-modify-write file
    store with no notion of "test" vs "real" — it will happily create and
    append to whatever path it is given. A test that builds ``Settings`` via
    ``model_copy(update={"paths": PathsSettings(cache_dir=...)})`` (naming only
    ``cache_dir``) silently replaces the *entire* ``paths`` model, since
    ``PathsSettings`` is a pydantic ``BaseModel`` and ``model_copy`` does not
    merge nested models field-by-field. ``output_dir`` then falls back to its
    relative default (``"outputs"``), which resolves under whatever the
    process's cwd happens to be — the real repo root under pytest — so a
    synthetic, mocked-Gemini test spend lands in the actual spend ledger that
    the accuracy programme's cost tracking depends on. See
    ``tests/test_gemini_client.py``'s ``_make_settings`` helper for the
    correct pattern: pass ``output_dir`` alongside ``cache_dir`` explicitly.

    This guards :meth:`CostLedger._write` specifically, not ``__init__`` or
    ``total()``. ``CostLedger.__init__`` is documented side-effect-free
    (``cost_ledger.py`` — constructing one only stores the path), and
    ``total()`` only reads, so neither can move the real ledger; only ``_write``
    can, so only ``_write`` needs to be intercepted. Guarding earlier (e.g. at
    construction) would also incorrectly reject legitimate reads of the real
    ledger path if any ever occurred.

    The repo root is computed from ``Path(__file__)`` rather than ``Path.cwd()``
    because ``cwd()`` is exactly the ambient, unreliable value this bug already
    exploited — a subprocess, a ``pytest`` invocation from a different
    directory, or a runner that ``chdir``s would all change ``cwd()`` without
    changing which repo we're actually in. ``Path(__file__).resolve().parent.parent``
    is fixed at import time and always names *this* repo's root, regardless of
    where the test process is launched from.

    Both the candidate path and the repo root are passed through
    :meth:`Path.resolve` before the :meth:`Path.is_relative_to` check. This is
    deliberate: a tmp directory handed to a test (e.g. via ``tempfile.mkdtemp``)
    may itself be reached through a symlink (macOS puts ``/tmp`` under
    ``/private/tmp``), and an unresolved comparison could either false-positive
    (flagging a legitimate tmp path that merely shares a symlinked prefix with
    the repo) or false-negative (missing a real repo-internal path expressed
    through a symlink). Resolving both sides first makes the containment check
    exact.

    Finally, the guard raises :class:`RepoLedgerWriteAttempted`, which derives
    from :class:`BaseException` rather than :class:`Exception`. That is not
    stylistic — it is the whole difference between a guard and a decoration.
    An earlier revision raised ``RuntimeError`` and was caught in the wild:
    ``correct_paper``'s broad ``except Exception`` handler
    (``lemely/io/correction_ai.py``) swallowed it, logged ``ai_marking_failed``,
    and fell through to ``_build_missing_corrected``. The real ledger was
    protected, but ``test_quiz_marking_repo.py``'s low-confidence test stayed
    **green while silently exercising the error-fallback path instead of the
    ``confidence=0.5`` path it documents** — the guard had converted a visible
    data-corruption bug into an invisible test-integrity one. Deriving from
    ``BaseException`` puts the guard outside every ``except Exception`` *on the
    same call stack*, so a masked write becomes a hard, immediate test failure
    that names its own cause. This mirrors how ``KeyboardInterrupt`` and
    pytest's own ``Failed`` avoid being eaten by application error handling.

    Two limits of this guard, stated here rather than left to be rediscovered:

    1. **It does not cross a thread boundary by itself.** Two ledger-writing
       paths run off-thread — ``InlineEnqueuer``'s task thread
       (``lemely/web/tasks.py``, which runs quiz marking in local dev) and ``_grading_pool``
       (``lemely/web/routers/teacher.py``), neither of which calls
       ``Future.result()``. An exception raised there surfaces only as
       ``PytestUnhandledThreadExceptionWarning``. That warning is promoted to
       an error in ``pyproject.toml``'s ``filterwarnings`` precisely so this
       guard stays loud across those two paths; without that promotion the
       write would be blocked but invisible. No test reaches a real
       ``CostLedger`` through either path today (both override the marking
       service), but the promotion is what keeps that true by accident-proof
       means rather than by luck.
    2. **It guards the ledger only, not ``output_dir`` generally.** The same
       ``paths.output_dir`` also feeds ``HistoryStore``, ``outputs/uploads/``
       and ``outputs/schemes/``, none of which are guarded, and ``outputs/``
       is gitignored (``.gitignore:46``) so repo-internal writes there are
       invisible to a dirty-tree check — which is exactly why this bug
       survived so long. Measured: the web/CLI fixtures that reach those
       consumers all set ``output_dir`` into ``tmp_path`` explicitly, and a
       before/after ``find outputs`` over the relevant modules shows no
       change, so the narrowing is safe today. It is not a general guarantee.
    """
    import lemely.io.cost_ledger as cost_ledger_module

    repo_root = Path(__file__).resolve().parent.parent
    original = cost_ledger_module.CostLedger._write

    def _guarded_write(
        self: cost_ledger_module.CostLedger, cumulative_usd: float, warnings_sent: list[float]
    ) -> None:
        resolved = self._path.resolve()
        if resolved.is_relative_to(repo_root):
            raise RepoLedgerWriteAttempted(
                f"A test tried to write the real spend ledger at {resolved}. "
                "Automated tests must never touch the repo's real "
                "outputs/gemini_spend.json — pass output_dir=Path(tmp) / "
                "'outputs' into PathsSettings alongside cache_dir (see "
                "tests/test_gemini_client.py's _make_settings helper)."
            )
        return original(self, cumulative_usd, warnings_sent)

    cost_ledger_module.CostLedger._write = _guarded_write  # type: ignore[method-assign]
    try:
        yield
    finally:
        cost_ledger_module.CostLedger._write = original  # type: ignore[method-assign]


@pytest.fixture(scope="session", autouse=True)
def _disable_ambient_toml() -> Iterator[None]:
    """Neutralise *ambient* ``lemely.toml`` discovery for the whole session.

    A developer's local ``lemely.toml`` — at the real repo root (``Path.cwd()``)
    or in ``~/.config/lemely/`` — would otherwise leak into ``load_settings()``
    calls that pass no explicit ``toml_path``/``cwd``, flipping defaults-only
    assertions. This wrapper suppresses discovery of those two ambient files but
    still discovers a ``lemely.toml`` inside a caller-supplied temporary ``cwd``
    (as the TOML-discovery test does) and never touches explicit ``toml_path``.
    """
    from pathlib import Path as _Path

    original = config_module._discover_toml
    real_root_toml = (_Path.cwd() / "lemely.toml").resolve()

    def _guarded_discovery(cwd: Path) -> Path | None:
        found = original(cwd)
        if found is None:
            return None
        resolved = found.resolve()
        # Suppress the real repo-root toml and any home-config toml (ambient
        # developer config); allow temp-cwd tomls that tests create explicitly.
        if resolved == real_root_toml or "lemely" in resolved.parent.parts[-2:]:
            return None
        return found

    config_module._discover_toml = _guarded_discovery  # type: ignore[assignment]
    try:
        yield
    finally:
        config_module._discover_toml = original  # type: ignore[assignment]


@pytest.fixture(scope="session")
def _isolated_ambient_database() -> Iterator[None]:
    """Give the session its own ambient database instead of the shared dev ``postgres``.

    The ambient database is whatever ``load_settings().database.url`` resolves to. Left unset
    it is the shared local dev ``postgres`` (and CI's service container), so anything that
    seeds or writes through it -- ``_seed_ambient_grade_boundaries`` first of all -- wrote
    into a database other work depends on, and a crashed run left its rows behind. When that
    URL names ``postgres``, this creates a uniquely named ``lemely_test_*`` database on the
    same server, migrates it to head, points ``LEMELY_DATABASE__URL`` at it for the session
    (every ambient consumer, including subprocesses, follows), and drops it at the end. Each
    xdist worker is its own process and gets its own database.

    A URL naming any other database is an explicit operator choice and is left alone. An
    unreachable server needs no isolation: the DB-backed tests skip on their own. A reachable
    server that cannot host a throwaway database ends the run with a clear message rather than
    falling back to the shared one.
    """
    import os as _os

    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import OperationalError

    from lemely.db.session import dispose_engine
    from lemely.runtime.config import load_settings
    from tests.ambient_database import (
        IsolationError,
        create_throwaway_database,
        drop_database,
        is_shared_dev_database,
        migrate_to_head,
    )

    # `load_settings()`, not `DatabaseSettings()`: only the former honours LEMELY_DATABASE__URL.
    base_url = load_settings().database.url
    if not is_shared_dev_database(base_url):
        yield
        return

    try:
        probe = create_engine(make_url(base_url).set(database="postgres"))
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        yield
        return

    previous_url = _os.environ.get("LEMELY_DATABASE__URL")
    throwaway = None
    try:
        throwaway = create_throwaway_database(base_url)
        migrate_to_head(throwaway.url)
    except IsolationError as exc:
        pytest.exit(str(exc), returncode=3)
    except Exception:
        if throwaway is not None:
            drop_database(base_url, throwaway.name)
        raise

    def _reset_url_caches() -> None:
        dispose_engine()
        deps = sys.modules.get("lemely.web.deps")
        if deps is not None:
            deps.get_settings.cache_clear()

    _reset_url_caches()
    try:
        yield
    finally:
        if previous_url is None:
            _os.environ.pop("LEMELY_DATABASE__URL", None)
        else:
            _os.environ["LEMELY_DATABASE__URL"] = previous_url
        _reset_url_caches()
        try:
            drop_database(base_url, throwaway.name)
        except Exception as exc:
            sys.stderr.write(f"could not drop throwaway database {throwaway.name}: {exc}\n")


@pytest.fixture(scope="session", autouse=True)
def _seed_ambient_grade_boundaries(_isolated_ambient_database: None) -> Iterator[None]:
    """Seed `component_thresholds` on the *ambient* database (once, session-wide).

    `GradeBoundaryStore()` (no sessionmaker argument -- used all over the web
    layer: `review_repo.py`, `student.py`, `parent.py`, `web/services/grading.py`,
    `app/cli.py`, `web/deps.py`) always resolves against `get_sessionmaker()`,
    the ambient database from `DatabaseSettings().url` -- never a test's own
    throwaway `pg_sessionmaker`/`migrated_sessionmaker` database. In CI (and any
    freshly migrated Postgres) that database's `component_thresholds` starts
    empty: `python scripts/ingest_thresholds.py` (docs/deployment.md §3.5) is a
    live scrape against ciegt.pooruli.com plus the official Cambridge PDFs,
    deliberately NOT run by a migration and unsuitable to run in CI (network
    dependency, "politeness" pacing, three parallel matrix jobs hammering one
    small site). Without *something* seeding that database, every code path
    above raises `EmptyGradeBoundaryStoreError` on its very first call, in any
    fresh environment -- which is exactly what broke CI on
    feature/backend-served-reference-data (component_thresholds' own migration)
    and every branch built on develop since.

    This fixture is autouse and writes to the ambient database, so it depends on
    `_isolated_ambient_database`: with the default URL the ambient database is the
    session's own throwaway one. When that fixture could not isolate (the server refused
    its probe) the URL still names the shared development `postgres`, and this fixture
    writes nothing rather than re-probe and seed it.

    The rows (`scripts/e2e_fixtures.py`'s `BOUNDARY_FIXTURE_ROWS`, shared with the
    Playwright database seed so the two cannot drift) are clearly-fake fixture data
    (`example.invalid` source URLs) standing in for that ingest, mirroring facts already documented
    elsewhere in this codebase so behaviour that depends on them stays correct:

    - 0625 paper 1 is Core-tier only (C-G, no A/B) on every recent session --
      see `lemely.io.grade_boundaries._load`'s own docstring and
      `test_web_parent.py::test_a_core_paper_has_no_reachable_grade_above_its_own_ceiling`.
    - 0625 paper 2's subject-default carries an A boundary (Extended, examined
      every session) -- what `test_student_correct.py::_mcq_scheme_extended`
      needs (paper 1, Core, is capped at C and has no A boundary at all -- see
      that fixture's own docstring), and what
      `test_web_parent.py::test_subject_detail_reports_the_distance_to_the_next_grade_up`
      needs a B boundary from. Deliberately seeded at a *different*
      session/variant than either test's default query (May/June 2020, paper
      variant 2) so both resolve via `subject_default`, not `exact` --
      `test_web_student.py::test_result_is_data_backed_with_empty_theory`
      pins that its own May/June 2020 paper-2 query has no exact-match row
      and reports the neutral "dash" provenance, not a fabricated "check".
    - `component_thresholds` never carries A* -- see
      `lemely.db.models.thresholds.ComponentThreshold`'s docstring ("Grade A*
      does not exist at this level").

    A third, otherwise-unused subject code carries a full A-G range so the
    global-default rung (every code path that resolves a subject/paper this
    fixture does not know about) has more than a Core-only vocabulary to draw
    on.

    Reachability is checked the same way `pg_sessionmaker` fixtures already do
    across the router test files: unreachable Postgres means every one of
    those tests already skips on its own, so this fixture just returns without
    seeding rather than failing collection for the whole session.
    """
    import sqlalchemy as sa
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import OperationalError

    from lemely.db.models.enums import SessionMonth
    from lemely.db.models.thresholds import ComponentThreshold
    from lemely.db.session import get_sessionmaker
    from lemely.io.grade_boundaries import invalidate_reference_cache
    from lemely.runtime.config import DatabaseSettings, load_settings
    from scripts.e2e_fixtures import BOUNDARY_FIXTURE_ROWS
    from tests.ambient_database import is_shared_dev_database

    # Not isolated (see above): the ambient URL is still the shared dev database. Writes go
    # through `get_sessionmaker()`, which resolves from `load_settings()`, so check that URL.
    if is_shared_dev_database(load_settings().database.url):
        yield
        return

    base_url = DatabaseSettings().url
    server_url = make_url(base_url).set(database="postgres")
    try:
        probe = create_engine(server_url)
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        yield
        return

    sm = get_sessionmaker()
    seeded_ids: list[object] = []
    try:
        with sm() as session:
            rows = [
                ComponentThreshold(
                    subject_code=subject,
                    session_month=SessionMonth.may_june,
                    session_year=year,
                    paper_number=paper,
                    paper_variant=1,
                    max_mark=max_mark,
                    thresholds=thresholds,
                    verified=True,
                    source_url=source_url,
                )
                for subject, year, paper, max_mark, thresholds, source_url in BOUNDARY_FIXTURE_ROWS
            ]
            session.add_all(rows)
            session.commit()
            seeded_ids = [row.id for row in rows]
    except sa.exc.SQLAlchemyError:
        # `component_thresholds` not migrated yet, or some other setup gap --
        # leave the ambient database untouched and let downstream tests fail
        # or skip on their own, as they did before this fixture existed.
        yield
        return

    invalidate_reference_cache()
    try:
        yield
    finally:
        try:
            with sm() as session:
                session.execute(
                    sa.delete(ComponentThreshold).where(ComponentThreshold.id.in_(seeded_ids))
                )
                session.commit()
        except sa.exc.SQLAlchemyError:
            pass
        invalidate_reference_cache()


@pytest.fixture(autouse=True)
def _reset_structlog_after_each_test() -> Iterator[None]:
    """Undo any process-wide structlog configuration a test performs.

    `lemely.runtime.logging.configure_logging()` calls `structlog.configure(...,
    cache_logger_on_first_use=True)` and installs a bridge handler on the
    stdlib root logger. It is invoked for real (not mocked) by a lot more of
    this suite than its own tests: every CLI test that drives
    `lemely.app.cli.main` reaches the `cli()` click group's callback, which
    calls `configure_logging()` on *every single invocation*
    (`lemely/app/cli.py:184`) -- and that is dozens of test functions across
    `test_cli*.py`, `test_accuracy_harness.py`, `test_question_generation.py`,
    `test_vapid_keygen.py`, and `tests/eval/test_labeller_cli.py`.
    `tests/test_runtime_logging.py` and `tests/test_web_entrypoint.py` call it
    directly too.

    Once `cache_logger_on_first_use=True` is set, it is never reset by
    anyone -- and every subsequent real `configure_logging()` call builds a
    brand new `processors` list and replaces `structlog`'s global one with it
    (`structlog.configure(processors=[...])`, a *new* list object each time,
    not a mutation of the old one). Any module-level logger
    (`log = structlog.get_logger(__name__)`, e.g. `lemely/db/review_repo.py`)
    that has already been bound -- which happens the first time it is used
    while caching is on -- keeps a permanent reference to whichever processors
    list was live *at that moment*. A later, unrelated `configure_logging()`
    call elsewhere in the suite orphans that reference for good: the logger
    goes on using the old list forever, while
    `structlog.testing.capture_logs()` (used by this suite's `capture_logs()`
    tests) works by mutating *the current* global list in place. Once a
    logger's cached reference and the current global list are different
    objects, `capture_logs()` can mutate all it wants and that logger's output
    will never show up in the captured entries -- reproduced in isolation as:
    `configure_logging(); log.info(...)` (caches); `configure_logging()` again
    (orphans it); `with capture_logs(): log.info(...)` yields `[]`.

    This is exactly why `tests/test_web_review.py`'s crop-route tests
    (`test_crop_route_404s_for_an_item_whose_attempt_has_no_upload` and
    siblings) saw an empty captured-log list only when the full suite ran, and
    passed every time the file ran alone: alphabetically-earlier CLI tests (and
    `test_runtime_logging.py`/`test_web_entrypoint.py`) are what call
    `configure_logging()` for real before `lemely.db.review_repo`'s logger
    ever gets used, and it is *that* accumulated pollution -- not
    `test_web_entrypoint.py` alone -- that orphans it. Fixing only
    `test_web_entrypoint.py`'s own tests would leave the CLI tests free to
    keep doing the same thing to the next logger some other test's
    `capture_logs()` depends on. Resetting `structlog`'s global defaults after
    *every* test, regardless of which one touched them, is the only fix that
    covers all of these call sites at once without having to find, and keep
    finding, every place that calls `configure_logging()` for real.

    Restoring the stdlib root logger's handlers/level the same way
    `test_web_entrypoint.py`'s own `pristine_root_logger` fixture already does
    covers the other half of what `configure_logging()` mutates (it clears
    root's handlers and installs its own bridge handler), so nothing here is
    redundant with that fixture -- this one just makes the guarantee
    suite-wide instead of local to one file.
    """
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    try:
        yield
    finally:
        structlog.reset_defaults()
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)


@pytest.fixture
def migrated_sessionmaker() -> Iterator[sessionmaker[Session]]:
    """A throwaway Postgres database with `alembic upgrade head` applied.

    Distinct from the `pg_sessionmaker` fixtures in the router tests, which use
    `Base.metadata.create_all` and therefore never execute a migration's data
    steps. Anything asserting what a migration *inserted* needs this one.
    """
    import os as _os
    import uuid as _uuid

    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import sessionmaker

    from lemely.runtime.config import DatabaseSettings

    base_url = DatabaseSettings().url
    server_url = make_url(base_url).set(database="postgres")
    try:
        probe = create_engine(server_url)
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        pytest.skip("local Postgres not reachable")

    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    dbname = f"lemely_mig_{_uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    url = make_url(base_url).set(database=dbname)

    cfg = Config("alembic.ini")
    rendered_url = url.render_as_string(hide_password=False)
    cfg.set_main_option("sqlalchemy.url", rendered_url)
    # `lemely/db/migrations/env.py` deliberately re-derives the URL from
    # `load_settings().database.url` rather than trusting whatever
    # `alembic.ini`/the Config object carries, so that migrations run with the
    # same env > .env > lemely.toml > default precedence as the app
    # (`env.py`'s own docstring). That means the `sqlalchemy.url` set above is
    # never actually read — `command.upgrade` would silently migrate the real
    # dev database instead of this throwaway one. Route through the same
    # env-var Settings reads (`LEMELY_DATABASE__URL`) so `load_settings()`
    # resolves to the throwaway database too.
    previous_db_url = _os.environ.get("LEMELY_DATABASE__URL")
    _os.environ["LEMELY_DATABASE__URL"] = rendered_url
    try:
        command.upgrade(cfg, "head")
    finally:
        if previous_db_url is None:
            _os.environ.pop("LEMELY_DATABASE__URL", None)
        else:
            _os.environ["LEMELY_DATABASE__URL"] = previous_db_url

    engine = create_engine(url)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def migrated_sessionmaker_with_downgrade() -> Iterator[
    tuple[sessionmaker[Session], Callable[[str], None]]
]:
    """Like `migrated_sessionmaker`, but also yields a callable to downgrade.

    For proving what a migration's `downgrade()` does to *data*, not just
    schema — `migrated_sessionmaker` alone has no way to seed rows before a
    downgrade runs. The callable takes a target revision (e.g. the previous
    migration's id) and runs `alembic downgrade` against the same throwaway
    database `migrated_sessionmaker` already migrated to head.
    """
    import os as _os
    import uuid as _uuid

    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import sessionmaker

    from lemely.runtime.config import DatabaseSettings

    base_url = DatabaseSettings().url
    server_url = make_url(base_url).set(database="postgres")
    try:
        probe = create_engine(server_url)
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        pytest.skip("local Postgres not reachable")

    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    dbname = f"lemely_mig_{_uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    url = make_url(base_url).set(database=dbname)

    cfg = Config("alembic.ini")
    rendered_url = url.render_as_string(hide_password=False)
    cfg.set_main_option("sqlalchemy.url", rendered_url)

    previous_db_url = _os.environ.get("LEMELY_DATABASE__URL")
    _os.environ["LEMELY_DATABASE__URL"] = rendered_url
    try:
        command.upgrade(cfg, "head")

        def downgrade_to(revision: str) -> None:
            command.downgrade(cfg, revision)

        engine = create_engine(url)
        try:
            yield sessionmaker(bind=engine, expire_on_commit=False, future=True), downgrade_to
        finally:
            engine.dispose()
    finally:
        if previous_db_url is None:
            _os.environ.pop("LEMELY_DATABASE__URL", None)
        else:
            _os.environ["LEMELY_DATABASE__URL"] = previous_db_url
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def worker_app_factory(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., TestClient]]:
    """Build the app as the API service (``worker=False``) or the worker (``worker=True``).

    ``backend_routes=True`` also mounts the backend-service task routes (flashcards, sweep).

    Mounting is decided inside ``create_app()``, so the env is set and the cached settings
    cleared before each build.
    """
    from fastapi.testclient import TestClient

    from lemely.web.app import create_app
    from lemely.web.deps import get_settings

    def build(*, worker: bool, secret: str | None, backend_routes: bool = False) -> TestClient:
        monkeypatch.setenv("LEMELY_TASKS__SERVE_WORKER_ROUTES", "true" if worker else "false")
        monkeypatch.setenv("LEMELY_TASKS__SERVE_TASK_ROUTES", "true" if backend_routes else "false")
        if secret is None:
            monkeypatch.delenv("LEMELY_TASKS__SECRET", raising=False)
        else:
            monkeypatch.setenv("LEMELY_TASKS__SECRET", secret)
        get_settings.cache_clear()
        return TestClient(create_app())

    yield build
    get_settings.cache_clear()
