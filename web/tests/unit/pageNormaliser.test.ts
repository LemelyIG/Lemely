import { describe, expect, it, vi } from "vitest"

import { pageByteBudget, type NormalPage } from "@/lib/scan/normalisePage"
import { createPageNormaliser } from "@/lib/scan/pageNormaliser"

/*
 * Pages are made ready in the background as they are picked or shot, so Send has little left to do.
 * `normalise` here is a stand-in that takes as long as the test lets it and answers with a page of a
 * chosen size, so what is under test is the queue: when work starts, what is reused, what is dropped,
 * and when a page is done again for a new budget.
 */

const MB = 1_000_000

interface Call {
  url: string
  budget: number
  signal: AbortSignal
}

function setup(options: { sizes?: Record<string, number>; concurrency?: number } = {}) {
  const calls: Call[] = []
  const gates = new Map<string, { promise: Promise<void>; open: () => void }>()
  let inFlight = 0
  let peak = 0
  /** How many more times each page's normalising fails. */
  const failures = new Map<string, number>()

  /** Holds the page's normalising until `open(url)`. */
  const hold = (url: string): void => {
    let open!: () => void
    const promise = new Promise<void>((resolve) => (open = resolve))
    gates.set(url, { promise, open })
  }
  const open = (url: string): void => gates.get(url)?.open()

  const normaliser = createPageNormaliser({
    concurrency: options.concurrency,
    load: async (url) => new Blob([url]),
    normalise: async (blob, { budget, signal }) => {
      const url = await blob.text()
      calls.push({ url, budget, signal })
      inFlight += 1
      peak = Math.max(peak, inFlight)
      try {
        await gates.get(url)?.promise
        const failing = failures.get(url) ?? 0
        if (failing > 0) {
          failures.set(url, failing - 1)
          throw new Error("decode failed")
        }
        const size = Math.min(options.sizes?.[url] ?? MB, budget)
        const page: NormalPage = { bytes: new Uint8Array(size), format: "jpeg" }
        return page
      } finally {
        inFlight -= 1
      }
    },
  })
  const callsFor = (url: string): Call[] => calls.filter((call) => call.url === url)
  const settled = (count: number) => vi.waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(count))
  return { normaliser, calls, callsFor, hold, open, settled, failures, peak: () => peak }
}

/** Lets everything already runnable run: loads, queue turns and settled promises. */
const idle = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 20))

describe("a page is made ready as soon as it is added", () => {
  it("starts every page when the list is synced, before anyone asks for the scan", async () => {
    const { normaliser, calls, settled } = setup()
    normaliser.sync(["a", "b"])
    await settled(2)
    expect(calls.map((call) => call.url).sort()).toEqual(["a", "b"])
  })

  it("Send makes no normalise call for pages that are already done", async () => {
    const { normaliser, calls, settled } = setup({ sizes: { a: 100, b: 200, c: 300 } })
    normaliser.sync(["a", "b", "c"])
    await settled(3)
    await idle()
    const before = calls.length
    const pages = await normaliser.collect(["a", "b", "c"])
    expect(calls).toHaveLength(before)
    expect(pages.map((page) => page.bytes.byteLength)).toEqual([100, 200, 300])
  })

  it("Send waits only for the pages that have not finished", async () => {
    const { normaliser, calls, hold, open, settled } = setup({ sizes: { a: 100, b: 200, c: 300 } })
    hold("b")
    normaliser.sync(["a", "b", "c"])
    await settled(3)
    await idle()
    let done = false
    const collecting = normaliser.collect(["a", "b", "c"]).then((pages) => ((done = true), pages))
    await idle()
    expect(done).toBe(false)
    open("b")
    const pages = await collecting
    expect(pages.map((page) => page.bytes.byteLength)).toEqual([100, 200, 300])
    expect(calls).toHaveLength(3)
  })
})

