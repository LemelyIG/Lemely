"""FastAPI application factory for the Lemely web backend.

:func:`create_app` wires the portal routers (meta, auth, teacher, student,
school), all mounted under ``/api``. Portal workers extend ``routers/teacher.py``
and ``routers/student.py`` in place — this factory never needs to change when new
endpoints are added.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from lemely import __version__
from lemely.db.session import get_sessionmaker
from lemely.io.model_table import configured_models
from lemely.reference_admin.limits import CHUNK_MAX_BYTES
from lemely.runtime.config import (
    anthropic_key_missing_tags,
    jwt_secret_problem,
    log_marking_flags,
)
from lemely.runtime.errors import AccessRestrictedError, EmptyGradeBoundaryStoreError
from lemely.web.deps import access_restricted_detail, get_settings, get_sweeper
from lemely.web.edge import BodyLimitMiddleware
from lemely.web.llm_price_refresh import (
    install_stale_refresh,
    refresh_prices,
    uninstall_stale_refresh,
)
from lemely.web.routers import (
    access,
    admin,
    admin_automations,
    admin_billing,
    admin_billing_customers,
    admin_billing_health,
    admin_billing_margin,
    admin_billing_payments,
    admin_billing_settings,
    admin_corpus,
    admin_marking,
    admin_missing_pages,
    admin_reference,
    admin_release,
    admin_tutor_sanctions,
    admin_tutoring_moderation,
    admin_tutoring_reports,
    admin_tutors,
    admin_waitlist,
    announcements,
    auth,
    billing,
    class_exams,
    classes,
    client_errors,
    contact,
    email_unsubscribe,
    exam_calendar,
    flashcards,
    friends,
    internal_automations,
    internal_jobs,
    internal_tasks,
    invites,
    leaderboard,
    marking,
    me,
    meta,
    missing_pages,
    notifications,
    paper_result,
    parent,
    parent_bookings,
    parent_tutor_access,
    paymob_webhooks,
    placement,
    practice,
    practice_hub,
    practice_run,
    quiz,
    reference,
    review,
    school,
    student,
    student_announcements,
    student_bookings,
    student_classes,
    student_deletion,
    student_home,
    student_reviews,
    student_self_review,
    student_tutor_access,
    student_tutoring_settings,
    study_plan,
    teacher,
    teacher_team,
    tutor_bookings,
    tutor_evidence,
    tutor_preview,
    tutor_profile,
    tutor_reviews,
    tutor_students,
    tutoring_blocks,
    tutoring_booking,
    tutoring_directory,
    tutoring_outcomes,
    tutoring_public,
    tutoring_reports,
    tutoring_reviews,
    usage,
    waitlist,
    widget,
    xp,
)
from lemely.web.scheduled_notifications import run_sweeper
from lemely.web.settings_errors import SETTINGS_ERROR_CODES, settings_unavailable_handler
from lemely.web.tasks import missing_cloud_settings
from lemely.web.tutoring_email import MOCK_WARNING, email_delivery_mode
from lemely.web.usage import (
    UsageBlocked,
    UsageUnavailable,
    usage_blocked_handler,
    usage_unavailable_handler,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator, Sequence

    from starlette.routing import BaseRoute

log = logging.getLogger(__name__)

_TUTORING_PATH = re.compile(r"/tutor(s|ing)?(/|$)")


def _tutoring_routes_mounted(app: FastAPI) -> bool:
    """True when any route of ``app`` is a tutoring route.

    ``include_router`` wraps a router in an object that exposes it as
    ``original_router``, so ``app.routes`` alone does not list the tutoring paths.
    """

    def walk(routes: Sequence[BaseRoute]) -> Iterator[str]:
        for route in routes:
            inner = getattr(route, "original_router", None)
            if inner is not None:
                yield from walk(inner.routes)
            else:
                yield getattr(route, "path", "")

    return any(_TUTORING_PATH.search(path) for path in walk(app.routes))


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Start the notification sweeper on startup and stop it on shutdown (spec §4).

    One asyncio task for the process. It is not started when
    ``settings.notifications.sweeper_enabled`` is false — the suite sets that
    so no test races a background task — and the settings are read here, at
    startup, rather than at import so a test can change the env and rebuild
    the app. Shutdown sets the stop event and waits for the loop to return:
    a pass in flight finishes (its rows are locked in its own transaction),
    the loop sees the event, and the task exits. Starlette runs this only
    inside ``with TestClient(app)`` / a real server, never for a bare
    ``TestClient(app)``, which is why every pre-existing test is unaffected.
    """
    settings = get_settings()
    # A test-mode Paymob key under ``expect_live`` stops the app here (a plain error, no
    # credentials in it); a public/secret mode mismatch only alerts, and checkout answers 503.
    settings.paymob.require_live_keys()
    settings.paymob.log_key_mode_mismatch()
    if os.environ.get("K_SERVICE"):
        problem = jwt_secret_problem(settings.supabase.jwt_secret.get_secret_value())
        if problem is not None:
            raise RuntimeError(f"LEMELY_SUPABASE__JWT_SECRET: {problem}; refusing to start.")
    log_marking_flags(settings.grading.marking_options())
    if (
        settings.access.restricted
        and os.environ.get("K_SERVICE")
        and email_delivery_mode(settings) == "mock"
    ):
        # Mock email hands verification links back in API responses; while the gate is the only
        # thing keeping strangers out, a deployed service must send real mail or not start.
        raise RuntimeError(
            "[access] allowed_email_domains is set on a deployed service but no email provider "
            "is configured (LEMELY_EMAIL__API_KEY): refusing to start."
        )
    if email_delivery_mode(settings) == "mock" and _tutoring_routes_mounted(_app):
        log.warning(MOCK_WARNING)
    # The same model table `lemely doctor` checks: every configured claude- model.
    missing_claude = anthropic_key_missing_tags(settings, configured_models(settings))
    if missing_claude:
        log.error(
            "ANTHROPIC_API_KEY is not set but task tag(s) %s use a claude- model; "
            "those calls will fail until it is configured",
            ", ".join(missing_claude),
        )
    # UD13-D: the admin AI price overrides are installed before the first call is priced; a failure
    # is logged and the code and config prices apply until a later refresh succeeds. From here on
    # a price read that finds them a minute old refreshes them, so this instance follows admin
    # writes even when Cloud Scheduler sends its sweeps to another one.
    install_stale_refresh(get_sessionmaker(settings))
    with contextlib.suppress(Exception):
        await asyncio.to_thread(refresh_prices, get_sessionmaker(settings))
    if os.environ.get("K_SERVICE") and settings.tasks.backend == "inline":
        # Each switch routes marking to a queue that does not exist here: refuse at boot, not on
        # the first request that would find nowhere to enqueue.
        for flag in ("marking_via_tasks", "student_marking_via_tasks"):
            if getattr(settings.tasks, flag):
                raise RuntimeError(
                    f"[tasks] {flag} needs backend=cloud on a deployed service: refusing to start."
                )
    if settings.tasks.backend == "cloud":
        # Fail at boot, not on the first marking request, when the deploy is misconfigured.
        missing_tasks = missing_cloud_settings(settings.tasks)
        if missing_tasks:
            raise RuntimeError(
                f"[tasks] backend=cloud needs: {', '.join(missing_tasks)}: refusing to start."
            )
    if settings.tasks.serve_worker_routes or settings.tasks.serve_task_routes:
        log.info("worker routes mounted: serving /api/internal/tasks/*")
    stop = asyncio.Event()
    task: asyncio.Task[None] | None = None
    # The worker never sweeps: the API service already does, and two would race. With
    # backend=cloud and the task routes served, the sweep is a self-rescheduling Cloud Task
    # (POST /sweep), not this loop; a cloud backend without the route keeps the loop.
    if (
        settings.notifications.sweeper_enabled
        and not settings.tasks.serve_worker_routes
        and not (settings.tasks.backend == "cloud" and settings.tasks.serve_task_routes)
    ):
        task = asyncio.create_task(
            run_sweeper(
                get_sweeper(),
                poll_seconds=settings.notifications.sweep_poll_seconds,
                stop=stop,
            ),
            name="notification-sweeper",
        )
        log.info(
            "notification sweeper started (every %ss)", settings.notifications.sweep_poll_seconds
        )
    try:
        yield
    finally:
        uninstall_stale_refresh()
        if task is not None:
            stop.set()
            await task


