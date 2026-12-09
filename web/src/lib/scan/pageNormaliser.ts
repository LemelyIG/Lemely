import { normalisePage, pageByteBudget, type NormalPage } from "./normalisePage"

/* Normalises each page in the background, from the moment it is picked or shot, so that Send has
 * nothing left to do but put finished pages into the PDF.
 *
 * Pages are keyed by their url: a page that is removed or replaced (a crop, a retake) has a url that is
 * no longer asked for, and its work is cancelled or its result dropped. At most two pages are worked on
 * at once, so a low-end phone is not decoding twenty photos together. The byte budget of a page is its
 * share of the upload limit, so it moves with the page count: when the count changes, only a page whose
 * finished result is over the new share is done again, from its original. */

type Normalise = (blob: Blob, options: { budget: number; signal: AbortSignal }) => Promise<NormalPage>

export interface PageNormaliserDeps {
  /** The page's original picture, from the url it was picked or shot as. */
  load?: (url: string) => Promise<Blob>
  normalise?: Normalise
  /** Pages worked on at once. */
  concurrency?: number
}

export interface PageNormaliser {
  /** The pages now on screen, in order: starts the ones not yet known, drops the ones no longer there, and re-budgets for the count. */
  sync: (urls: readonly string[]) => void
  /** The finished pages for these urls, in order, waiting only for those not finished yet. */
  collect: (urls: readonly string[]) => Promise<NormalPage[]>
  /** Cancels everything; the normaliser can be used again. */
  dispose: () => void
}

interface Entry {
  url: string
  abort: AbortController
  blob: Promise<Blob> | null
  result: NormalPage | null
  /** The budget `result` was made for. */
  budget: number
  active: Promise<void> | null
  failed: boolean
}

export const DEFAULT_CONCURRENCY = 2

export function createPageNormaliser(deps: PageNormaliserDeps = {}): PageNormaliser {
  const load = deps.load ?? ((url: string) => fetch(url).then((response) => response.blob()))
  const normalise: Normalise = deps.normalise ?? ((blob, options) => normalisePage(blob, options))
  const max = deps.concurrency ?? DEFAULT_CONCURRENCY

  const entries = new Map<string, Entry>()
  let budget = pageByteBudget(0)

  let running = 0
  const queue: Array<() => void> = []
  const pump = (): void => {
    while (running < max && queue.length > 0) {
      running += 1
      queue.shift()?.()
    }
  }
  const limited = <T>(task: () => Promise<T>): Promise<T> =>
    new Promise<T>((resolve, reject) => {
      queue.push(() => {
        task()
          .then(resolve, reject)
          .finally(() => {
            running -= 1
            pump()
          })
      })
      pump()
    })

  /** One run of the work for a page, at the budget as it stands when the run starts. A cancelled page
   * does no work if it is still waiting, and its result is dropped if it was already under way. */
  function work(entry: Entry): Promise<void> {
    return limited(async () => {
      const { signal } = entry.abort
      signal.throwIfAborted()
      entry.blob ??= load(entry.url)
      const original = await entry.blob
      signal.throwIfAborted()
      const used = budget
      const result = await normalise(original, { budget: used, signal })
      if (signal.aborted) return
      entry.result = result
      entry.budget = used
    })
  }

  /** The page's result for the budget as it stands, running the work (again) only when it must. One run
   * per page at a time: a caller that finds one under way waits for it and then looks again. */
  async function settle(entry: Entry, retryFailed: boolean): Promise<NormalPage> {
    for (;;) {
      if (entry.active) {
        await entry.active.catch(() => undefined)
        continue
      }
      if (entry.abort.signal.aborted) throw new DOMException("The page was removed", "AbortError")
      if (entry.result && (entry.budget === budget || entry.result.bytes.byteLength <= budget)) return entry.result
      if (entry.failed && !retryFailed) throw new Error("This page could not be prepared")
      entry.failed = false
      const run: Promise<void> = work(entry)
        .catch((error: unknown) => {
          if (!entry.abort.signal.aborted) entry.failed = true
          throw error
        })
        .finally(() => {
          if (entry.active === run) entry.active = null
        })
      entry.active = run
      await run
    }
  }

  function sync(urls: readonly string[]): void {
    const wanted = new Set(urls)
    for (const [url, entry] of entries) {
      if (wanted.has(url)) continue
      entry.abort.abort()
      entries.delete(url)
    }
    budget = pageByteBudget(urls.length)
    for (const url of urls) {
      if (!entries.has(url)) {
        entries.set(url, { url, abort: new AbortController(), blob: null, result: null, budget, active: null, failed: false })
      }
    }
    for (const entry of entries.values()) {
      // In the background: a failure is held on the entry and reported when Send asks for the page.
      if (!entry.failed) void settle(entry, false).catch(() => undefined)
    }
  }

  async function collect(urls: readonly string[]): Promise<NormalPage[]> {
    sync(urls)
    const wanted = urls.map((url) => entries.get(url))
    return Promise.all(wanted.map((entry) => (entry ? settle(entry, true) : Promise.reject(new Error("Unknown page")))))
  }

  function dispose(): void {
    for (const entry of entries.values()) entry.abort.abort()
    entries.clear()
  }

  return { sync, collect, dispose }
}
