import { describe, expect, it, vi, type Mock } from "vitest"
import { openRearCamera, REAR_CAMERA_REQUESTS } from "@/lib/scan/cameraStream"

/*
 * The scan camera used to ask `getUserMedia({ video: { facingMode: "environment" } })` and nothing
 * else, so a phone was free to answer with 640x480 and every page it took was soft. These tests pin
 * what is asked now (the largest mode the rear camera has) and that a device that cannot honour the
 * ask still gets a camera, because a scanner that opens no camera at all is worse than a soft one.
 */

const stream = { id: "stream" } as unknown as MediaStream

/** An error like the DOMExceptions getUserMedia raises, from "another realm": it only has a name. */
const named = (name: string): { name: string } => ({ name })

type GetUserMedia = (constraints?: MediaStreamConstraints) => Promise<MediaStream>

function devicesThat(...outcomes: Array<"ok" | { name: string }>): { getUserMedia: Mock<GetUserMedia> } {
  const getUserMedia = vi.fn<GetUserMedia>()
  for (const outcome of outcomes) {
    if (outcome === "ok") getUserMedia.mockResolvedValueOnce(stream)
    else getUserMedia.mockRejectedValueOnce(outcome)
  }
  return { getUserMedia }
}

const video = (call: unknown): MediaTrackConstraints => ((call as MediaStreamConstraints[])[0].video ?? {}) as MediaTrackConstraints

describe("the first request asks for the rear camera's best resolution", () => {
  it("asks for the rear camera with an ideal size no phone sensor reaches, so the largest mode wins", async () => {
    const devices = devicesThat("ok")
    await expect(openRearCamera(devices)).resolves.toBe(stream)
    expect(devices.getUserMedia).toHaveBeenCalledTimes(1)
    const asked = video(devices.getUserMedia.mock.calls[0])
    expect(asked.facingMode).toBe("environment")
    // Ideal, never exact or min: an exact size is the one thing that makes a device refuse.
    expect(asked.width).toEqual({ ideal: expect.any(Number) })
    expect(asked.height).toEqual({ ideal: expect.any(Number) })
    expect((asked.width as ConstrainULongRange).ideal).toBeGreaterThanOrEqual(3840)
    expect((asked.height as ConstrainULongRange).ideal).toBeGreaterThanOrEqual(3024)
  })

  it("never asks for audio", () => {
    for (const request of REAR_CAMERA_REQUESTS) expect(request.audio).toBeFalsy()
  })
})

describe("a device that cannot honour the ask still gets a camera", () => {
  it("falls back to the rear camera at any size when the sized request is OverconstrainedError", async () => {
    const devices = devicesThat(named("OverconstrainedError"), "ok")
    await expect(openRearCamera(devices)).resolves.toBe(stream)
    expect(devices.getUserMedia).toHaveBeenCalledTimes(2)
    expect(devices.getUserMedia.mock.calls[1][0]).toEqual({ video: { facingMode: "environment" } })
  })

  it("falls back to any camera when even facingMode is refused (older WebViews)", async () => {
    const devices = devicesThat(named("OverconstrainedError"), named("OverconstrainedError"), "ok")
    await expect(openRearCamera(devices)).resolves.toBe(stream)
    expect(devices.getUserMedia.mock.calls[2][0]).toEqual({ video: true })
  })

  it("treats a legacy TypeError and ConstraintNotSatisfiedError like OverconstrainedError", async () => {
    await expect(openRearCamera(devicesThat(named("TypeError"), "ok"))).resolves.toBe(stream)
    await expect(openRearCamera(devicesThat(named("ConstraintNotSatisfiedError"), "ok"))).resolves.toBe(stream)
  })

  it("retries smaller when the camera will not start at the big size (NotReadableError, AbortError)", async () => {
    await expect(openRearCamera(devicesThat(named("NotReadableError"), "ok"))).resolves.toBe(stream)
    await expect(openRearCamera(devicesThat(named("AbortError"), "ok"))).resolves.toBe(stream)
  })

  it.each(["NotAllowedError", "PermissionDeniedError", "SecurityError"])(
    "does not retry %s: asking again cannot change the answer",
    async (name) => {
      const devices = devicesThat(named(name), "ok")
      await expect(openRearCamera(devices)).rejects.toEqual(named(name))
      expect(devices.getUserMedia).toHaveBeenCalledTimes(1)
    },
  )

  it("reports the last error when every request fails, so the error screen is named for it", async () => {
    const devices = devicesThat(named("OverconstrainedError"), named("OverconstrainedError"), named("NotFoundError"))
    await expect(openRearCamera(devices)).rejects.toEqual(named("NotFoundError"))
    expect(devices.getUserMedia).toHaveBeenCalledTimes(3)
  })
})
