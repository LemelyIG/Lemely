/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
// web/src/portals/student/screens/practice/run/PracticeRun.tsx
import { useLayoutEffect, useRef, type KeyboardEvent } from "react"
import type { PracticeRun as Run } from "@/lib/practiceRunTypes"
import { Kbd } from "@/components/ui/kbd"
import { checkIsFullMarks, enterTarget, keyAction, mcqTiles } from "./practiceRunModel"
import { usePracticeRunController } from "./usePracticeRunController"
import { useFitViewport } from "./useFitViewport"
import { RunHeader } from "./RunHeader"
import { QuestionBody } from "./QuestionBody"
import { OfflineBanner } from "./RunStates"
import { RevealSheet } from "./RevealSheet"
import { BlankSheet, LeaveSheet } from "./RunSheets"
import "./practiceRun.css"

export function PracticeRun({ run }: { run: Run }) {
  const ctl = usePracticeRunController(run)
  const fit = useFitViewport<HTMLDivElement>()
  const q = ctl.current
  const answer = q ? (ctl.state.answers[q.questionRef] ?? { answerText: null, workingText: null }) : { answerText: null, workingText: null }
  const check = q ? ctl.state.checks[q.questionRef] : undefined
  const locked = ctl.locked
  const revealOpen = ctl.state.revealRef !== null

  const prompt = useRef<HTMLDivElement>(null)
  const focusNext = useRef(false)
  useLayoutEffect(() => {
    if (!focusNext.current) return
    focusNext.current = false
    prompt.current?.focus()
  }, [q?.questionRef])

  function onNext() {
    if (ctl.state.index < run.questions.length - 1) focusNext.current = true
    ctl.onNext()
  }

  function onKey(e: KeyboardEvent<HTMLDivElement>) {
    const target = e.target
    if (e.defaultPrevented || !(target instanceof HTMLElement) || !e.currentTarget.contains(target)) return
    const action = keyAction(e.key, {
      kind: ctl.kind,
      optionCount: q?.mcqOptions?.length ?? 0,
      blocked: ctl.state.sheet !== null || e.metaKey || e.ctrlKey || e.altKey,
      inTextField: target.tagName === "INPUT" || target.tagName === "TEXTAREA",
      inTextarea: target.tagName === "TEXTAREA",
    })
    if (!action) return
    if (action.type === "primary") {
      const enter = enterTarget(revealOpen ? (ctl.reveal?.kind ?? null) : null, target.tagName === "BUTTON")
      if (enter === "native") return
      e.preventDefault()
      if (enter === "next") onNext()
      else ctl.onPrimary()
      return
    }
    const group = target.closest('[role="radiogroup"]')
    if (!locked && q && group) {
      e.preventDefault()
      group.querySelectorAll<HTMLButtonElement>('button[role="radio"]')[action.index]?.focus()
      ctl.onChoose(mcqTiles(q.mcqOptions ?? [])[action.index].option)
    }
  }

  if (!q) return null
  const p = ctl.primary
  return (
    <div ref={fit} onKeyDown={onKey} className="relative mx-auto flex min-h-[calc(100dvh-4rem)] w-full max-w-[640px] flex-col sidebar:pt-3">
      <h1 className="sr-only">{run.title}</h1>
      <RunHeader run={run} ctl={ctl} />
      {!ctl.online ? <OfflineBanner /> : null}
      <QuestionBody
        promptRef={prompt}
        question={q}
        kind={ctl.kind}
        answer={answer}
        locked={locked}
        correct={checkIsFullMarks(check)}
        dim={revealOpen}
        saveStatus={ctl.saveStatus}
        onAnswer={ctl.onAnswer}
        onChoose={ctl.onChoose}
      />
      {ctl.lockedDraft ? (
        <details className="mx-[18px] rounded-lg bg-surface-container p-3 text-on-surface">
          <summary>See your unsaved draft</summary>
          <p>Your saved answer is locked. This draft stays on this device and won't be marked.</p>
          {ctl.lockedDraft.answerText ? <p className="whitespace-pre-wrap break-words">{ctl.lockedDraft.answerText}</p> : null}
          {ctl.lockedDraft.workingText ? <p className="whitespace-pre-wrap break-words">{ctl.lockedDraft.workingText}</p> : null}
        </details>
      ) : null}
      {!revealOpen ? (
        <div className="grid gap-1 px-[18px] pb-[26px] pt-2.5">
          {ctl.state.submitError ? <p role="alert" className="m-0 text-center font-sans text-[13px] text-error">{ctl.state.submitError}</p> : null}
          <button
            type="button"
            onClick={ctl.onPrimary}
            disabled={p.disabled || ctl.submitting}
            aria-disabled={p.disabled || ctl.submitting}
            className="min-h-[50px] w-full rounded-[18px] bg-primary font-sans text-[15.5px] font-bold text-on-primary shadow-hover disabled:bg-surface-container-high disabled:text-on-surface-variant disabled:shadow-none"
          >
            {ctl.submitting ? "Submitting…" : p.label}
            <Kbd className="ms-2 hidden bg-on-primary/20 text-current sidebar:inline">Enter</Kbd>
          </button>
          {ctl.state.submitError && p.kind !== "finish" ? (
            <button type="button" onClick={ctl.finishAnyway} disabled={ctl.submitting} className="min-h-11 justify-self-center px-3.5 font-sans text-[14px] font-semibold text-on-surface-variant">
              Retry submission
            </button>
          ) : null}
          {!ctl.online && p.kind === "waitOnline" ? (
            <button type="button" onClick={ctl.onSkip} className="min-h-11 justify-self-center px-3.5 font-sans text-[14px] font-semibold text-on-surface-variant">
              Skip to next question
            </button>
          ) : null}
          {ctl.kind === "mcq" ? (
            <p className="m-0 mt-2.5 hidden text-center font-sans text-[13px] text-on-surface-variant sidebar:block">
              With an answer focused, press <Kbd>A</Kbd>–<Kbd>D</Kbd> to choose
            </p>
          ) : null}
        </div>
      ) : null}
      {ctl.reveal ? (
        <RevealSheet
          view={ctl.reveal}
          isLast={ctl.state.index === run.questions.length - 1}
          onNext={onNext}
          onRetry={ctl.onPrimary}
          onChallenge={ctl.onChallenge}
        />
      ) : null}
      <LeaveSheet open={ctl.state.sheet === "leave"} position={q.position} onKeepGoing={ctl.closeSheet} onLeave={ctl.leave} />
      <BlankSheet
        open={ctl.state.sheet === "blank"}
        run={run}
        state={ctl.state}
        onGoTo={ctl.goToBlank}
        onFinish={ctl.finishAnyway}
        onClose={ctl.closeSheet}
        submitting={ctl.submitting}
      />
    </div>
  )
}
