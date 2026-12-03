import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement, type ComponentType } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { prerenderToNodeStream } from "react-dom/static"
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import type { Session } from "@/lib/auth/storage"
import { stripComments } from "./support/jsxSource"
import { stubHost } from "./support/adminHost"

// Both reach browser APIs this Node suite does not have.
vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({
  clearUploadQueue: () => Promise.resolve(),
  clearAllUploads: () => Promise.resolve(),
}))
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: () => "", dismiss: () => {} }) }))

type Env = "staging" | "production"

const ALL_ROLES = ["student", "parent", "teacher", "school_admin", "platform_admin"] as const

function sessionFor(role: string): Session {
  return { accessToken: "a", refreshToken: "r", userId: "u", role } as Session
}
const admin = sessionFor("platform_admin")
const student = sessionFor("student")

/** Not expired, so `RequireAuth` reads it as a live session. */
function liveSession(role: string): Session {
  const payload = Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")
  return { accessToken: `h.${payload}.s`, refreshToken: null, userId: "u", role } as Session
}

let storage: typeof import("@/lib/auth/storage")
let adminEnv: typeof import("@/lib/adminEnv")

// Transforms the screen's whole import graph once, outside any one test's timeout.
beforeAll(async () => {
  stubHost("admin.lemelyig.com")
  await import("@/portals/admin/environment/AdminSignIn")
  await import("@/lib/auth/RequireAuth")
}, 60_000)

beforeEach(async () => {
  stubHost("admin.lemelyig.com")
  adminEnv = await import("@/lib/adminEnv")
  storage = await import("@/lib/auth/storage")
})
afterEach(() => {
  vi.unstubAllGlobals()
})

describe("adminGate", () => {
  it.each([
    [null, false, ["platform_admin"], "sign-in"],
    [admin, true, ["platform_admin"], "sign-in"],
    [student, false, ["platform_admin"], "wrong-role"],
    [student, false, ["student"], "elsewhere"], // no other portal exists on this host
    [null, false, ["student"], "elsewhere"],
    [admin, false, ["platform_admin"], "allow"],
    [admin, false, ALL_ROLES, "allow"], // /settings
    [student, false, ALL_ROLES, "wrong-role"],
  ] as [Session | null, boolean, readonly string[], string][])(
    "%o, stranded %s, for %o: %s",
    async (session, stranded, allowedRoles, out) => {
      const { adminGate } = await import("@/lib/auth/adminGate")
      expect(adminGate({ session, stranded, allowedRoles })).toBe(out)
    },
  )
})

async function inApp(node: React.ReactNode, at = "/platform"): Promise<string> {
  const { AuthProvider } = await import("@/lib/auth/AuthContext")
  const { AdminRoot } = await import("@/portals/admin/environment/AdminRoot")
  const { MemoryRouter } = await import("react-router-dom")
  return renderToStaticMarkup(
    createElement(
      AdminRoot,
      null,
      createElement(AuthProvider, null, createElement(MemoryRouter, { initialEntries: [at] }, node)),
    ),
  )
}

async function signIn(props: { wrongRole?: boolean } = {}): Promise<string> {
  const { AdminSignIn } = await import("@/portals/admin/environment/AdminSignIn")
  return inApp(createElement(AdminSignIn as ComponentType<{ wrongRole?: boolean }>, props))
}

