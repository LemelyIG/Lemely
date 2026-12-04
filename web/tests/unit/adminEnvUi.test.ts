import { existsSync, readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement, type ReactNode } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { prerenderToNodeStream } from "react-dom/static"
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { oklchToSrgb, readTokenBlock } from "../../vite/brandTokens"
import { stripComments } from "./support/jsxSource"
import { stubHost } from "./support/adminHost"

// Both reach browser APIs this Node suite does not have.
vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: () => "", dismiss: () => {} }) }))

type Env = "staging" | "production"

const DIR = join(import.meta.dirname, "../../src/portals/admin/environment")
const read = (file: string): string => (existsSync(join(DIR, file)) ? readFileSync(join(DIR, file), "utf8") : "")
const css = read("admin-env.css").replace(/\/\*[\s\S]*?\*\//g, "")
const switchSource = stripComments(read("EnvSwitch.tsx"))
const barSource = stripComments(read("DangerBar.tsx"))

let adminEnv: typeof import("@/lib/adminEnv")

// Transforms the admin portal's import graph once, outside any one test's timeout.
beforeAll(async () => {
  stubHost("admin.lemelyig.com")
  await import("@/portals/admin")
}, 60_000)

beforeEach(async () => {
  stubHost("admin.lemelyig.com")
  adminEnv = await import("@/lib/adminEnv")
})
afterEach(() => {
  vi.unstubAllGlobals()
})

async function render(component: "EnvSwitch" | "DangerBar"): Promise<string> {
  const { AdminRoot } = await import("@/portals/admin/environment/AdminRoot")
  const part =
    component === "EnvSwitch"
      ? (await import("@/portals/admin/environment/EnvSwitch")).EnvSwitch
      : (await import("@/portals/admin/environment/DangerBar")).DangerBar
  return renderToStaticMarkup(createElement(AdminRoot, null, createElement(part)))
}

/** The `<button role="radio">` for one environment. */
function radio(html: string, name: string): string {
  const button = (html.match(/<button[^>]*role="radio"[\s\S]*?<\/button>/g) ?? []).find((b) => b.includes(`>${name}<`))
  if (!button) throw new Error(`no ${name} radio`)
  return button
}

describe("EnvSwitch", () => {
  it.each([
    ["staging", "Staging", "Production"],
    ["production", "Production", "Staging"],
  ] as [Env, string, string][])(
    "renders two radios with %s checked and only it in the tab order",
    async (env, active, other) => {
      adminEnv.setAdminEnv(env)
      const html = await render("EnvSwitch")
      const label = /role="radiogroup"[^>]*aria-labelledby="([^"]+)"/.exec(html)?.[1]
      expect(label).toBeTruthy()
      expect(html).toMatch(new RegExp(`id="${label}"[^>]*>Environment<`))
      expect(html.match(/role="radio"/g)).toHaveLength(2)
      expect(radio(html, "Staging")).toContain(">staging.lemelyig.com<")
      expect(radio(html, "Production")).toContain(">lemelyig.com<")
      expect(radio(html, active)).toContain('aria-checked="true"')
      expect(radio(html, active)).toContain('tabindex="0"')
      expect(radio(html, other)).toContain('aria-checked="false"')
      expect(radio(html, other)).toContain('tabindex="-1"')
    },
  )

  it("names its own group, so the sidebar's and the drawer's can both be on the page", async () => {
    const { AdminRoot } = await import("@/portals/admin/environment/AdminRoot")
    const { EnvSwitch } = await import("@/portals/admin/environment/EnvSwitch")
    const html = renderToStaticMarkup(createElement(AdminRoot, null, createElement(EnvSwitch), createElement(EnvSwitch)))
    const ids = [...html.matchAll(/aria-labelledby="([^"]+)"/g)].map((m) => m[1])
    expect(new Set(ids).size).toBe(2)
  })

  it("has no select element and no Binny import in either source file", () => {
    expect(switchSource).not.toBe("")
    expect(barSource).not.toBe("")
    for (const source of [switchSource, barSource]) {
      expect(source).not.toMatch(/<select/i)
      expect(source).not.toMatch(/binny/i)
    }
  })

  it("moves focus with the arrow keys and never switches with them", () => {
    const handler = switchSource.slice(switchSource.indexOf("function onKeyDown"), switchSource.indexOf("return ("))
    expect(handler).toContain("ArrowDown")
    expect(handler).toContain(".focus()")
    expect(handler).not.toMatch(/switchEnv|switchAdminEnv|setAdminEnv/)
  })

  it("measures the API of its own environment, every minute", () => {
    expect(switchSource).toContain('queryKey: ["admin", "health", env]')
    expect(switchSource).toMatch(/request<unknown>\("\/health", \{ env[,\s]/)
    expect(switchSource).toContain("refetchInterval: 60_000")
    expect(switchSource).toContain("API unavailable")
  })

  it.each([
    ["staging", "production"],
    ["production", "staging"],
  ] as [Env, Env][])("shows %s's latency and never %s's", async (env, other) => {
    adminEnv.setAdminEnv(env)
    const { queryClientFor } = await import("@/lib/queryClient")
    queryClientFor(env).setQueryData(["admin", "health", env], 41)
    queryClientFor(other).setQueryData(["admin", "health", other], 99)
    const html = await render("EnvSwitch")
    expect(html).toContain("API 41 ms")
    expect(html).not.toContain("99")
  })
})

describe("DangerBar", () => {
  it("renders the bar's message in production and makes it inert in staging", async () => {
    adminEnv.setAdminEnv("production")
    const live = await render("DangerBar")
    expect(live).toContain("You are in production. What happens here reaches students.")
    // Reference data is read only in production: the bar must not promise editing.
    expect(live.replace(/<[^>]+>/g, " ")).not.toMatch(/\bedit/i)
    expect(live).toContain("lemelyig.com")
    expect(live).toContain("Back to staging")
    expect(live).not.toContain("inert")
    adminEnv.setAdminEnv("staging")
    expect(await render("DangerBar")).toMatch(/<div[^>]*class="[^"]*lm-admin-bar[^"]*"[^>]*inert=""/)
  })
})

describe("the admin layout", () => {
  async function layout(lane: "platform" | "school", host: string): Promise<string> {
    vi.unstubAllGlobals()
    stubHost(host)
    const { platformAdminRoute, schoolAdminRoute } = await import("@/portals/admin")
    const { AuthProvider } = await import("@/lib/auth/AuthContext")
    const { QueryClientProvider } = await import("@tanstack/react-query")
    const { queryClient } = await import("@/lib/queryClient")
    const { createMemoryRouter, RouterProvider } = await import("react-router-dom")
    const route = lane === "platform" ? platformAdminRoute : schoolAdminRoute
    const router = createMemoryRouter([{ path: "*", element: route.element }])
    const app: ReactNode = createElement(AuthProvider, null, createElement(RouterProvider, { router }))
    const { prelude } = await prerenderToNodeStream(
      createElement(QueryClientProvider, { client: queryClient }, app),
    )
    let html = ""
    for await (const chunk of prelude) html += String(chunk)
    return html
  }

  it("carries the switch, the bar and the pill on the admin host", async () => {
    const html = await layout("platform", "admin.lemelyig.com")
    expect(html.match(/role="radiogroup"/g)).toHaveLength(1)
    expect(html).toContain("lm-admin-bar")
    expect(html).toContain("lm-admin-pill")
  })

  it.each([
    ["platform", "lemelyig.com"],
    ["platform", "staging.lemelyig.com"],
    ["school", "lemelyig.com"],
    ["school", "admin.lemelyig.com"],
  ] as ["platform" | "school", string][])(
    "renders neither off the admin host nor in the school lane (%s lane, %s)",
    async (lane, host) => {
      const html = await layout(lane, host)
      expect(html).toContain("<main")
      expect(html).not.toContain("radiogroup")
      expect(html).not.toContain("lm-admin-")
      expect(html).not.toContain("Back to staging")
    },
  )
})

/** Every style rule's selector, at any nesting; keyframe steps and at-rules are not selectors. */
function selectors(source: string): string[] {
  const out: string[] = []
  const walk = (block: string) => {
    let at = 0
    for (;;) {
      const open = block.indexOf("{", at)
      if (open === -1) return
      let depth = 1
      let end = open + 1
      while (depth > 0 && end < block.length) {
        if (block[end] === "{") depth += 1
        if (block[end] === "}") depth -= 1
        end += 1
      }
      const prelude = block.slice(at, open).trim()
      const body = block.slice(open + 1, end - 1)
      if (/^@(media|supports|layer)/.test(prelude)) walk(body)
      else if (!prelude.startsWith("@")) out.push(...prelude.split(",").map((s) => s.trim()))
      at = end
    }
  }
  walk(source)
  return out
}

type Rgb = [number, number, number]
function luminance(rgb: Rgb): number {
  const [r, g, b] = rgb.map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
const onWhite = (rgb: Rgb): number => 1.05 / (luminance(rgb) + 0.05)

describe("admin-env.css", () => {
  it("keeps the theme out of it", () => {
    expect(css).not.toBe("")
    const override = /:root\[data-admin-env\]\[data-theme="dark"\] \{\s*--admin-danger: oklch\(0\.52 0\.19 25\);\s*\}/
    expect(css).toMatch(override)
    expect(css.replace(override, "")).not.toMatch(/data-theme|color-scheme|\.dark/)
  })

  it("scopes every rule to the admin host", () => {
    const all = selectors(css)
    expect(all.length).toBeGreaterThan(5)
    for (const selector of all) expect(selector).toMatch(/^(:root\[data-admin-env|\.lm-admin-)/)
  })

  it("animates one inherited number so remounts cannot restart it", () => {
    expect(css).toMatch(/@property --admin-p \{[^}]*inherits: true/)
    expect(css).toMatch(/transition:\s*--admin-p 450ms var\(--ease-expo\)/)
    expect(css).toMatch(/@property --admin-thumb \{[^}]*inherits: true/)
    expect(css).toMatch(/--admin-thumb 450ms var\(--ease-spring\)/)
    // Nothing else transitions: an element's own transition would not run on a remount.
    expect(css.match(/transition(-property)?:/g)).toHaveLength(1)
  })

  it("drives the thumb, the tint, the ring and the bar from those numbers", () => {
    expect(css).toMatch(/translateY\([^;]*var\(--admin-thumb\)/)
    expect(css).toContain("calc(var(--admin-p) * 6%)")
    expect(css).toContain("calc(var(--admin-p) * 3px)")
    expect(css).toMatch(/max-height: calc\(var\(--admin-p\) \* 320px\);[^}]*overflow: hidden/)
  })

  it("pings only where motion is welcome", () => {
    const reducedOff = css.slice(css.indexOf("@media (prefers-reduced-motion: no-preference)"))
    expect(css.indexOf("@media (prefers-reduced-motion: no-preference)")).toBeGreaterThan(-1)
    expect(css.match(/animation:/g)).toHaveLength(1)
    expect(reducedOff).toContain("animation: lm-admin-ping")
  })

  it("keeps white text on the bar at 4.5:1 or better in both themes", () => {
    const index = readFileSync(join(import.meta.dirname, "../../src/index.css"), "utf8")
    expect(css).toMatch(/:root\[data-admin-env\] \{[^}]*--admin-danger: var\(--md-error\)/)
    const light = readTokenBlock(index, ":root").get("md-error")!
    const dark = /--admin-danger: oklch\(([\d.]+) ([\d.]+) ([\d.]+)\)/.exec(css)!
    expect(onWhite(oklchToSrgb(...light))).toBeGreaterThanOrEqual(4.5)
    expect(onWhite(oklchToSrgb(Number(dark[1]), Number(dark[2]), Number(dark[3])))).toBeGreaterThanOrEqual(4.5)
  })
})

describe("the wave", () => {
  const origin = { left: 10, top: 20, width: 100, height: 40 } as DOMRect

  function stubDocument() {
    const finish: { run?: () => void } = {}
    const animate = vi.fn((_frames: Keyframe[], _options: KeyframeAnimationOptions) => ({
      set onfinish(run: () => void) {
        finish.run = run
      },
    }))
    const node = { className: "", style: {} as Record<string, string>, animate, remove: vi.fn() }
    const appendChild = vi.fn()
    vi.stubGlobal("document", { createElement: () => node, body: { appendChild }, documentElement: { dataset: {} } })
    return { node, animate, appendChild, finish }
  }

  it("lasts 650ms, grows from the pressed option and removes itself", async () => {
    const { node, animate, appendChild, finish } = stubDocument()
    const { playWave } = await import("@/portals/admin/environment/envMotion")
    playWave(origin, "production", false)
    expect(appendChild).toHaveBeenCalledExactlyOnceWith(node)
    expect(node.style).toMatchObject({ left: "60px", top: "40px" })
    expect(node.style.background).toContain("var(--admin-danger)")
    const [frames, options] = animate.mock.calls[0]
    expect(frames).toEqual([
      { transform: "scale(0)", opacity: 1 },
      { transform: "scale(1)", opacity: 0 },
    ])
    expect(options.duration).toBe(650)
    expect(node.remove).not.toHaveBeenCalled()
    finish.run!()
    expect(node.remove).toHaveBeenCalledOnce()
  })

  it("takes the primary colour on the way back to staging", async () => {
    const { node } = stubDocument()
    const { playWave } = await import("@/portals/admin/environment/envMotion")
    playWave(origin, "staging", false)
    expect(node.style.background).toContain("var(--md-primary)")
  })

  it("is skipped under reduced motion, with both fades", async () => {
    const { animate, appendChild } = stubDocument()
    const { fadeContent, playWave } = await import("@/portals/admin/environment/envMotion")
    playWave(origin, "production", true)
    expect(appendChild).not.toHaveBeenCalled()
    expect(fadeContent("out", true)).toBeNull()
    expect(fadeContent("in", true)).toBeNull()
    expect(animate).not.toHaveBeenCalled()
  })

  it("fades the content out over 110ms and in over 260ms", async () => {
    stubDocument()
    const animate = vi.fn((_frames: Keyframe[], _options: KeyframeAnimationOptions) => ({}))
    vi.stubGlobal("document", { getElementById: () => ({ animate }) })
    const { fadeContent } = await import("@/portals/admin/environment/envMotion")
    fadeContent("out", false)
    fadeContent("in", false)
    expect(animate.mock.calls.map(([, options]) => options.duration)).toEqual([110, 260])
  })
})

describe("the switch action", () => {
  const source = stripComments(read("useEnvSwitch.ts"))

  it("refuses while a save is in flight, in words", () => {
    expect(source).toContain('"Wait for the current save to finish, then switch."')
    expect(source).toMatch(/=== "busy"/)
  })

  it("refuses with unsaved work, in words", () => {
    expect(source).toContain('"Save or discard your changes, then switch."')
    expect(source).toMatch(/=== "unsaved"/)
  })

  it("puts focus on the remounted switch once, and only after a switch", async () => {
    const { markArrival, takeArrival } = await import("@/portals/admin/environment/envMotion")
    expect(takeArrival()).toBe(false)
    markArrival(true)
    expect(takeArrival()).toBe(true)
    expect(takeArrival()).toBe(false)
    markArrival(true)
    markArrival(false)
    expect(takeArrival()).toBe(false)
  })
})
