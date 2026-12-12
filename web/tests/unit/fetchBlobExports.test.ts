import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError, fetchBlob, fetchBlobDownload, fetchBlobUrl } from "../../src/lib/api.ts"

/*
 * The three binary GETs share one private request (`fetchBlobResponse`): each export keeps its
 * own signature and result, and a refusal fails all three the same way.
 */
const pdf = (headers: Record<string, string> = {}) =>
  new Response(new Uint8Array([37, 80, 68, 70]), { status: 200, headers })

beforeEach(() => {
  const store = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
  })
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:made")
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe("fetchBlobDownload", () => {
  it("returns the object URL with the filename the server proposed", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => pdf({ "Content-Disposition": 'attachment; filename="0580-42-scan.pdf"' })))
    await expect(fetchBlobDownload("/marking/p1/pdf")).resolves.toEqual({
      url: "blob:made",
      filename: "0580-42-scan.pdf",
    })
  })

  it("has a null filename when the server proposed none", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => pdf()))
    await expect(fetchBlobDownload("/marking/p1/pdf")).resolves.toEqual({ url: "blob:made", filename: null })
  })
})

describe("fetchBlobUrl", () => {
  it("returns only the object URL, whatever the server proposed as a name", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => pdf({ "Content-Disposition": 'attachment; filename="a.pdf"' })))
    await expect(fetchBlobUrl("/papers/1/preview")).resolves.toBe("blob:made")
  })
})

describe("fetchBlob", () => {
  it("returns the response body as a Blob, with no object URL made", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => pdf()))
    const blob = await fetchBlob("/release/bundles/b/chunks/d/1")
    expect(await blob.text()).toBe("%PDF")
    expect(URL.createObjectURL).not.toHaveBeenCalled()
  })
})

describe("all three share the request handling", () => {
  const exports: [string, (path: string) => Promise<unknown>][] = [
    ["fetchBlobDownload", fetchBlobDownload],
    ["fetchBlobUrl", fetchBlobUrl],
    ["fetchBlob", fetchBlob],
  ]

  it.each(exports)("%s throws an ApiError carrying the status of a refused read", async (_name, call) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "Not yours." }), { status: 404 })))
    const failure = await call("/papers/1/preview").catch((err: unknown) => err)
    expect(failure).toBeInstanceOf(ApiError)
    expect((failure as ApiError).status).toBe(404)
    expect(URL.createObjectURL).not.toHaveBeenCalled()
  })

  it.each(exports)("%s carries a busy 503's Retry-After, so a caller can wait it out (#293)", async (_name, call) => {
    vi.stubGlobal("fetch", vi.fn(async () =>
      new Response(JSON.stringify({ detail: "busy" }), { status: 503, headers: { "Retry-After": "7" } })))
    const failure = await call("/papers/1/preview").catch((err: unknown) => err)
    expect(failure).toBeInstanceOf(ApiError)
    expect((failure as ApiError).status).toBe(503)
    expect((failure as ApiError).retryAfter).toBe(7)
  })

  it.each(exports)("%s sends one GET to the path", async (_name, call) => {
    const fetchMock = vi.fn(async () => pdf())
    vi.stubGlobal("fetch", fetchMock)
    await call("/papers/1/preview")
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(String((fetchMock.mock.calls[0] as unknown[])[0])).toMatch(/\/papers\/1\/preview$/)
  })
})
