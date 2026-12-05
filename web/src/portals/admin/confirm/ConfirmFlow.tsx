/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState, useSyncExternalStore } from "react"
import { Button } from "@/components/ui/button"
import { Modal } from "@/components/ui/modal"
import { useUnsaved } from "../screens/reference/useUnsaved"
import { CancelWindowToast, windowAnnouncement } from "./CancelWindowToast"
import { CountdownConfirmDialog } from "./CountdownConfirmDialog"
import { ReauthDialog } from "./ReauthDialog"
import { createConfirmController, type ConfirmController, type ConfirmDeps } from "./confirmMachine"
import type { ConfirmCopy, LeaveQuestion } from "./confirmCopy"

/*
 * The kit put together: one controller per confirmation intent, and the
 * dialog, the re-auth and the cancel-window toast it shows in turn. The screen
 * that owns the intent keeps its request identity and body; `submit` and
 * `check` always read the latest ones.
 */

/**
 * A controller for this component's lifetime. `resetKey` is the preview and
 * the choice (full or partial): when it changes, the confirmation starts over.
 */
export function useConfirmation<T>(deps: ConfirmDeps<T>, resetKey: string): ConfirmController {
  const latest = useRef(deps)
  useEffect(() => {
    latest.current = deps
  })
  const [controller] = useState(() =>
    createConfirmController<T>({
      ...deps,
      submit: (signal) => latest.current.submit(signal),
      check: () => latest.current.check(),
    }),
  )
  useEffect(() => {
    controller.start()
    return () => controller.stop()
  }, [controller])
  const seen = useRef(resetKey)
  useEffect(() => {
    if (seen.current === resetKey) return
    seen.current = resetKey
    controller.changed()
  }, [controller, resetKey])
  return controller
}

interface ConfirmFlowProps {
  controller: ConfirmController
  copy: ConfirmCopy
  /** The signed-in admin, named by the password field. */
  adminName: string
}

interface LeaveGuardProps {
  question: LeaveQuestion
  /** The question opened: hold the window so its answer can't change under the cursor. */
  onAsk?(): void
  /** Stayed: a fresh window. */
  onStay?(): void
  /** Leaving: cancel what has not been sent. */
  onLeave?(): void
}

/**
 * Mounted in the window, the hold and while sending: leaving the screen (a
 * link, Back) waits on this question, and closing the tab asks first. Leaving
 * in the window cancels (nothing sent); leaving while sending may lose the answer.
 */
function LeaveGuard({ question, onAsk, onStay, onLeave }: LeaveGuardProps) {
  const guard = useUnsaved(true)
  const ask = useRef(onAsk)
  useEffect(() => {
    ask.current = onAsk
  })
  useEffect(() => {
    if (guard.asking) ask.current?.()
  }, [guard.asking])
  const stay = () => {
    guard.stay()
    onStay?.()
  }
  return (
    <Modal
      open={guard.asking}
      onClose={stay}
      size="sm"
      historyEntry={false}
      title={question.title}
      footer={
        <div data-primary-first className="flex flex-wrap justify-end gap-2">
          <Button variant="primary" data-autofocus onClick={stay}>
            Stay
          </Button>
          <Button
            variant="ghost"
            onClick={() => {
              onLeave?.()
              guard.confirm()
            }}
          >
            {question.leave}
          </Button>
        </div>
      }
    >
      <p className="m-0 text-body-md text-on-surface">{question.body}</p>
    </Modal>
  )
}

export function ConfirmFlow({ controller, copy, adminName }: ConfirmFlowProps) {
  const { state, now } = useSyncExternalStore(controller.subscribe, controller.getSnapshot, controller.getSnapshot)

  switch (state.phase) {
    case "idle":
      return null
    case "reauth":
      return (
        <ReauthDialog
          open
          name={adminName}
          env={controller.env}
          next={state.resend ? copy.againText : undefined}
          beginReauth={controller.beginReauth}
          onElevated={controller.elevated}
          onCancel={() => controller.cancel()}
        />
      )
    case "reading":
    case "ready": {
      const msLeft = state.phase === "ready" ? 0 : state.unlockAt - (state.hiddenAt ?? now)
      return (
        <CountdownConfirmDialog
          open
          copy={copy}
          msLeft={Math.max(0, msLeft)}
          onConfirm={controller.confirm}
          onCancel={() => controller.cancel()}
        />
      )
    }
    case "window":
    case "held": {
      const msLeft = state.phase === "window" ? Math.max(0, state.sendAt - now) : null
      // One guard across window and hold, so the question stays open while the window waits on it.
      return (
        <>
          {msLeft === null ? (
            <CancelWindowToast text={copy.heldText} announce={copy.heldText} />
          ) : (
            <CancelWindowToast
              text={copy.windowText(Math.ceil(msLeft / 1000))}
              announce={windowAnnouncement(copy, msLeft)}
              msLeft={msLeft}
              onCancel={() => controller.cancel()}
            />
          )}
          <LeaveGuard
            key="leave"
            question={copy.leave.window}
            onAsk={controller.hold}
            onStay={controller.resume}
            onLeave={() => controller.cancel("left")}
          />
        </>
      )
    }
    case "sending":
      return (
        <>
          <CancelWindowToast text={copy.nowText} announce={copy.nowText} />
          <LeaveGuard key="leave" question={copy.leave.sending} />
        </>
      )
    case "done":
      return <CancelWindowToast text={copy.doneText} announce={copy.doneText} onDismiss={controller.dismiss} />
    case "unknown":
      return (
        <CancelWindowToast
          text={copy.unknownText}
          announce={copy.unknownText}
          onCheck={controller.check}
          checking={state.checking}
          onDismiss={state.checking ? undefined : controller.dismiss}
          dismissLabel="Close and check history later"
        />
      )
    case "failed": {
      const text = copy.failedText(state.error)
      return <CancelWindowToast text={text} announce={text} onDismiss={controller.dismiss} />
    }
    case "cancelled": {
      if (state.reason === "left") return null
      const text = copy.cancelledText(state.reason)
      return <CancelWindowToast text={text} announce={text} onDismiss={controller.dismiss} />
    }
  }
}
