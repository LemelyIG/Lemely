import { createElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { beforeEach, describe, expect, it, vi } from "vitest"

/*
 * The real sign-out wiring, driven rather than read: `AuthProvider`'s own
 * `logout` over the real queue functions, and the two settings screens'
 * own handlers over a real `deliberateSignOut`.
 *
 * There is no DOM here, so the components run on the server renderer.
 * `useState` is the one thing replaced: it keeps each slot between renders
 * so a press can be followed by a re-render, and so the question `logout`
 * puts into state can be answered.
 */
const h = vi.hoisted(() => {
  const slots: unknown[] = []
  const cursor = { at: 0 }
  return {
    slots,
    cursor,
    backing: new Map<string, unknown>(),
    session: { userId: "a" as string | undefined },
    settings: { on: false },
    endSession: vi.fn(async () => {}),
    logout: vi.fn<(beforeEnd?: () => Promise<void>) => Promise<boolean>>(),
    revoked: [] as string[],
    events: [] as string[],
    modals: [] as Array<{ title: string; open: boolean; onConfirm: () => void }>,
    buttons: [] as Array<{ children?: unknown; onClick?: () => void }>,
    devices: [
      { deviceId: "this", isCurrent: true, userAgent: null, lastActiveAt: null },
      { deviceId: "other", isCurrent: false, userAgent: null, lastActiveAt: null },
    ],
  }
})

vi.mock("react", async (importActual) => {
  const actual = await importActual<typeof import("react")>()
  const useState = (initial: unknown) => {
    const at = h.cursor.at++
    if (!(at in h.slots)) h.slots[at] = typeof initial === "function" ? (initial as () => unknown)() : initial
    const set = (next: unknown) => {
      h.slots[at] = typeof next === "function" ? (next as (prev: unknown) => unknown)(h.slots[at]) : next
    }
    return [h.slots[at], set]
  }
  return { ...actual, useState }
})

vi.mock("idb-keyval", () => ({
  get: async (key: string) => h.backing.get(key),
  set: async (key: string, value: unknown) => {
    h.backing.set(key, value)
  },
  del: async (key: string) => {
    h.backing.delete(key)
  },
  keys: async () => [...h.backing.keys()],
}))
vi.mock("@/lib/auth/storage", () => ({
  getSession: () => (h.session.userId ? { userId: h.session.userId, role: "student" } : null),
  endSession: h.endSession,
  endAllSessions: h.endSession,
  setSession: vi.fn(),
  getDeviceId: () => "device",
  subscribeToSession: () => () => {},
}))
vi.mock("@/lib/api", () => ({ request: vi.fn() }))
vi.mock("@tanstack/react-query", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tanstack/react-query")>()),
  useMutation: () => ({}),
}))

// The settings screens get the held-open sign-out below. The provider's own tests get the real hook.
vi.mock("@/lib/auth/AuthContext", async (importActual) => {
  const actual = await importActual<typeof import("@/lib/auth/AuthContext")>()
  return { ...actual, useAuth: () => (h.settings.on ? { logout: h.logout, requestPasswordReset: {} } : actual.useAuth()) }
})
vi.mock("@/lib/hooks/useDeviceApi", () => ({
  useDevices: () => ({ data: { devices: h.devices, maxDevices: 3 } }),
  useRevokeDevice: () => ({
    mutate: (id: string) => {
      h.revoked.push(id)
    },
    mutateAsync: async (id: string) => {
      h.revoked.push(id)
      h.events.push(`revoke ${id}`)
      return { removed: true, wasCurrent: id === "this" }
    },
  }),
}))
vi.mock("@/lib/hooks/useMeApi", () => ({ useProfile: () => ({ data: { email: "a@example.com", emailVerified: true } }) }))
vi.mock("@/components/ui/query-state", () => ({
  QueryState: ({ query, children }: { query: { data: unknown }; children: (data: unknown) => ReactNode }) => children(query.data),
}))
vi.mock("@/components/ui/confirm-modal", () => ({
  ConfirmModal: (props: { title: string; open: boolean; onConfirm: () => void }) => {
    h.modals.push(props)
    return null
  },
}))
vi.mock("@/components/ui/button", () => ({
  Button: (props: { children?: unknown; onClick?: () => void }) => {
    h.buttons.push(props)
    return null
  },
  buttonVariants: () => "",
}))
vi.mock("react-router-dom", () => ({ Link: () => null }))

import { AuthProvider, useAuth } from "@/lib/auth/AuthContext"
import { deliberateSignOut } from "@/lib/auth/signOut"
import { enqueueUpload, listQueuedUploads } from "@/lib/offline/uploadQueue"
import { AccountSettingsSection } from "@/portals/settings/AccountSettings"
import { DeviceSettingsSection } from "@/portals/settings/DeviceSettings"

const flush = async () => {
  for (let turn = 0; turn < 20; turn++) await Promise.resolve()
}

const render = (node: ReactNode) => {
  h.cursor.at = 0
  h.modals.length = 0
  h.buttons.length = 0
  renderToStaticMarkup(node)
}

beforeEach(() => {
  h.slots.length = 0
  h.backing.clear()
  h.session.userId = "a"
  h.settings.on = false
  h.endSession.mockClear()
  h.logout.mockReset()
  h.revoked.length = 0
  h.events.length = 0
})