describe("a page that goes away", () => {
  it("never reaches the work if it was still waiting, and is never sent", async () => {
    const { normaliser, calls, hold, open, settled } = setup({ concurrency: 2 })
    hold("a")
    hold("b")
    normaliser.sync(["a", "b", "c"]) // c waits behind a and b
    await settled(2)
    normaliser.sync(["a", "b"]) // c is taken off
    open("a")
    open("b")
    const pages = await normaliser.collect(["a", "b"])
    await idle()
    expect(pages).toHaveLength(2)
    expect(calls.map((call) => call.url).sort()).toEqual(["a", "b"])
  })

  it("has its work cancelled and its result dropped if it was already running", async () => {
    const { normaliser, callsFor, hold, open, settled } = setup()
    hold("a")
    normaliser.sync(["a", "b"])
    await settled(2)
    normaliser.sync(["b"])
    expect(callsFor("a")[0].signal.aborted).toBe(true)
    open("a")
    await idle()
    // Added again, the page is done from scratch: the dropped result was not kept for it.
    normaliser.sync(["a", "b"])
    await vi.waitFor(() => expect(callsFor("a")).toHaveLength(2))
    const pages = await normaliser.collect(["a", "b"])
    expect(pages).toHaveLength(2)
  })

  it("is replaced, not joined, when its url changes (a crop or a retake): only the new page is worked on and sent", async () => {
    const { normaliser, callsFor, settled } = setup({ sizes: { a1: 111, a2: 222, b: 333 } })
    normaliser.sync(["a1", "b"])
    await settled(2)
    await idle()
    normaliser.sync(["a2", "b"])
    await settled(3)
    await idle()
    expect(callsFor("a1")[0].signal.aborted).toBe(true)
    expect(callsFor("b")).toHaveLength(1)
    const pages = await normaliser.collect(["a2", "b"])
    expect(pages.map((page) => page.bytes.byteLength)).toEqual([222, 333])
  })

  it("is cancelled with everything else when the screen is left", async () => {
    const { normaliser, calls, hold, settled } = setup()
    hold("a")
    normaliser.sync(["a"])
    await settled(1)
    normaliser.dispose()
    expect(calls[0].signal.aborted).toBe(true)
  })
})

describe("a page count change re-budgets", () => {
  const sixteen = Array.from({ length: 16 }, (_, i) => `p${i}`)
  /** Eight pages just under the 16-page share, eight well under it. */
  const sizes = Object.fromEntries(sixteen.map((url, i) => [url, i < 8 ? 1_490_000 : 1_000_000]))

  it("does again only the pages that are over the new share, at the new budget, from the original", async () => {
    const { normaliser, calls, callsFor, settled } = setup({ sizes })
    normaliser.sync(sixteen)
    await settled(16)
    await idle()
    expect(calls.every((call) => call.budget === pageByteBudget(16))).toBe(true)

    const seventeen = [...sixteen, "p16"]
    normaliser.sync(seventeen)
    await vi.waitFor(() => expect(calls).toHaveLength(16 + 1 + 8))
    await idle()
    expect(calls).toHaveLength(25)
    const budget = pageByteBudget(17)
    expect(budget).toBeLessThan(1_490_000)
    for (const [i, url] of sixteen.entries()) expect(callsFor(url), url).toHaveLength(i < 8 ? 2 : 1)
    expect(callsFor("p0")[1].budget).toBe(budget)
    expect(callsFor("p16")[0].budget).toBe(budget)
    const pages = await normaliser.collect(seventeen)
    expect(pages.every((page) => page.bytes.byteLength <= budget)).toBe(true)
  })

  it("does nothing again when the count falls and the budget only grows", async () => {
    const { normaliser, calls, settled } = setup({ sizes })
    normaliser.sync([...sixteen, "p16"])
    await settled(17)
    await idle()
    const before = calls.length
    normaliser.sync(sixteen)
    await idle()
    await normaliser.collect(sixteen)
    expect(calls).toHaveLength(before)
  })

  it("does a page again when the count changed while it was running and its result is over the new share", async () => {
    const { normaliser, callsFor, hold, open, settled } = setup({ sizes: { first: 1_490_000 } })
    hold("first")
    normaliser.sync(["first"])
    await settled(1)
    normaliser.sync(["first", ...Array.from({ length: 16 }, (_, i) => `x${i}`)])
    open("first")
    await vi.waitFor(() => expect(callsFor("first")).toHaveLength(2))
    expect(callsFor("first")[1].budget).toBe(pageByteBudget(17))
  })
})

describe("the queue", () => {
  it("works on at most two pages at once, however many are added", async () => {
    const urls = ["a", "b", "c", "d", "e"]
    const { normaliser, hold, open, settled, peak } = setup()
    for (const url of urls) hold(url)
    normaliser.sync(urls)
    await settled(2)
    await idle()
    expect(peak()).toBe(2)
    for (const url of urls) {
      open(url)
      await idle()
    }
    await normaliser.collect(urls)
    expect(peak()).toBe(2)
  })

  it("holds a failure for Send instead of retrying in a loop, and tries the page again when Send asks", async () => {
    const { normaliser, callsFor, failures } = setup({ sizes: { x: 500 } })
    failures.set("x", 1)
    normaliser.sync(["x"])
    await idle()
    normaliser.sync(["x"])
    await idle()
    expect(callsFor("x")).toHaveLength(1)
    const pages = await normaliser.collect(["x"])
    expect(callsFor("x")).toHaveLength(2)
    expect(pages[0].bytes.byteLength).toBe(500)
  })

  it("rejects Send for a page that keeps failing", async () => {
    const { normaliser, failures } = setup()
    failures.set("x", 99)
    await expect(normaliser.collect(["x"])).rejects.toThrow("decode failed")
  })
})
