import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { resolveAdminTarget } from "../../worker/adminTarget.ts"

const TEAM = "lemely-test.cloudflareaccess.com"
const AUD = "a1".repeat(32)
const env = {
  STAGING_BACKEND_URL: "https://staging.invalid", PRODUCTION_BACKEND_URL: "https://production.invalid",
  ACCESS_TEAM_DOMAIN: TEAM, ACCESS_AUD: AUD,
}
const ctx = { waitUntil: (_: Promise<unknown>) => {}, passThroughOnException: () => {} }
const RSA = {
  name: "RSASSA-PKCS1-v1_5", hash: "SHA-256", modulusLength: 2048,
  publicExponent: new Uint8Array([1, 0, 1]),
}

let current: CryptoKeyPair
let other: CryptoKeyPair
let currentJwk: JsonWebKey & { kid: string }
let otherJwk: JsonWebKey & { kid: string }

async function publicJwk(pair: CryptoKeyPair, kid: string): Promise<JsonWebKey & { kid: string }> {
  const { kty, n, e } = await crypto.subtle.exportKey("jwk", pair.publicKey)
  return { kid, kty, n, e, alg: "RS256", use: "sig" }
}

beforeAll(async () => {
  current = await crypto.subtle.generateKey(RSA, true, ["sign", "verify"])
  other = await crypto.subtle.generateKey(RSA, true, ["sign", "verify"])
  currentJwk = await publicJwk(current, "current")
  otherJwk = await publicJwk(other, "other")
})

const seconds = () => Math.floor(Date.now() / 1000)
const b64 = (value: unknown) =>
  Buffer.from(typeof value === "string" ? value : JSON.stringify(value)).toString("base64url")
const claims = (over: Record<string, unknown> = {}) => ({
  iss: `https://${TEAM}`, aud: [AUD], exp: seconds() + 600, nbf: seconds() - 10,
  type: "app", sub: "7335d417-61da-459d-899c-0a01c76a2f94", ...over,
})

function token(
  over: Record<string, unknown> = {},
  header: Record<string, unknown> = {},
  signer: CryptoKeyPair = current,
): Promise<string> {
  return signPayload(JSON.stringify(claims(over)), header, signer)
}

async function signPayload(
  payload: string,
  header: Record<string, unknown> = {},
  signer: CryptoKeyPair = current,
): Promise<string> {
  const signed = `${b64({ alg: "RS256", typ: "JWT", kid: "current", ...header })}.${b64(payload)}`
  const signature = await crypto.subtle.sign(RSA.name, signer.privateKey, new TextEncoder().encode(signed))
  return `${signed}.${Buffer.from(signature).toString("base64url")}`
}

type Handler = { fetch(r: Request, e: typeof env, c: typeof ctx): Promise<Response> }
let admin: Handler
let seen: Request[]
let certCalls: number
let certInit: RequestInit | undefined
// What the certs endpoint and the backend answer; tests replace either.
let certs: () => Response | Promise<Response>
let upstream: () => Response | Promise<Response>

