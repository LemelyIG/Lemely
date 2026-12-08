import { readFileSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

/**
 * Packet A6 — the static-asset security headers (Cloudflare Pages/Workers
 * Static Assets reads `public/_headers` verbatim; see also nginx.conf and
 * worker/index.ts for the same five headers applied to the other two
 * deploy targets this product ships).
 */

const ROOT = fileURLToPath(new URL("../../", import.meta.url))
const headers = readFileSync(join(ROOT, "public/_headers"), "utf8")

interface Rule {
  pattern: string
  unset: string[]
  set: [name: string, value: string][]
}

/** The file as Cloudflare reads it: an unindented pattern, then its indented lines. */
function parseRules(source: string): Rule[] {
  const rules: Rule[] = []
  for (const line of source.split("\n")) {
    if (line.trim() === "" || line.startsWith("#")) continue
    if (!/^\s/.test(line)) {
      rules.push({ pattern: line.trim(), unset: [], set: [] })
      continue
    }
    const text = line.trim()
    const rule = rules[rules.length - 1]
    if (text.startsWith("! ")) rule.unset.push(text.slice(2))
    else rule.set.push([text.slice(0, text.indexOf(":")), text.slice(text.indexOf(":") + 1).trim()])
  }
  return rules
}

const CSP = "Content-Security-Policy"
const ADMIN_PATTERN = "https://admin.lemelyig.com/*"
const GCS_UPLOAD = "https://storage.googleapis.com/upload/"

/**
 * Directive name to its sources. Names are case-insensitive, and a browser keeps
 * the first of a repeated directive and ignores the rest, so a repeat fails here.
 */
function directiveEntries(policy: string): (readonly [string, string])[] {
  return policy.split(";").map((part) => {
    const text = part.trim()
    const space = text.indexOf(" ")
    return [text.slice(0, space).toLowerCase(), text.slice(space + 1)] as const
  })
}

function directives(policy: string): Map<string, string> {
  const entries = directiveEntries(policy)
  expect(new Set(entries.map(([name]) => name)).size).toBe(entries.length)
  return new Map(entries)
}

describe("reading a policy", () => {
  it("treats directive names as the browser does, whatever their case", () => {
    const entries = directiveEntries("CONNECT-SRC 'self'; connect-src 'self' https://storage.googleapis.com/upload/")
    expect(new Set(entries.map(([name]) => name)).size).toBe(1)
  })
})

/*
 * Admins upload exam files straight from the browser to Google Cloud Storage,
 * so the admin document alone may connect there, and only to the upload path.
 */
describe("the admin host's Content-Security-Policy", () => {
  const rules = parseRules(headers)
  const ruleFor = (pattern: string) => rules.find((rule) => rule.pattern === pattern)
  const policyOf = (pattern: string) => ruleFor(pattern)?.set.find(([name]) => name === CSP)?.[1] ?? ""

  it("has exactly two rules: every host, then the admin host", () => {
    expect(rules.map((rule) => rule.pattern)).toEqual(["/*", ADMIN_PATTERN])
  })

  it("replaces the public policy instead of sending two, and changes no other header", () => {
    const admin = ruleFor(ADMIN_PATTERN)
    expect(admin?.unset).toEqual([CSP])
    expect(admin?.set.map(([name]) => name)).toEqual([CSP])
    // Cloudflare joins repeated headers, and a browser then enforces both policies.
    expect(ruleFor("/*")?.unset).toEqual([])
  })

  it("differs from the public policy in connect-src and nothing else", () => {
    const pub = directives(policyOf("/*"))
    const admin = directives(policyOf(ADMIN_PATTERN))
    expect(pub.get("connect-src")).toBe("'self'")
    expect(admin.get("connect-src")).toBe(`'self' ${GCS_UPLOAD}`)
    expect([...admin.keys()]).toEqual([...pub.keys()])
    for (const [name, sources] of pub) {
      if (name !== "connect-src") expect(admin.get(name), name).toBe(sources)
    }
  })

  it("names the upload path in no other rule", () => {
    const others = rules.filter((rule) => rule.pattern !== ADMIN_PATTERN)
    expect(JSON.stringify(others)).not.toContain(GCS_UPLOAD)
  })

  it("keeps every line within Cloudflare's 2,000 characters, or the line is dropped", () => {
    for (const line of headers.split("\n")) expect(line.length).toBeLessThanOrEqual(2000)
  })
})

describe("public/_headers", () => {
  it("applies to every path via the /* block", () => {
    expect(headers).toMatch(/^\/\*\s*$/m)
  })

  /*
   * T08 (SPEC §b.5, decision row 17): tutor cards are indexable unless the
   * tutor opted out, and the Worker decides each card's X-Robots-Tag. A
   * `/tutors` rule here, or an X-Robots-Tag on the catch-all block, would
   * mark every card noindex if the platform ever applied this file to the
   * Worker's responses. `tests/test_deploy_headers.py` holds the same guard
   * with a canary for its parser.
   */
  it("has no /tutors rule and sets no X-Robots-Tag (row 17)", () => {
    const patterns = headers
      .split("\n")
      .filter((line) => line.trim() !== "" && !line.startsWith("#") && !/^\s/.test(line))
      .map((line) => line.trim())
    expect(patterns).toContain("/*")
    expect(patterns.filter((pattern) => /tutors/i.test(pattern))).toEqual([])
    expect(headers).not.toMatch(/X-Robots-Tag/i)
  })

  it("sets Strict-Transport-Security with a one-year max-age and includeSubDomains", () => {
    expect(headers).toContain("Strict-Transport-Security: max-age=31536000; includeSubDomains")
  })

  it("sets X-Content-Type-Options: nosniff", () => {
    expect(headers).toContain("X-Content-Type-Options: nosniff")
  })

  it("sets Referrer-Policy: strict-origin-when-cross-origin", () => {
    expect(headers).toContain("Referrer-Policy: strict-origin-when-cross-origin")
  })

  it("sets Permissions-Policy denying microphone/geolocation/interest-cohort, allowing camera on self", () => {
    expect(headers).toContain(
      "Permissions-Policy: camera=(self), microphone=(), geolocation=(), interest-cohort=()",
    )
  })

  describe("Content-Security-Policy", () => {
    const cspLine = headers.split("\n").find((line) => line.includes("Content-Security-Policy:"))

    it("is present", () => {
      expect(cspLine).toBeDefined()
    })

    it("defaults to self and never allows unsafe-inline in script-src", () => {
      expect(cspLine).toContain("default-src 'self'")
      expect(cspLine).toContain("script-src 'self'")
      expect(cspLine).not.toMatch(/script-src[^;]*unsafe-inline/)
    })

    /*
     * Cloudflare auto-injects its Web Analytics beacon into every response it
     * proxies, so the host has to be allowed for the beacon to run at all.
     * The host form is deliberate: the injected URL carries a version suffix
     * (`/beacon.min.js/v31edd6df...`), and CSP path matching demands an exact
     * match for a source that does not end in `/`, so the path form
     * Cloudflare's own docs suggest would not match what actually ships.
     * What must never come back is a nonce, a hash, or `unsafe-inline` —
     * asserted above and again here, because a host allowlist and an inline
     * escape hatch are not the same concession.
     */
    it("allows only the Cloudflare beacon and Turnstile hosts in script-src, never an inline escape hatch", () => {
      expect(cspLine).toContain(
        "script-src 'self' https://static.cloudflareinsights.com https://challenges.cloudflare.com;",
      )
      // Turnstile (the waitlist's bot check) renders in an iframe from the same host.
      expect(cspLine).toContain("frame-src https://challenges.cloudflare.com;")
      expect(cspLine).not.toMatch(/script-src[^;]*nonce-/)
      expect(cspLine).not.toMatch(/script-src[^;]*sha(256|384|512)-/)
      expect(cspLine).not.toMatch(/script-src[^;]*\*/)
    })

    /*
     * Avatars are V4 signed GCS URLs (`_avatar_url_for` in
     * `lemely/web/routers/me.py`) rendered by `<Avatar src=...>`, so the
     * image load is cross-origin. Without this host the browser blocked
     * every avatar and the initials fallback rendered instead — the exact
     * regression this pins. `data:`/`blob:` stay for the local preview
     * `ProfileSettings` shows while an upload is in flight.
     */
    it("allows the signed-URL avatar host in img-src, and nothing broader", () => {
      expect(cspLine).toContain("img-src 'self' data: blob: https://storage.googleapis.com;")
      expect(cspLine).not.toMatch(/img-src[^;]*\*/)
    })

    it("blocks framing entirely and disables plugin content", () => {
      expect(cspLine).toContain("frame-ancestors 'none'")
      expect(cspLine).toContain("object-src 'none'")
    })

    it("locks down base-uri and form-action", () => {
      expect(cspLine).toContain("base-uri 'none'")
      expect(cspLine).toContain("form-action 'self'")
    })
  })
})
