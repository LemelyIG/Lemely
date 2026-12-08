/*
 * L3 run controller. A thin React wrapper: the autosave queue and the flag
 * queue live in `practiceRunEffects.ts` (unit-tested with fake timers); every
 * decision lives in `practiceRunModel.ts`. The autosave keeps QuizTaker's
 * contract point for point (K18–K25): each keystroke goes to local state and
 * the dirty localStorage cache, a 600 ms debounced save is serialised per
 * question, marked clean only if the cache is unchanged, retried on reconnect
 * and after reload, and flushed (blocking) before submit. The set is answered,
 * submitted and marked once at the end. QuizTaker itself is not touched
 * (placement still uses it).
 */
import { useCallback, useEffect, useReducer, useRef, useState } from "react"
import { useNavigate } from "react-router-dom"
import { useQueryClient } from "@tanstack/react-query"
import { useSaveQuizAnswer, useSubmitQuiz } from "@/lib/hooks/usePlacementApi"
import { practiceRunKeys, useFlagQuestion } from "@/lib/hooks/usePracticeRunApi"
import { fetchPracticeRun } from "@/lib/practiceRunApi"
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
import { answerKind, blankPositions, initialRunState, primaryAction, runReducer, runRedirect } from "./practiceRunModel"
import {
  createAutosave,
  createFlagQueue,
  practiceInvalidationKeys,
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
  const flagQuestion = useFlagQuestion(id)

  const cacheKey = answerCacheKey(id)
  const initialCache = useRef<CachedAnswers>({})
  const [state, dispatch] = useReducer(runReducer, undefined, () => {
    const storage = safeStorage()
    const cached = (storage && readCachedAnswers(storage, cacheKey)) ?? {}
    initialCache.current = cached
    return initialRunState(run, cached)
  })
  const [saveStatus, setSaveStatus] = useState<Record<string, SaveStatus>>({})
  const [submitting, setSubmitting] = useState(false)
  const submitPending = useRef(false)
  const runKey = practiceRunKeys.run(id)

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
    if (online) void getAutosave().retryDirty()
  }, [online, getAutosave])

  const invalidate = () => {
    for (const queryKey of practiceInvalidationKeys(id)) void queryClient.invalidateQueries({ queryKey })
  }

  const onAnswer = (field: "answerText" | "workingText", value: string) => {
    if (!current || submitPending.current) return
    const ref = current.questionRef
    const draft = getAutosave().cache()[ref]
    const prev = (draft?.dirty ? draft : state.answers[ref]) ?? { answerText: null, workingText: null }
    dispatch({ type: "answer", questionRef: ref, field, value })
    getAutosave().edit(ref, { ...prev, [field]: value })
  }

  const onChoose = (option: string) => onAnswer("answerText", option)

  // ── Navigation, finish and submit (K2, K22, K25, K28–K30) ────────────
  /**
   * True when the server already holds this run as submitted or marked. A submit that timed out or
   * dropped may still have been recorded, and from then on every save and every second submit is
   * refused, so only the server can say whether the student is stuck or already done.
   */
  async function serverHoldsSubmit(): Promise<boolean> {
    try {
      return runRedirect(await fetchPracticeRun(id)) === "result"
    } catch {
      return false
    }
  }

  async function submit() {
    if (submitPending.current) return
    submitPending.current = true
    setSubmitting(true)
    dispatch({ type: "clearSubmitError" })
    let submitted = false
    try {
      const autosave = getAutosave()
      const refs = run.questions.map((q) => q.questionRef)
      const [answersSaved, flagsSaved] = await Promise.all([autosave.flush(refs), getFlagQueue().flush()])
      if (!answersSaved || !flagsSaved) {
        dispatch({ type: "submitFailed", message: answersSaved ? "We couldn't save your flag. Flag it again before submitting." : FLUSH_FAILED })
        return
      }
      try {
        await submitQuiz.mutateAsync()
      } catch (err) {
        if (!(await serverHoldsSubmit())) {
          dispatch({ type: "submitFailed", message: studentSaveFailureMessage(err) })
          return
        }
      }
      if (!Object.values(autosave.cache()).some((entry) => entry.dirty)) safeStorage()?.removeItem(cacheKey)
      invalidate()
      submitted = true
      navigate(`/student/practice/result/${id}`, { state: { justSubmitted: true } })
    } catch (err) {
      dispatch({ type: "submitFailed", message: studentSaveFailureMessage(err) })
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

  const primary = primaryAction(run, state)
  function onPrimary() {
    if (primary.kind === "next") dispatch({ type: "next" })
    else finish()
  }

  function onToggleFlag(ref = current?.questionRef) {
    if (!ref || submitPending.current) return
    void getFlagQueue().toggle(ref, !state.flagged[ref], Boolean(state.flagged[ref]))
  }

  return {
    state,
    current,
    locked: !!current && submitting,
    kind,
    online,
    saveStatus: current ? (saveStatus[current.questionRef] ?? "idle") : "idle",
    primary,
    onAnswer,
    onChoose,
    onPrimary,
    onGoTo: (index: number) => dispatch({ type: "goTo", index }),
    onToggleFlag,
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
