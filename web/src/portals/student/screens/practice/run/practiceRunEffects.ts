/*
 * L3 run effects as plain functions: the autosave queue, the check poll, and
 * the small mappers the controller hook uses. Timers and the API are injected,
 * so the node-only Vitest setup can drive them with fake timers. The hook
 * (`usePracticeRunController`) only wires these to React.
 */
import {
  buildRetrySavePayload,
  dirtyQuestionRefs,
  isCacheEntryUnchanged,
  refsToFlush,
  refsToRetry,
  type CachedAnswers,
  type LocalAnswer,
} from "@/components/quiz/quizTakerData"
import { CHECK_POLL_MS, practiceRunKeys } from "@/lib/hooks/usePracticeRunApi"
import { isCheckLimitReached, type PracticeCheck, type PracticeCheckResult } from "@/lib/practiceRunTypes"
import { CHECK_TIMEOUT_MS, type RunAction } from "./practiceRunModel"

export const AUTOSAVE_DEBOUNCE_MS = 600

/**
 * Drafts set aside while a question's answer is locked (the screen shows the server's answer) live under their
 * own key, so `Autosave.adopt` rewriting the answer cache never removes them, and they survive a reload.
 */
export function heldDraftsKey(assignmentId: string): string {
  return `lm.practice.held.${assignmentId}`
}

export type SaveStatus = "idle" | "saving" | "saved" | "error"

export interface Timers {
  setTimeout: (fn: () => void, ms: number) => unknown
  clearTimeout: (handle: unknown) => void
}

export interface AutosaveDeps {
  initial: CachedAnswers
  save: (questionRef: string, body: ReturnType<typeof buildRetrySavePayload>) => Promise<unknown>
  /** Writes the whole cache to localStorage. */
  persist: (cache: CachedAnswers) => void
  onStatus: (questionRef: string, status: SaveStatus) => void
  timers: Timers
  debounceMs?: number
}

export interface Autosave {
  cache: () => CachedAnswers
  edit: (questionRef: string, entry: LocalAnswer) => void
  markClean: (questionRef: string, entry: LocalAnswer) => void
  /** Replaces the question's entry with `entry` (clean) and drops any pending save, so a draft the screen no longer shows is never sent. */
  adopt: (questionRef: string, entry: LocalAnswer) => void
  /** Saves now (blocking). With `refs`, only those questions. True when none of them is left dirty. */
  flush: (refs?: string[]) => Promise<boolean>
  retryDirty: (canSave?: (questionRef: string) => boolean) => Promise<void>
  dispose: () => void
}

export function createAutosave(deps: AutosaveDeps): Autosave {
  const debounceMs = deps.debounceMs ?? AUTOSAVE_DEBOUNCE_MS
  let cache: CachedAnswers = deps.initial
  let disposed = false
  const handles = new Map<string, unknown>()
  const chains = new Map<string, Promise<void>>()
  const busy = new Set<string>()

  const write = (ref: string, entry: LocalAnswer, dirty: boolean): void => {
    if (disposed) return
    cache = { ...cache, [ref]: { ...entry, dirty } }
    deps.persist(cache)
  }

  const cancel = (ref: string): void => {
    const handle = handles.get(ref)
    if (handle !== undefined) {
      deps.timers.clearTimeout(handle)
      handles.delete(ref)
    }
  }

  const enqueue = (ref: string): Promise<void> => {
    const runSave = async (): Promise<void> => {
      const entry = cache[ref]
      if (disposed || !entry || !entry.dirty) return
      const sent: LocalAnswer = { answerText: entry.answerText, workingText: entry.workingText }
      deps.onStatus(ref, "saving")
      try {
        await deps.save(ref, buildRetrySavePayload(sent))
      } catch {
        if (!disposed) deps.onStatus(ref, "error")
        return
      }
      if (disposed || !isCacheEntryUnchanged(cache[ref], sent)) return
      write(ref, sent, false)
      deps.onStatus(ref, "saved")
    }
    const prev = chains.get(ref) ?? Promise.resolve()
    const chained: Promise<void> = prev.then(runSave, runSave).then(() => {
      if (chains.get(ref) === chained) {
        chains.delete(ref)
        busy.delete(ref)
      }
    })
    chains.set(ref, chained)
    busy.add(ref)
    return chained
  }

  return {
    cache: () => cache,
    edit(ref, entry) {
      if (disposed) return
      write(ref, entry, true)
      cancel(ref)
      handles.set(
        ref,
        deps.timers.setTimeout(() => {
          handles.delete(ref)
          void enqueue(ref)
        }, debounceMs),
      )
    },
    markClean(ref, entry) {
      // A newer edit stays dirty and keeps its debounce, so it still gets saved.
      if (!isCacheEntryUnchanged(cache[ref], entry)) return
      cancel(ref)
      write(ref, entry, false)
    },
    adopt(ref, entry) {
      cancel(ref)
      write(ref, entry, false)
    },
    async flush(refs) {
      for (const ref of refs ?? [...handles.keys()]) cancel(ref)
      const pending = refs ?? refsToFlush(cache, busy)
      await Promise.all(pending.map(enqueue))
      const dirty = dirtyQuestionRefs(cache)
      return refs ? refs.every((r) => !dirty.includes(r)) : dirty.length === 0
    },
    async retryDirty(canSave = () => true) {
      await Promise.all(refsToRetry(cache, busy).filter(canSave).map(enqueue))
    },
    dispose() {
      disposed = true
      for (const ref of [...handles.keys()]) cancel(ref)
    },
  }
}