describe("AuthProvider logout, over the real queue", () => {
  const paper = (id: string, ownerId: string) => ({
    id,
    ownerId,
    idempotencyKey: `key-${id}`,
    scan: new Blob(["scan"]),
    scanName: "scan.pdf",
    markScheme: null,
    createdAt: Date.now(),
  })
  const ids = async () => (await listQueuedUploads()).map((entry) => entry.id).sort()

  type Auth = ReturnType<typeof useAuth>
  const mount = (): Auth => {
    let auth: Auth | undefined
    const Probe = () => {
      auth = useAuth()
      return null
    }
    render(createElement(AuthProvider, null, createElement(Probe)))
    if (!auth) throw new Error("AuthProvider did not render")
    return auth
  }

  beforeEach(async () => {
    await enqueueUpload(paper("a-waiting", "a"))
    // Failed: at the attempt cap. Still a paper this student would lose.
    h.backing.set("lemely-upload:a-failed", { ...paper("a-failed", "a"), attempts: 5, status: "queued" })
    await enqueueUpload(paper("b-waiting", "b"))
  })

  it("asks a student with unsent papers, counting only their own, and ends nothing meanwhile", async () => {
    const signedOut = vi.fn()
    void mount().logout().then(signedOut)
    await flush()

    const asked = mount().signOutPrompt
    expect(asked).toMatchObject({ count: 2, open: true })
    expect(signedOut).not.toHaveBeenCalled()
    expect(h.endSession).not.toHaveBeenCalled()
    expect(await ids()).toEqual(["a-failed", "a-waiting", "b-waiting"])
  })

  it("Keep: the session and every paper stay", async () => {
    const leaving = mount().logout()
    await flush()
    mount().signOutPrompt?.answer(false)

    expect(await leaving).toBe(false)
    expect(h.endSession).not.toHaveBeenCalled()
    expect(await ids()).toEqual(["a-failed", "a-waiting", "b-waiting"])
  })

  it("Sign out anyway: only this student's papers go, then the session ends", async () => {
    const leaving = mount().logout()
    await flush()
    mount().signOutPrompt?.answer(true)

    expect(await leaving).toBe(true)
    expect(h.endSession).toHaveBeenCalledTimes(1)
    expect(await ids()).toEqual(["b-waiting"])
  })

  it("does not ask a student with no unsent papers, and leaves the others' alone", async () => {
    h.session.userId = "c"
    expect(await mount().logout()).toBe(true)
    expect(mount().signOutPrompt).toBeNull()
    expect(h.endSession).toHaveBeenCalledTimes(1)
    expect(await ids()).toEqual(["a-failed", "a-waiting", "b-waiting"])
  })
})

describe("settings sign-outs revoke nothing until the student has agreed", () => {
  let answer: (signOut: boolean) => void
  let asked: boolean

  beforeEach(() => {
    asked = false
    h.settings.on = true
    // A student with one unsent paper: the real decision, with the question held open.
    h.logout.mockImplementation((beforeEnd) =>
      deliberateSignOut({
        currentOwner: () => "a",
        unsentIds: async () => ["a-paper"],
        confirm: () =>
          new Promise<boolean>((resolve) => {
            asked = true
            answer = resolve
          }),
        beforeEnd,
        removePapers: async () => {
          h.events.push("remove papers")
        },
        end: async () => {
          h.events.push("end")
        },
      }),
    )
  })

  const modal = (title: string) => {
    const found = h.modals.find((candidate) => candidate.title === title)
    if (!found) throw new Error(`no "${title}" modal`)
    return found
  }

  describe("AccountSettings, sign out everywhere", () => {
    const confirmEverywhere = async () => {
      render(createElement(AccountSettingsSection))
      modal("Sign out everywhere?").onConfirm()
      await flush()
    }

    it("has revoked no device while the question is open", async () => {
      await confirmEverywhere()
      expect(asked).toBe(true)
      expect(h.revoked).toEqual([])
    })

    it("Keep: no device is revoked and the session stays", async () => {
      await confirmEverywhere()
      answer(false)
      await flush()
      expect(h.revoked).toEqual([])
      expect(h.events).toEqual([])
    })

    it("Sign out anyway: revokes the other devices, then this one, then removes the papers and ends", async () => {
      await confirmEverywhere()
      answer(true)
      await flush()
      expect(h.events).toEqual(["revoke other", "revoke this", "remove papers", "end"])
    })
  })

  describe("DeviceSettings, sign out this device", () => {
    const confirmThisDevice = async () => {
      render(createElement(DeviceSettingsSection))
      const press = h.buttons.find((button) => button.children === "Sign out this device")
      if (!press?.onClick) throw new Error("no button for this device")
      press.onClick()
      expect(h.revoked).toEqual([])

      render(createElement(DeviceSettingsSection))
      const confirm = modal("Sign out this device?")
      expect(confirm.open).toBe(true)
      confirm.onConfirm()
      await flush()
    }

    it("has not revoked the device while the question is open", async () => {
      await confirmThisDevice()
      expect(asked).toBe(true)
      expect(h.revoked).toEqual([])
    })

    it("Keep: the device is not revoked and the session stays", async () => {
      await confirmThisDevice()
      answer(false)
      await flush()
      expect(h.revoked).toEqual([])
      expect(h.events).toEqual([])
    })

    it("Sign out anyway: revokes this device, then removes the papers and ends", async () => {
      await confirmThisDevice()
      answer(true)
      await flush()
      expect(h.events).toEqual(["revoke this", "remove papers", "end"])
    })
  })
})