beforeEach(async () => {
  // The key cache lives in module scope: a fresh module is a fresh isolate.
  vi.resetModules()
  admin = (await import("../../worker/admin.ts")).default as unknown as Handler
  seen = []
  certCalls = 0
  certs = () => Response.json({ keys: [currentJwk] })
  upstream = () => new Response("{}", { headers: { "Set-Cookie": "a=b" } })
  vi.stubGlobal("fetch", async (input: Request | string, init?: RequestInit) => {
    if (typeof input === "string") {
      expect(input).toBe(`https://${TEAM}/cdn-cgi/access/certs`)
      certInit = init
      certCalls += 1
      return certs()
    }
    seen.push(input)
    return upstream()
  })
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

async function call(
  path: string,
  headers: Record<string, string> = {},
  init: RequestInit = {},
  vars: Partial<typeof env> = {},
): Promise<Response> {
  return admin.fetch(
    new Request(`https://admin.lemelyig.com${path}`, { headers, ...init }), { ...env, ...vars }, ctx)
}

/** A call that carries a valid Access token. */
async function send(path: string, headers: Record<string, string> = {}, init: RequestInit = {}) {
  return call(path, { "Cf-Access-Jwt-Assertion": await token(), ...headers }, init)
}

async function withToken(jwt: string): Promise<number> {
  return (await call("/api/staging/me", { "Cf-Access-Jwt-Assertion": jwt })).status
}

function expectLocked(res: Response) {
  expect(res.headers.get("Cache-Control")).toBe("no-store")
  expect(res.headers.get("Content-Security-Policy")).toContain("default-src 'self'")
  expect(res.headers.get("X-Content-Type-Options")).toBe("nosniff")
}

describe("resolveAdminTarget", () => {
  it.each([
    ["/api/staging/admin/overview", "https://staging.invalid", "staging", "/api/admin/overview"],
    ["/api/production/admin/overview", "https://production.invalid", "production", "/api/admin/overview"],
    ["/api/staging", "https://staging.invalid", "staging", "/api"],
  ])("%s", (path, backend, name, mapped) => {
    expect(resolveAdminTarget(path, env)).toEqual({ backend, env: name, path: mapped })
  })

  it.each([
    "/api", "/api/", "/api/me", "/api/internal/x", "/api/stagingx/me", "/api/STAGING/me",
    "/api/preview/me", "/api/https://evil.invalid/me", "/tutors", "/tutors/1", "/", "/platform",
    "/api/staging/internal", "/api/staging/internal/waitlist/digest",
    "/api/production/internal/flashcards/generate", "/api/staging/Internal/x",
    "/api/staging/%69nternal/x", "/api/staging/internal%2Fwaitlist%2Fdigest",
    "/api/staging//internal/x", "/api/staging/%2Finternal/x", "/api/staging/x/..%2Finternal/y",
    "/api/staging/%2E%2E%2Finternal", "/api/staging/x%5Cinternal", "/api/staging/%E0%A4%A",
  ])("refuses %s", (path) => expect(resolveAdminTarget(path, env)).toBeNull())

  it("keeps a path that only looks similar", () => {
    expect(resolveAdminTarget("/api/staging/internals/x", env)?.path).toBe("/api/internals/x")
  })
})

describe("admin Worker proxy", () => {
  it("forwards to the named backend with the query string and no edge secret", async () => {
    await send("/api/production/me?x=1", { "X-Lemely-Edge-Secret": "forged" })
    expect(seen[0].url).toBe("https://production.invalid/api/me?x=1")
    expect(seen[0].headers.has("X-Lemely-Edge-Secret")).toBe(false)
  })

  it("keeps Authorization and the elevated header, drops cookies and Access credentials", async () => {
    await send("/api/staging/me", {
      Authorization: "Bearer t", "X-Lemely-Elevated": "e", Cookie: "CF_Authorization=jwt",
      "Cf-Access-Authenticated-User-Email": "a@b.c", "Cf-Access-Client-Secret": "s",
    })
    expect(seen[0].headers.get("Authorization")).toBe("Bearer t")
    expect(seen[0].headers.get("X-Lemely-Elevated")).toBe("e")
    for (const h of ["Cookie", "Cf-Access-Jwt-Assertion", "Cf-Access-Authenticated-User-Email",
      "Cf-Access-Client-Secret"]) expect(seen[0].headers.has(h), h).toBe(false)
  })

  it("never caches, never sets a backend cookie, and sets the security headers", async () => {
    const res = await send("/api/staging/tutoring/tutors")
    expectLocked(res)
    expect(res.headers.has("Set-Cookie")).toBe(false)
  })

  it("forwards the method and body", async () => {
    await send("/api/staging/auth/login", {}, { method: "POST", body: "payload" })
    expect(seen[0].method).toBe("POST")
    expect(await seen[0].text()).toBe("payload")
  })

  it("streams the response body through unbuffered", async () => {
    // Never closes: a Worker that buffered the body would never answer.
    upstream = () => new Response(
      new ReadableStream({ start: (c) => c.enqueue(new TextEncoder().encode("data: 1\n\n")) }))
    const res = await send("/api/staging/events")
    const reader = res.body!.getReader()
    expect(new TextDecoder().decode((await reader.read()).value)).toBe("data: 1\n\n")
    await reader.cancel()
  })

  it.each(["/api/me", "/tutors/1", "/api/staging/internal/waitlist/digest"])(
    "answers 404 for %s without any upstream request", async (path) => {
      const res = await send(path)
      expect(res.status).toBe(404)
      expectLocked(res)
      expect(seen).toHaveLength(0)
    })

  it.each([
    ["a network error", () => Promise.reject(new Error("connect 10.0.0.1 refused"))],
    ["a synchronous throw", () => { throw new TypeError("bad host production.invalid") }],
  ])("answers a fixed 502 on %s", async (_name, fail) => {
    upstream = fail as () => Promise<Response>
    const res = await send("/api/production/me")
    expect(res.status).toBe(502)
    expectLocked(res)
    expect(await res.text()).toBe("Bad gateway")
  })

  it("answers 502, not an exception, when a backend URL is missing", async () => {
    const res = await call("/api/staging/me", { "Cf-Access-Jwt-Assertion": await token() }, {},
      { STAGING_BACKEND_URL: "" })
    expect(res.status).toBe(502)
    expect(seen).toHaveLength(0)
  })
})

describe("upstream redirects", () => {
  it.each([
    ["an absolute URL on the same backend", "https://staging.invalid/api/me/?a=1#f", "/api/staging/me/?a=1#f"],
    ["an absolute path", "/api/me/", "/api/staging/me/"],
    ["a relative path", "other", "/api/staging/admin/other"],
    ["its own host with userinfo", "https://u:p@staging.invalid/api/x", "/api/staging/x"],
    ["the other backend", "https://production.invalid/api/me", null],
    ["another origin", "https://evil.invalid/api/me", null],
    ["a protocol-relative host", "//evil.invalid/api/me", null],
    ["a backslash host", "\\\\evil.invalid/api/me", null],
    ["a scheme downgrade", "http://staging.invalid/api/me", null],
    ["another port", "https://staging.invalid:8443/api/me", null],
    ["a script URL", "javascript:alert(1)", null],
    ["a path outside the API", "/docs", null],
    ["a lookalike API path", "/apix/me", null],
    ["a climb out of the API", "/api/../docs", null],
    ["an unparsable URL", "https://[", null],
  ])("%s", async (_name, location, expected) => {
    upstream = () => new Response(null, { status: 307, headers: { Location: location } })
    const res = await send("/api/staging/admin/overview")
    expect(seen[0].redirect).toBe("manual")
    expect(seen).toHaveLength(1)
    expect(res.status).toBe(307)
    expect(res.headers.get("Location")).toBe(expected)
    expectLocked(res)
  })
})

describe("Cloudflare Access is verified before anything is proxied", () => {
  it("accepts a valid token, with aud as an array or a string", async () => {
    expect(await withToken(await token())).toBe(200)
    expect(await withToken(await token({ aud: AUD }))).toBe(200)
    expect(await withToken(await token({ aud: ["x", AUD] }))).toBe(200)
    expect(await withToken(await token({ nbf: undefined }))).toBe(200)
    expect(seen).toHaveLength(4)
  })

  it.each<[string, () => Promise<string>]>([
    ["wrong aud", () => token({ aud: ["b2".repeat(32)] })],
    ["an aud that only contains the tag", () => token({ aud: `${AUD}x` })],
    ["no aud", () => token({ aud: undefined })],
    ["wrong iss", () => token({ iss: "https://evil.cloudflareaccess.com" })],
    ["iss without the scheme", () => token({ iss: TEAM })],
    ["unknown kid", () => token({}, { kid: "nobody" })],
    ["no kid", () => token({}, { kid: undefined })],
    ["a kid that is an object property", () => token({}, { kid: "__proto__" })],
    ["another key's signature", () => token({}, {}, other)],
    ["expired", () => token({ exp: seconds() - 1 })],
    ["no exp", () => token({ exp: undefined })],
    ["exp overflowing to infinity", () => signPayload(JSON.stringify(claims()).replace(/"exp":\d+/, '"exp":1e400'))],
    ["exp as a string", () => token({ exp: String(seconds() + 600) })],
    ["nbf in the future", () => token({ nbf: seconds() + 600 })],
    ["nbf overflowing to negative infinity", () => signPayload(JSON.stringify(claims()).replace(/"nbf":\d+/, '"nbf":-1e400'))],
    ["nbf as a string", () => token({ nbf: "0" })],
    ["an Access global session token", () => token({ type: "org" })],
    ["a missing Access token type", () => token({ type: undefined })],
    ["an Access service token", () => token({ sub: "", nbf: undefined, common_name: "service.access" })],
    ["a missing Access subject", () => token({ sub: undefined })],
    ["a blank Access subject", () => token({ sub: " " })],
    ["a non-string Access subject", () => token({ sub: 7 })],
    ["a signed token too large for a browser cookie", () => token({ custom: "x".repeat(4096) })],
    ["alg HS256", () => token({}, { alg: "HS256" })],
    ["alg none", () => token({}, { alg: "none" })],
    ["alg rs256", () => token({}, { alg: "rs256" })],
    ["alg none and no signature", async () => `${b64({ alg: "none", kid: "current" })}.${b64(claims())}.`],
    ["a critical extension", () => token({}, { crit: ["b64"], b64: false })],
    ["HS256 keyed with the public key", async () => {
      const signed = `${b64({ alg: "HS256", kid: "current" })}.${b64(claims())}`
      const key = await crypto.subtle.importKey("raw", Buffer.from(currentJwk.n!, "base64url"),
        { name: "HMAC", hash: "SHA-256" }, false, ["sign"])
      const mac = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(signed))
      return `${signed}.${Buffer.from(mac).toString("base64url")}`
    }],
    ["a tampered payload", async () => {
      const [header, , signature] = (await token()).split(".")
      return `${header}.${b64(claims({ email: "attacker@evil.invalid" }))}.${signature}`
    }],
    ["two parts", async () => (await token()).split(".").slice(0, 2).join(".")],
    ["four parts", async () => `${await token()}.x`],
    ["two tokens in one header", async () => `${await token()}, ${await token()}`],
    ["not a token", async () => "garbage"],
    ["not base64", async () => "!!!.???.***"],
    ["not JSON", async () => `${b64("{")}.${b64("{")}.AAAA`],
    ["JSON null", async () => `${b64("null")}.${b64("null")}.AAAA`],
    ["invalid UTF-8", async () => `_w.${b64(claims())}.AAAA`],
    ["an impossible base64 length", async () => `${(await token()).split(".").slice(0, 2).join(".")}.A`],
  ])("refuses %s", async (_name, make) => {
    const jwt = await make()
    const res = await call("/api/production/me", {
      "Cf-Access-Jwt-Assertion": jwt, Authorization: "Bearer t",
    })
    expect(res.status).toBe(403)
    expectLocked(res)
    expect(await res.text()).toBe("Forbidden")
    expect(seen).toHaveLength(0)
  })

  it("denies if signature verification throws", async () => {
    const jwt = await token()
    vi.spyOn(crypto.subtle, "verify").mockRejectedValue(new Error("verification failed"))
    const res = await call("/api/staging/me", { "Cf-Access-Jwt-Assertion": jwt })
    expect(res.status).toBe(403)
    expectLocked(res)
    expect(seen).toHaveLength(0)
  })

  it("refuses a missing header, and a token that is only in the cookie", async () => {
    for (const headers of [{}, { Cookie: `CF_Authorization=${await token()}` }]) {
      const res = await call("/api/staging/me", headers as Record<string, string>)
      expect(res.status).toBe(403)
      expectLocked(res)
    }
    expect(seen).toHaveLength(0)
    expect(certCalls).toBe(0)
  })

  it.each<[string, Partial<typeof env>]>([
    ["no team domain", { ACCESS_TEAM_DOMAIN: "" }],
    ["an unset team domain", { ACCESS_TEAM_DOMAIN: undefined }],
    ["no AUD", { ACCESS_AUD: "" }],
    ["an unset AUD", { ACCESS_AUD: undefined }],
    ["a malformed AUD", { ACCESS_AUD: "not-hex" }],
    ["a foreign team domain", { ACCESS_TEAM_DOMAIN: "evil.invalid" }],
    ["a lookalike suffix", { ACCESS_TEAM_DOMAIN: "evilcloudflareaccess.com" }],
    ["a longer host", { ACCESS_TEAM_DOMAIN: `${TEAM}.evil.invalid` }],
    ["the bare Access host", { ACCESS_TEAM_DOMAIN: "cloudflareaccess.com" }],
    ["a URL", { ACCESS_TEAM_DOMAIN: `https://${TEAM}` }],
    ["a path", { ACCESS_TEAM_DOMAIN: `evil.invalid/${TEAM}` }],
    ["userinfo", { ACCESS_TEAM_DOMAIN: `${TEAM}@evil.invalid` }],
    ["a port", { ACCESS_TEAM_DOMAIN: `${TEAM}:8443` }],
    ["a trailing newline", { ACCESS_TEAM_DOMAIN: `${TEAM}\n` }],
  ])("answers 503 with %s, valid token or not", async (_name, vars) => {
    for (const headers of [{}, { "Cf-Access-Jwt-Assertion": await token() }]) {
      const res = await call("/api/staging/me", headers as Record<string, string>, {}, vars)
      expect(res.status).toBe(503)
      expectLocked(res)
      expect(await res.text()).toBe("Service unavailable")
    }
    expect(seen).toHaveLength(0)
    expect(certCalls).toBe(0)
  })
})

describe("Access signing keys", () => {
  const at = (ms: number) => vi.setSystemTime(Date.UTC(2026, 10, 30) + ms)
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] })
    at(0)
  })
  const MINUTE = 60_000

  it.each<[string, () => Response | Promise<Response>]>([
    ["a network error", () => Promise.reject(new Error("no route"))],
    ["a 500", () => new Response("no", { status: 500 })],
    ["a redirect", () => new Response(null, { status: 302, headers: { Location: "https://evil.invalid" } })],
    ["not JSON", () => new Response("<html>")],
    ["no keys", () => Response.json({ keys: [] })],
    ["the wrong shape", () => Response.json({ keys: "x" })],
    ["JSON null", () => Response.json(null)],
    ["only unusable keys", () => Response.json({ keys: [null, { kid: "current", kty: "oct", k: "AA" }] })],
  ])("answers 503 without an upstream request on %s, then recovers", async (_name, answer) => {
    certs = answer
    const res = await send("/api/staging/me")
    expect(res.status).toBe(503)
    expectLocked(res)
    expect(await res.text()).toBe("Service unavailable")
    expect(seen).toHaveLength(0)
    certs = () => Response.json({ keys: [currentJwk] })
    at(6_000)
    expect(await withToken(await token())).toBe(200)
  })

  it("does not hammer a failing certs endpoint", async () => {
    certs = () => new Response("no", { status: 500 })
    for (let i = 0; i < 5; i += 1) expect(await withToken(await token())).toBe(503)
    expect(certCalls).toBe(1)
  })

  it("gives the fetch owner and waiters a bounded timeout and backs off after failure", async () => {
    vi.useRealTimers()
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] })
    at(0)
    const jwt = await token()
    certs = () => new Promise<Response>(() => {})
    let owner: number | undefined
    let waiter: number | undefined
    const ownerCall = withToken(jwt).then((status) => { owner = status })
    const waiterCall = withToken(jwt).then((status) => { waiter = status })
    expect(certInit?.redirect).toBe("manual")
    expect(certCalls).toBe(1)

    await vi.advanceTimersByTimeAsync(5_025)
    expect({ owner, waiter }).toEqual({ owner: 503, waiter: 503 })
    expect(certInit?.signal?.aborted).toBe(true)
    await Promise.all([ownerCall, waiterCall])

    certs = () => Response.json({ keys: [currentJwk] })
    expect(await withToken(jwt)).toBe(503)
    expect(certCalls).toBe(1)
    at(10_001)
    expect(await withToken(jwt)).toBe(200)
    expect(certCalls).toBe(2)
  })

  it("denies a token that expires while loading signing keys", async () => {
    const jwt = await token({ exp: seconds() + 1 })
    certs = () => {
      at(1_000)
      return Response.json({ keys: [currentJwk] })
    }
    expect(await withToken(jwt)).toBe(403)
    expect(seen).toHaveLength(0)
  })

  it("denies a token that expires during signature verification", async () => {
    const jwt = await token({ exp: seconds() + 1 })
    const verify = crypto.subtle.verify.bind(crypto.subtle)
    vi.spyOn(crypto.subtle, "verify").mockImplementation(async (...args) => {
      const valid = await verify(...args)
      at(1_000)
      return valid
    })
    expect(await withToken(jwt)).toBe(403)
    expect(seen).toHaveLength(0)
  })

  it("skips one broken key and still uses the good one", async () => {
    certs = () => Response.json({ keys: [{ kid: "bad", kty: "RSA", n: "!", e: "!" }, currentJwk] })
    expect(await withToken(await token())).toBe(200)
  })

  it("ignores a key that is not an RS256 signing key", async () => {
    certs = () => Response.json({ keys: [{ ...currentJwk, use: "enc" }, { ...currentJwk, alg: "RS512" }, otherJwk] })
    expect(await withToken(await token())).toBe(403)
  })

  it("keeps the keys for an hour, then fetches them again", async () => {
    await withToken(await token())
    at(59 * MINUTE)
    expect(await withToken(await token())).toBe(200)
    expect(certCalls).toBe(1)
    at(61 * MINUTE)
    expect(await withToken(await token())).toBe(200)
    expect(certCalls).toBe(2)
  })

  it("stops trusting a key past the hour when it cannot be fetched again", async () => {
    await withToken(await token())
    certs = () => new Response("no", { status: 500 })
    at(61 * MINUTE)
    expect(await withToken(await token())).toBe(503)
  })

  it("keeps using a fresh key while the endpoint is down", async () => {
    await withToken(await token())
    certs = () => new Response("no", { status: 500 })
    at(5 * MINUTE)
    expect(await withToken(await token({}, { kid: "nobody" }))).toBe(503)
    expect(await withToken(await token())).toBe(200)
  })

  it("picks up a rotated key, and drops the one that was removed", async () => {
    expect(await withToken(await token())).toBe(200)
    certs = () => Response.json({ keys: [otherJwk] })
    at(2 * MINUTE)
    expect(await withToken(await token({}, { kid: "other" }, other))).toBe(200)
    expect(await withToken(await token())).toBe(403)
    expect(certCalls).toBe(2)
  })

  it("backs off unknown kids for 15 seconds after the last refresh completes", async () => {
    certs = () => {
      at(4_000)
      return Response.json({ keys: [currentJwk] })
    }
    expect(await withToken(await token())).toBe(200)
    const rotated = await token({}, { kid: "other" }, other)
    certs = () => Response.json({ keys: [otherJwk] })
    at(18_999)
    expect(await withToken(rotated)).toBe(403)
    expect(certCalls).toBe(1)
    at(19_001)
    expect(await withToken(rotated)).toBe(200)
    expect(certCalls).toBe(2)
  })

  it("fetches nothing for a token whose claims already fail", async () => {
    expect(await withToken(await token({ aud: "x" }, { kid: "junk" }))).toBe(403)
    expect(certCalls).toBe(0)
  })

  it("lets concurrent requests share one fetch", async () => {
    certs = async () => {
      await new Promise((resolve) => setTimeout(resolve, 60))
      return Response.json({ keys: [currentJwk] })
    }
    const jwt = await token()
    const statuses = await Promise.all(Array.from({ length: 8 }, () => withToken(jwt)))
    expect(statuses).toEqual(Array(8).fill(200))
    expect(certCalls).toBe(1)
  })

  it("keeps the fetch alive when the request that started it goes away", async () => {
    const kept: Promise<unknown>[] = []
    const watched = { ...ctx, waitUntil: (p: Promise<unknown>) => { kept.push(p) } }
    await admin.fetch(new Request("https://admin.lemelyig.com/api/staging/me", {
      headers: { "Cf-Access-Jwt-Assertion": await token() },
    }), env, watched)
    expect(kept).toHaveLength(1)
  })
})
