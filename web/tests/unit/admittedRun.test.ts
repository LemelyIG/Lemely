import { describe, expect, it, vi } from "vitest"
import { whenAdmitted } from "@/lib/marking/admittedRun"

async function* frames<T>(items: T[], failWith?: Error): AsyncGenerator<T> {
  for (const item of items) yield item
  if (failWith) throw failWith
}

describe("whenAdmitted", () => {
  it("calls onAdmitted once, before the first frame is seen", async () => {
    const order: string[] = []
    const onAdmitted = vi.fn(() => order.push("admitted"))
    for await (const f of whenAdmitted(frames(["a", "b"]), onAdmitted)) order.push(f)
    expect(order).toEqual(["admitted", "a", "b"])
    expect(onAdmitted).toHaveBeenCalledTimes(1)
  })

  it("never calls it for a run refused before any frame", async () => {
    const onAdmitted = vi.fn()
    const run = async () => { for await (const _ of whenAdmitted(frames<string>([], new Error("409")), onAdmitted)) void _ }
    await expect(run()).rejects.toThrow("409")
    expect(onAdmitted).not.toHaveBeenCalled()
  })

  it("never calls it for a run that ends silently", async () => {
    const onAdmitted = vi.fn()
    for await (const _ of whenAdmitted(frames<string>([]), onAdmitted)) void _
    expect(onAdmitted).not.toHaveBeenCalled()
  })
})
