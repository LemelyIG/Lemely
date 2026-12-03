import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost } from "./support/adminHost"

/*
 * "Open file" on a source file: a five-minute signed link, opened in a tab that
 * cannot reach back into the console, and only when it points at the bucket.
 */

vi.mock("@/lib/offline/queryPersister", () => ({ persister: { removeClient: () => Promise.resolve() } }))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

const SHA = "ab".repeat(32)
const SIGNED = `https://storage.googleapis.com/lemely-corpus/${SHA}?X-Goog-Algorithm=GOOG4-RSA-SHA256&X-Goog-Signature=abc`

interface FakeTab {
  opener: unknown
  closed: boolean
  location: { replace: (url: string) => void }
  close: () => void
  replaced: string[]
}

let open: typeof import("@/portals/admin/screens/reference/openCorpusFile")
let tab: FakeTab
let windowOpen: ReturnType<typeof vi.fn>
let link: () => Response | Promise<Response>

function fakeTab(): FakeTab {
  const made: FakeTab = {
    opener: { console: true },
    closed: false,
    replaced: [],
    location: { replace: (url) => made.replaced.push(url) },
    close: () => {
      made.closed = true
    },
  }
  return made
}

beforeEach(async () => {
  stubHost("admin.lemelyig.com")
  tab = fakeTab()
  windowOpen = vi.fn(() => tab)
  vi.stubGlobal("window", { ...globalThis.window, open: windowOpen, addEventListener: () => {} })
  link = () => new Response(JSON.stringify({ url: SIGNED, expiresInSeconds: 300 }), { status: 200 })
  vi.stubGlobal("fetch", async () => await link())
  const storage = await import("@/lib/auth/storage")
  storage.setSession({ accessToken: "t", refreshToken: null, userId: "a", role: "platform_admin" }, "staging")
  open = await import("@/portals/admin/screens/reference/openCorpusFile")
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("corpusLinkTarget", () => {
  it("refuses a blob: address even though its origin reads as storage", () => {
    expect(new URL("blob:https://storage.googleapis.com/0b6f").origin).toBe("https://storage.googleapis.com")
    expect(open.corpusLinkTarget("blob:https://storage.googleapis.com/0b6f")).toBeNull()
  })

  it("accepts a signed link on the bucket's host", () => {
    expect(open.corpusLinkTarget(SIGNED)).toBe(SIGNED)
  })

  it.each([
    "https://example.org/file.pdf",
    "http://storage.googleapis.com/b/o",
    "https://storage.googleapis.com.evil.test/b/o",
    "https://storage.googleapis.com@evil.test/b/o",
    "https://user@storage.googleapis.com/b/o",
    "https://:pw@storage.googleapis.com/b/o",
    "https://storage.googleapis.com:8443/b/o",
    "javascript:alert(1)",
    "/api/staging/admin/reference/corpus_files/x",
    "",
    42,
    null,
  ])("refuses %j", (url) => {
    expect(open.corpusLinkTarget(url)).toBeNull()
  })
})

describe("openCorpusFile", () => {
  it("cuts the new tab off from the console before it goes anywhere", async () => {
    const opener: unknown[] = []
    tab.location.replace = (url) => {
      opener.push(tab.opener)
      tab.replaced.push(url)
    }
    await expect(open.openCorpusFile(SHA, new AbortController().signal)).resolves.toBeNull()
    expect(windowOpen).toHaveBeenCalledWith("about:blank", "_blank")
    expect(opener).toEqual([null])
    expect(tab.replaced).toEqual([SIGNED])
  })

  it("closes the tab and says so when the link points anywhere but the bucket", async () => {
    link = () => new Response(JSON.stringify({ url: "https://evil.test/x.pdf", expiresInSeconds: 300 }), { status: 200 })
    await expect(open.openCorpusFile(SHA, new AbortController().signal)).resolves.toBe("This file can't be opened here.")
    expect(tab.replaced).toEqual([])
    expect(tab.closed).toBe(true)
  })

  it("closes the tab quietly when it was stopped", async () => {
    const stop = new AbortController()
    link = () => {
      stop.abort()
      return new Response(JSON.stringify({ url: SIGNED, expiresInSeconds: 300 }), { status: 200 })
    }
    await expect(open.openCorpusFile(SHA, stop.signal)).resolves.toBeNull()
    expect(tab.replaced).toEqual([])
    expect(tab.closed).toBe(true)
  })

  it("asks for nothing when the browser blocks the tab", async () => {
    windowOpen.mockReturnValue(null)
    const fetched = vi.fn(async () => await link())
    vi.stubGlobal("fetch", fetched)
    await expect(open.openCorpusFile(SHA, new AbortController().signal)).resolves.toBe("Your browser blocked the new tab.")
    expect(fetched).not.toHaveBeenCalled()
  })

  it("closes the tab on a refusal without showing what the server said", async () => {
    link = () => new Response(JSON.stringify({ detail: { code: "SECRET-not-found" } }), { status: 404 })
    const failure = await open.openCorpusFile(SHA, new AbortController().signal)
    expect(failure).toEqual(expect.any(String))
    expect(failure).not.toContain("SECRET")
    expect(tab.closed).toBe(true)
  })
})
