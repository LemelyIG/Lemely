import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react"
import { useMutation, type UseMutationResult } from "@tanstack/react-query"
import { activeEnv } from "@/lib/adminEnv"
import { request } from "@/lib/api"
import { deliberateSignOut } from "@/lib/auth/signOut"
import { listQueuedUploads, removeUnsentUploads } from "@/lib/offline/uploadQueue"
import type {
  LoginRequest,
  ParentSignupBody,
  PasswordResetConfirmBody,
  PasswordResetConfirmResponse,
  PasswordResetRequestBody,
  PasswordResetRequestResponse,
  ResendVerificationResponse,
  SignupRequest,
  TokenResponse,
  VerifyEmailBody,
  VerifyEmailCodeBody,
  VerifyEmailResponse,
} from "@/lib/authTypes"
import {
  getDeviceId,
  getSession,
  sessionGeneration,
  setSession,
  endAllSessions,
  subscribeToSession,
  takeSessionExpired,
  type Session,
} from "./storage"

/*
 * Session/auth plumbing shared by every portal. Each network call is a
 * react-query mutation wrapping the typed `request()` client; a successful
 * signup/login/OTP-verify mints a Session that's persisted to localStorage
 * (via lib/auth/storage) and mirrored into this context's state so consumers
 * re-render immediately. `logout()` clears both.
 *
 * No `fallback` is ever passed to `request()` here — an auth failure must
 * surface as a real ApiError, never silently resolve.
 *
 * `verifyEmail`, `verifyEmailCode`, `resendVerification`,
 * `requestPasswordReset` and `confirmPasswordReset` (Task 13, spec §4.4's
 * G-07/G-06) join the group below without an `onSuccess: applySession` of
 * their own: none of the five returns a token, so none of them has a
 * session to mint — that is `login`/`signup`/`parentSignup`'s shape, not
 * this one. Nothing here clears the session on `confirmPasswordReset`
 * either, even though `AuthService.reset_password` revokes every device
 * server-side: G-06 is one of the nine routes `LoginRoute` bounces a
 * signed-in visitor away from (spec §4.4), so this mutation is never
 * reachable with a session in this context to clear in the first place.
 *
 * The phone-code parent login's own two mutations (D3.11) are retired as of
 * the parent-invites design (docs/superpowers/specs/2026-09-08-parent-
 * invites-design.md): `parentSignup` below is their replacement's only
 * session-minting call. The pre-account steps of that flow — requesting and
 * verifying an email code against a specific invite — mint no session of
 * their own and live in `lib/hooks/useParentSignupApi.ts` instead, the same
 * "no `applySession`, because there is nothing to mint yet" split
 * `useInvitesApi.ts`'s own module docstring already draws for
 * `useInvitePreview`/`useRedeemInvite`.
 */

/**
 * Login variables. `confirmDeviceEviction` is the second half of the D5.12
 * handshake: the first attempt is sent without it and may come back 409 with
 * the account's signed-in devices (G-10); the same credentials are re-sent with
 * it once the user has agreed to sign the oldest device out. The password is
 * therefore verified again on confirm, which is what makes the confirmation
 * unforgeable by anyone who did not just type it.
 */
export interface LoginVariables {
  email: string
  password: string
  confirmDeviceEviction?: boolean
  /** Which device to sign out (G-10); see `LoginRequest.deviceToSignOut`. */
  deviceToSignOut?: string
}

/**
 * The two roles a visitor may request for *themselves* on `/signup` (D7.1).
 * `school_admin` and `platform_admin` are privileged and are never offered on
 * this form — narrowing the type here, rather than only in what G-02 renders,
 * means no call site can even construct a signup request for either, not
 * merely that the UI declines to. The server enforces the identical allowlist
 * independently (`_SELF_SERVICE_SIGNUP_ROLES`, `lemely/web/routers/auth.py`)
 * and 403s anything else — this type is belt, that check is suspenders (D1.7,
 * revised in scope but not in spirit by D7.1: a self-registered teacher
 * escalates nothing, every teacher service being ownership-scoped by
 * construction with no super-role bypass).
 */
export type SelfServiceRole = "student" | "teacher"

/**
 * Signup variables. `role` is `SelfServiceRole`, not the wire-level `Role`
 * (`authTypes.ts`), for exactly the reason that type's own comment gives.
 *
 * `acceptedTerms` (D7.11) has no default here either, mirroring
 * `SignupRequestDTO.acceptedTerms`'s own refusal to default it: a caller
 * (G-03) must decide it explicitly, never inherit a silent `false` from this
 * type the way an optional field would let it.
 */
export interface SignupVariables {
  email: string
  password: string
  role: SelfServiceRole
  acceptedTerms: boolean
  displayName?: string
  /** UD-11: required, in any format the person typed; the server normalises it. */
  phone: string
}

