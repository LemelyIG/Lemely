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
import { useCheckQuestion, useFlagQuestion } from "@/lib/hooks/usePracticeRunApi"
import { fetchPracticeCheck } from "@/lib/practiceRunApi"
import { useOnlineStatus } from "@/lib/online"
import { studentSaveFailureMessage } from "@/lib/studentOutcome"
import { useToast } from "@/components/ui/toast"
import type { PracticeRun } from "@/lib/practiceRunTypes"
import {
  answerCacheKey,
  readCachedAnswers,
  writeCachedAnswers,
  type CachedAnswers,
} from "@/components/quiz/quizTakerData"
import {
  answerKind,
  blankPositions,
  initialRunState,
  primaryAction,
  limitRevealView,
  revealView,
  runReducer,
} from "./practiceRunModel"
import {
  checkResultAction,
  createAutosave,
  createFlagQueue,
  practiceInvalidationKeys,
  startCheckPoll,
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
  const initialCache = useRef<CachedAnswers>({})
  const [state, dispatch] = useReducer(runReducer, undefined, () => {
    const storage = safeStorage()
    initialCache.current = (storage && readCachedAnswers(storage, cacheKey)) ?? {}
    return initialRunState(run, initialCache.current)
  })
  const [saveStatus, setSaveStatus] = useState<Record<string, SaveStatus>>({})
  const [submitting, setSubmitting] = useState(false)

  const current = run.questions[state.index]
  const kind = current ? answerKind(current) : "structured"

  const saveMutateAsync = saveAnswer.mutateAsync
  const saveRef = useRef(saveMutateAsync)
  saveRef.current = saveMutateAsync

  const autosaveRef = useRef<Autosave | null>(null)
  const getAutosave = useCallback((): Autosave => {
    if (!autosaveRef.current) {
      autosaveRef.current = createAutosave({
        initial: initialCache.current,
        save: (questionRef, body) => saveRef.current({ questionRef, body }),
        persist: (cache) => {
          const storage = safeStorage()
          if (storage) writeCachedAnswers(storage, cacheKey, cache)
        },
        onStatus: (questionRef, status) => setSaveStatus((s) => ({ ...s, [questionRef]: status })),
        timers: browserTimers,
      })
    }
    return autosaveRef.current
  }, [cacheKey])

  const flagMutateAsync = flagQuestion.mutateAsync
  const flagSendRef = useRef(flagMutateAsync)
  flagSendRef.current = flagMutateAsync
  const flagQueueRef = useRef<FlagQueue | null>(null)
  const getFlagQueue = (): FlagQueue => {
    if (!flagQueueRef.current) {
      flagQueueRef.current = createFlagQueue({
        send: (questionRef, flagged) => flagSendRef.current({ questionRef, flagged }),
        apply: (questionRef, flagged) => dispatch({ type: "flag", questionRef, flagged }),
        onError: () => toast({ variant: "error", title: "Couldn't save the flag" }),
      })
    }
    return flagQueueRef.current
  }

  useEffect(() => {
    const autosave = getAutosave()
    return () => autosave.dispose()
  }, [getAutosave])

  useEffect(() => {
    if (online) void getAutosave().retryDirty()
  }, [online, getAutosave])

  const invalidate = () => {
    for (const queryKey of practiceInvalidationKeys(id)) void queryClient.invalidateQueries({ queryKey })
  }

  const onAnswer = (field: "answerText" | "workingText", value: string) => {
    if (!current) return
    const ref = current.questionRef
    const prev = state.answers[ref] ?? { answerText: null, workingText: null }
    dispatch({ type: "answer", questionRef: ref, field, value })
    getAutosave().edit(ref, { ...prev, [field]: value })
  }

  const onChoose = (option: string) => onAnswer("answerText", option)

  // ── Check and poll ───────────────────────────────────────────────────
  const pendingRef =
    state.revealRef && state.checks[state.revealRef]?.status === "checking" ? state.revealRef : null
  useEffect(() => {
    if (!pendingRef) return
    return startCheckPoll({
      fetchCheck: () => fetchPracticeCheck(id, pendingRef),
      onCheck: (check) => {
        dispatch({ type: "checkUpdated", check })
        invalidate()
      },
      onTimeout: () => dispatch({ type: "checkTimedOut", questionRef: pendingRef }),
      timers: browserTimers,
    })
    // `invalidate` only closes over `id` and the stable query client.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, pendingRef])

  async function onCheck() {
    if (!current) return
    const ref = current.questionRef
    const answer = state.answers[ref] ?? { answerText: null, workingText: null }
    // The check body carries the answer, so only this question's queue must drain first.
    await getAutosave().flush([ref]).catch(() => false)
    try {
      const result = await checkQuestion.mutateAsync({ questionRef: ref, body: { answerText: answer.answerText, workingText: answer.workingText } })
      getAutosave().markClean(ref, answer)
      dispatch(checkResultAction(ref, result))
      invalidate()
    } catch (err) {
      toast({ variant: "error", title: "Couldn't check this one", description: studentSaveFailureMessage(err) })
    }
  }

  // ── Navigation, finish and submit (K2, K22, K25, K28–K30) ────────────
  async function submit() {
    setSubmitting(true)
    dispatch({ type: "clearSubmitError" })
    const ok = await getAutosave().flush()
    if (!ok) {
      setSubmitting(false)
      dispatch({ type: "submitFailed", message: FLUSH_FAILED })
      return
    }
    try {
      await submitQuiz.mutateAsync()
      safeStorage()?.removeItem(cacheKey)
      invalidate()
      navigate(`/student/practice/result/${id}`, { state: { justSubmitted: true } })
    } catch (err) {
      setSubmitting(false)
      dispatch({ type: "submitFailed", message: studentSaveFailureMessage(err) })
    }
  }

  function finish() {
    if (blankPositions(run, state).length > 0) dispatch({ type: "openSheet", sheet: "blank" })
    else void submit()
  }

  const primary = primaryAction(run, state, online)
  function onPrimary() {
    if (primary.disabled) return
    if (primary.kind === "check") void onCheck()
    else if (primary.kind === "next") dispatch({ type: "next" })
    else if (primary.kind === "finish") finish()
  }
  const onNext = () => (state.index === run.questions.length - 1 ? finish() : dispatch({ type: "next" }))

  function onToggleFlag(ref = current?.questionRef) {
    if (!ref) return
    getFlagQueue().toggle(ref, !state.flagged[ref], Boolean(state.flagged[ref]))
  }

  function onChallenge() {
    if (!current) return
    if (!state.flagged[current.questionRef]) onToggleFlag(current.questionRef)
    toast({ variant: "success", title: "Flagged. A teacher will look again." })
  }

  const reveal = state.revealRef && state.limited[state.revealRef]
    ? limitRevealView()
    : state.revealRef
    ? revealView(
        state.checks[state.revealRef],
        run.questions.find((q) => q.questionRef === state.revealRef)?.questionType ?? "",
      )
    : null

  return {
    state,
    current,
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
