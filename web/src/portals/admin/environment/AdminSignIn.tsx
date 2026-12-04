/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 — the switch, then one form naming the environment it signs in to; nothing else on the page. */
import { useEffect, useRef, useState, type FormEvent } from "react"
import { BrandLockup } from "@/components/ui/brand-lockup"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { MAIN_CONTENT_ID } from "@/components/ui/skip-link"
import { getAdminEnv } from "@/lib/adminEnv"
import { ApiError } from "@/lib/api"
import { useAuth } from "@/lib/auth/AuthContext"
import { endSession, peekSessionExpired } from "@/lib/auth/storage"
import { signInFailureMessage } from "@/lib/authOutcome"
import { isDeviceLimitChallenge, type DeviceLimitChallenge } from "@/lib/deviceTypes"
import { DeviceLimitNotice } from "@/portals/auth/DeviceLimitNotice"
import { EnvSwitch } from "./EnvSwitch"

const PANEL_CLASS =
  "flex w-full flex-col gap-5 rounded-lg border border-outline-variant bg-surface-container-lowest p-6 sm:p-8"

/**
 * Sign-in for one environment, rendered by `RequireAuth` in place of the page
 * that needed it. Nothing navigates on success: the session changes and the
 * guard renders the page.
 */
export function AdminSignIn({ wrongRole = false }: { wrongRole?: boolean }) {
  // Fixed at mount: a switch remounts this screen.
  const [env] = useState(getAdminEnv)
  return (
    <div data-portal="teacher" className="lm-admin-tint lm-admin-frame flex min-h-dvh flex-col items-center gap-6 bg-surface px-4 pt-16 pb-12 sm:pt-24">
      <BrandLockup size="md">
        <span className="text-body-sm text-on-surface-variant">Platform admin</span>
      </BrandLockup>
      <div className="w-full max-w-100">
        <EnvSwitch />
      </div>
      <main id={MAIN_CONTENT_ID} tabIndex={-1} className="flex w-full max-w-100 flex-col focus:outline-none">
        {wrongRole ? <WrongRole env={env} /> : <SignInForm env={env} />}
      </main>
    </div>
  )
}

type Env = ReturnType<typeof getAdminEnv>

/**
 * A sign-out removes the control that held focus, and the remount that follows
 * drops it to the body. The heading takes it then, so a keyboard or screen
 * reader user starts here. Focus anything else already holds (the switch, after
 * a switch) stays where it is.
 */
function useHeadingTakesLostFocus() {
  const ref = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    const active = document.activeElement
    if (active === null || active === document.body) ref.current?.focus({ preventScroll: true })
  }, [])
  return ref
}

function WrongRole({ env }: { env: Env }) {
  const headingRef = useHeadingTakesLostFocus()
  return (
    <section className={PANEL_CLASS}>
      <h1 ref={headingRef} tabIndex={-1} className="text-display-md text-on-surface focus:outline-none">
        This account can’t use the admin console.
      </h1>
      <p className="text-body-md text-on-surface-variant">
        Sign in to {env} with a platform admin account instead.
      </p>
      <Button type="button" variant="accent" size="lg" onClick={() => void endSession(undefined, env)}>
        Use another account
      </Button>
    </section>
  )
}

function SignInForm({ env }: { env: Env }) {
  const { login } = useAuth()
  const { reset } = login
  const headingRef = useHeadingTakesLostFocus()
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const [challenge, setChallenge] = useState<DeviceLimitChallenge | null>(null)
  const [failure, setFailure] = useState<string | null>(null)
  // Read on every render, not taken once: the guard's effect sets it after this
  // screen first mounts, and it must survive a switch away and back. Signing in
  // takes it (`AuthProvider`).
  const expired = peekSessionExpired(env)

  // The password goes with this component's state; `reset` lets go of the
  // mutation that carried it, which `AuthProvider` would otherwise keep.
  useEffect(() => () => reset(), [reset])

  const signIn = (confirmDeviceEviction: boolean, deviceToSignOut?: string) => {
    setFailure(null)
    login.mutate(
      { email, password, confirmDeviceEviction, deviceToSignOut },
      {
        onError: (error) => {
          const detail = error instanceof ApiError ? error.detail : undefined
          if (isDeviceLimitChallenge(detail)) {
            // Not a failure: the password was right, and confirming re-sends it.
            setChallenge(detail)
            return
          }
          setChallenge(null)
          setFailure(signInFailureMessage(error))
          setPassword("")
          reset()
        },
      },
    )
  }

  if (challenge) {
    return (
      <DeviceLimitNotice
        challenge={challenge}
        isPending={login.isPending}
        onConfirm={(deviceId) => signIn(true, deviceId)}
        onCancel={() => {
          setChallenge(null)
          setPassword("")
          reset()
        }}
      />
    )
  }

  return (
    <form
      className={PANEL_CLASS}
      onSubmit={(event: FormEvent<HTMLFormElement>) => {
        event.preventDefault()
        signIn(false)
      }}
    >
      <div className="flex flex-col gap-1.5">
        <h1 ref={headingRef} tabIndex={-1} className="text-display-md text-on-surface focus:outline-none">
          Sign in to {env}
        </h1>
        {expired ? (
          <p role="status" className="text-body-md text-on-surface-variant">
            Your session expired. Please sign in again.
          </p>
        ) : null}
      </div>

      <Input
        label="Email"
        type="email"
        required
        autoComplete="username"
        value={email}
        onChange={(event) => setEmail(event.target.value)}
      />
      <Input
        label="Password"
        type="password"
        required
        autoComplete="current-password"
        enterKeyHint="go"
        value={password}
        onChange={(event) => setPassword(event.target.value)}
      />

      {failure ? (
        <p role="alert" className="text-body-sm text-error">
          {failure}
        </p>
      ) : null}

      <Button type="submit" variant="accent" size="lg" loading={login.isPending}>
        {login.isPending ? "Signing in…" : "Sign in"}
      </Button>
    </form>
  )
}
