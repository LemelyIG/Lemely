// @vitest-environment jsdom
/**
 * #293. One interactive worker renders every preview and crop, so a grid that asks for many
 * thumbnails at once can get a 503 "busy". `useScanPreview` turned any rejection into a blank
 * card until it remounted. A 503 is now retried with a short backoff (the server's Retry-After
 * when it sends one) up to a limit, and the grid fetches at most a few previews at a time.
 */
import "./support/dom-setup"
import { renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  fetchBlobUrl: vi.fn(),
}))

import { ApiError, fetchBlobUrl } from "@/lib/api"
import { PREVIEW_MAX_ATTEMPTS, PREVIEW_MAX_CONCURRENT, useScanPreview } from "@/lib/hooks/useTeacherApi"

const fetchUrl = vi.mocked(fetchBlobUrl)
const busy = (retryAfter?: number) => new ApiError(503, "busy", undefined, retryAfter)

beforeEach(() => {
  fetchUrl.mockReset()
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {})
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe("useScanPreview after a busy 503", () => {
  it("retries and ends with the thumbnail instead of a blank card", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    fetchUrl.mockRejectedValueOnce(busy()).mockResolvedValueOnce("blob:thumb")
    const { result } = renderHook(() => useScanPreview("p1"))
    await vi.runAllTimersAsync()
    await waitFor(() => expect(result.current).toBe("blob:thumb"))
    expect(fetchUrl).toHaveBeenCalledTimes(2)
  })

  it("waits the server's Retry-After before asking again", async () => {
    vi.useFakeTimers()
    fetchUrl.mockRejectedValueOnce(busy(5)).mockResolvedValueOnce("blob:thumb")
    renderHook(() => useScanPreview("p1"))
    await vi.advanceTimersByTimeAsync(4_900)
    expect(fetchUrl).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(200)
    expect(fetchUrl).toHaveBeenCalledTimes(2)
  })

  it("gives up after its retry limit and leaves the card empty", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    fetchUrl.mockRejectedValue(busy())
    const { result } = renderHook(() => useScanPreview("p1"))
    await vi.runAllTimersAsync()
    await waitFor(() => expect(fetchUrl).toHaveBeenCalledTimes(PREVIEW_MAX_ATTEMPTS))
    await vi.runAllTimersAsync()
    expect(fetchUrl).toHaveBeenCalledTimes(PREVIEW_MAX_ATTEMPTS)
    expect(result.current).toBeNull()
  })

  it("does not retry a failure that waiting cannot fix", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    fetchUrl.mockRejectedValue(new ApiError(404, "gone"))
    const { result } = renderHook(() => useScanPreview("p1"))
    await vi.runAllTimersAsync()
    expect(fetchUrl).toHaveBeenCalledTimes(1)
    expect(result.current).toBeNull()
  })

  it("stops retrying once the card unmounts", async () => {
    vi.useFakeTimers()
    fetchUrl.mockRejectedValueOnce(busy()).mockResolvedValueOnce("blob:thumb")
    const { unmount } = renderHook(() => useScanPreview("p1"))
    await vi.advanceTimersByTimeAsync(0)
    unmount()
    await vi.runAllTimersAsync()
    expect(fetchUrl).toHaveBeenCalledTimes(1)
  })
})

describe("a grid of previews", () => {
  it(`fetches at most ${PREVIEW_MAX_CONCURRENT} at once and starts the next as one finishes`, async () => {
    const pending: Array<(url: string) => void> = []
    fetchUrl.mockImplementation(() => new Promise<string>((resolve) => pending.push(resolve)))
    const cards = Array.from({ length: 12 }, (_, i) => renderHook(() => useScanPreview(`p${i}`)))
    await waitFor(() => expect(fetchUrl).toHaveBeenCalledTimes(PREVIEW_MAX_CONCURRENT))
    pending[0]!("blob:0")
    await waitFor(() => expect(fetchUrl).toHaveBeenCalledTimes(PREVIEW_MAX_CONCURRENT + 1))
    expect(cards[0]!.result.current).toBe("blob:0")
    // Unmounting a card that is still waiting for a slot gives the slot to the next card.
    cards[PREVIEW_MAX_CONCURRENT + 1]!.unmount()
    pending[1]!("blob:1")
    await waitFor(() => expect(fetchUrl).toHaveBeenCalledTimes(PREVIEW_MAX_CONCURRENT + 2))
    expect(fetchUrl.mock.calls.map((c) => c[0])).not.toContain(`/papers/p${PREVIEW_MAX_CONCURRENT + 1}/preview`)
    for (const card of cards) card.unmount()
  })
})
