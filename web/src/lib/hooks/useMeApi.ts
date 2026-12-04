import { isAccessRestricted } from "@/lib/access-api"
import {
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
  type UseMutationResult,
  type UseQueryResult,
} from "@tanstack/react-query"
import { request } from "@/lib/api"
import { LEADERBOARD_KEY } from "@/lib/hooks/useLeaderboardApi"
import type {
  ConfidenceRating,
  ConfidenceRatingsUpdate,
  EnrolmentListRequest,
  PhoneState,
  Profile,
  StudentProfile,
  StudentProfileUpdate,
  StudentProfileWithEnrolments,
  SubjectEnrolment,
  TimezoneState,
  TimezoneUpdate,
} from "@/lib/meTypes"

/*
 * React-query hooks wrapping `/api/me/*` (`lemely/web/routers/me.py`), reachable
 * by every authenticated role. Follows useStudentApi.ts's conventions: one hook
 * per endpoint, no `fallback` passed to `request()` — a real backend/auth
 * failure must surface as a query error the screen can render, never silently
 * resolve to empty data.
 */

const PROFILE_KEY = ["me", "profile"] as const

export function useProfile(): UseQueryResult<Profile, Error> {
  return useQuery({
    queryKey: PROFILE_KEY,
    queryFn: () => request<Profile>("/me/profile"),
    // The pre-launch gate refuses this read for an unverified account (403 `access_restricted`).
    // Retrying cannot change that, so fail at once and let the caller use its fallback copy.
    retry: (count, error) => !isAccessRestricted(error) && count < 1,
  })
}

/**
 * `PUT /me/timezone` (push-delivery spec §3). Same partial-echo shape as the
 * notification-preferences hook: the response is the *stored* state, which for
 * an ignored device write is the earlier choice unchanged, so it is merged into
 * the cached profile rather than assumed from the request.
 */
export function usePutTimezone(): UseMutationResult<TimezoneState, Error, TimezoneUpdate> {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (update: TimezoneUpdate) =>
      request<TimezoneState>("/me/timezone", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(update satisfies TimezoneUpdate),
      }),
    onSuccess: (state) => {
      queryClient.setQueryData<Profile>(PROFILE_KEY, (old) => (old ? { ...old, ...state } : old))
    },
  })
}

/**
 * `PUT /me/phone` (UD-11): save or change the caller's number. The body is whatever the person
 * typed; the response is the stored E.164 value. A 422 carries `phone_required` or `phone_invalid`
 * (`lib/phone.ts`) and the old number is kept. The result is merged into the cached profile, so
 * the phone banner and the profile card react without waiting on a refetch, then the profile is
 * refetched to stay the source of truth.
 */
export function usePutPhone(): UseMutationResult<PhoneState, Error, string> {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (phone: string) =>
      request<PhoneState>("/me/phone", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ phone }),
      }),
    onSuccess: (state) => {
      queryClient.setQueryData<Profile>(PROFILE_KEY, (old) => (old ? { ...old, ...state } : old))
      queryClient.invalidateQueries({ queryKey: PROFILE_KEY })
    },
  })
}

/**
 * `POST /me/avatar` — upload a new profile picture. `image` is the field name
 * the router expects; `request()` skips the JSON content-type for a
 * `FormData` body (see its own comment), so the browser sets its own
 * multipart boundary here same as `uploadScan` in `useStudentApi.ts`.
 *
 * Writes the returned profile into the cache synchronously and invalidates —
 * the same belt-and-braces pair `useCompleteOnboarding` uses, so a screen
 * reading `profile.avatarUrl` right after this resolves sees the new URL on
 * its very next render rather than the pre-upload one.
 */
export function useUploadAvatar(): UseMutationResult<Profile, Error, File> {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (file: File) => {
      const form = new FormData()
      form.append("image", file)
      return request<Profile>("/me/avatar", { method: "POST", body: form })
    },
    onSuccess: (data) => {
      queryClient.setQueryData<Profile>(PROFILE_KEY, data)
      queryClient.invalidateQueries({ queryKey: PROFILE_KEY })
    },
  })
}

/** `DELETE /me/avatar` — remove the caller's profile picture. Same
 * cache-write-then-invalidate pair as `useUploadAvatar`. */
export function useRemoveAvatar(): UseMutationResult<Profile, Error, void> {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => request<Profile>("/me/avatar", { method: "DELETE" }),
    onSuccess: (data) => {
      queryClient.setQueryData<Profile>(PROFILE_KEY, data)
      queryClient.invalidateQueries({ queryKey: PROFILE_KEY })
    },
  })
}

