import { readFileSync } from "node:fs"
import { join } from "node:path"
import vm from "node:vm"
import { describe, expect, it } from "vitest"

/*
 * Source-text pins for Task 13 (C5b) that a pure-logic unit test can't
 * otherwise reach: `shell-init.js` is plain ES5 run before any bundle exists
 * (no `theme.ts` import possible — see that file's own comment), and
 * `index.css`/`ProfileSettings.tsx`/`storage.ts` are asserted here rather
 * than through jsdom because this runner has none (`vitest.config.ts`'s own
 * header) — these are repo invariants, not component behaviour, which is
 * the Playwright suite's job (`e2e/theme.spec.ts`).
 */

const ROOT = join(import.meta.dirname, "..", "..")

describe("shell-init.js: flash-free theme init", () => {
  const source = readFileSync(join(ROOT, "public/shell-init.js"), "utf8")

  it("reads the theme storage key", () => {
    expect(source).toContain("lemely.theme")
  })

  it("resolves against the OS dark-mode media query", () => {
    expect(source).toContain("prefers-color-scheme: dark")
  })

  it("sets data-theme via the dataset API", () => {
    expect(source).toContain("dataset.theme")
  })

  it("reads the meta's dark theme-color attribute", () => {
    expect(source).toContain("data-theme-dark")
  })

  it("is wrapped in a try block — localStorage and matchMedia can both throw", () => {
    expect(source).toContain("try {")
  })

  it("implements the same three-way resolveTheme table theme.ts pins in code", () => {
    // Pins shell-init.js's inline table against theme.ts's resolveTheme so
    // the two cannot silently diverge: stored "light"/"dark" win outright,
    // anything else falls back to the OS signal.
    expect(source).toMatch(/!signedIn/)
    expect(source).toContain("lemely.session")
    expect(source).toMatch(/storedTheme === "light"/)
    expect(source).toMatch(/storedTheme === "dark"/)
    expect(source).toMatch(/prefersDark \? "dark" : "light"/)
  })
})

/** Runs the real `shell-init.js` against stand-in browser globals and returns what it paints. */
function runShellInit(opts: { session?: string | null; theme?: string | null; osDark: boolean }) {
  const store: Record<string, string> = {}
  if (opts.session != null) store["lemely.session"] = opts.session
  if (opts.theme != null) store["lemely.theme"] = opts.theme
  const dataset: Record<string, string> = {}
  const sandbox = {
    localStorage: { getItem: (k: string) => (k in store ? store[k] : null) },
    window: { matchMedia: () => ({ matches: opts.osDark }) },
    location: { pathname: "/landing" },
    document: {
      documentElement: { dataset },
      querySelector: () => null,
      getElementById: () => ({ dataset: {} }),
      addEventListener: () => {},
    },
  }
  vm.runInNewContext(readFileSync(join(ROOT, "public/shell-init.js"), "utf8"), sandbox)
  return dataset.theme
}

describe("shell-init.js: effective theme = signed in ? preference : light (executed)", () => {
  const SESSION = JSON.stringify({ accessToken: "a.b.c", refreshToken: null, userId: "u1", role: "student" })

  it("paints light for an anonymous visitor even when the OS is dark", () => {
    expect(runShellInit({ osDark: true })).toBe("light")
  })

  it("paints light for an anonymous visitor whose device once stored a dark preference", () => {
    expect(runShellInit({ theme: "dark", osDark: true })).toBe("light")
  })

  it("treats an unparseable or null stored session as anonymous", () => {
    expect(runShellInit({ session: "not json", theme: "dark", osDark: true })).toBe("light")
    expect(runShellInit({ session: "null", theme: "dark", osDark: true })).toBe("light")
  })

  it("paints the stored preference for a signed-in user", () => {
    expect(runShellInit({ session: SESSION, theme: "dark", osDark: false })).toBe("dark")
    expect(runShellInit({ session: SESSION, theme: "light", osDark: true })).toBe("light")
  })

  it("follows the OS for a signed-in user on System (or no stored preference)", () => {
    expect(runShellInit({ session: SESSION, osDark: true })).toBe("dark")
    expect(runShellInit({ session: SESSION, theme: "system", osDark: false })).toBe("light")
  })
})

/** Runs `shell-init.js` as a page on `hostname`, with the given local and session storage. */
function runShellInitOn(
  hostname: string,
  opts: { local?: Record<string, string>; session?: Record<string, string>; sessionThrows?: boolean } = {},
): Record<string, string> {
  const dataset: Record<string, string> = {}
  vm.runInNewContext(readFileSync(join(ROOT, "public/shell-init.js"), "utf8"), {
    localStorage: { getItem: (k: string) => opts.local?.[k] ?? null },
    sessionStorage: {
      getItem: (k: string) => {
        if (opts.sessionThrows) throw new Error("storage is disabled")
        return opts.session?.[k] ?? null
      },
    },
    window: { matchMedia: () => ({ matches: false }) },
    location: { hostname, pathname: "/platform" },
    document: {
      documentElement: { dataset },
      querySelector: () => null,
      getElementById: () => ({ dataset: {} }),
      addEventListener: () => {},
    },
  })
  return dataset
}