describe("AdminSignIn", () => {
  it.each([
    ["staging", "Sign in to staging", "Sign in to production"],
    ["production", "Sign in to production", "Sign in to staging"],
  ] as [Env, string, string][])("names %s", async (env, own, other) => {
    adminEnv.setAdminEnv(env)
    const html = await signIn()
    expect(html).toContain(own)
    expect(html).not.toContain(other)
  })

  it("offers both environments", async () => {
    const html = await signIn()
    expect(html.match(/role="radio"/g)).toHaveLength(2)
    expect(html).toContain("staging.lemelyig.com")
    expect(html).toContain(">lemelyig.com<")
  })

  it("links nowhere: no sign-up and no public site exist on this host", async () => {
    const html = await signIn()
    expect(html).not.toContain('href="/signup')
    expect(html).not.toContain('href="/"')
  })

  it("shows the expiry line in the environment whose session expired, and only there", async () => {
    storage.markSessionExpired("platform_admin", "production")
    expect(await signIn()).not.toContain("Your session expired")
    adminEnv.setAdminEnv("production")
    expect(await signIn()).toContain("Your session expired")
    // Reading it does not use it up: the reader may switch away and back.
    expect(await signIn()).toContain("Your session expired")
  })

  it("refuses an account of another role and offers another account", async () => {
    storage.setSession(liveSession("student"), "staging")
    const html = await signIn({ wrongRole: true })
    expect(html).toContain("This account can’t use the admin console.")
    expect(html).toContain("Use another account")
    expect(html).not.toContain('type="password"')
    expect(html.match(/role="radio"/g)).toHaveLength(2)
  })

  it("forgets the expiry once that environment signs in again, and only that one's", () => {
    const source = stripComments(
      readFileSync(join(import.meta.dirname, "../../src/lib/auth/AuthContext.tsx"), "utf8"),
    )
    expect(source).toContain("if (env !== null) takeSessionExpired(env)")
  })

  it("ends only this environment's session, and drops the password on failure and on unmount", () => {
    const source = stripComments(
      readFileSync(join(import.meta.dirname, "../../src/portals/admin/environment/AdminSignIn.tsx"), "utf8"),
    )
    expect(source).toContain("endSession(undefined, env)")
    expect(source).not.toContain("endAllSessions")
    expect(source).not.toContain("logout")
    expect(source).not.toMatch(/useNavigate|navigate\(|<Navigate/)
    expect(source).toMatch(/onError: \(error\) => \{[\s\S]*?setPassword\(""\)/)
    expect(source).toMatch(/useEffect\(\(\) => \(\) => reset\(\), \[reset\]\)/)
  })
})

describe("RequireAuth on the admin host", () => {
  /** Waits for the lazy sign-in, in the data router `RouteSkeleton` needs. */
  async function guard(allowedRoles: readonly string[]): Promise<string> {
    const { AuthProvider } = await import("@/lib/auth/AuthContext")
    const { RequireAuth } = await import("@/lib/auth/RequireAuth")
    const { AdminRoot } = await import("@/portals/admin/environment/AdminRoot")
    const { createMemoryRouter, RouterProvider } = await import("react-router-dom")
    const router = createMemoryRouter([
      {
        path: "*",
        element: createElement(RequireAuth, {
          allowedRoles,
          children: createElement("p", null, "the console"),
        }),
      },
    ])
    const { prelude } = await prerenderToNodeStream(
      createElement(
        AdminRoot,
        null,
        createElement(AuthProvider, null, createElement(RouterProvider, { router })),
      ),
    )
    let html = ""
    for await (const chunk of prelude) html += String(chunk)
    return html
  }

  it("lets a platform admin in", async () => {
    storage.setSession(liveSession("platform_admin"), "staging")
    expect(await guard(["platform_admin"])).toContain("the console")
  })

  it("shows nothing guarded to the other environment's admin", async () => {
    storage.setSession(liveSession("platform_admin"), "staging")
    adminEnv.setAdminEnv("production")
    const html = await guard(["platform_admin"])
    expect(html).not.toContain("the console")
    expect(html).toMatch(/<h1[^>]*>Sign in to (<!-- -->)?production/)
  })

  it("shows nothing guarded to another role, even on a route that role may use elsewhere", async () => {
    storage.setSession(liveSession("student"), "staging")
    const elsewhere = await guard(["student"])
    expect(elsewhere).not.toContain("the console")
    expect(elsewhere).not.toContain("the admin console")
    const wrongRole = await guard(ALL_ROLES)
    expect(wrongRole).not.toContain("the console")
    expect(wrongRole).toContain("This account can’t use the admin console.")
  })

  it("is unchanged off the admin host", async () => {
    vi.unstubAllGlobals()
    stubHost("lemelyig.com")
    storage = await import("@/lib/auth/storage")
    storage.setSession(liveSession("student"))
    const { AuthProvider } = await import("@/lib/auth/AuthContext")
    const { RequireAuth } = await import("@/lib/auth/RequireAuth")
    const { QueryClientProvider } = await import("@tanstack/react-query")
    const { queryClient } = await import("@/lib/queryClient")
    const { MemoryRouter } = await import("react-router-dom")
    const html = renderToStaticMarkup(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(
          AuthProvider,
          null,
          createElement(
            MemoryRouter,
            null,
            createElement(RequireAuth, {
              allowedRoles: ["student"],
              children: createElement("p", null, "the portal"),
            }),
          ),
        ),
      ),
    )
    expect(html).toContain("the portal")
  })
})

describe("routes.tsx on the admin host", () => {
  const source = stripComments(readFileSync(join(import.meta.dirname, "../../src/routes.tsx"), "utf8"))

  it.each(["Root", "LoginRoute", "SessionEndedRoute"])("%s goes straight to the console", (name) => {
    const body = source.slice(source.indexOf(`function ${name}(`))
    expect(body.slice(0, body.indexOf("\n}\n"))).toMatch(
      /if \(isAdminHost\(\)\) return <Navigate to="\/platform" replace \/>/,
    )
  })
})
