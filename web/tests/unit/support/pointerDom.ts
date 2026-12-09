/*
 * A controllable primary pointer for the fake DOM (support/fakeDom.ts): `window.matchMedia` answers
 * the coarse-pointer query from a flag that `flip` changes and announces, the way a real
 * MediaQueryList does, plus timers that follow vitest's fake clock. Install after `installFakeDom`.
 */
import { FakeEvent, type FakeDom, type FakeNode } from "./fakeDom"

export interface PointerDom {
  /** Switch the primary pointer and tell every subscriber, inside `act`. */
  flip: (coarse: boolean) => Promise<void>
}

export function installPointer(dom: FakeDom, coarse: boolean): PointerDom {
  const view = dom.document.defaultView
  const listeners = new Set<() => void>()
  let now = coarse
  view.matchMedia = (query: string) => ({
    get matches() { return query.includes("coarse") ? now : false },
    addEventListener: (_type: string, fn: () => void) => { listeners.add(fn) },
    removeEventListener: (_type: string, fn: () => void) => { listeners.delete(fn) },
  })
  view.setTimeout = (...a: Parameters<typeof setTimeout>) => globalThis.setTimeout(...a)
  view.clearTimeout = (id: Parameters<typeof clearTimeout>[0]) => globalThis.clearTimeout(id)
  view.requestAnimationFrame = (fn: () => void) => globalThis.setTimeout(fn, 16) as unknown as number
  view.cancelAnimationFrame = (id: number) => globalThis.clearTimeout(id as unknown as Parameters<typeof clearTimeout>[0])
  return {
    async flip(next) {
      const { act } = await import("react")
      now = next
      await act(async () => { listeners.forEach((fn) => fn()) })
    },
  }
}

/** Gives a hidden file input the files a picker would hand over, then fires its `change` through React. */
export async function pickFiles(input: FakeNode, files: File[]) {
  const { act } = await import("react")
  Object.defineProperty(input, "files", { configurable: true, value: files })
  Object.defineProperty(input, "type", { configurable: true, value: "file" })
  await act(async () => { input.dispatchEvent(new FakeEvent("change")) })
}