// ── Student onboarding profile (P4.3 chunk B / P4.8 chunk A) ───────────────

const STUDENT_PROFILE_KEY = ["me", "student-profile"] as const

export function useStudentProfile(): UseQueryResult<StudentProfileWithEnrolments, Error> {
  return useQuery({
    queryKey: STUDENT_PROFILE_KEY,
    queryFn: () => request<StudentProfileWithEnrolments>("/me/student-profile"),
  })
}

/**
 * After a student-profile change: refetch the profile, and every cached board. The ranking opt-out is part of
 * this profile, and a class board holds no rank for an opted-out student (`viewer.rank: null`), so a cached board
 * is stale the moment the setting flips. Without this, Me's Standings door reads a wrong line until the board refetches.
 */
export function invalidateAfterStudentProfileChange(queryClient: QueryClient): void {
  queryClient.invalidateQueries({ queryKey: STUDENT_PROFILE_KEY })
  queryClient.invalidateQueries({ queryKey: LEADERBOARD_KEY })
}

export function usePatchStudentProfile(): UseMutationResult<
  StudentProfile,
  Error,
  StudentProfileUpdate
> {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: StudentProfileUpdate) =>
      request<StudentProfile>("/me/student-profile", {
        method: "PATCH",
        body: JSON.stringify(body satisfies StudentProfileUpdate),
      }),
    onSuccess: (profile, update) => {
      queryClient.setQueryData<StudentProfileWithEnrolments>(STUDENT_PROFILE_KEY, (old) =>
        old ? { ...old, profile } : old,
      )
      invalidateAfterStudentProfileChange(queryClient)
      if ("examLocation" in update) {
        queryClient.invalidateQueries({ queryKey: ["student", "exam-calendar"] })
      }
    },
  })
}

export function usePutEnrolments(): UseMutationResult<
  SubjectEnrolment[],
  Error,
  EnrolmentListRequest
> {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: EnrolmentListRequest) =>
      request<SubjectEnrolment[]>("/me/student-profile/enrolments", {
        method: "PUT",
        body: JSON.stringify(body satisfies EnrolmentListRequest),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: STUDENT_PROFILE_KEY })
    },
  })
}

export function usePutConfidenceRatings(): UseMutationResult<
  ConfidenceRating[],
  Error,
  { subjectCode: string; ratings: ConfidenceRatingsUpdate["ratings"] }
> {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ subjectCode, ratings }) =>
      request<ConfidenceRating[]>(
        `/me/student-profile/enrolments/${subjectCode}/confidence-ratings`,
        {
          method: "PUT",
          body: JSON.stringify({ ratings } satisfies ConfidenceRatingsUpdate),
        },
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: STUDENT_PROFILE_KEY })
    },
  })
}

export function useCompleteOnboarding(): UseMutationResult<StudentProfile, Error, void> {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () =>
      request<StudentProfile>("/me/student-profile/complete-onboarding", { method: "POST" }),
    /*
     * Write the returned profile into the cache *synchronously*, then
     * invalidate. Invalidating alone is not enough here and the difference is
     * a trap the D7.9 gate walks straight into.
     *
     * `invalidateQueries` marks the query stale and starts a refetch without
     * blocking. `Onboarding.handleFinish` navigates the moment this mutation
     * resolves, so the very next render happens while the cache still holds
     * the pre-completion profile — `onboardingCompletedAt: null`. The student
     * portal's gate reads exactly that field and sends the student back to
     * `/student/onboard`, so finishing onboarding bounced straight back into
     * onboarding and the wizard could never be escaped.
     *
     * The endpoint already returns the updated profile, which is presumably
     * why it returns one at all. Writing it into the cached wrapper (the query
     * holds `{profile, enrolments}`; the response is just the profile) makes
     * the gate's read correct before `navigate` can run. The invalidate stays
     * so the enrolments half is refreshed too.
     *
     * Found by the E2E student journey, which sat on "Question 5 of 5" clicking
     * Finish ten times and never left the wizard.
     */
    onSuccess: (profile) => {
      queryClient.setQueryData<StudentProfileWithEnrolments>(STUDENT_PROFILE_KEY, (old) =>
        old ? { ...old, profile } : old,
      )
      queryClient.invalidateQueries({ queryKey: STUDENT_PROFILE_KEY })
    },
  })
}
