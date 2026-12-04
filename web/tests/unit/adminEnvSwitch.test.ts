import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import type { QueryClient } from "@tanstack/react-query"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stripComments } from "./support/jsxSource"
import { stubHost } from "./support/adminHost"

let switchAdminEnv: (typeof import("@/lib/adminEnvSwitch"))["switchAdminEnv"]
let registerUnsaved: (typeof import("@/lib/adminEnvSwitch"))["registerUnsaved"]
let queryClientFor: (typeof import("@/lib/queryClient"))["queryClientFor"]
let replaceQueryClient: (typeof import("@/lib/queryClient"))["replaceQueryClient"]
let adminEnv: typeof import("@/lib/adminEnv")

beforeEach(async () => {
  stubHost("admin.lemelyig.com")
  adminEnv = await import("@/lib/adminEnv")
  ;({ queryClientFor, replaceQueryClient } = await import("@/lib/queryClient"))
  ;({ switchAdminEnv, registerUnsaved } = await import("@/lib/adminEnvSwitch"))
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const noCaches = { removePersistedQueries: () => undefined, clearUploadQueue: () => Promise.resolve() }

/** A save that never finishes. */
function startPendingMutation(client: QueryClient): void {
  void client
    .getMutationCache()
    .build(client, { mutationFn: () => new Promise<void>(() => {}) })
    .execute(undefined)
}

describe("switchAdminEnv", () => {
  it("switches and tells subscribers", async () => {
    const seen = vi.fn()
    adminEnv.subscribeAdminEnv(seen)
    expect(await switchAdminEnv("production")).toBe("switched")
    expect(adminEnv.getAdminEnv()).toBe("production")
    expect(seen).toHaveBeenCalledOnce()
  })

  it("does nothing for the current environment", async () => {
    const seen = vi.fn()
    const fadeOut = vi.fn(() => Promise.resolve())
    adminEnv.subscribeAdminEnv(seen)
    expect(await switchAdminEnv("staging", fadeOut)).toBe("same")
    expect(seen).not.toHaveBeenCalled()
    expect(fadeOut).not.toHaveBeenCalled()
  })

  it("refuses while a save is in flight, and stays put", async () => {
    const fadeOut = vi.fn(() => Promise.resolve())
    startPendingMutation(queryClientFor("staging"))
    expect(await switchAdminEnv("production", fadeOut)).toBe("busy")
    expect(adminEnv.getAdminEnv()).toBe("staging")
    expect(fadeOut).not.toHaveBeenCalled()
  })

  it("checks again after the fade", async () => {
    expect(await switchAdminEnv("production", async () => startPendingMutation(queryClientFor("staging")))).toBe("busy")
    expect(adminEnv.getAdminEnv()).toBe("staging")
  })

  it("sees a save made after the session was replaced during the fade", async () => {
    const { endSession } = await import("@/lib/auth/storage")
    const result = await switchAdminEnv("production", async () => {
      void endSession({ ...noCaches, clearQueries: () => replaceQueryClient("staging") }, "staging")
      startPendingMutation(queryClientFor("staging"))
    })
    expect(result).toBe("busy")
    expect(adminEnv.getAdminEnv()).toBe("staging")
  })

  it("is not held up by a save in the other environment", async () => {
    startPendingMutation(queryClientFor("production"))
    expect(await switchAdminEnv("production")).toBe("switched")
  })

  it("is refused with an unsaved edit or a running upload, before any fade", async () => {
    const fadeOut = vi.fn(() => Promise.resolve())
    const seen = vi.fn()
    adminEnv.subscribeAdminEnv(seen)
    const release = registerUnsaved(() => true)
    expect(await switchAdminEnv("production", fadeOut)).toBe("unsaved")
    expect(adminEnv.getAdminEnv()).toBe("staging")
    expect(fadeOut).not.toHaveBeenCalled()
    expect(seen).not.toHaveBeenCalled()
    release()
    expect(await switchAdminEnv("production", fadeOut)).toBe("switched")
  })

  it("asks every holder, and only while it says so", async () => {
    let dirty = false
    registerUnsaved(() => false)
    registerUnsaved(() => dirty)
    dirty = true
    expect(await switchAdminEnv("production")).toBe("unsaved")
    dirty = false
    expect(await switchAdminEnv("production")).toBe("switched")
  })

  it("checks for unsaved work again after the fade", async () => {
    let dirty = false
    registerUnsaved(() => dirty)
    expect(await switchAdminEnv("production", async () => void (dirty = true))).toBe("unsaved")
    expect(adminEnv.getAdminEnv()).toBe("staging")
  })

  // A refused switch leaves the open editor's own reads running.
  it("refuses before it cancels the current environment's queries", async () => {
    let dirty = false
    registerUnsaved(() => dirty)
    const cancel = vi.spyOn(queryClientFor("staging"), "cancelQueries")
    expect(await switchAdminEnv("production", async () => void (dirty = true))).toBe("unsaved")
    expect(cancel).not.toHaveBeenCalled()
  })

  it("lets only one switch run at a time", async () => {
    let finishFade: () => void = () => {}
    const first = switchAdminEnv("production", () => new Promise<void>((resolve) => (finishFade = resolve)))
    expect(await switchAdminEnv("production")).toBe("same")
    finishFade()
    expect(await first).toBe("switched")
    expect(await switchAdminEnv("staging")).toBe("switched")
  })

  it("stops the old client's retry from fetching in the new environment", async () => {
    vi.useFakeTimers()
    const bases: string[] = []
    void queryClientFor("staging")
      .fetchQuery({
        queryKey: ["q"],
        retry: 3,
        retryDelay: 50,
        queryFn: () => {
          bases.push(adminEnv.apiBase())
          throw new Error("x")
        },
      })
      .catch(() => {})
    await vi.advanceTimersByTimeAsync(0)
    await switchAdminEnv("production")
    await vi.advanceTimersByTimeAsync(1000)
    expect(bases).toEqual(["/api/staging"])
  })
})

describe("AdminRoot", () => {
  it("announces the environment and gives the tree that environment's client", async () => {
    const { AdminRoot } = await import("@/portals/admin/environment/AdminRoot")
    const { useQueryClient } = await import("@tanstack/react-query")
    const { queryClientFor: clientFor } = await import("@/lib/queryClient")
    const { setAdminEnv } = await import("@/lib/adminEnv")
    const seen: QueryClient[] = []
    const Probe = () => {
      seen.push(useQueryClient())
      return null
    }
    const render = () => renderToStaticMarkup(createElement(AdminRoot, null, createElement(Probe)))
    expect(render()).toMatch(/role="status"[^>]*class="sr-only"[^>]*>Staging environment</)
    setAdminEnv("production")
    expect(render()).toMatch(/role="status"[^>]*class="sr-only"[^>]*>Production environment</)
    expect(seen).toEqual([clientFor("staging"), clientFor("production")])
    expect(seen[0]).not.toBe(seen[1])
  })
})

describe("main.tsx on the admin host", () => {
  const source = stripComments(readFileSync(join(import.meta.dirname, "..", "..", "src/main.tsx"), "utf8"))

  /** The bodies of every `if (!isAdminHost()) { … }`, by brace matching. */
  function offAdminBlocks(): [number, number][] {
    const blocks: [number, number][] = []
    const opener = "if (!isAdminHost()) {"
    for (let at = source.indexOf(opener); at !== -1; at = source.indexOf(opener, at + 1)) {
      let depth = 1
      let i = at + opener.length
      for (; depth > 0 && i < source.length; i++) {
        if (source[i] === "{") depth++
        else if (source[i] === "}") depth--
      }
      blocks.push([at, i])
    }
    return blocks
  }

  it.each([
    "registerPushClientBridge",
    "setAccessRestrictedHandler",
    "registerWidgetClientBridge",
    "installFileHandlerBridge",
  ])("calls %s only off it", (name) => {
    const callSites = [...source.matchAll(new RegExp(`\\b${name}\\(`, "g"))].map((m) => m.index)
    expect(callSites).toHaveLength(1)
    expect(offAdminBlocks().some(([from, to]) => callSites[0] > from && callSites[0] < to)).toBe(true)
  })

  it.each(["PushAutoEnable", "UpdateToast"])("renders %s only off it", (name) => {
    expect([...source.matchAll(new RegExp(`<${name}\\b`, "g"))]).toHaveLength(1)
    expect(source).toMatch(new RegExp(`\\{!isAdminHost\\(\\) && <${name} />\\}`))
  })

  it("renders AdminRoot on it and the persisted provider elsewhere", () => {
    const render = source.slice(source.indexOf("createRoot("))
    const branch = /\{isAdminHost\(\) \? \(([\s\S]*?)\) : \(([\s\S]*)\)\}/.exec(render)
    expect(branch).not.toBeNull()
    expect(branch![1]).toContain("<AdminRoot>")
    expect(branch![1]).not.toContain("PersistQueryClientProvider")
    expect(branch![2]).toContain("<PersistQueryClientProvider")
    expect([...source.matchAll(/<PersistQueryClientProvider/g)]).toHaveLength(1)
  })
})
