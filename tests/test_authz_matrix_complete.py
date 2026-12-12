"""Exhaustive, generated authorization matrix over **every** route (P6.3).

``tests/test_authz_matrix.py`` (P1.6) proves the RBAC guarantee on a *hand-listed*
spread of routes. That list stopped growing at Phase 3: the Phase-4 and Phase-5
routers (flashcards, friends, leaderboard, xp, notifications, practice, placement,
announcements, exam calendar, parent portal) are almost entirely absent from it,
and nothing made adding a route fail a test. This file closes that hole, and is
the file MISSION §4's Phase-6 "authz matrix re-verified" criterion is measured on.

Three properties, in increasing strength:

1. :func:`test_every_route_is_declared` — the app's route set and ``EXPECTED``'s
   key set are **equal**. A new route with no entry fails; a deleted route with a
   stale entry fails. This is the drift gate the hand-listed matrix never had.
2. :func:`test_declared_guard_matches_the_wired_guard` — the guard declared here
   equals the guard actually wired into the route's dependency tree, read out of
   the ``require_role`` closure. Catches a route that keeps its entry but quietly
   loses or widens its guard.
3. The behavioural pair — every non-public route answers **401** to an
   unauthenticated caller, and every role-gated route answers **403** to each of
   the five platform roles it does not name. These issue real requests and are
   the actual proof; 1 and 2 only guarantee they are asked about every route.

**On the provenance of EXPECTED, stated plainly:** its rows were seeded from the
wired guards and then reviewed against MISSION §1/§3's role model, not derived
independently. So property 2 is a *freeze* of a reviewed state, not an
independent check of it — its value is that any later change must be made twice,
deliberately. Properties 1 and 3 are independent of how the table was produced.

The 403 sweep never reaches a handler: ``require_role`` raises before any service
or session dependency resolves, so this file needs no database.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from lemely.auth.tokens import mint_access_token
from lemely.db.models.enums import Role
from lemely.runtime.config import Settings
from lemely.web import create_app
from lemely.web.deps import AuthContext, get_auth_context, get_settings

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI
    from fastapi.dependencies.models import Dependant

# Guard vocabulary. ``PUBLIC`` means no authentication at all; ``AUTH_ANY`` means
# authenticated but deliberately role-agnostic (the /api/me and notification
# surfaces every signed-in role shares).
PUBLIC = "PUBLIC"
AUTH_ANY = "AUTH_ANY"
STUDENT = frozenset({"student"})
PARENT = frozenset({"parent"})
TEACHER = frozenset({"teacher"})
SCHOOL_ADMIN = frozenset({"school_admin"})
PLATFORM_ADMIN = frozenset({"platform_admin"})
TEACHER_OR_SCHOOL_ADMIN = frozenset({"teacher", "school_admin"})
STAFF = frozenset({"teacher", "school_admin", "platform_admin"})
# Marking progress (redesign L6): the student who owns the upload, or staff who can see
# the teacher paper. Ownership and DS11 visibility are object-level (a foreign id is a 404).
STUDENT_OR_STAFF = frozenset({"student", "teacher", "school_admin", "platform_admin"})
# Tutoring (docs/tutoring/SPEC.md §c.1): decision-log row 10, parents browse and
# book for a linked child.
STUDENT_OR_PARENT = frozenset({"student", "parent"})
# Tutoring blocks B1-B3 (SPEC §c.1): a student or a tutor blocks the other side;
# parents hold no blocks (O-18).
STUDENT_OR_TEACHER = frozenset({"student", "teacher"})
# Tutoring report R1 (SPEC §c.1): every party to a tutoring session may report;
# no verified-email gate (SC-15 exception), and no admin role files reports.
TUTORING_PARTY = frozenset({"student", "parent", "teacher"})

ALL_ROLES = frozenset(role.value for role in Role)

# (method, path) → the guard that route must carry. Reviewed, not inferred.
EXPECTED: dict[tuple[str, str], str | frozenset[str]] = {
    # ── TEACHER (40) ────────────────────
    # Billing phase 06: only a teacher holds seats, and only the paying teacher acts on them
    # (404 for any other teacher; the acting-teacher header is never read).
    ("POST", "/api/billing/subscriptions/{subscription_id}/seats/quote"): TEACHER,
    ("POST", "/api/billing/subscriptions/{subscription_id}/seats"): TEACHER,
    ("PUT", "/api/billing/subscriptions/{subscription_id}/seats/pending"): TEACHER,
    ("POST", "/api/classes"): TEACHER,
    ("DELETE", "/api/classes/{class_id}"): TEACHER,
    ("PATCH", "/api/classes/{class_id}"): TEACHER,
    # Paymob billing Phase 03 (spec §2.2, §2.3, §7): the teacher-team router. Lead
    # teacher only, acting on the caller's own team; an assistant never reaches
    # another teacher's seats, caps or assistants through it (row-level proof:
    # tests/test_web_teacher_team.py). Redeeming an assistant invite needs a
    # teacher account, hence TEACHER on that route too.
    ("GET", "/api/teacher/team/seats"): TEACHER,
    ("GET", "/api/teacher/team/capacity"): TEACHER,
    ("PUT", "/api/teacher/team/seats/{member_id}/scope"): TEACHER,
    ("DELETE", "/api/teacher/team/seats/{member_id}"): TEACHER,
    ("PUT", "/api/teacher/team/members/{member_id}/cap"): TEACHER,
    ("GET", "/api/teacher/team/assistants"): TEACHER,
    ("POST", "/api/teacher/team/assistants/invites"): TEACHER,
    ("GET", "/api/teacher/team/invites"): TEACHER,
    ("DELETE", "/api/teacher/team/invites/{invite_id}"): TEACHER,
    ("POST", "/api/teacher/team/assistants/redeem"): TEACHER,
    ("PATCH", "/api/teacher/team/assistants/{member_id}"): TEACHER,
    ("DELETE", "/api/teacher/team/assistants/{member_id}"): TEACHER,
    ("GET", "/api/teacher/team/memberships"): TEACHER,
    # Tutoring T1-T5 (SPEC §c.1). ADR-T01: role half only; "owns a tutor
    # profile" is object-level (tests/test_web_tutor.py,
    # tests/test_web_tutoring_authz_profiles.py), invisible to this sweep.
    ("GET", "/api/tutor/profile"): TEACHER,
    ("POST", "/api/tutor/profile"): TEACHER,
    ("PATCH", "/api/tutor/profile"): TEACHER,
    ("POST", "/api/tutor/profile/submit"): TEACHER,
    ("PUT", "/api/tutor/profile/availability"): TEACHER,
    # Tutoring T6-T7 (SPEC §c.1): evidence is scoped to the caller's profile (O20).
    ("POST", "/api/tutor/profile/evidence"): TEACHER,
    ("DELETE", "/api/tutor/profile/evidence/{evidence_id}"): TEACHER,
    # Tutoring T18, T21 (SPEC §c.1): role half only; the own-profile rule is
    # object-level (tests/test_web_tutoring_authz_reviews.py).
    ("POST", "/api/tutor/reviews/{review_id}/reply"): TEACHER,
    ("GET", "/api/tutor/reviews"): TEACHER,
    # Tutoring T19, T20 (SPEC §c.1): grant-gated and audit-logged on every read
    # (ADR-T02); school_admin and platform_admin are denied by the guard, so there
    # is no admin path to granted data. The grant rule is object-level
    # (tests/test_web_tutoring_authz_grants.py).
    ("GET", "/api/tutor/students"): TEACHER,
    ("GET", "/api/tutor/students/{student_id}"): TEACHER,
    # Tutoring T8 (SPEC §c.1): the caller's own profile as students see it; outcomes
    # only while listed or in review (tests/test_web_tutoring_outcomes.py).
    ("GET", "/api/tutor/profile/preview"): TEACHER,
    # Tutoring T9-T17 (SPEC §c.1): role half only; the own-booking rule (O4), the
    # notes table (O9) and the suspended/closed refusal are object-level
    # (tests/test_web_tutoring_authz_bookings_tutor.py).
    ("GET", "/api/tutor/bookings"): TEACHER,
    ("GET", "/api/tutor/bookings/{booking_id}"): TEACHER,
    ("POST", "/api/tutor/bookings/{booking_id}/accept"): TEACHER,
    ("POST", "/api/tutor/bookings/{booking_id}/decline"): TEACHER,
    ("POST", "/api/tutor/bookings/{booking_id}/cancel"): TEACHER,
    ("POST", "/api/tutor/bookings/{booking_id}/complete"): TEACHER,
    ("POST", "/api/tutor/bookings/{booking_id}/no-show"): TEACHER,
    ("GET", "/api/tutor/bookings/{booking_id}/notes"): TEACHER,
    ("POST", "/api/tutor/bookings/{booking_id}/notes"): TEACHER,
    # ── SCHOOL_ADMIN (8) ────────────────────
    ("GET", "/api/school/seats"): SCHOOL_ADMIN,
    ("POST", "/api/school/seats/invite"): SCHOOL_ADMIN,
    ("POST", "/api/school/seats/{seat_id}/revoke"): SCHOOL_ADMIN,
    # D7.3/spec §1.2: mints a redeemable seat invite code (the alternative to
    # `invite_student` above, which creates the account outright). Same
    # school_admin-only guard, same reason - a seat is a school_admin's to
    # give out, not a teacher's.
    ("POST", "/api/school/seats/invite-code"): SCHOOL_ADMIN,
    # P4.7 (UI spec K-01/K-03). Same router, so the same guard by construction —
    # but declared individually here on purpose: property 2 is a freeze, and a
    # route inheriting a guard it should not have is exactly what a
    # router-level `dependencies=[...]` makes easy to miss.
    ("GET", "/api/school/overview"): SCHOOL_ADMIN,
    ("GET", "/api/school/teachers"): SCHOOL_ADMIN,
    ("POST", "/api/school/teachers/invite"): SCHOOL_ADMIN,
    ("POST", "/api/school/teachers/{teacher_id}/remove"): SCHOOL_ADMIN,
    # ── PLATFORM_ADMIN ────────────────────
    # P4.7 (UI spec X-01/X-02/X-03), and the first routes in the product gated
    # to this role. Note what the 403 sweep below therefore proves here: a
    # `school_admin` is denied every one of them. There is no super-role, and
    # the platform console is a different door rather than a wider one
    # (D1.6/D1.10).
    ("GET", "/api/admin/overview"): PLATFORM_ADMIN,
    # Admin console re-auth. Also needs the stored role, which is row-level
    # (tests/test_reauth.py) and invisible to this sweep.
    ("POST", "/api/auth/reauth"): PLATFORM_ADMIN,
    ("GET", "/api/admin/activations"): PLATFORM_ADMIN,
    ("POST", "/api/admin/activations/{subscription_id}/activate"): PLATFORM_ADMIN,
    ("POST", "/api/admin/activations/{subscription_id}/reject"): PLATFORM_ADMIN,
    ("GET", "/api/admin/quiz-submissions/attention"): PLATFORM_ADMIN,
    ("POST", "/api/admin/quiz-submissions/{submission_id}/retry-marking"): PLATFORM_ADMIN,
    ("GET", "/api/admin/pipeline"): PLATFORM_ADMIN,
    # D7.8 / spec §1.1: the account graph's missing first link — before these,
    # no production path created a `School` row or a `school_admin` account.
    # `school_admin` is denied here for the same reason it is denied every
    # other PLATFORM_ADMIN route above: a school_admin administers a school,
    # they do not mint one (Task 12's own boundary test for this route).
    ("GET", "/api/admin/schools"): PLATFORM_ADMIN,
    ("POST", "/api/admin/schools"): PLATFORM_ADMIN,
    ("PATCH", "/api/admin/schools/{school_id}"): PLATFORM_ADMIN,
    ("POST", "/api/admin/schools/{school_id}/admins"): PLATFORM_ADMIN,
    # Tutoring A1-A4 (SPEC §c.1): A2 alone issues logged evidence URLs (SC-22, SC-23).
    ("GET", "/api/admin/tutors"): PLATFORM_ADMIN,
    ("GET", "/api/admin/tutors/{tutor_id}"): PLATFORM_ADMIN,
    ("POST", "/api/admin/tutors/{tutor_id}/approve"): PLATFORM_ADMIN,
    ("POST", "/api/admin/tutors/{tutor_id}/reject"): PLATFORM_ADMIN,
    # Tutoring A5, A12 (SPEC §c.1): suspend and close, each one transaction with its
    # sweep (grants, future sessions, school-less enrolments; SPEC §a.3).
    ("POST", "/api/admin/tutors/{tutor_id}/suspend"): PLATFORM_ADMIN,
    ("POST", "/api/admin/tutors/{tutor_id}/close"): PLATFORM_ADMIN,
    # Tutoring A9-A11 (SPEC §c.1): the report queue, detail and resolution. A10 is the
    # only admin path to notes, each view logged (O15, SC-23).
    # Landing-page waitlist queue: list, CSV export, one applicant, status/note edit.
    # Phone numbers are readable here and nowhere else.
    ("GET", "/api/admin/waitlist"): PLATFORM_ADMIN,
    ("GET", "/api/admin/waitlist/export.csv"): PLATFORM_ADMIN,
    ("GET", "/api/admin/waitlist/{applicant_id}"): PLATFORM_ADMIN,
    ("PATCH", "/api/admin/waitlist/{applicant_id}"): PLATFORM_ADMIN,
    ("GET", "/api/admin/tutoring/reports"): PLATFORM_ADMIN,
    ("GET", "/api/admin/tutoring/reports/{report_id}"): PLATFORM_ADMIN,
    ("POST", "/api/admin/tutoring/reports/{report_id}/resolve"): PLATFORM_ADMIN,
    # Tutoring A6-A8 (SPEC §c.1): the review and reply moderation queue.
    ("GET", "/api/admin/tutoring/moderation"): PLATFORM_ADMIN,
    ("POST", "/api/admin/tutoring/reviews/{review_id}/moderate"): PLATFORM_ADMIN,
    ("POST", "/api/admin/tutoring/replies/{reply_id}/moderate"): PLATFORM_ADMIN,
    # Admin billing (Phase 07, spec §8): one router gated to platform_admin; every write is
    # audited in the same transaction (tests/test_admin_billing_*.py).
    ("GET", "/api/admin/billing/catalogue"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/tiers"): PLATFORM_ADMIN,
    ("PUT", "/api/admin/billing/tiers/{plan_tier_id}"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/tiers/{plan_tier_id}/sync"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/packs"): PLATFORM_ADMIN,
    ("PUT", "/api/admin/billing/packs/{credit_pack_id}"): PLATFORM_ADMIN,
    ("GET", "/api/admin/billing/packs/{credit_pack_id}/price-impact"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/rates"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/estimators"): PLATFORM_ADMIN,
    ("PUT", "/api/admin/billing/free-allowances"): PLATFORM_ADMIN,
    ("GET", "/api/admin/billing/customers"): PLATFORM_ADMIN,
    ("GET", "/api/admin/billing/customers/{user_id}"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/customers/{user_id}/grant"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/customers/{user_id}/adjust"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/customers/{user_id}/forgive-debt"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/customers/{user_id}/manual-activation"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/extend"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/subscriptions/{subscription_id}/cancel"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/payments/{payment_id}/refund"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/payments/{payment_id}/void"): PLATFORM_ADMIN,
    ("GET", "/api/admin/billing/payments"): PLATFORM_ADMIN,
    ("GET", "/api/admin/billing/problems"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/payments/{payment_id}/reconcile"): PLATFORM_ADMIN,
    ("GET", "/api/admin/billing/health"): PLATFORM_ADMIN,
    ("GET", "/api/admin/billing/margin"): PLATFORM_ADMIN,
    ("GET", "/api/admin/billing/settings"): PLATFORM_ADMIN,
    ("PUT", "/api/admin/billing/settings"): PLATFORM_ADMIN,
    ("GET", "/api/admin/billing/credit-rates"): PLATFORM_ADMIN,
    ("PUT", "/api/admin/billing/credit-rates/{currency}"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/credit-rates/{currency}/clear"): PLATFORM_ADMIN,
    ("GET", "/api/admin/billing/llm-prices"): PLATFORM_ADMIN,
    ("PUT", "/api/admin/billing/llm-prices/{model}"): PLATFORM_ADMIN,
    ("POST", "/api/admin/billing/llm-prices/{model}/clear"): PLATFORM_ADMIN,
    # Corpus files (writes also need staging: require_reference_writes).
    ("GET", "/api/admin/reference/corpus_files/{sha256}/link"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/corpus_files/uploads"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/corpus_files/uploads/{upload_id}/finalize"): PLATFORM_ADMIN,
    ("PUT", "/api/admin/reference/corpus_files/uploads/{upload_id}/content"): PLATFORM_ADMIN,
    # Reference console (writes and the draft list also need staging).
    ("GET", "/api/admin/reference/summary"): PLATFORM_ADMIN,
    ("GET", "/api/admin/reference/drafts"): PLATFORM_ADMIN,
    ("DELETE", "/api/admin/reference/drafts/{draft_id}"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/publish"): PLATFORM_ADMIN,
    ("GET", "/api/admin/reference/changesets"): PLATFORM_ADMIN,
    ("GET", "/api/admin/reference/changesets/{changeset_id}"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/changesets/{changeset_id}/rollback"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/changesets/{changeset_id}/rollback/preview"): PLATFORM_ADMIN,
    # Releases (phase 3): staging serves the bundle, production the transfer; commit and
    # production rollback also need elevation, which tests/test_web_admin_release.py proves.
    ("POST", "/api/admin/reference/release/bundles"): PLATFORM_ADMIN,
    ("GET", "/api/admin/reference/release/bundles/{bundle_id}/chunks/{dataset}/{seq}"): (
        PLATFORM_ADMIN
    ),
    ("POST", "/api/admin/reference/release/bundles/{bundle_id}/links"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/release/transfers"): PLATFORM_ADMIN,
    ("GET", "/api/admin/reference/release/transfers/{transfer_id}"): PLATFORM_ADMIN,
    ("DELETE", "/api/admin/reference/release/transfers/{transfer_id}"): PLATFORM_ADMIN,
    ("PUT", "/api/admin/reference/release/transfers/{transfer_id}/chunks/{dataset}/{seq}"): (
        PLATFORM_ADMIN
    ),
    ("POST", "/api/admin/reference/release/transfers/{transfer_id}/files"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/release/transfers/{transfer_id}/preview"): PLATFORM_ADMIN,
    ("GET", "/api/admin/reference/release/transfers/{transfer_id}/rows"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/release/transfers/{transfer_id}/commit"): PLATFORM_ADMIN,
    # Anomalies (phase 4): read on both sides; marking expected also needs staging.
    ("GET", "/api/admin/reference/anomalies"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/anomalies/ack"): PLATFORM_ADMIN,
    ("DELETE", "/api/admin/reference/anomalies/ack/{ack_id}"): PLATFORM_ADMIN,
    # Automations and alerts (phase 4): every route also needs staging (require_reference_writes).
    ("GET", "/api/admin/automations"): PLATFORM_ADMIN,
    ("GET", "/api/admin/automations/runs/{run_id}"): PLATFORM_ADMIN,
    ("PATCH", "/api/admin/automations/{job_id}"): PLATFORM_ADMIN,
    ("POST", "/api/admin/automations/{job_id}/run"): PLATFORM_ADMIN,
    ("GET", "/api/admin/alerts"): PLATFORM_ADMIN,
    ("POST", "/api/admin/alerts/{alert_id}/resolve"): PLATFORM_ADMIN,
    ("GET", "/api/admin/reference/{dataset}/rows"): PLATFORM_ADMIN,
    ("GET", "/api/admin/reference/{dataset}/row"): PLATFORM_ADMIN,
    ("GET", "/api/admin/reference/{dataset}/coverage"): PLATFORM_ADMIN,
    ("GET", "/api/admin/reference/{dataset}/export"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/{dataset}/drafts"): PLATFORM_ADMIN,
    ("POST", "/api/admin/reference/{dataset}/import"): PLATFORM_ADMIN,
    # Missing-pages feature switches, their audit history and the drain (design v17 §6.1-§6.2).
    ("GET", "/api/admin/missing-pages"): PLATFORM_ADMIN,
    ("GET", "/api/admin/missing-pages/history"): PLATFORM_ADMIN,
    ("POST", "/api/admin/missing-pages/switches/{name}"): PLATFORM_ADMIN,
    ("GET", "/api/admin/missing-pages/switches/{name}/drain-preview"): PLATFORM_ADMIN,
    ("POST", "/api/admin/missing-pages/switches/{name}/drain"): PLATFORM_ADMIN,
    # Claiming a missing-pages run: only the owner, so the guard is the roles an owner may hold.
    ("POST", "/api/student/uploads/{upload_id}/missing-pages/claim"): STUDENT,
    ("POST", "/api/papers/{paper_id}/missing-pages/claim"): STAFF,
    # ── TEACHER_OR_SCHOOL_ADMIN (7) ────────────────────
    ("GET", "/api/teacher/announcements"): TEACHER_OR_SCHOOL_ADMIN,
    ("POST", "/api/teacher/announcements"): TEACHER_OR_SCHOOL_ADMIN,
    ("DELETE", "/api/teacher/announcements/{announcement_id}"): TEACHER_OR_SCHOOL_ADMIN,
    # D7.3/spec §1.2: mints a redeemable class invite code. Router-level guard
    # on `classes.py` is the STAFF triple; narrowed here, per-route, to just
    # the two roles that may manage a class's roster (D3.1) - platform_admin
    # cannot reach this route, mirroring every other class-mutating route.
    ("POST", "/api/school/classes/{class_id}/invite-code"): TEACHER_OR_SCHOOL_ADMIN,
    # D9 (design §5): unshare/reshare one paper from one class. Router-level
    # guard is the STAFF triple; narrowed per-route to the two roles that
    # manage a class, like the invite code above - platform_admin has no class
    # scope to act in. Row-level: the class scope check, then the attempt must
    # belong to a student on that class's roster (else 404).
    ("POST", "/api/classes/{class_id}/papers/{attempt_id}/unshare"): TEACHER_OR_SCHOOL_ADMIN,
    ("DELETE", "/api/classes/{class_id}/papers/{attempt_id}/unshare"): TEACHER_OR_SCHOOL_ADMIN,
    # Controller addition (Task 13's review): the minimal read that makes
    # unshared state visible again. Same guard, same reasoning — the two
    # roles that manage a class, never platform_admin.
    ("GET", "/api/classes/{class_id}/papers"): TEACHER_OR_SCHOOL_ADMIN,
    # ── PARENT (11) ────────────────────
    ("GET", "/api/parent/children"): PARENT,
    ("GET", "/api/parent/children/{child_id}"): PARENT,
    ("GET", "/api/parent/children/{child_id}/subjects/{code}"): PARENT,
    ("GET", "/api/parent/children/{child_id}/weaknesses"): PARENT,
    # Tutoring PA1-PA5 (SPEC §c.1): the child link is checked on every call (O7);
    # cancel and complete only for the parent who requested the booking (O8).
    ("GET", "/api/parent/children/{child_id}/bookings"): PARENT,
    ("GET", "/api/parent/children/{child_id}/bookings/{booking_id}"): PARENT,
    ("GET", "/api/parent/children/{child_id}/bookings/{booking_id}/notes"): PARENT,
    ("POST", "/api/parent/children/{child_id}/bookings/{booking_id}/cancel"): PARENT,
    ("POST", "/api/parent/children/{child_id}/bookings/{booking_id}/complete"): PARENT,
    # Tutoring PA6, PA7 (SPEC §c.1): read-only (decision row 16 i); the link is
    # object-level and re-checked on every call (O7, O22:
    # tests/test_web_tutoring_authz_parent_sharing.py).
    ("GET", "/api/parent/children/{child_id}/tutor-grants"): PARENT,
    ("GET", "/api/parent/children/{child_id}/tutor-access-log"): PARENT,
    # ── PUBLIC (29) ────────────────────
    ("POST", "/api/auth/login"): PUBLIC,
    # Whether sign-in is restricted (a boolean, never the domains): read before any account exists.
    ("GET", "/api/access/config"): PUBLIC,
    # spec §4: the child-issued parent signup, replacing the retired
    # `/api/auth/otp/*` pair. Public by the same necessity as `/auth/signup`
    # itself — there is no caller identity yet, only an invite code and (from
    # step two on) a proof token that the email step minted.
    ("POST", "/api/auth/parent/request-code"): PUBLIC,
    ("POST", "/api/auth/parent/verify-code"): PUBLIC,
    ("POST", "/api/auth/parent/signup"): PUBLIC,
    # Unauthenticated by necessity: it exists to replace an access token that
    # has already expired, so gating it behind one would make it unreachable at
    # exactly the moment it is needed. The refresh token in the body is the
    # credential, and it authorises nothing else — a distinct `aud` means it is
    # rejected as a bearer token on every other route (see test_auth_router.py's
    # `test_a_refresh_token_cannot_be_used_as_a_bearer_token`).
    ("POST", "/api/auth/refresh"): PUBLIC,
    ("POST", "/api/auth/signup"): PUBLIC,
    # Issue #10 / D7 §4.3, three of the four new account-lifecycle routes.
    # Each redeems (or requests) a single-use token that IS the credential —
    # there is no caller identity to authenticate yet (verify-email,
    # password-reset/confirm) or the identity must stay unconfirmed by design
    # (password-reset/request's binding anti-enumeration rule: a 404 here
    # would be an oracle for which addresses hold an account).
    ("POST", "/api/auth/verify-email"): PUBLIC,
    ("POST", "/api/auth/password-reset/request"): PUBLIC,
    ("POST", "/api/auth/password-reset/confirm"): PUBLIC,
    ("GET", "/api/health"): PUBLIC,
    # PR 1 chunk C: the browser error-report sink. Deliberately unauthenticated
    # — a signed-out login-page crash must still be reportable, and the route
    # is rate-limited + size-capped instead (see its own module docstring).
    ("POST", "/api/client-errors"): PUBLIC,
    # Landing-page FAQ composer: anonymous visitor, rate-limited + size-capped
    # (see lemely/web/routers/contact.py).
    ("POST", "/api/contact"): PUBLIC,
    # Landing-page waitlist: anonymous, rate-limited, size-capped, honeypotted. Step 1
    # (POST) mints a one-time token; step 2 (PATCH) redeems it. The digest trigger is
    # not a user route: it is guarded by the X-Cron-Secret header (404 when no secret
    # is configured), see lemely/web/routers/waitlist.py.
    ("GET", "/api/waitlist/config"): PUBLIC,
    ("POST", "/api/waitlist"): PUBLIC,
    ("PATCH", "/api/waitlist"): PUBLIC,
    ("POST", "/api/waitlist/confirm"): PUBLIC,
    ("POST", "/api/internal/waitlist/digest"): PUBLIC,
    # Cloud Scheduler's sweeper trigger: no user either, guarded by the same X-Cron-Secret
    # scheme (503 when no secret is configured), see lemely/web/routers/internal_jobs.py.
    ("POST", "/api/internal/jobs/sweep"): PUBLIC,
    ("POST", "/api/internal/flashcards/generate"): PUBLIC,
    # L11: the one-click opt-out of a parent instant email. Anonymous by design (the reader of
    # an email may be signed out); the signed token is the credential. POST only, throttled
    # per caller, one 400 for every invalid token (lemely/web/routers/email_unsubscribe.py).
    ("POST", "/api/email/unsubscribe"): PUBLIC,
    # Reference-data automations (phase 4): not a user route. The X-Cron-Secret header (404
    # when unset, the production default), then the staging gate (409 edit_in_staging), both
    # before any read; see lemely/web/routers/internal_automations.py.
    ("POST", "/api/internal/automations/tick"): PUBLIC,
    # D7.3/spec §1.2: G-08's pre-account preview. Public and unauthenticated
    # by design - a visitor sees what a code joins *before* creating an
    # account, and `InviteService.preview` is written to be paranoid about
    # disclosure precisely because this route carries no bearer token at all
    # (see its own docstring for the "no id, no roster, no count" rule).
    ("GET", "/api/invites/{code}"): PUBLIC,
    # Tutoring P1-P3 (SPEC §c.1, rows 5a/5b): the minimal public card only, no
    # availability filter; `public, max-age=60` and `X-Robots-Tag: noindex`.
    ("GET", "/api/public/tutors"): PUBLIC,
    ("GET", "/api/public/tutors/{tutor_id}"): PUBLIC,
    ("GET", "/api/public/tutoring-areas"): PUBLIC,
    # Billing pricing page: active tiers and sellable packs, public fields only (no
    # ids, Paymob plan or allowances), IP rate-limited (tests/test_web_billing.py).
    ("GET", "/api/billing/public-catalogue"): PUBLIC,
    # Billing spec 2026-11-02 §5.1/§6: Paymob's server-to-server callbacks hold
    # no Lemely token; the HMAC in the query string is the only authenticity
    # check (401 on mismatch, inside the handler). tests/test_web_paymob_webhooks.py.
    ("POST", "/api/webhooks/paymob/transaction"): PUBLIC,
    # Billing phase 05: the subscription callback is public for the same reason. The HMAC is in
    # the body and signs the trigger and subscription id; 401 on mismatch, 503 while the secret
    # is unset, checked before any database work (tests/test_web_subscriptions.py).
    ("POST", "/api/webhooks/paymob/subscription"): PUBLIC,
    # ── STUDENT_OR_PARENT (7) ────────────────────
    # Tutoring SP1-SP2 (SPEC §c.1, row 10). SP2 also needs a verified email.
    ("GET", "/api/tutors"): STUDENT_OR_PARENT,
    ("GET", "/api/tutors/{tutor_id}"): STUDENT_OR_PARENT,
    # SP3: reviews, behind a verified email.
    ("GET", "/api/tutors/{tutor_id}/reviews"): STUDENT_OR_PARENT,
    # SP4: outcome figures (ADR-T04), behind a verified email; SP2's 404 when hidden (O11).
    ("GET", "/api/tutors/{tutor_id}/outcomes"): STUDENT_OR_PARENT,
    # SP5, SP6: slots and the booking request, behind a verified email; a parent
    # books only for a linked child (O6).
    ("GET", "/api/tutors/{tutor_id}/slots"): STUDENT_OR_PARENT,
    ("POST", "/api/bookings"): STUDENT_OR_PARENT,
    # ── STUDENT_OR_TEACHER (3) ────────────────────
    # Tutoring B1-B3 (SPEC §c.1): a student blocks by tutor profile id, a tutor by
    # student id (SC-19, O13, O28); "owns a tutor profile" is object-level, as for TEACHER.
    ("GET", "/api/tutoring/blocks"): STUDENT_OR_TEACHER,
    ("POST", "/api/tutoring/blocks"): STUDENT_OR_TEACHER,
    ("DELETE", "/api/tutoring/blocks/{counterpart_id}"): STUDENT_OR_TEACHER,
    # ── TUTORING_PARTY (15) ────────────────────
    # Tutoring R1 (SPEC §c.1): target visibility (O12, O19) is object-level.
    ("POST", "/api/tutoring/reports"): TUTORING_PARTY,
    # Billing (spec 2026-11-02 §5.5, §7): the same three roles buy and pay.
    # Role half only. Object-level rules: a parent buys only for a linked child,
    # a payment is visible to its payer or beneficiary, receipts are the
    # caller's own payments (tests/test_web_billing.py IDOR cases).
    ("GET", "/api/billing/catalogue"): TUTORING_PARTY,
    ("POST", "/api/billing/checkout/pack"): TUTORING_PARTY,
    ("GET", "/api/billing/payments/{payment_id}"): TUTORING_PARTY,
    ("GET", "/api/billing/receipts"): TUTORING_PARTY,
    # Index R3: the caller's own saved cards, masked only.
    ("GET", "/api/billing/cards"): TUTORING_PARTY,
    # Index R3: object-level; a parent sees only a linked child (tests/test_web_billing_summary.py).
    ("GET", "/api/billing/summary"): TUTORING_PARTY,
    # Billing phase 05: role half only. Checkout is capped per user and priced on the server, a
    # parent buys only for a linked child, and change/cancel are payer-only with one 404 for a
    # beneficiary, a stranger and an assistant (tests/test_web_subscriptions.py IDOR cases).
    ("POST", "/api/billing/subscriptions/checkout"): TUTORING_PARTY,
    ("GET", "/api/billing/subscriptions"): TUTORING_PARTY,
    ("POST", "/api/billing/subscriptions/{subscription_id}/downgrade"): TUTORING_PARTY,
    ("POST", "/api/billing/subscriptions/{subscription_id}/cancel"): TUTORING_PARTY,
    # Billing phase 06: role half only. Upgrade and auto top-up are payer-only (one identical 404
    # for a beneficiary, a stranger, an unlinked parent), a parent manages auto top-up only for a
    # linked student, and both checkout POSTs share the payer's checkout budget
    # (tests/test_web_billing_charges.py).
    ("POST", "/api/billing/subscriptions/{subscription_id}/upgrade/quote"): TUTORING_PARTY,
    ("POST", "/api/billing/subscriptions/{subscription_id}/upgrade"): TUTORING_PARTY,
    ("GET", "/api/billing/auto-topup"): TUTORING_PARTY,
    ("PUT", "/api/billing/auto-topup"): TUTORING_PARTY,
    # ── AUTH_ANY (25) ────────────────────
    # An image of a student's script: authenticated only, and every caller who may not see
    # it (a teacher, an admin, another student, an unlinked parent) gets the same 404 from
    # `PaperResultService`, so no role-versus-id difference tells an outsider anything. The
    # role sweep below therefore does not apply; `tests/test_web_paper_result.py`'s
    # `test_crop_matrix` / `test_page_matrix` prove every role and target.
    ("GET", "/api/attempts/{attempt_id}/questions/{question_result_id}/crop"): AUTH_ANY,
    ("GET", "/api/attempts/{attempt_id}/questions/{question_result_id}/page"): AUTH_ANY,
    # Billing phase 04: usage estimate, meter and history answer only about the caller.
    ("POST", "/api/usage/estimate"): AUTH_ANY,
    ("GET", "/api/usage/meter"): AUTH_ANY,
    ("GET", "/api/usage/history"): AUTH_ANY,
    ("GET", "/api/me/devices"): AUTH_ANY,
    ("DELETE", "/api/me/devices/{device_id}"): AUTH_ANY,
    ("GET", "/api/me/notification-preferences"): AUTH_ANY,
    ("PUT", "/api/me/notification-preferences"): AUTH_ANY,
    ("GET", "/api/me/profile"): AUTH_ANY,
    ("PUT", "/api/me/phone"): AUTH_ANY,
    ("PUT", "/api/me/timezone"): AUTH_ANY,
    # Profile picture set/clear: any authenticated role, same as the profile
    # GET above -- a student and a teacher both have exactly one avatar to
    # manage, gated only by `get_auth_context` (never a caller-supplied id).
    ("POST", "/api/me/avatar"): AUTH_ANY,
    ("DELETE", "/api/me/avatar"): AUTH_ANY,
    ("GET", "/api/notifications"): AUTH_ANY,
    ("GET", "/api/notifications/counts"): AUTH_ANY,
    ("GET", "/api/notifications/push/config"): AUTH_ANY,
    ("POST", "/api/notifications/push/subscribe"): AUTH_ANY,
    ("POST", "/api/notifications/push/unsubscribe"): AUTH_ANY,
    ("POST", "/api/notifications/read-all"): AUTH_ANY,
    ("POST", "/api/notifications/{notification_id}/read"): AUTH_ANY,
    # The subject catalogue and UI enumerations: authenticated for any role
    # (see the router's own docstring) since onboarding is a student flow but
    # the screens resolving a syllabus code to a display name span the
    # student portal, and the payload carries nothing user-specific.
    ("GET", "/api/reference"): AUTH_ANY,
    # D7.3/spec §1.2: redeem is authenticated but role-agnostic - an invite's
    # own `role` decides what redeeming it does, not the caller's platform
    # role, so this is `get_auth_context` alone (no `require_role`), the same
    # AUTH_ANY shape as the `/api/me/*` routes above.
    ("POST", "/api/invites/{code}/redeem"): AUTH_ANY,
    # Issue #10 / D7 §4.3: re-mint and re-send is scoped to "whoever this
    # token belongs to", never to a caller-supplied address (an attacker
    # could otherwise fill a body field with someone else's email) - so it is
    # `get_auth_context` alone, the same AUTH_ANY shape as the invite-redeem
    # route above, not a `require_role` guard.
    ("POST", "/api/auth/verify-email/resend"): AUTH_ANY,
    # spec §4.4/DS15: the code half of the link-and-code pair. Authenticated
    # (any signed-in role) because the address is read from the caller's own
    # session, never a body field — the same AUTH_ANY shape as
    # `verify-email/resend` above, not a `require_role` guard. Not PUBLIC like
    # `/verify-email` (the link route): a six-digit code is a much weaker
    # bearer credential than the link's opaque token, so it is scoped to the
    # caller's own session rather than redeemable by anyone who has it.
    ("POST", "/api/auth/verify-email/code"): AUTH_ANY,
    # ── STAFF (59) ────────────────────
    ("GET", "/api/classes/{class_id}"): STAFF,
    ("GET", "/api/classes/{class_id}/analytics"): STAFF,
    ("GET", "/api/classes/{class_id}/analytics/exams"): STAFF,
    ("GET", "/api/classes/{class_id}/analytics/exams/{exam_key}"): STAFF,
    ("GET", "/api/classes/{class_id}/analytics/exams/{exam_key}/marks.csv"): STAFF,
    ("GET", "/api/classes/{class_id}/analytics/exams/{exam_key}/questions/{question_id}"): STAFF,
    # Console paper deletion (Task 17, R2). Row-level: only the uploader may
    # delete/restore their own paper — another teacher's, or a school_admin
    # looking at it, gets the same fixed 404
    # (``TeacherPaperDeletionService``'s own docstring). No integrity hold, so
    # there is no 409 branch to gate further than the router's own STAFF.
    ("DELETE", "/api/papers/{paper_id}"): STAFF,
    ("POST", "/api/papers/{paper_id}/restore"): STAFF,
    ("GET", "/api/papers/deleted"): STAFF,
    ("POST", "/api/classes/{class_id}/enroll"): STAFF,
    ("GET", "/api/classes/{class_id}/roster"): STAFF,
    ("DELETE", "/api/classes/{class_id}/students/{student_id}"): STAFF,
    ("GET", "/api/grading/queue"): STAFF,
    ("GET", "/api/papers"): STAFF,
    ("POST", "/api/papers/upload"): STAFF,
    ("GET", "/api/papers/{paper_id}"): STAFF,
    # Renders page 1 of a stored scan. Staff-only for the same reason the paper
    # detail is: it is a student's answer sheet.
    ("GET", "/api/papers/{paper_id}/preview"): STAFF,
    # Queues the same marking run without the stream (the console's retry).
    # ``POST /papers/{id}/extract`` and ``POST /papers/{id}/grade`` are
    # deleted (DS14): marking now starts at upload and runs in the
    # background against the repository, so there is no separate SSE
    # extract/grade step to gate here.
    ("POST", "/api/papers/{paper_id}/regrade"): STAFF,
    # Bulk upload and cover linking (redesign L6, cover-linking Task 7). Role half
    # only. Ownership is object-level (tests/test_bulk_upload_authz.py): another
    # teacher's batch or paper is a 404, a school_admin of the uploader's school
    # may read a batch but never change one, and a platform_admin is refused (403)
    # on every one except creating a batch of their own.
    ("POST", "/api/papers/batches"): STAFF,
    ("GET", "/api/papers/batches/{batch_id}"): STAFF,
    ("POST", "/api/papers/batches/{batch_id}/release"): STAFF,
    ("GET", "/api/papers/{paper_id}/student-options"): STAFF,
    ("PUT", "/api/papers/{paper_id}/student"): STAFF,
    ("POST", "/api/papers/{paper_id}/cover/retry"): STAFF,
    ("POST", "/api/papers/{paper_id}/show"): STAFF,
    ("POST", "/api/quizzes/generate"): STAFF,
    ("GET", "/api/quizzes/pools"): STAFF,
    ("POST", "/api/quizzes/preview"): STAFF,
    ("GET", "/api/quizzes/topics"): STAFF,
    ("GET", "/api/schemes"): STAFF,
    ("POST", "/api/schemes"): STAFF,
    ("GET", "/api/teacher/at-risk"): STAFF,
    ("POST", "/api/teacher/at-risk/{student_id}/acknowledge"): STAFF,
    ("DELETE", "/api/teacher/at-risk/{student_id}/acknowledge/{reason}"): STAFF,
    ("GET", "/api/teacher/classes"): STAFF,
    ("GET", "/api/teacher/overview"): STAFF,
    ("GET", "/api/teacher/quizzes"): STAFF,
    ("POST", "/api/teacher/quizzes"): STAFF,
    ("GET", "/api/teacher/quizzes/pool-count"): STAFF,
    ("GET", "/api/teacher/quizzes/{quiz_id}"): STAFF,
    ("PATCH", "/api/teacher/quizzes/{quiz_id}"): STAFF,
    ("GET", "/api/teacher/quizzes/{quiz_id}/assignments"): STAFF,
    ("POST", "/api/teacher/quizzes/{quiz_id}/assignments"): STAFF,
    ("DELETE", "/api/teacher/quizzes/{quiz_id}/assignments/{assignment_id}"): STAFF,
    ("GET", "/api/teacher/quizzes/{quiz_id}/assignments/{assignment_id}/results"): STAFF,
    ("POST", "/api/teacher/quizzes/{quiz_id}/questions/generate"): STAFF,
    ("DELETE", "/api/teacher/quizzes/{quiz_id}/questions/{question_ref}"): STAFF,
    ("POST", "/api/teacher/quizzes/{quiz_id}/status"): STAFF,
    ("GET", "/api/teacher/review"): STAFF,
    ("POST", "/api/teacher/review/bulk-approve"): STAFF,
    ("GET", "/api/teacher/review/{item_id}"): STAFF,
    # The staff triple is the router-level guard only. This route serves an
    # image of a student's script, so the guard that matters is the row-level
    # one inside `ReviewService.get_item_crop_source` — the review item's own
    # roster-union visibility rule, under which `platform_admin` sees no
    # classes and therefore no scan. Proven in
    # `tests/test_web_review.py::test_crop_route_refuses_a_caller_who_cannot_see_the_student`,
    # which this table's role sweep cannot reach (it never gets past
    # `require_role`).
    ("GET", "/api/teacher/review/{item_id}/crop"): STAFF,
    # L5 "Whole page": the same image-of-a-script surface as `/crop`, behind the
    # same router-level staff triple. The row-level guard is shared too: both
    # routes go through `_render_item_scan` and
    # `ReviewService.get_item_crop_source`, so a caller who cannot see the
    # student gets no page either. Proven in
    # `tests/test_web_review.py` (the `/page` ownership cases), which this
    # table's role sweep cannot reach.
    ("GET", "/api/teacher/review/{item_id}/page"): STAFF,
    ("POST", "/api/teacher/review/{item_id}/dismiss"): STAFF,
    ("POST", "/api/teacher/review/{item_id}/resolve"): STAFF,
    ("GET", "/api/teacher/students/{student_id}"): STAFF,
    ("GET", "/api/teacher/students/{student_id}/papers/{attempt_id}"): STAFF,
    # The teacher's latest uploads with their marking state (redesign L6).
    ("GET", "/api/teacher/uploads/recent"): STAFF,
    # ── STUDENT_OR_STAFF (3) ────────────────────
    # Marking progress, polled and streamed, and the stored scan as a PDF (redesign L6).
    ("GET", "/api/marking/{paper_id}/progress"): STUDENT_OR_STAFF,
    ("GET", "/api/marking/{paper_id}/events"): STUDENT_OR_STAFF,
    ("GET", "/api/marking/{paper_id}/pdf"): STUDENT_OR_STAFF,
    # ── STUDENT (99) ────────────────────
    # Tutoring S1-S5, S14, S15 (SPEC §c.1): the caller's own bookings only (O5); a
    # parent reads them through PA1-PA3. S15 records the safety notice (row 16 ii).
    ("GET", "/api/student/bookings"): STUDENT,
    ("GET", "/api/student/bookings/{booking_id}"): STUDENT,
    ("POST", "/api/student/bookings/{booking_id}/cancel"): STUDENT,
    ("GET", "/api/student/bookings/{booking_id}/notes"): STUDENT,
    ("POST", "/api/student/bookings/{booking_id}/notes"): STUDENT,
    ("POST", "/api/student/bookings/{booking_id}/complete"): STUDENT,
    ("POST", "/api/student/tutoring-safety-notice"): STUDENT,
    # Tutoring S12, S13 (SPEC §c.1): the outcome-figure opt-out is the student's
    # own row (SPEC §a.5); a parent can neither read nor change it.
    ("GET", "/api/student/tutoring-settings"): STUDENT,
    ("PUT", "/api/student/tutoring-settings"): STUDENT,
    # Tutoring S6, S7 (SPEC §c.1): a parent cannot review (locked row 7).
    ("POST", "/api/student/bookings/{booking_id}/review"): STUDENT,
    ("PATCH", "/api/student/reviews/{review_id}"): STUDENT,
    # Tutoring S8-S11 (SPEC §c.1): the student alone grants and revokes (rows 2+3a,
    # 4); a parent reads grants and the log only through PA6/PA7.
    ("GET", "/api/student/tutor-grants"): STUDENT,
    ("POST", "/api/student/tutor-grants"): STUDENT,
    ("POST", "/api/student/tutor-grants/{grant_id}/revoke"): STUDENT,
    ("GET", "/api/student/tutor-access-log"): STUDENT,
    # Tutoring S17 (SPEC §c.4, SC-2c): leave a school-less class. New route on
    # the existing student_classes router.
    ("DELETE", "/api/student/classes/{class_id}"): STUDENT,
    # Tutoring S16 (SPEC §c.4, SC-2e): the teachers who see the caller's
    # progress through a class roster. New route on the existing student router.
    ("GET", "/api/student/tutor-access/classes"): STUDENT,
    ("GET", "/api/me/student-profile"): STUDENT,
    ("PATCH", "/api/me/student-profile"): STUDENT,
    ("POST", "/api/me/student-profile/complete-onboarding"): STUDENT,
    ("PUT", "/api/me/student-profile/enrolments"): STUDENT,
    ("PUT", "/api/me/student-profile/enrolments/{subject_code}/confidence-ratings"): STUDENT,
    ("GET", "/api/student/announcements"): STUDENT,
    ("GET", "/api/student/announcements/unread-count"): STUDENT,
    ("POST", "/api/student/announcements/{announcement_id}/read"): STUDENT,
    ("GET", "/api/student/classes"): STUDENT,
    ("POST", "/api/student/classes/join"): STUDENT,
    ("POST", "/api/student/correct"): STUDENT,
    ("GET", "/api/student/exam-calendar"): STUDENT,
    ("DELETE", "/api/student/flashcards/cards/{card_id}"): STUDENT,
    ("PATCH", "/api/student/flashcards/cards/{card_id}"): STUDENT,
    ("POST", "/api/student/flashcards/cards/{card_id}/review"): STUDENT,
    ("GET", "/api/student/flashcards/decks"): STUDENT,
    ("POST", "/api/student/flashcards/decks"): STUDENT,
    ("POST", "/api/student/flashcards/decks/generate"): STUDENT,
    ("DELETE", "/api/student/flashcards/decks/{deck_id}/generation"): STUDENT,
    ("DELETE", "/api/student/flashcards/decks/{deck_id}"): STUDENT,
    ("GET", "/api/student/flashcards/decks/{deck_id}"): STUDENT,
    ("PATCH", "/api/student/flashcards/decks/{deck_id}"): STUDENT,
    ("GET", "/api/student/flashcards/decks/{deck_id}/generation"): STUDENT,
    ("POST", "/api/student/flashcards/decks/{deck_id}/generation/retry"): STUDENT,
    ("POST", "/api/student/flashcards/decks/{deck_id}/cards"): STUDENT,
    ("GET", "/api/student/flashcards/due"): STUDENT,
    ("GET", "/api/student/flashcards/weak-topics"): STUDENT,
    ("GET", "/api/student/friends"): STUDENT,
    ("POST", "/api/student/friends/requests"): STUDENT,
    ("DELETE", "/api/student/friends/{friendship_id}"): STUDENT,
    ("POST", "/api/student/friends/{friendship_id}/accept"): STUDENT,
    ("GET", "/api/student/leaderboard"): STUDENT,
    ("GET", "/api/attempts/{attempt_id}/result"): STUDENT_OR_PARENT,
    ("POST", "/api/attempts/{attempt_id}/questions/{question_result_id}/challenge"): STUDENT,
    # Student self-review (spec 2026-09-17): both verbs on the one path.
    (
        "GET",
        "/api/student/attempts/{attempt_id}/questions/{question_result_id}/self-review",
    ): STUDENT,
    (
        "POST",
        "/api/student/attempts/{attempt_id}/questions/{question_result_id}/self-review",
    ): STUDENT,
    ("GET", "/api/student/attempts/{attempt_id}/questions"): STUDENT,
    # Student paper deletion (design 2026-09-22-paper-deletion-design.md, §8).
    ("DELETE", "/api/student/attempts/{attempt_id}"): STUDENT,
    ("POST", "/api/student/attempts/{attempt_id}/restore"): STUDENT,
    ("GET", "/api/student/attempts/deleted"): STUDENT,
    ("GET", "/api/student/overview"): STUDENT,
    ("GET", "/api/student/home"): STUDENT,
    ("GET", "/api/student/parent-links"): STUDENT,
    ("DELETE", "/api/student/parent-links/{parent_id}"): STUDENT,
    # spec §4: the child-issued parent-invite surface (P3.6a's "Your parent
    # code" / "Send a one-time link" cards). Replaces the retired
    # `POST /api/student/parent-links` (invite an existing parent by phone).
    ("GET", "/api/student/parent-invites"): STUDENT,
    ("POST", "/api/student/parent-invites"): STUDENT,
    ("DELETE", "/api/student/parent-invites/{code}"): STUDENT,
    ("POST", "/api/student/parent-invites/code/rotate"): STUDENT,
    ("POST", "/api/student/placement"): STUDENT,
    ("GET", "/api/student/placement/{assignment_id}/result"): STUDENT,
    ("GET", "/api/student/placement/{subject_code}/availability"): STUDENT,
    ("POST", "/api/student/practice"): STUDENT,
    ("GET", "/api/student/practice/{assignment_id}/export"): STUDENT,
    ("GET", "/api/student/practice/{assignment_id}/result"): STUDENT,
    ("GET", "/api/student/practice/{assignment_id}/run"): STUDENT,
    ("GET", "/api/student/practice/{assignment_id}/summary"): STUDENT,
    ("PUT", "/api/student/practice/{assignment_id}/questions/{question_ref}/flag"): STUDENT,
    ("GET", "/api/student/practice/{subject_code}/preview"): STUDENT,
    ("GET", "/api/student/practice/{subject_code}/topics"): STUDENT,
    ("GET", "/api/student/practice/papers/{subject_code}"): STUDENT,
    ("POST", "/api/student/practice/papers/{paper_id}"): STUDENT,
    ("GET", "/api/student/practice/runs"): STUDENT,
    ("GET", "/api/student/quizzes"): STUDENT,
    ("GET", "/api/student/quizzes/{assignment_id}"): STUDENT,
    ("PUT", "/api/student/quizzes/{assignment_id}/answers/{question_ref}"): STUDENT,
    ("POST", "/api/student/quizzes/{assignment_id}/submit"): STUDENT,
    ("GET", "/api/student/result/{paper_id}"): STUDENT,
    ("GET", "/api/student/standings"): STUDENT,
    ("GET", "/api/student/study-plan"): STUDENT,
    ("POST", "/api/student/study-plan"): STUDENT,
    ("POST", "/api/student/study-plan/sessions/{session_id}/complete"): STUDENT,
    ("POST", "/api/student/study-plan/sessions/{session_id}/move"): STUDENT,
    ("GET", "/api/student/study-plan/{subject_code}"): STUDENT,
    ("GET", "/api/student/subject/{code}"): STUDENT,
    ("POST", "/api/student/uploads"): STUDENT,
    ("GET", "/api/student/uploads/active"): STUDENT,
    ("GET", "/api/student/uploads/{paper_id}"): STUDENT,
    # The paper check: detect once, or let the student name the paper (redesign L6).
    ("POST", "/api/student/uploads/{paper_id}/detect"): STUDENT,
    ("PUT", "/api/student/uploads/{paper_id}/paper"): STUDENT,
    ("PUT", "/api/student/uploads/{paper_id}/mark-scheme"): STUDENT,
    ("GET", "/api/student/widget"): STUDENT,
    ("GET", "/api/student/xp"): STUDENT,
}

WORKER_EXPECTED: dict[tuple[str, str], str | frozenset[str]] = {
    # Marking worker (lemely/web/routers/internal_tasks.py ``worker_router``): mounted only on
    # the lemely-worker service (tasks.serve_worker_routes), behind Cloud Run IAM (OIDC) and the
    # X-Cron-Secret header. Not user routes.
    ("POST", "/api/internal/tasks/ping"): PUBLIC,
    ("POST", "/api/internal/tasks/quiz-marking"): PUBLIC,
}

BACKEND_TASK_EXPECTED: dict[tuple[str, str], str | frozenset[str]] = {
    # Backend task routes (``backend_router``, tasks.serve_task_routes): flashcard decks and the
    # sweep chain. The backend is public, so the guard is in the app: the X-Cron-Secret header and a
    # verified Google ID token (audience tasks.backend_url, caller tasks.invoker_service_account);
    # marking is deliberately not served on it.
    ("POST", "/api/internal/tasks/ping"): PUBLIC,
    ("POST", "/api/internal/tasks/flashcards/generate"): PUBLIC,
    ("POST", "/api/internal/tasks/sweep"): PUBLIC,
}


def _flatten(router: object) -> list[APIRoute]:
    """Collect every ``APIRoute`` in the app.

    FastAPI keeps an included router as an ``_IncludedRouter`` wrapper on
    ``app.routes`` rather than flattening its routes into the app, so a plain
    ``for r in app.routes`` sees only the four docs routes. Recurse through
    ``original_router`` instead. (``app.openapi()["paths"]`` would give the same
    path set but not the dependency tree property 2 needs.)
    """
    found: list[APIRoute] = []
    for route in getattr(router, "routes", []):
        if isinstance(route, APIRoute):
            found.append(route)
        else:
            inner = getattr(route, "original_router", None)
            if inner is not None:
                found.extend(_flatten(inner))
    return found


def _walk(dependant: Dependant) -> Iterator[Dependant]:
    yield dependant
    for sub in dependant.dependencies:
        yield from _walk(sub)


def _wired_guard(route: APIRoute) -> str | frozenset[str]:
    """Read the guard actually wired into ``route`` out of its dependency tree.

    ``require_role`` returns a closure named ``_guard`` holding the allowed role
    values in a free variable; a route can carry more than one (router-level plus
    per-route), and both must pass, so the effective set is their intersection.
    """
    roles: set[str] | None = None
    authenticated = False
    for dependant in _walk(route.dependant):
        call = dependant.call
        if call is get_auth_context:
            authenticated = True
        if call is None or getattr(call, "__name__", "") != "_guard" or not call.__closure__:
            continue
        cells = dict(zip(call.__code__.co_freevars, call.__closure__, strict=True))
        allowed = cells["allowed_values"].cell_contents
        roles = set(allowed) if roles is None else roles & set(allowed)
    if roles is not None:
        return frozenset(roles)
    return AUTH_ANY if authenticated else PUBLIC


# Placeholder path-parameter values. Never reached — the guard rejects first —
# but they must route, so ``{...}`` cannot be left in the URL.
_PLACEHOLDERS = {
    "code": "0625",
    "subject_code": "0625",
    "question_ref": "1a",
    "reason": "declining_trend",
    "paper_id": "0",
    "dataset": "grade_boundaries",
    "seq": "0",
}


def _concrete(path: str) -> str:
    out = path
    while "{" in out:
        name = out[out.index("{") + 1 : out.index("}")]
        out = out.replace(f"{{{name}}}", _PLACEHOLDERS.get(name, str(uuid.uuid4())), 1)
    return out


ROUTES = sorted(
    (method, route.path)
    for route in _flatten(create_app().router)
    for method in route.methods
    if method not in {"HEAD", "OPTIONS"}
)
_NON_PUBLIC = [(m, p) for m, p in ROUTES if EXPECTED.get((m, p)) != PUBLIC]
_ROLE_GATED = [
    (m, p, role)
    for m, p in ROUTES
    if isinstance(EXPECTED.get((m, p)), frozenset)
    for role in sorted(ALL_ROLES - EXPECTED[(m, p)])  # type: ignore[operator]
]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    data = Settings().model_dump()
    data["paths"]["output_dir"] = tmp_path / "outputs"
    return Settings.model_validate(data)


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    application = create_app()
    application.dependency_overrides[get_settings] = lambda: settings
    return application


# ── 1. Completeness: no route escapes the matrix ──────────────────────────────


def test_every_route_is_declared() -> None:
    """The app's routes and ``EXPECTED``'s keys are the same set, both ways."""
    actual = set(ROUTES)
    declared = set(EXPECTED)
    assert actual - declared == set(), "route(s) added with no authz declaration"
    assert declared - actual == set(), "stale authz declaration(s) for deleted route(s)"


@pytest.mark.parametrize(
    ("worker", "extra"), [(True, WORKER_EXPECTED), (False, BACKEND_TASK_EXPECTED)]
)
def test_task_service_routes_are_declared(
    worker_app_factory, worker: bool, extra: dict[tuple[str, str], str | frozenset[str]]
) -> None:
    """Each task service adds exactly its own routes to the API's, with that guard."""
    app = worker_app_factory(worker=worker, secret="s", backend_routes=not worker).app
    routes = _flatten(app.router)
    actual = {
        (method, route.path)
        for route in routes
        for method in route.methods
        if method not in {"HEAD", "OPTIONS"}
    }
    assert actual == set(EXPECTED) | set(extra)
    for route in routes:
        for method in route.methods:
            key = (method, route.path)
            if key in extra:
                assert extra[key] == _wired_guard(route)


