/* Hallmark · pre-emit critique: P4 H4 E3 S3 R4 V3 */
import { useEffect, useRef, useState } from "react"
import { Link } from "react-router-dom"
import { CheckCircle, EnvelopeSimple, LinkBreak, WarningCircle } from "@phosphor-icons/react"
import { Button, buttonVariants } from "@/components/ui/button"
import { SkipLink, MAIN_CONTENT_ID } from "@/components/ui/skip-link"
import { cn } from "@/lib/utils"
import {
  UNSUBSCRIBE_COPY,
  focusesHeading,
  hasToken,
  readToken,
  submitUnsubscribe,
  type UnsubscribeState,
} from "./emailUnsubscribeModel"

/*
 * `/email/unsubscribe?token=…`: where the footer line of a parent's instant email lands. Public and
 * outside every gate (the reader may be signed out). It never changes anything on arrival; only the
 * button POSTs, so a mail scanner or link preview that opens the page unsubscribes nobody.
 *
 * Parent surface: no Binny. The one decision gets the whole screen, the way the other full-page
 * states do (`FullPageState`), with a tinted icon tile instead of a doodle.
 */

const TILE: Record<UnsubscribeState, { tone: string; Icon: typeof EnvelopeSimple }> = {
  confirm: { tone: "bg-primary-container text-on-primary-container", Icon: EnvelopeSimple },
  working: { tone: "bg-primary-container text-on-primary-container", Icon: EnvelopeSimple },
  done: { tone: "bg-success-container text-on-success-container", Icon: CheckCircle },
  invalid: { tone: "bg-surface-container-high text-on-surface-variant", Icon: LinkBreak },
  rate: { tone: "bg-tertiary-container text-on-tertiary-container", Icon: WarningCircle },
  failed: { tone: "bg-tertiary-container text-on-tertiary-container", Icon: WarningCircle },
}

export function EmailUnsubscribe() {
  const [token] = useState(() => readToken(window.location.search))
  const [state, setState] = useState<UnsubscribeState>(hasToken(token) ? "confirm" : "invalid")
  const headingRef = useRef<HTMLHeadingElement>(null)
  const pressed = useRef(false)

  // The pressed button is disabled and then replaced, which drops focus to the page: bring it to the
  // answer, and let the heading say it (so the live region below is not also read).
  useEffect(() => {
    if (focusesHeading(state, pressed.current)) headingRef.current?.focus()
  }, [state])

  // This page is for one reader holding one link: keep it out of search results.
  useEffect(() => {
    document.title = "Turn off emails · Lemely"
    const meta = document.createElement("meta")
    meta.name = "robots"
    meta.content = "noindex, nofollow"
    document.head.appendChild(meta)
    return () => meta.remove()
  }, [])

  async function turnOff() {
    pressed.current = true
    setState("working")
    setState(await submitUnsubscribe(token))
  }

  const copy = UNSUBSCRIBE_COPY[state]
  const { tone, Icon } = TILE[state]
  const retry = state === "failed" || state === "rate"

  return (
    <div className="lm-standalone-top flex min-h-dvh flex-col bg-surface">
      <SkipLink />
      <main
        id={MAIN_CONTENT_ID}
        tabIndex={-1}
        className="mx-auto flex w-full max-w-md flex-1 flex-col items-center justify-center gap-6 px-6 py-16 text-center focus:outline-none"
      >
        <span
          className={cn("grid size-20 place-items-center rounded-2xl", tone)}
          aria-hidden="true"
        >
          <Icon size={40} weight="duotone" />
        </span>

        <div className="flex flex-col gap-2">
          <h1 ref={headingRef} tabIndex={-1} className="text-display-md text-balance text-on-surface focus:outline-none">
            {copy.title}
          </h1>
          <p className="text-body-md text-pretty text-on-surface-variant">{copy.body}</p>
        </div>

        <div className="mt-2 flex w-full flex-col items-stretch justify-center gap-2 sm:w-auto sm:flex-row">
          {state === "confirm" || state === "working" || retry ? (
            <Button
              variant="primary"
              size="md"
              className="min-h-11"
              disabled={state === "working"}
              onClick={() => void turnOff()}
            >
              {state === "working" ? "Turning off" : retry ? "Try again" : "Turn off"}
            </Button>
          ) : null}
          {state === "done" || state === "invalid" ? (
            <Link
              to="/parent/emails"
              className={cn(buttonVariants({ variant: "primary", size: "md" }), "min-h-11")}
            >
              Open Emails
            </Link>
          ) : null}
        </div>
      </main>
    </div>
  )
}