describe("shell-init.js: admin environment (executed)", () => {
  const SESSION = JSON.stringify({ accessToken: "a.b.c", refreshToken: null, userId: "u1", role: "platform_admin" })

  it.each(["lemely.session.staging", "lemely.session.production"])("counts %s alone as signed in", (key) => {
    const painted = runShellInitOn("admin.lemelyig.com", { local: { [key]: SESSION, "lemely.theme": "dark" } })
    expect(painted.theme).toBe("dark")
  })

  // The app counts only the host's own sessions (`hasAnySession`); a first paint that
  // counted any other would flash that theme and then drop it.
  it.each([
    ["admin.lemelyig.com", "lemely.session"],
    ["admin.lemelyig.com", "lemely.session.staging.ended"],
    ["lemelyig.com", "lemely.session.staging"],
    ["lemelyig.com", "lemely.session.production"],
  ])("on %s does not count %s", (hostname, key) => {
    expect(runShellInitOn(hostname, { local: { [key]: SESSION, "lemely.theme": "dark" } }).theme).toBe("light")
  })

  it("still sees a live session beside an unparseable one", () => {
    const local = { "lemely.session.staging": "not json", "lemely.session.production": SESSION, "lemely.theme": "dark" }
    expect(runShellInitOn("admin.lemelyig.com", { local }).theme).toBe("dark")
  })

  it("paints the same theme in staging and production", () => {
    const local = { "lemely.session.staging": SESSION, "lemely.theme": "light" }
    for (const env of ["staging", "production"]) {
      expect(runShellInitOn("admin.lemelyig.com", { local, session: { "lemely.admin.env": env } }).theme).toBe("light")
    }
  })

  it.each([
    ["production", "production"],
    ["staging", "staging"],
    ["../internal", "staging"],
    [undefined, "staging"],
  ])("reads the stored environment %s as %s on the admin host", (stored, painted) => {
    const session: Record<string, string> = stored === undefined ? {} : { "lemely.admin.env": stored }
    expect(runShellInitOn("admin.lemelyig.com", { session }).adminEnv).toBe(painted)
  })

  it("falls back to staging when sessionStorage throws, and still paints the theme", () => {
    const painted = runShellInitOn("admin.lemelyig.com", { sessionThrows: true })
    expect([painted.adminEnv, painted.theme]).toEqual(["staging", "light"])
  })

  it.each(["lemelyig.com", "staging.lemelyig.com", "localhost", "admin.lemelyig.com.evil.com"])(
    "sets nothing on %s",
    (host) => {
      expect(runShellInitOn(host, { session: { "lemely.admin.env": "production" } })).not.toHaveProperty("adminEnv")
    },
  )
})

describe("index.html: theme-color meta carries both resolved-colour attributes", () => {
  const html = readFileSync(join(ROOT, "index.html"), "utf8")

  it("declares data-theme-light on the theme-color meta", () => {
    expect(html).toMatch(/<meta[\s\S]*?name="theme-color"[\s\S]*?data-theme-light=/)
  })

  it("declares data-theme-dark on the theme-color meta", () => {
    expect(html).toMatch(/<meta[\s\S]*?name="theme-color"[\s\S]*?data-theme-dark=/)
  })
})

describe("index.css: data-theme is the single theme switch", () => {
  const css = readFileSync(join(ROOT, "src/index.css"), "utf8")

  it("has no prefers-color-scheme media query anywhere", () => {
    // Deliberate deviation from a two-selector spec (media query + data
    // attribute): one ladder, one switch, no drift between what an
    // unauthenticated OS-only reader sees and what the toggle produces — see
    // Task 13's own behaviour 4. The pre-mount shell and the theme-color meta
    // also both need the attribute regardless, so the media query would be a
    // second mechanism for the same decision.
    expect(css).not.toMatch(/prefers-color-scheme/)
  })

  it("still declares exactly one dark token block outside the @media print override", () => {
    // C4/C5 review fix: `@media print` now also targets
    // `:root[data-theme="dark"]` directly, at the same specificity the dark
    // ladder itself uses — otherwise `@media` adds no specificity of its own
    // and a bare `:root` print override loses the cascade to the ladder,
    // which is exactly how printing under a dark theme preference used to
    // leave the printed page on dark paper/ink (see printStyles.test.ts).
    // That occurrence is a print-scoped override forcing LIGHT values, not a
    // second dark *ladder* — this invariant is about the ladder itself
    // (Task 13's "one ladder, one switch"), so it excludes the print block
    // before counting.
    const withoutPrintBlock = css.replace(/@media print \{[\s\S]*?\n\}/, "")
    const matches = withoutPrintBlock.match(/:root\[data-theme="dark"\]\s*\{/g) ?? []
    expect(matches).toHaveLength(1)
  })
})

describe("ProfileSettings.tsx: Appearance setting", () => {
  it("names the Appearance section", () => {
    const source = readFileSync(join(ROOT, "src/portals/settings/ProfileSettings.tsx"), "utf8")
    expect(source).toContain("Appearance")
  })
})

describe("storage.ts: endSession does not clear the theme preference", () => {
  const source = readFileSync(join(ROOT, "src/lib/auth/storage.ts"), "utf8")

  it("endSession's body references neither THEME_STORAGE_KEY nor the lemely.theme literal", () => {
    const start = source.indexOf("export function endSession")
    expect(start).toBeGreaterThan(-1)
    const end = source.indexOf("\n}", start)
    expect(end).toBeGreaterThan(start)
    const body = source.slice(start, end)
    expect(body).not.toContain("THEME_STORAGE_KEY")
    expect(body).not.toContain("lemely.theme")
  })
})