interface AuthContextValue {
  session: Session | null
  login: UseMutationResult<TokenResponse, Error, LoginVariables>
  signup: UseMutationResult<TokenResponse, Error, SignupVariables>
  /**
   * `POST /auth/parent/signup` — the session-minting last step of the
   * parent-invites flow (spec §4/§5). `proofToken` (from
   * `useVerifyParentCode`, `useParentSignupApi.ts`) stands in for a password
   * the account does not have yet, the same way the retired phone flow's own
   * code-verify mutation used to stand in for one before D3.11 was
   * superseded. One call both creates the
   * account and links it to the inviting child server-side — see
   * `ParentSignupBody`'s own comment (`authTypes.ts`) — so, unlike
   * `SignupDetails.tsx`'s student/teacher path, nothing here calls
   * `useRedeemInvite` afterwards.
   */
  parentSignup: UseMutationResult<TokenResponse, Error, ParentSignupBody>
  verifyEmail: UseMutationResult<VerifyEmailResponse, Error, { token: string }>
  verifyEmailCode: UseMutationResult<VerifyEmailResponse, Error, { code: string }>
  resendVerification: UseMutationResult<ResendVerificationResponse, Error, void>
  requestPasswordReset: UseMutationResult<PasswordResetRequestResponse, Error, { email: string }>
  confirmPasswordReset: UseMutationResult<
    PasswordResetConfirmResponse,
    Error,
    { token: string; newPassword: string }
  >
  /**
   * A deliberate sign-out. A student with papers not sent yet is asked first
   * (`SignOutConfirm`), because signing out removes them. Resolves true once
   * the session has ended and its caches are cleared, false when they kept it.
   * `beforeEnd` is work the sign-out implies, such as revoking devices, and
   * runs only after the student has agreed.
   */
  logout: (beforeEnd?: () => Promise<void>) => Promise<boolean>
  /** The question `logout` is waiting on, for `SignOutConfirm` to show. */
  signOutPrompt: SignOutPrompt | null
}

export interface SignOutPrompt {
  /** Papers this student has not sent yet. */
  count: number
  /** False once answered: the count stays so the copy holds while the modal closes. */
  open: boolean
  answer: (signOut: boolean) => void
}

const AuthContext = createContext<AuthContextValue | null>(null)

