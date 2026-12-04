import { createElement as h } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, it, vi } from "vitest"
import { stubHost } from "./support/adminHost"

/*
 * L1 (final web review): the admin host registers no service worker, so asking
 * it for a push subscription waits forever. Push is not offered there at all.
 */

vi.setConfig({ testTimeout: 30_000 })

function browserWithPush(): void {
  vi.stubGlobal("navigator", { userAgent: "test", serviceWorker: {} })
  vi.stubGlobal("window", { PushManager: class {}, Notification: class {} })
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("push support", () => {
  it("is off on the admin host, even in a browser that has push", async () => {
    stubHost("admin.lemelyig.com")
    browserWithPush()
    const push = await import("@/lib/push/pushEnable")
    expect(push.pushSupported()).toBe(false)
    expect(await push.currentPushSubscription()).toBeNull()
  })

  it("is unchanged on the public host", async () => {
    stubHost("lemelyig.com")
    browserWithPush()
    const push = await import("@/lib/push/pushEnable")
    expect(push.pushSupported()).toBe(true)
  })
})

describe("the notification settings", () => {
  async function render(hostname: string): Promise<{ html: string; fetched: string[] }> {
    stubHost(hostname)
    const fetched: string[] = []
    vi.stubGlobal("fetch", async (url: string) => {
      fetched.push(String(url))
      return new Response("{}", { status: 200 })
    })
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query")
    const { NotificationSettingsSection } = await import("@/portals/settings/NotificationSettings")
    const client = new QueryClient()
    const html = renderToStaticMarkup(h(QueryClientProvider, { client }, h(NotificationSettingsSection)))
    return { html, fetched }
  }

  it("leave out this device's push on the admin host, keeping the rest", async () => {
    const { html } = await render("admin.lemelyig.com")
    expect(html).not.toContain("This device")
    expect(html).not.toContain("push notifications")
    expect(html).toContain("What you get told about")
    expect(html).toContain("Quiet hours")
  })

  it("keep it on the public host", async () => {
    const { html } = await render("lemelyig.com")
    expect(html).toContain("This device")
  })

  it("do not ask the admin host's API for push keys", async () => {
    const source = (await import("node:fs")).readFileSync(
      (await import("node:path")).join(import.meta.dirname, "..", "..", "src", "portals", "settings", "NotificationSettings.tsx"),
      "utf8",
    )
    expect(source).toMatch(/const adminHost = isAdminHost\(\)/)
    expect(source).toMatch(/usePushConfig\(!adminHost\)/)
  })
})
