import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import { CameraStateScreen } from "@/components/scan/CameraStateScreen"
import { SAFE_BOTTOM_BAR, SAFE_CLOSE_TOP, SAFE_TOP_BAR } from "@/components/scan/styles"
import { torchAfterProbe, watchTrackEnded } from "@/lib/scan/cameraStream"

interface FakeTrack {
  stop: ReturnType<typeof vi.fn>
  addEventListener: (type: string, fn: () => void) => void
  removeEventListener: (type: string, fn: () => void) => void
  fireEnded: () => void
}

function fakeTrack(): FakeTrack {
  const listeners = new Set<() => void>()
  return {
    stop: vi.fn(),
    addEventListener: (_t, fn) => void listeners.add(fn),
    removeEventListener: (_t, fn) => void listeners.delete(fn),
    fireEnded: () => listeners.forEach((fn) => fn()),
  }
}

const streamOf = (tracks: FakeTrack[]) => ({ getTracks: () => tracks }) as unknown as MediaStream

describe("torchAfterProbe (I1)", () => {
  it("keeps the torch on when the probe re-runs after an Auto toggle or rotation", () => {
    expect(torchAfterProbe({ available: true, on: true }, true)).toEqual({ available: true, on: true })
  })
  it("resets to off on a new stream (N1: the LED is off after the track ended and Try again)", () => {
    expect(torchAfterProbe({ available: true, on: true }, true, true)).toEqual({ available: true, on: false })
  })
  it("starts off on a fresh stream and drops to off when unsupported", () => {
    expect(torchAfterProbe({ available: false, on: false }, true)).toEqual({ available: true, on: false })
    expect(torchAfterProbe({ available: true, on: true }, false)).toEqual({ available: false, on: false })
  })
})

describe("watchTrackEnded (I2)", () => {
  it("stops every track and reports once when a track ends mid-session", () => {
    const a = fakeTrack()
    const b = fakeTrack()
    const onEnded = vi.fn()
    watchTrackEnded(streamOf([a, b]), onEnded)
    a.fireEnded()
    a.fireEnded()
    expect(onEnded).toHaveBeenCalledTimes(1)
    expect(a.stop).toHaveBeenCalled()
    expect(b.stop).toHaveBeenCalled()
  })
  it("does nothing after the returned disposer runs", () => {
    const a = fakeTrack()
    const onEnded = vi.fn()
    watchTrackEnded(streamOf([a]), onEnded)()
    a.fireEnded()
    expect(onEnded).not.toHaveBeenCalled()
  })
})

describe("safe-area insets (I3)", () => {
  it("pads the top bar, bottom bar and close button for notches", () => {
    expect(SAFE_TOP_BAR).toContain("env(safe-area-inset-top)")
    expect(SAFE_BOTTOM_BAR).toContain("env(safe-area-inset-bottom)")
    expect(SAFE_CLOSE_TOP).toContain("env(safe-area-inset-top)")
  })
  it("applies the inset to the error screen's Close button", () => {
    const html = renderToStaticMarkup(createElement(CameraStateScreen, { kind: "blocked", onPrimary: () => undefined, onUpload: () => undefined, onClose: () => undefined }))
    expect(html).toContain("env(safe-area-inset-top)")
  })
})
