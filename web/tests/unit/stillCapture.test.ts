import { afterEach, describe, expect, it, vi } from "vitest"
import { chooseSource, decodeStill, grabStill } from "@/lib/scan/stillCapture"

/*
 * ImageCapture.takePhoto() gives a full-resolution still where the video frame is whatever the
 * stream negotiated. It is a bonus on the browsers that have it (Chrome on Android), so every way
 * it can be missing or fail must end in `null`, which the camera reads as "use the video frame".
 */

const track = (readyState: MediaStreamTrackState = "live") => ({ readyState }) as MediaStreamTrack
const photo = (size = 4): Blob => new Blob([new Uint8Array(size)], { type: "image/jpeg" })

function captureOf(takePhoto: () => Promise<Blob>): new (t: MediaStreamTrack) => { takePhoto: () => Promise<Blob> } {
  return class {
    takePhoto = takePhoto
  }
}

afterEach(() => vi.useRealTimers())

describe("grabStill", () => {
  it("is null where ImageCapture does not exist (Safari, Firefox)", async () => {
    expect(await grabStill(track(), { ctor: null })).toBeNull()
  })

  it("is null with no track", async () => {
    expect(await grabStill(undefined, { ctor: captureOf(async () => photo()) })).toBeNull()
  })

  it("is null for a track that has ended", async () => {
    const takePhoto = vi.fn(async () => photo())
    expect(await grabStill(track("ended"), { ctor: captureOf(takePhoto) })).toBeNull()
    expect(takePhoto).not.toHaveBeenCalled()
  })

  it("returns the photo takePhoto makes", async () => {
    const blob = photo()
    expect(await grabStill(track(), { ctor: captureOf(async () => blob) })).toBe(blob)
  })

  it("is null when takePhoto rejects (OperationError, NotSupportedError)", async () => {
    const ctor = captureOf(() => Promise.reject(Object.assign(new Error("no"), { name: "OperationError" })))
    expect(await grabStill(track(), { ctor })).toBeNull()
  })

  it("is null when the constructor throws", async () => {
    const ctor = class {
      constructor() {
        throw new TypeError("not a video track")
      }
    } as never
    expect(await grabStill(track(), { ctor })).toBeNull()
  })

  it("is null for an empty photo", async () => {
    expect(await grabStill(track(), { ctor: captureOf(async () => photo(0)) })).toBeNull()
  })

  it("gives up on a takePhoto that never answers, so the shutter cannot hang", async () => {
    vi.useFakeTimers()
    const pending = grabStill(track(), { ctor: captureOf(() => new Promise<Blob>(() => undefined)), timeoutMs: 3000 })
    await vi.advanceTimersByTimeAsync(3001)
    expect(await pending).toBeNull()
  })
})

describe("decodeStill", () => {
  const bitmap = { width: 4032, height: 3024, close: () => undefined } as ImageBitmap

  it("decodes with the EXIF turn applied, so a phone's sideways sensor frame comes out upright", async () => {
    const create = vi.fn(async () => bitmap)
    expect(await decodeStill(photo(), create)).toBe(bitmap)
    expect(create).toHaveBeenCalledWith(expect.any(Blob), { imageOrientation: "from-image" })
  })

  it("decodes without options when the browser rejects them", async () => {
    const create = vi
      .fn<(b: Blob, o?: ImageBitmapOptions) => Promise<ImageBitmap>>()
      .mockRejectedValueOnce(new TypeError("bad option"))
      .mockResolvedValueOnce(bitmap)
    expect(await decodeStill(photo(), create)).toBe(bitmap)
    expect(create).toHaveBeenCalledTimes(2)
  })

  it("is null when the photo cannot be decoded", async () => {
    expect(await decodeStill(photo(), vi.fn().mockRejectedValue(new Error("corrupt")))).toBeNull()
  })

  it("is null when the bitmap is empty", async () => {
    const empty = { width: 0, height: 0, close: vi.fn() } as unknown as ImageBitmap
    expect(await decodeStill(photo(), vi.fn().mockResolvedValue(empty))).toBeNull()
    expect(empty.close).toHaveBeenCalled()
  })
})

describe("chooseSource", () => {
  it("takes the still when it is the same way up and at least as big as the video frame", () => {
    expect(chooseSource({ width: 1080, height: 1920 }, { width: 3024, height: 4032 })).toBe("still")
    expect(chooseSource({ width: 1080, height: 1920 }, { width: 1080, height: 1920 })).toBe("still")
  })

  it("takes the still when its shape differs (a 3:4 still beside a 9:16 stream): the page is found again in it", () => {
    expect(chooseSource({ width: 1080, height: 1920 }, { width: 3024, height: 4032 })).toBe("still")
    expect(chooseSource({ width: 1920, height: 1080 }, { width: 4032, height: 3024 })).toBe("still")
  })

  it("keeps the video frame when the still is turned the other way, never a sideways page", () => {
    expect(chooseSource({ width: 1080, height: 1920 }, { width: 4032, height: 3024 })).toBe("video")
    expect(chooseSource({ width: 1920, height: 1080 }, { width: 3024, height: 4032 })).toBe("video")
  })

  it("keeps the video frame when the still is smaller", () => {
    expect(chooseSource({ width: 2160, height: 3840 }, { width: 960, height: 1280 })).toBe("video")
  })

  it("keeps the video frame when there is no still", () => {
    expect(chooseSource({ width: 1080, height: 1920 }, null)).toBe("video")
  })
})