def create_app() -> FastAPI:
    """Build and return the configured FastAPI application.

    Includes the meta/health router, the auth router, and the (initially empty)
    teacher and student portal routers so portal workers never edit this module.
    """
    app = FastAPI(
        title="Lemely API",
        description="Backend for the Lemely Teacher and Student portals.",
        # Sourced from the installed package metadata, never hand-edited: a
        # literal here silently drifts from pyproject.toml (it sat at 0.1.0
        # through five phases). An editable install needs `pip install -e .`
        # after a version bump before this reports the new number.
        version=__version__,
        lifespan=_lifespan,
    )
    # Body-size cap for the public waitlist writes, enforced while the body is read.
    app.add_middleware(
        BodyLimitMiddleware,
        limit=waitlist.MAX_BODY_BYTES,
        paths=waitlist.BODY_LIMITED_PATHS | email_unsubscribe.BODY_LIMITED_PATHS,
        methods=frozenset({"POST", "PATCH"}),
    )
    # A release chunk is capped before FastAPI or the route reads it (the route caps it too).
    app.add_middleware(
        BodyLimitMiddleware,
        limit=CHUNK_MAX_BYTES,
        path_pattern=admin_release.CHUNK_PATH,
        methods=frozenset({"PUT"}),
    )
    app.include_router(meta.router)
    app.include_router(access.router)
    app.include_router(reference.router)
    app.include_router(client_errors.router)
    app.include_router(contact.router)
    app.include_router(waitlist.router)
    app.include_router(email_unsubscribe.router)
    app.include_router(admin_waitlist.router)
    app.include_router(internal_jobs.router)
    app.include_router(admin_missing_pages.router)
    app.include_router(missing_pages.router)
    app.include_router(auth.router)
    app.include_router(teacher.router)
    app.include_router(classes.router)
    app.include_router(class_exams.router)
    app.include_router(review.router)
    app.include_router(quiz.router)
    app.include_router(quiz.student_router)
    app.include_router(placement.router)
    app.include_router(practice.router)
    app.include_router(practice_run.router)
    app.include_router(practice_hub.router)
    app.include_router(flashcards.router)
    app.include_router(flashcards.worker_router)
    app.include_router(study_plan.router)
    app.include_router(leaderboard.router)
    app.include_router(xp.router)
    app.include_router(friends.router)
    app.include_router(student_announcements.router)
    app.include_router(student_classes.router)
    app.include_router(student_self_review.router)
    app.include_router(student_deletion.router)
    app.include_router(exam_calendar.router)
    app.include_router(notifications.router)
    app.include_router(student.router)
    app.include_router(marking.router)
    app.include_router(student_home.router)
    app.include_router(school.router)
    app.include_router(admin.router)
    app.include_router(admin_billing.router)
    app.include_router(admin_billing_customers.router)
    app.include_router(admin_billing_health.router)
    app.include_router(admin_billing_margin.router)
    app.include_router(admin_billing_payments.router)
    app.include_router(admin_billing_settings.router)
    app.include_router(admin_marking.router)
    app.include_router(invites.router)
    app.include_router(teacher_team.router)
    app.include_router(parent.router)
    app.include_router(me.router)
    app.include_router(announcements.router)
    app.include_router(widget.router)
    app.include_router(tutoring_public.router)
    app.include_router(tutoring_directory.router)
    app.include_router(tutor_profile.router)
    app.include_router(tutor_evidence.router)
    app.include_router(admin_tutors.router)
    app.include_router(tutoring_reviews.router)
    app.include_router(student_reviews.router)
    app.include_router(tutor_reviews.router)
    app.include_router(admin_tutoring_moderation.router)
    app.include_router(student_tutor_access.router)
    app.include_router(tutor_students.router)
    app.include_router(tutoring_booking.router)
    app.include_router(student_bookings.router)
    app.include_router(parent_bookings.router)
    app.include_router(tutor_bookings.router)
    app.include_router(tutoring_outcomes.router)
    app.include_router(tutor_preview.router)
    app.include_router(student_tutoring_settings.router)
    app.include_router(parent_tutor_access.router)
    app.include_router(tutoring_blocks.router)
    app.include_router(admin_tutor_sanctions.router)
    app.include_router(tutoring_reports.router)
    app.include_router(admin_tutoring_reports.router)
    app.include_router(billing.router)
    app.include_router(paymob_webhooks.router)
    app.include_router(usage.router)
    # Paymob billing Phase 06: a settled metered job may queue an auto top-up, and a settled
    # upgrade or seat purchase pushes the new renewal amount (both idempotent across apps).
    from lemely.web.deps_billing import auto_topup_post_settle, register_billing_amount_pusher
    from lemely.web.usage import register_post_settle_hook

    register_post_settle_hook(auto_topup_post_settle)
    register_billing_amount_pusher()
    # Billing spec §5.7: a blocked metered action is a top-level 402 body, not `detail`.
    app.add_exception_handler(UsageBlocked, usage_blocked_handler)
    # A ledger outage that stopped metered work before it started: 503 + Retry-After.
    app.add_exception_handler(UsageUnavailable, usage_unavailable_handler)
    # UD-13: a missing ``billing_settings`` row is a retryable 503 with a code, never a bare 500.
    for settings_error in SETTINGS_ERROR_CODES:
        app.add_exception_handler(settings_error, settings_unavailable_handler)
    tasks_settings = get_settings().tasks
    if tasks_settings.serve_worker_routes:
        app.include_router(internal_tasks.worker_router)
    if tasks_settings.serve_task_routes:
        app.include_router(internal_tasks.backend_router)
    app.include_router(internal_automations.router)
    app.include_router(paper_result.router)
    app.include_router(admin_corpus.router)
    app.include_router(admin_release.router)
    app.include_router(admin_reference.router)
    app.include_router(admin_automations.router)

    @app.exception_handler(AccessRestrictedError)
    async def _access_restricted(_request: Request, exc: AccessRestrictedError) -> JSONResponse:
        """Answer 403 ``access_restricted`` wherever the auth service refuses an address.

        Raised by :class:`~lemely.auth.service.AuthService` on signup, login, refresh and the
        parent code flows, including when a seat or invite creator reaches it. It is not an
        ``AuthError``, so no route's own 400/401 mapping can swallow it. Same body shape as
        the dependency's refusal (``{"detail": {"code": ..., "reason": ...}}``).
        """
        return JSONResponse(
            status_code=403, content={"detail": access_restricted_detail(exc.reason)}
        )

    @app.exception_handler(EmptyGradeBoundaryStoreError)
    async def _thresholds_not_ingested(
        _request: Request, exc: EmptyGradeBoundaryStoreError
    ) -> JSONResponse:
        """Answer 503, not 500, when the threshold table has never been ingested.

        Every grading surface builds a ``GradeBoundaryStore`` of its own
        (``routers/student.py``, ``routers/parent.py``, ``db/review_repo.py``,
        ``web/services/grading.py``), so this is handled once here rather than
        at each of those call sites. Refusing is the intended behaviour — a
        boundary the exam board never published is not a grade — but a bare 500
        told an operator only that something threw. The cause is a deployed
        environment where ``alembic upgrade head`` ran and
        ``scripts/ingest_thresholds.py`` did not, which is unavailability.

        The exception is repr'd into the message rather than left to
        ``exc_info``: the stdlib-to-structlog bridge in
        ``lemely.runtime.logging`` forwards only ``record.getMessage()``, so a
        deployed log would otherwise carry no cause at all (same reason as
        ``routers/meta.py``'s health record).
        """
        logging.getLogger(__name__).error("grade thresholds are not ingested: %r", exc)
        return JSONResponse(
            status_code=503,
            content={
                "detail": (
                    "Grade boundaries are not available: this database has no verified "
                    "component_thresholds rows. Run `python scripts/ingest_thresholds.py` "
                    "against it."
                )
            },
        )

    return app


__all__ = ["create_app"]