function toSession(result: TokenResponse): Session {
  return {
    accessToken: result.accessToken,
    refreshToken: result.refreshToken,
    userId: result.userId,
    role: result.role,
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  // The environment this provider was mounted for (`null` off the admin host).
  // A switch remounts the provider, so everything below is pinned to it: a
  // sign-in that finishes after a switch is stored where it was requested.
  const [env] = useState(activeEnv)
  const [session, setSessionState] = useState<Session | null>(() => getSession(env))

  // `lib/api.ts` also writes the stored session — it swaps in a silently
  // refreshed access token, and clears the session outright when the server
  // refuses to refresh it. Neither can reach React state on its own, so without
  // this the context would still be holding a session the storage layer had
  // already thrown away, and `RequireAuth` would keep rendering the portal.
  useEffect(() => {
    const unsubscribe = subscribeToSession((next) => {
      if (env === activeEnv()) setSessionState(next)
    })
    if (env !== null) {
      // Another tab can change it between the first render and this effect.
      const stored = getSession(env)
      setSessionState((held) => (JSON.stringify(held) === JSON.stringify(stored) ? held : stored))
    }
    return unsubscribe
  }, [env])

  // Taken as a sign-in starts. If it has changed by the answer, someone signed
  // out or in meanwhile (perhaps in another tab), and theirs is the later word.
  const beginSignIn = () => sessionGeneration(env)

  const applySession = (result: TokenResponse, _variables: unknown, generation: string) => {
    if (generation !== sessionGeneration(env)) throw new Error("The session changed while signing in.")
    const next = toSession(result)
    setSession(next, env)
    // The admin host's inline sign-in only peeks at the expiry; this uses it up.
    if (env !== null) takeSessionExpired(env)
    if (env === activeEnv()) setSessionState(next)
  }

  const login = useMutation({
    mutationFn: ({ email, password, confirmDeviceEviction, deviceToSignOut }: LoginVariables) =>
      request<TokenResponse>("/auth/login", {
        method: "POST",
        env: env ?? undefined,
        body: JSON.stringify({
          email,
          password,
          deviceId: getDeviceId(),
          confirmDeviceEviction: confirmDeviceEviction ?? false,
          deviceToSignOut,
        } satisfies LoginRequest),
      }),
    onMutate: beginSignIn,
    onSuccess: applySession,
  })

  const signup = useMutation({
    mutationFn: ({ email, password, role, acceptedTerms, displayName, phone }: SignupVariables) =>
      request<TokenResponse>("/auth/signup", {
        method: "POST",
        env: env ?? undefined,
        body: JSON.stringify({
          email,
          password,
          role,
          acceptedTerms,
          displayName,
          phone,
          deviceId: getDeviceId(),
        } satisfies SignupRequest),
      }),
    onMutate: beginSignIn,
    onSuccess: applySession,
  })

  // `deviceId` is always freshly read here, exactly like `login`/`signup`
  // above — a caller-supplied value in `ParentSignupBody` is overwritten
  // rather than trusted, the same "this context owns the device id" rule.
  const parentSignup = useMutation({
    mutationFn: (variables: ParentSignupBody) =>
      request<TokenResponse>("/auth/parent/signup", {
        method: "POST",
        env: env ?? undefined,
        body: JSON.stringify({
          ...variables,
          deviceId: getDeviceId(),
        } satisfies ParentSignupBody),
      }),
    onMutate: beginSignIn,
    onSuccess: applySession,
  })

  const verifyEmail = useMutation({
    mutationFn: ({ token }: { token: string }) =>
      request<VerifyEmailResponse>("/auth/verify-email", {
        method: "POST",
        body: JSON.stringify({ token } satisfies VerifyEmailBody),
      }),
  })

  // DS15's companion to `verifyEmail` above: authenticated (the address
  // comes from the caller's own bearer token server-side, per
  // `VerifyEmailCodeBody`'s own comment), so this is a second `/auth/`-
  // prefixed call that skips `api.ts`'s pre-emptive refresh exactly like
  // `resendVerification` below — harmless here for the same reason.
  const verifyEmailCode = useMutation({
    mutationFn: ({ code }: { code: string }) =>
      request<VerifyEmailResponse>("/auth/verify-email/code", {
        method: "POST",
        body: JSON.stringify({ code } satisfies VerifyEmailCodeBody),
      }),
  })

  // Deliberately no request body — `ResendVerificationResponseDTO`'s own
  // docstring is explicit that the caller is read from the bearer token, on
  // both ends: a body-supplied address would let an attacker trigger a send
  // to someone else's inbox. That does mean this is the first *authenticated*
  // call under the `/auth/` prefix: `api.ts`'s `isAuthCall` check (anything
  // starting `/auth/`) exists to keep login/signup/refresh's own 401s from
  // ever being read as "stale token", and as a side effect it also skips this
  // path's pre-emptive refresh and its one-shot 401 retry — both harmless for
  // those public routes, which never depend on the bearer token being fresh.
  // For this route a stale access token can therefore surface as a bare 401
  // instead of transparently refreshing first, same as it would if `api.ts`
  // did not special-case `/auth/` at all. Left as is: `api.ts` is outside
  // this task's file list, and any other authenticated request the same
  // screen fires in the background still refreshes the stored session
  // normally, which this call then picks up on a retry.
  const resendVerification = useMutation({
    mutationFn: () =>
      request<ResendVerificationResponse>("/auth/verify-email/resend", { method: "POST" }),
  })

  const requestPasswordReset = useMutation({
    mutationFn: ({ email }: { email: string }) =>
      request<PasswordResetRequestResponse>("/auth/password-reset/request", {
        method: "POST",
        body: JSON.stringify({ email } satisfies PasswordResetRequestBody),
      }),
  })

  const confirmPasswordReset = useMutation({
    mutationFn: ({ token, newPassword }: { token: string; newPassword: string }) =>
      request<PasswordResetConfirmResponse>("/auth/password-reset/confirm", {
        method: "POST",
        body: JSON.stringify({ token, newPassword } satisfies PasswordResetConfirmBody),
      }),
  })

  const [signOutPrompt, setSignOutPrompt] = useState<SignOutPrompt | null>(null)
  const signingOut = useRef(false)

  const logout = async (beforeEnd?: () => Promise<void>): Promise<boolean> => {
    // One sign-out at a time: a second tap must not open a second question.
    if (signingOut.current) return false
    signingOut.current = true
    try {
      return await deliberateSignOut({
        currentOwner: () => getSession()?.userId,
        unsentIds: async (ownerId) => (await listQueuedUploads()).filter((entry) => entry.ownerId === ownerId).map((entry) => entry.id),
        confirm: (count) =>
          new Promise<boolean>((answer) => setSignOutPrompt({ count, open: true, answer })).finally(() =>
            setSignOutPrompt((asked) => asked && { ...asked, open: false }),
          ),
        beforeEnd,
        removePapers: (ownerId, ids) => removeUnsentUploads(ownerId, ids),
        // `endAllSessions` clears every session on this host (both admin environments) and their cached reads.
        // `subscribeToSession` above mirrors that into state.
        end: () => endAllSessions(),
      })
    } finally {
      signingOut.current = false
    }
  }

  const value: AuthContextValue = {
    session,
    login,
    signup,
    parentSignup,
    verifyEmail,
    verifyEmailCode,
    resendVerification,
    requestPasswordReset,
    confirmPasswordReset,
    logout,
    signOutPrompt,
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error("useAuth must be used within an AuthProvider")
  return ctx
}