# ── 2. The declared guard is the wired guard ──────────────────────────────────


def test_declared_guard_matches_the_wired_guard() -> None:
    mismatched = {
        (method, route.path): (EXPECTED.get((method, route.path)), _wired_guard(route))
        for route in _flatten(create_app().router)
        for method in route.methods
        if method not in {"HEAD", "OPTIONS"}
        and EXPECTED.get((method, route.path)) != _wired_guard(route)
    }
    assert mismatched == {}


# ── 3a. Unauthenticated → 401 on every non-public route ───────────────────────


@pytest.mark.parametrize(("method", "path"), _NON_PUBLIC, ids=lambda v: str(v))
def test_unauthenticated_caller_is_401(app: FastAPI, method: str, path: str) -> None:
    resp = TestClient(app).request(method, _concrete(path))
    assert resp.status_code == 401, (method, path, resp.status_code)
    assert resp.headers.get("WWW-Authenticate") == "Bearer", (method, path)


# ── 3b. Every role a route does not name → 403 ────────────────────────────────


@pytest.mark.parametrize(("method", "path", "role"), _ROLE_GATED, ids=lambda v: str(v))
def test_disallowed_role_is_403(app: FastAPI, method: str, path: str, role: str) -> None:
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(user_id="u1", role=role)
    resp = TestClient(app).request(method, _concrete(path))
    assert resp.status_code == 403, (method, path, role, resp.status_code)