export class CheckDeadlineError extends Error {}

/** Bound a request even when it never settles (for example, while auth is being refreshed). */
export async function withCheckDeadline<T>(
  request: (signal: AbortSignal) => Promise<T>,
  timers: Timers,
): Promise<T> {
  const controller = new AbortController()
  let handle: unknown
  const timeout = new Promise<never>((_, reject) => {
    handle = timers.setTimeout(() => {
      reject(new CheckDeadlineError("Check request timed out"))
      controller.abort()
    }, CHECK_TIMEOUT_MS)
  })
  try {
    return await Promise.race([request(controller.signal), timeout])
  } finally {
    timers.clearTimeout(handle)
  }
}

export interface CheckPollDeps {
  fetchCheck: () => Promise<PracticeCheck>
  onCheck: (check: PracticeCheck) => void
  onTimeout: () => void
  timers: Timers
  intervalMs?: number
  timeoutMs?: number
}

/** Polls one running check every `intervalMs` until it settles or `timeoutMs` passes. Returns a stop function. */
export function startCheckPoll(deps: CheckPollDeps): () => void {
  const intervalMs = deps.intervalMs ?? CHECK_POLL_MS
  const timeoutMs = deps.timeoutMs ?? CHECK_TIMEOUT_MS
  let stopped = false
  let pollHandle: unknown

  const stop = (): void => {
    stopped = true
    deps.timers.clearTimeout(pollHandle)
    deps.timers.clearTimeout(timeoutHandle)
  }

  const schedule = (): void => {
    pollHandle = deps.timers.setTimeout(() => void tick(), intervalMs)
  }

  const tick = async (): Promise<void> => {
    let next: PracticeCheck | null = null
    try {
      next = await deps.fetchCheck()
    } catch {
      next = null
    }
    if (stopped) return
    if (next && next.status !== "checking") {
      stop()
      deps.onCheck(next)
      return
    }
    schedule()
  }

  const timeoutHandle = deps.timers.setTimeout(() => {
    if (stopped) return
    stop()
    deps.onTimeout()
  }, timeoutMs)
  schedule()
  return stop
}

/** A 429 `limitReached` becomes `checkLimitReached`; a real check becomes `checkUpdated`. */
export function checkResultAction(questionRef: string, result: PracticeCheckResult): RunAction {
  return isCheckLimitReached(result)
    ? { type: "checkLimitReached", questionRef }
    : { type: "checkUpdated", check: result }
}

/** The mutation hooks do not invalidate, so the controller does it after a check or submit. */
export function practiceInvalidationKeys(id: string): (readonly string[])[] {
  return [practiceRunKeys.run(id), practiceRunKeys.summary(id)]
}

export interface FlagQueueDeps {
  send: (questionRef: string, flagged: boolean) => Promise<unknown>
  /** Puts a flag value on screen (optimistic update or rollback). */
  apply: (questionRef: string, flagged: boolean) => void
  onError: (questionRef: string) => void
}

export interface FlagQueue {
  /** `before` is the on-screen value ahead of this toggle. Only the first toggle per question reads it. */
  toggle: (questionRef: string, next: boolean, before: boolean) => Promise<boolean>
  flush: () => Promise<boolean>
}

/**
 * Sends flag toggles one at a time per question, in order. A failure rolls the
 * screen back to the last value the server confirmed, but only when no newer
 * toggle is queued behind it, so a double toggle cannot strand a wrong value.
 */
export function createFlagQueue(deps: FlagQueueDeps): FlagQueue {
  const confirmed = new Map<string, boolean>()
  const chains = new Map<string, Promise<boolean>>()
  const latest = new Map<string, number>()
  let seq = 0

  return {
    toggle(ref, next, before) {
      if (!confirmed.has(ref)) confirmed.set(ref, before)
      const mine = ++seq
      latest.set(ref, mine)
      deps.apply(ref, next)
      const run = async (): Promise<boolean> => {
        try {
          await deps.send(ref, next)
          confirmed.set(ref, next)
          return true
        } catch {
          if (latest.get(ref) === mine) {
            deps.apply(ref, confirmed.get(ref) ?? before)
            deps.onError(ref)
          }
          return false
        } finally {
          if (latest.get(ref) === mine) chains.delete(ref)
        }
      }
      const prev = chains.get(ref) ?? Promise.resolve()
      const pending = prev.then(run)
      chains.set(ref, pending)
      return pending
    },
    async flush() {
      return (await Promise.all(chains.values())).every(Boolean)
    },
  }
}
