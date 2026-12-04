/*
 * L3 run controller. A thin React wrapper: the autosave queue, the check poll
 * and the result mappers live in `practiceRunEffects.ts` (unit-tested with fake
 * timers); every decision lives in `practiceRunModel.ts`. The autosave keeps
 * QuizTaker's contract point for point (K18–K25): each keystroke goes to local
 * state and the dirty localStorage cache, a 600 ms debounced save is serialised
 * per question, marked clean only if the cache is unchanged, retried on
 * reconnect and after reload, and flushed (blocking) before a check and before
 * submit. QuizTaker itself is not touched (placement still uses it).
 */
import { useCallback, useEffect, useReducer, useRef, useState } from "react"
import { useNavigate } from "react-router-dom"
import { useQueryClient } from "@tanstack/react-query"
import { useSaveQuizAnswer, useSubmitQuiz } from "@/lib/hooks/usePlacementApi"
import { practiceRunKeys, useCheckQuestion, useFlagQuestion } from "@/lib/hooks/usePracticeRunApi"
import { fetchPracticeCheck, fetchPracticeRun } from "@/lib/practiceRunApi"
import { useOnlineStatus } from "@/lib/online"
import { studentSaveFailureMessage } from "@/lib/studentOutcome"
import { useToast } from "@/components/ui/toast"
import { isCheckLimitReached, type PracticeRun } from "@/lib/practiceRunTypes"
import {
  answerCacheKey,
  readCachedAnswers,
  writeCachedAnswers,
  type CachedAnswers,
} from "@/components/quiz/quizTakerData"
import {
  answerKind,
  blankPositions,
  holdLockedDrafts,
  initialRunState,
  primaryAction,
  limitRevealView,
  releasableDrafts,
  revealView,
  runReducer,
  submitFailureMessage,
  SUBMIT_STILL_CHECKING,
} from "./practiceRunModel"
import {
  CheckDeadlineError,
  createAutosave,
  createFlagQueue,
  heldDraftsKey,
  practiceInvalidationKeys,
  startCheckPoll,
  withCheckDeadline,
  type Autosave,
  type FlagQueue,
  type SaveStatus,
  type Timers,
} from "./practiceRunEffects"

const FLUSH_FAILED =
  "We couldn't save your latest answers, so we haven't submitted yet. Check your connection and try again. Nothing you've written has been lost."

const browserTimers: Timers = {
  setTimeout: (fn, ms) => window.setTimeout(fn, ms),
  clearTimeout: (handle) => window.clearTimeout(handle as number),
}

function safeStorage(): Storage | null {
  try {
    return window.localStorage
  } catch {
    return null
  }
}