# ── 3c. The same rejections through the REAL token chain ─────────────────────
#
# 3a and 3b override ``get_auth_context``, so they prove ``require_role`` given a
# correctly-populated AuthContext — they cannot see a break in token decoding
# itself, because the code that builds the context is the code they replace. The
# P6.3 review named that as the gap. These cases use a genuinely minted token and
# no override at all, one representative route per guard class, so the whole
# chain (header → decode → claim extraction → role compare) is exercised.
_REPRESENTATIVE = {
    guard: next((m, p) for m, p in ROUTES if EXPECTED[(m, p)] == guard)
    for guard in (
        STUDENT,
        PARENT,
        TEACHER,
        SCHOOL_ADMIN,
        TEACHER_OR_SCHOOL_ADMIN,
        STAFF,
        STUDENT_OR_PARENT,
        STUDENT_OR_TEACHER,
        TUTORING_PARTY,
    )
}
_REAL_TOKEN_CASES = [
    (method, path, role)
    for guard, (method, path) in _REPRESENTATIVE.items()
    for role in sorted(ALL_ROLES - guard)
]


@pytest.mark.parametrize(("method", "path", "role"), _REAL_TOKEN_CASES, ids=lambda v: str(v))
def test_real_token_of_a_disallowed_role_is_403(
    app: FastAPI, settings: Settings, method: str, path: str, role: str
) -> None:
    token = mint_access_token(
        user_id=uuid.uuid4(), settings=settings, app_role=role, provider="email"
    )
    resp = TestClient(app).request(
        method, _concrete(path), headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 403, (method, path, role, resp.status_code)


@pytest.mark.parametrize(
    "header",
    [
        "Bearer not-a-jwt",
        "Bearer " + "a.b.c",
        "Basic dXNlcjpwYXNz",
        "",
    ],
)
def test_a_malformed_credential_is_401_not_a_pass(app: FastAPI, header: str) -> None:
    """A token the chain cannot decode must fail closed."""
    method, path = _REPRESENTATIVE[STUDENT]
    resp = TestClient(app).request(method, _concrete(path), headers={"Authorization": header})
    assert resp.status_code == 401, (header, resp.status_code)


def test_the_sweeps_actually_cover_the_surface() -> None:
    """Guard against a silently empty parametrization (P6.2's decoration lesson)."""
    assert len(ROUTES) == len(EXPECTED)
    # 9 auth entrypoints (the original 5, minus the two retired
    # `/api/auth/otp/*` routes, plus spec §4's three `/api/auth/parent/*`
    # routes, plus issue #10's verify-email, password-reset/request,
    # password-reset/confirm) + /api/health + invite preview + PR 1 chunk C's
    # client-error sink + the three public tutoring routes (P1 directory, P2
    # card, P3 areas) + the landing page contact form + the public pricing catalogue
    # + the two Paymob webhooks (transaction, subscription) + the five waitlist routes
    # (config, step 1, step 2, email confirmation, secret-guarded digest trigger)
    # + the access config read + the secret-guarded sweeper trigger
    # + the secret-guarded flashcard generation scheduler trigger + the L11 unsubscribe route
    # + the secret-guarded automations tick (phase 4).
    assert len(_NON_PUBLIC) == len(ROUTES) - 29
    assert len(_ROLE_GATED) > 300
    assert len(_REPRESENTATIVE) == 9
    assert len(_REAL_TOKEN_CASES) >= 20


def test_the_section_counts_in_this_file_match_what_it_registers() -> None:
    """The "── STUDENT (60) ──" headings are checked, not decorative.

    They were wrong: STUDENT read 57 against 60 entries and AUTH_ANY 18
    against 19, because nothing compared them. A count nobody verifies drifts
    silently, and this file is the registry a reviewer reads to answer "is the
    new route covered?". Parsing the headings out of the source keeps the
    numbers honest without duplicating them as literals in an assertion.
    """
    source = Path(__file__).read_text(encoding="utf-8")
    headings = re.findall(r"#\s*\u2500+\s*([A-Z_]+)\s*\((\d+)\)", source)
    assert headings, "section headings are the thing under test; none were found"

    names = globals()
    actual = Counter(
        str(sorted(role)) if isinstance(role, frozenset) else role for role in EXPECTED.values()
    )
    for name, written in headings:
        role = names[name]
        key = str(sorted(role)) if isinstance(role, frozenset) else role
        assert actual[key] == int(written), (
            f"section {name} says {written}, EXPECTED holds {actual[key]}"
        )
