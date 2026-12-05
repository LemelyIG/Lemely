/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useLayoutEffect, useReducer, useRef, useState, type FormEvent } from "react"
import { LockKeyOpen } from "@phosphor-icons/react"
import type { AdminEnv } from "@/lib/adminEnv"
import { ApiError } from "@/lib/api"
import { referenceErrorCode } from "@/lib/adminReference"
import { reauthAttempts } from "@/lib/elevation"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Modal } from "@/components/ui/modal"
import "./confirm.css"

/*
 * "Confirm it’s you": the fresh sign-in production writes need. The password
 * lives in this component's state only, is cleared on a refusal and when the
 * dialog closes, and goes nowhere but the reauth request.
 */

interface ReauthDialogProps {
  open: boolean
  /** The signed-in admin, as the field's label names them. */
  name: string
  env?: AdminEnv
  /** Set when a confirmation waits on this sign-in: why it is asked again, and what follows. */
  next?: string
  beginReauth(): symbol | null
  onElevated(attempt: symbol): void
  onCancel(): void
}

function refusal(err: unknown): string {
  if (err instanceof ApiError) {
    const code = referenceErrorCode(err)
    if (code === "wrong_password") return "That password is not right."
    if (err.status === 429) return "Too many tries. Wait a minute, then try again."
    if (err.status === 503) return "Sign-in is not available right now. Try again in a moment."
    if (code === "session_required") return "Your session changed. Sign in again."
  }
  return "Lemely could not check your password. Try again."
}

interface FormState {
  password: string
  pending: boolean
  error: string | null
}
type FormAction =
  | { type: "input"; value: string }
  | { type: "submit" }
  | { type: "refused"; error: string }
  | { type: "elevated" }
  | { type: "close" }

const EMPTY: FormState = { password: "", pending: false, error: null }

/** The form's state. Every way out of a submit, and closing, forgets the password. */
export function reauthForm(state: FormState = EMPTY, event: FormAction): FormState {
  switch (event.type) {
    case "input":
      return { ...state, password: event.value }
    case "submit":
      return { ...state, pending: true, error: null }
    case "refused":
      return { password: "", pending: false, error: event.error }
    case "elevated":
    case "close":
      return EMPTY
  }
}

export function ReauthDialog({ open, name, env = "production", next, beginReauth, onElevated, onCancel }: ReauthDialogProps) {
  const [{ password, pending, error }, dispatch] = useReducer(reauthForm, EMPTY)
  const field = useRef<HTMLInputElement>(null)

  const [attempts] = useState(reauthAttempts)

  function cancel() {
    attempts.abort()
    onCancel()
  }

  // Closing or unmounting forgets the password, including any copy the browser kept in the field.
  useLayoutEffect(() => {
    if (!open) dispatch({ type: "close" })
    return () => attempts.abort()
  }, [open, attempts])
  useLayoutEffect(() => {
    const input = field.current
    return () => {
      if (input) input.value = ""
    }
  }, [])

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!open || !password || attempts.busy) return
    const attempt = beginReauth()
    if (attempt === null) return
    dispatch({ type: "submit" })
    try {
      // False: closed or superseded meanwhile, and nothing was kept.
      if (!(await attempts.run(env, password))) return
      dispatch({ type: "elevated" })
      onElevated(attempt)
    } catch (err) {
      dispatch({ type: "refused", error: refusal(err) })
      field.current?.focus()
    }
  }

  return (
    <Modal
      open={open}
      onClose={cancel}
      size="sm"
      title="Confirm it’s you"
      description="Production actions need a fresh sign-in. You stay elevated for 10 minutes, then Lemely asks again."
    >
      <form className="flex flex-col gap-4" onSubmit={submit}>
        {next ? <p className="m-0 px-1 text-body-sm text-on-surface">{next}</p> : null}
        <Input
          ref={field}
          data-autofocus
          label={`Password for ${name}`}
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(event) => dispatch({ type: "input", value: event.target.value })}
          error={error ?? undefined}
          // The dialog body clips at its edges: room for the focus ring.
          wrapperClassName="px-1"
        />
        <div className="flex items-center justify-end gap-2 border-t border-outline-variant pt-4">
          <Button type="button" variant="secondary" onClick={cancel}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            disabled={!password}
            loading={pending}
            icon={<LockKeyOpen size={16} aria-hidden="true" />}
          >
            Continue
          </Button>
        </div>
      </form>
    </Modal>
  )
}