export function usePracticeRunController(run: PracticeRun) {
  const id = run.assignmentId
  const navigate = useNavigate()
  const { toast } = useToast()
  const queryClient = useQueryClient()
  const online = useOnlineStatus()
  const saveAnswer = useSaveQuizAnswer(id)
  const submitQuiz = useSubmitQuiz(id)
  const checkQuestion = useCheckQuestion(id)
  const flagQuestion = useFlagQuestion(id)

  const cacheKey = answerCacheKey(id)
  const heldKey = heldDraftsKey(id)
  const initialCache = useRef<CachedAnswers>({})
  // Drafts set aside while the server's locked answer is shown: displayed, never saved or checked, kept in
  // browser storage under their own key, and put back in the editor when the lock lifts (N1, N2).
  const heldRef = useRef<CachedAnswers>({})
  const [state, dispatch] = useReducer(runReducer, undefined, () => {
    const storage = safeStorage()
    const cached = (storage && readCachedAnswers(storage, cacheKey)) ?? {}
    const stored = (storage && readCachedAnswers(storage, heldKey)) ?? {}
    const settled = holdLockedDrafts(run, cached, stored)
    // Held first, so the draft is never only in memory while the cache drops it.
    if (storage && settled.held !== stored) writeCachedAnswers(storage, heldKey, settled.held)
    if (storage && settled.cache !== cached) writeCachedAnswers(storage, cacheKey, settled.cache)
    initialCache.current = settled.cache
    heldRef.current = settled.held
    return initialRunState(run, settled.cache)
  })
  const [saveStatus, setSaveStatus] = useState<Record<string, SaveStatus>>({})
  const [submitting, setSubmitting] = useState(false)
  const submitPending = useRef(false)
  const starts = useRef(new Set<string>())
  const unconfirmedStarts = useRef(new Set<string>())
  const [starting, setStarting] = useState<Record<string, boolean>>({})
  const [heldDrafts, setHeldDrafts] = useState<CachedAnswers>(() => heldRef.current)
  const setHeld = useCallback((next: CachedAnswers) => {
    heldRef.current = next
    const storage = safeStorage()
    if (storage) {
      if (Object.keys(next).length) writeCachedAnswers(storage, heldKey, next)
      else storage.removeItem(heldKey)
    }
    setHeldDrafts(next)
  }, [heldKey])
  const runKey = practiceRunKeys.run(id)

  const current = run.questions[state.index]
  const currentRef = useRef(current?.questionRef)
  currentRef.current = current?.questionRef
  const locked = (ref: string) => state.checks[ref]?.status === "checking" || state.checks[ref]?.status === "checked"
  const lockedRef = useRef(locked)
  lockedRef.current = locked
  const kind = current ? answerKind(current) : "structured"

  const saveMutateAsync = saveAnswer.mutateAsync
  const saveRef = useRef(saveMutateAsync)
  saveRef.current = saveMutateAsync

  const autosaveRef = useRef<Autosave | null>(null)
  const getAutosave = useCallback((): Autosave => {
    if (!autosaveRef.current) {
      autosaveRef.current = createAutosave({
        initial: initialCache.current,
        save: async (questionRef, body) => {
          const owner = autosaveRef.current
          const saved = await saveRef.current({ questionRef, body })
          if (autosaveRef.current !== owner) return
          const key = practiceRunKeys.run(id)
          await queryClient.cancelQueries({ queryKey: key, exact: true })
          if (autosaveRef.current !== owner) return
          queryClient.setQueryData<PracticeRun>(key, (snapshot) => snapshot && ({
            ...snapshot,
            questions: snapshot.questions.map((q) => q.questionRef === questionRef ? {
              ...q, answerText: saved.answerText, workingText: saved.workingText,
            } : q),
          }))
        },
        persist: (cache) => {
          const storage = safeStorage()
          if (storage) writeCachedAnswers(storage, cacheKey, cache)
        },
        onStatus: (questionRef, status) => setSaveStatus((s) => ({ ...s, [questionRef]: status })),
        timers: browserTimers,
      })
    }
    return autosaveRef.current
  }, [cacheKey, id, queryClient])

  const flagMutateAsync = flagQuestion.mutateAsync
  const flagSendRef = useRef(flagMutateAsync)
  flagSendRef.current = flagMutateAsync
  const flagQueueRef = useRef<FlagQueue | null>(null)
  const getFlagQueue = (): FlagQueue => {
    if (!flagQueueRef.current) {
      flagQueueRef.current = createFlagQueue({
        send: async (questionRef, flagged) => {
          const saved = await flagSendRef.current({ questionRef, flagged })
          await queryClient.cancelQueries({ queryKey: runKey, exact: true })
          queryClient.setQueryData<PracticeRun>(runKey, (snapshot) => snapshot && ({
            ...snapshot,
            questions: snapshot.questions.map((q) => q.questionRef === questionRef ? { ...q, flagged: saved.flagged } : q),
          }))
        },
        apply: (questionRef, flagged) => dispatch({ type: "flag", questionRef, flagged }),
        onError: () => toast({ variant: "error", title: "Couldn't save the flag" }),
      })
    }
    return flagQueueRef.current
  }

  useEffect(() => {
    const autosave = getAutosave()
    return () => {
      initialCache.current = autosave.cache()
      autosave.dispose()
      autosaveRef.current = null
    }
  }, [getAutosave])

  useEffect(() => {
    if (online) void getAutosave().retryDirty((ref) => !lockedRef.current(ref))
  }, [online, getAutosave])

  const invalidate = () => {
    for (const queryKey of practiceInvalidationKeys(id)) void queryClient.invalidateQueries({ queryKey })
  }

  const onAnswer = (field: "answerText" | "workingText", value: string) => {
    if (!current || submitPending.current) return
    const ref = current.questionRef
    if (starts.current.has(ref) || locked(ref)) return
    if (heldRef.current[ref]) {
      const { [ref]: _superseded, ...rest } = heldRef.current
      setHeld(rest)
    }
    const draft = getAutosave().cache()[ref]
    const prev = (draft?.dirty ? draft : state.answers[ref]) ?? { answerText: null, workingText: null }
    dispatch({ type: "answer", questionRef: ref, field, value })
    getAutosave().edit(ref, { ...prev, [field]: value })
  }

  const onChoose = (option: string) => onAnswer("answerText", option)

  // ── Check and poll ───────────────────────────────────────────────────
  const polls = useRef(new Map<string, () => void>())
  useEffect(() => {
    const active = polls.current
    return () => {
      for (const stop of active.values()) stop()
      active.clear()
    }
  }, [id])
  useEffect(() => {
    const active = polls.current
    for (const [ref, stop] of active) {
      if (state.checks[ref]?.status !== "checking") {
        stop()
        active.delete(ref)
      }
    }
    for (const [ref, check] of Object.entries(state.checks)) {
      if (check.status !== "checking" || active.has(ref)) continue
      active.set(ref, startCheckPoll({
        fetchCheck: () => fetchPracticeCheck(id, ref),
        onCheck: (check) => {
          dispatch({ type: "checkUpdated", check, reveal: currentRef.current === ref })
          for (const queryKey of practiceInvalidationKeys(id)) void queryClient.invalidateQueries({ queryKey })
        },
        onTimeout: () => dispatch({ type: "checkTimedOut", questionRef: ref }),
        timers: browserTimers,
      }))
    }
  }, [id, queryClient, state.checks])

  // N2: when a question's lock lifts (its check failed or timed out), its held draft goes back in the editor and
  // into the autosave, so what is shown is what gets saved. A newer unsaved edit, if any, wins over the held copy.
  useEffect(() => {
    const free = releasableDrafts(heldRef.current, state.checks).filter((ref) => !starts.current.has(ref))
    if (!free.length) return
    const autosave = getAutosave()
    const rest = { ...heldRef.current }
    for (const ref of free) {
      const pending = autosave.cache()[ref]
      const source = pending?.dirty ? pending : rest[ref]
      const answer = { answerText: source.answerText, workingText: source.workingText }
      delete rest[ref]
      dispatch({ type: "restoreDraft", questionRef: ref, answer })
      autosave.edit(ref, answer)
    }
    setHeld(rest)
    // `heldDrafts` and `starting` are read through refs; listing them re-runs this when a draft is held or a Check ends.
  }, [state.checks, heldDrafts, starting, getAutosave, setHeld])

  async function reconcileLocked(ref: string) {
    const snapshot = await withCheckDeadline((signal) => fetchPracticeRun(id, signal), browserTimers).catch(() => null)
    const question = snapshot?.questions.find((q) => q.questionRef === ref)
    if (!question) return null
    if (question.check?.status !== "checking" && question?.check?.status !== "checked") return false
    queryClient.setQueryData(runKey, snapshot)
    const server = { answerText: question.answerText, workingText: question.workingText }
    // The screen now shows the server answer, so the unsaved draft must not stay in the autosave cache.
    // Stored before `adopt` rewrites the cache, so the draft is on this device at every step.
    const draft = getAutosave().cache()[ref]
    if (draft?.dirty) setHeld({ ...heldRef.current, [ref]: { answerText: draft.answerText, workingText: draft.workingText, dirty: true } })
    getAutosave().adopt(ref, server)
    dispatch({ type: "checkUpdated", check: question.check, answer: server, reveal: false })
    return true
  }

  async function onCheck() {
    if (!current || submitPending.current) return
    const ref = current.questionRef
    if (starts.current.has(ref) || locked(ref)) return
    starts.current.add(ref)
    setStarting((pending) => ({ ...pending, [ref]: true }))
    const autosave = getAutosave()
    const answer = autosave.cache()[ref]?.dirty ? autosave.cache()[ref] : state.answers[ref]
    try {
      if (unconfirmedStarts.current.has(ref)) {
        const reconciled = await reconcileLocked(ref)
        if (reconciled === null) {
          toast({ variant: "error", title: "Couldn't confirm the check", description: "Check your connection and try again." })
          return
        }
        unconfirmedStarts.current.delete(ref)
        if (reconciled) return
      }
      if (!(await autosave.flush([ref]))) {
        if (await reconcileLocked(ref)) return
        throw new Error(FLUSH_FAILED)
      }
      const result = await withCheckDeadline((signal) => checkQuestion.mutateAsync({
        questionRef: ref,
        body: { answerText: answer?.answerText ?? null, workingText: answer?.workingText ?? null },
        signal,
      }), browserTimers)
      const reveal = currentRef.current === ref
      if (isCheckLimitReached(result)) dispatch({ type: "checkLimitReached", questionRef: ref, reveal })
      else dispatch({ type: "checkUpdated", check: result, reveal })
      invalidate()
    } catch (err) {
      const reconciled = await reconcileLocked(ref)
      if (err instanceof CheckDeadlineError && reconciled === null) unconfirmedStarts.current.add(ref)
      if (!reconciled) toast({ variant: "error", title: "Couldn't check this one", description: studentSaveFailureMessage(err) })
    } finally {
      starts.current.delete(ref)
      setStarting((pending) => ({ ...pending, [ref]: false }))
    }
  }

  // ── Navigation, finish and submit (K2, K22, K25, K28–K30) ────────────
  async function submit() {
    if (submitPending.current) return
    if (starts.current.size || Object.values(state.checks).some((check) => check.status === "checking")) {
      dispatch({ type: "submitFailed", message: SUBMIT_STILL_CHECKING })
      return
    }
    submitPending.current = true
    setSubmitting(true)
    dispatch({ type: "clearSubmitError" })
    let submitted = false
    try {
      const autosave = getAutosave()
      const editable = run.questions.map((q) => q.questionRef).filter((ref) => !locked(ref))
      const [answersSaved, flagsSaved] = await Promise.all([autosave.flush(editable), getFlagQueue().flush()])
      if (!answersSaved || !flagsSaved) {
        dispatch({ type: "submitFailed", message: answersSaved ? "We couldn't save your flag. Flag it again before submitting." : FLUSH_FAILED })
        return
      }
      await submitQuiz.mutateAsync()
      if (!Object.values(autosave.cache()).some((entry) => entry.dirty)) safeStorage()?.removeItem(cacheKey)
      // The run is over: a draft set aside on a checked question can no longer be used.
      safeStorage()?.removeItem(heldKey)
      invalidate()
      submitted = true
      navigate(`/student/practice/result/${id}`, { state: { justSubmitted: true } })
    } catch (err) {
      dispatch({ type: "submitFailed", message: submitFailureMessage(err) })
    } finally {
      // After a successful submit the button stays disabled until the route unmounts, so a double tap cannot send twice.
      if (!submitted) {
        submitPending.current = false
        setSubmitting(false)
      }
    }
  }

  function finish() {
    if (blankPositions(run, state).length > 0) dispatch({ type: "openSheet", sheet: "blank" })
    else void submit()
  }

  const currentStarting = current ? starting[current.questionRef] : false
  const primary = currentStarting ? { kind: "checking", label: "Checking…", disabled: true } as const : primaryAction(run, state, online)
  function onPrimary() {
    if (primary.disabled) return
    if (primary.kind === "check") void onCheck()
    else if (primary.kind === "next") dispatch({ type: "next" })
    else if (primary.kind === "finish") finish()
  }
  const onNext = () => (state.index === run.questions.length - 1 ? finish() : dispatch({ type: "next" }))

  function onToggleFlag(ref = current?.questionRef) {
    if (!ref || submitPending.current) return
    void getFlagQueue().toggle(ref, !state.flagged[ref], Boolean(state.flagged[ref]))
  }

  async function onChallenge() {
    if (!current || submitPending.current) return
    const ref = current.questionRef
    const queue = getFlagQueue()
    const saved = state.flagged[ref] ? await queue.flush() : await queue.toggle(ref, true, false)
    if (saved) toast({ variant: "success", title: "Flagged. A teacher will look again." })
  }

  const reveal = state.revealRef && state.limited[state.revealRef]
    ? limitRevealView()
    : state.revealRef
    ? revealView(
        state.checks[state.revealRef],
        run.questions.find((q) => q.questionRef === state.revealRef)?.questionType ?? "",
      )
    : null

  const draft = current ? (autosaveRef.current?.cache() ?? initialCache.current)[current.questionRef] : undefined
  return {
    state,
    current,
    locked: !!current && (currentStarting || locked(current.questionRef) || submitting),
    lockedDraft: current && locked(current.questionRef) ? (heldDrafts[current.questionRef] ?? (draft?.dirty ? draft : null)) : null,
    kind,
    online,
    saveStatus: current ? (saveStatus[current.questionRef] ?? "idle") : "idle",
    primary,
    reveal,
    onAnswer,
    onChoose,
    onPrimary,
    onNext,
    onSkip: () => dispatch({ type: "skip" }),
    onGoTo: (index: number) => dispatch({ type: "goTo", index }),
    onToggleFlag,
    onChallenge,
    openLeave: () => dispatch({ type: "openSheet", sheet: "leave" }),
    closeSheet: () => dispatch({ type: "closeSheet" }),
    leave: () => navigate("/student"),
    goToBlank: () => {
      const first = blankPositions(run, state)[0]
      const index = run.questions.findIndex((q) => q.position === first)
      dispatch({ type: "goTo", index })
    },
    finishAnyway: () => void submit(),
    submitting,
  }
}

export type PracticeRunController = ReturnType<typeof usePracticeRunController>
