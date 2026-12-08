import { createElement as h } from "react"
import { afterAll, afterEach, describe, expect, it, vi } from "vitest"
import { stubHost } from "./support/adminHost"
import { byTag, find, installFakeDom, mount, type Mounted } from "./support/fakeDom"

/*
 * Where focus lands after an environment switch. The remount drops it, and on a
 * phone it also closes the drawer the switch was pressed in, leaving only the
 * hidden sidebar's switch: focus on that would go nowhere, so the page takes it.
 */

const dom = installFakeDom()
Object.assign(dom.document.documentElement, { dataset: {} })
afterAll(() => dom.restore())

vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: () => "", dismiss: () => {} }) }))

vi.setConfig({ testTimeout: 30_000 })

type Node = Mounted["container"]
const isChecked = (node: Node) => node.getAttribute("aria-checked") === "true"
let rects = 1

// The layout and selector calls the fake document has no need of elsewhere.
Object.assign(Object.getPrototypeOf(dom.document.createElement("div")), {
  getClientRects: () => ({ length: rects }),
  querySelector(this: Node) {
    return find(this, isChecked)
  },
  animate: () => ({}),
})

let view: Mounted | null = null

afterEach(async () => {
  await view?.unmount()
  view = null
  vi.unstubAllGlobals()
})

/** The page as it mounts in production, with or without a switch behind it. */
async function arrive({ switched, visible }: { switched: boolean; visible: boolean }) {
  stubHost("admin.lemelyig.com")
  vi.stubGlobal("fetch", async () => new Response("{}", { status: 503 }))
  rects = visible ? 1 : 0
  const { setAdminEnv } = await import("@/lib/adminEnv")
  const { markArrival } = await import("@/portals/admin/environment/envMotion")
  const { EnvSwitch } = await import("@/portals/admin/environment/EnvSwitch")
  const { MAIN_CONTENT_ID } = await import("@/components/ui/skip-link")
  const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query")
  Object.assign(dom.document, {
    getElementById: (id: string) => (id === MAIN_CONTENT_ID ? find(dom.document.body, byTag("main")) : null),
    querySelector: () => null,
  })
  dom.document.activeElement = null
  setAdminEnv("production")
  markArrival(switched)
  view = await mount(
    dom,
    h(
      QueryClientProvider,
      { client: new QueryClient() },
      h("main", { id: MAIN_CONTENT_ID, tabIndex: -1 }),
      h(EnvSwitch),
    ),
  )
  return {
    radio: find(view.container, isChecked)!,
    main: find(view.container, byTag("main"))!,
  }
}

describe("focus after an environment switch", () => {
  it("lands on the checked radio where the switch is on screen", async () => {
    const { radio } = await arrive({ switched: true, visible: true })
    expect(radio.textContent).toContain("Production")
    expect(dom.document.activeElement === radio).toBe(true)
  })

  it("lands on the page where the switch is hidden, below the sidebar width", async () => {
    const { main } = await arrive({ switched: true, visible: false })
    expect(dom.document.activeElement === main).toBe(true)
  })

  it("is left alone on an ordinary load", async () => {
    const { radio, main } = await arrive({ switched: false, visible: true })
    expect(dom.document.activeElement === radio).toBe(false)
    expect(dom.document.activeElement === main).toBe(false)
  })
})
