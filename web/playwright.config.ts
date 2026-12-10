import { execSync } from "node:child_process"
import path from "node:path"
import { fileURLToPath } from "node:url"
import { defineConfig, devices } from "@playwright/test"
import {
  E2E_DATABASE_NAME,
  bypassProxyForLoopback,
  e2eDatabaseUrl,
  scrubLibpqOverrides,
} from "./e2e/e2e-env"

const __dirname = path.dirname(fileURLToPath(import.meta.url))

/*
 * P2.10 acceptance suite. Two real webServer processes are booted by
 * Playwright itself: the backend (scripts/e2e_server.py — the real FastAPI
 * app against the real local Supabase stack, only the Gemini-vision seam
 * mocked) and the frontend (vite dev server, whose existing /api proxy
 * targets the backend's default port 8000 — see vite.config.ts).
 *
 * The backend needs the local Supabase stack's service-role/anon keys. We
 * resolve those once at config-eval time via `supabase status -o json` so
 * the test run is self-contained and doesn't depend on the invoking shell
 * already having them exported.
 */

interface SupabaseStatus {
  ANON_KEY: string
  SERVICE_ROLE_KEY: string
  /** The local Postgres, e.g. `postgresql://postgres:postgres@127.0.0.1:54322/postgres`. */
  DB_URL?: string
  /** The local API gateway GoTrue sits behind, e.g. `http://127.0.0.1:54321`. */
  API_URL?: string
}

function resolveSupabaseStatus(): SupabaseStatus {
  try {
    // The Supabase CLI is installed at ~/.local/bin/supabase, which this
    // sandbox's non-interactive/non-login shells do not put on PATH
    // (~/.bash_profile only sources ~/.bashrc, never ~/.profile, so the
    // ~/.local/bin PATH entry there never applies) — prepend it explicitly
    // rather than depend on the invoking shell's PATH.
    const raw = execSync("supabase status -o json", {
      stdio: ["ignore", "pipe", "ignore"],
      env: { ...process.env, PATH: `${process.env.HOME}/.local/bin:${process.env.PATH}` },
    }).toString()
    return JSON.parse(raw) as SupabaseStatus
  } catch (err) {
    // Surface a clear failure at config-eval time rather than a confusing
    // "service-role key is not configured" error deep in a test run.
    throw new Error(
      `Could not resolve Supabase local-stack keys via "supabase status -o json". Is the local stack up? (${String(err)})`,
    )
  }
}

const repoRoot = path.resolve(__dirname, "..")
const supabaseStatus = resolveSupabaseStatus()
const supabaseEnv: Record<string, string> = {
  LEMELY_SUPABASE__SERVICE_ROLE_KEY: supabaseStatus.SERVICE_ROLE_KEY,
  LEMELY_SUPABASE__ANON_KEY: supabaseStatus.ANON_KEY,
  // The keys and the URL come from the same stack. Left ambient, the URL could name
  // another local stack, and the reset would purge that stack's e2e accounts.
  ...(supabaseStatus.API_URL ? { LEMELY_SUPABASE__URL: supabaseStatus.API_URL } : {}),
}
// Exported into this process's own env (not just threaded into webServer's
// `env` below) so `./e2e/global-setup.ts` — a bare module path Playwright
// invokes directly, which cannot receive config-module-scoped values any
// other way — inherits them without re-shelling out to `supabase status`
// itself.
//
// The app's own data lives in a database of its own (`lemely_e2e`, recreated by
// `./e2e/global-setup.ts` on every run), never in the shared `postgres`
// database. The URL is the local stack's own Postgres (from `supabase status`)
// with only the database name changed, and it overrides any
// `LEMELY_DATABASE__URL` already exported in the invoking shell. `PYTHONPATH`
// pins the helper scripts to this checkout, because every worktree shares one
// venv whose editable install may point at another one.
const databaseUrl = e2eDatabaseUrl(supabaseStatus.DB_URL)
Object.assign(process.env, supabaseEnv, {
  LEMELY_DATABASE__URL: databaseUrl,
  PYTHONPATH: repoRoot,
})
// libpq variables that would override the URL's explicit loopback host, and an ambient
// HTTP proxy that would carry the service-role-keyed GoTrue calls: see `./e2e/e2e-env.ts`.
scrubLibpqOverrides(process.env)
bypassProxyForLoopback(process.env)

/**
 * `process.env` is typed `string | undefined` per key, but Playwright's
 * `webServer.env` requires `string`. Node never actually *stores* an undefined
 * value — the type is wide because reading an unset key yields `undefined` — so
 * dropping those keys matches the runtime exactly. Filtering rather than
 * asserting keeps the guarantee real: if a value ever genuinely is undefined it
 * is omitted, instead of reaching the subprocess as the literal "undefined".
 *
 * Found by P6.1 when `e2e/` and this file entered a tsconfig for the first time
 * since Phase 3 (D3.20) — it was the only error in 13 files and 30 test blocks.
 */
function definedEnv(env: NodeJS.ProcessEnv): Record<string, string> {
  return Object.fromEntries(
    Object.entries(env).filter((entry): entry is [string, string] => entry[1] !== undefined),
  )
}

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: 1,
  reporter: "list",
  // P3.10 chunk d: seeds the shared multi-role fixture (scripts/seed_e2e.py)
  // exactly once for the whole run — see global-setup.ts for why this can't
  // be a cached-promise helper instead.
  globalSetup: path.join(__dirname, "e2e/global-setup.ts"),
  use: {
    baseURL: "http://127.0.0.1:5173",
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
    /*
     * P5.11: pin one `lemely.deviceId` across every browser context so the
     * whole run presents as a single device to the D1.11 3-device registry.
     *
     * WHY THIS IS CORRECT AND NOT A WORKAROUND. `lemely/db/device_repo.py`'s
     * own contract: "A stable, client-supplied `client_device_id` ... lets a
     * re-login on the *same* device reuse its row — its `last_seen_at` is
     * refreshed rather than a new slot consumed." The SPA mints that id once
     * into localStorage (`src/lib/auth/storage.ts`) precisely so repeated
     * logins from one browser do not eat slots. Playwright hands every test a
     * fresh context, hence a fresh localStorage, hence a *fresh* id — so the
     * suite was manufacturing a new "device" per spec. One CI browser on one
     * machine is one device; the fresh id was the test-isolation artifact, and
     * this restores the semantics the product was built with.
     *
     * WHAT IT COST TO LEARN. The seeded teacher is shared, and three specs log
     * in as it through the real UI (`reduced-motion` twice via `gotoSchemes`,
     * `engagement`, `teacher-journey`). That was exactly MAX_DEVICES=3 — at
     * the cap with zero headroom — so P5.11 adding the `engagement` login made
     * a fourth, and `teacher-journey` (last alphabetically, so last to run)
     * was served G-10's 409 device-limit challenge instead of `/teacher`. It
     * read as a broken teacher login; it was the device limit working.
     *
     * WHY GLOBAL RATHER THAN PER-SPEC. Getting under the cap by converting one
     * spec to `injectSession` would leave headroom of one, and the next spec
     * that logs in as a shared account breaks a *different*, alphabetically
     * later spec. That failure is silent and order-dependent. Pinning the id
     * removes the class of bug rather than this instance of it.
     *
     * IT DOES NOT WEAKEN G-10. The dedicated device-limit account is seeded
     * with three rows whose `client_device_id` is NULL (`scripts/seed_e2e.py`),
     * deliberately so no browser can ever match one — a pinned id matches
     * nothing there and still gets its 409 challenge.
     */
    storageState: path.join(__dirname, "e2e/device-state.json"),
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
      testIgnore: /native-feel\.spec\.ts/,
    },
    // B7 (Task 12): native-feel.spec.ts runs only under real device
    // emulation — a desktop viewport can't exercise the 16px input /
    // 44px tap-target / safe-area assertions honestly. Playwright 1.62's
    // `devices["iPhone 15"]` profile is WebKit-based; this sandbox has no
    // WebKit build installed (`npx playwright install webkit` fails —
    // missing host deps, `libicu74`/`libxml2`/`libflite1`, and installing
    // them needs sudo this environment doesn't grant) so it falls back to
    // the plan's own documented fallback: the same device metrics
    // (viewport, DPR, touch) under Chromium instead of WebKit. Record of
    // that fallback lives here and in the Task 12 commit body — re-check
    // `npx playwright install --dry-run webkit` next time this file is
    // touched and switch back to the real device profile once WebKit is
    // available.
    {
      name: "iphone-15",
      use: { ...devices["iPhone 15"], defaultBrowserType: "chromium" },
      // review-queue.spec.ts is matched too: its desktop tests skip on this
      // project by name and its one phone test skips everywhere else.
      testMatch: /(native-feel|review-queue|grading-ledger)\.spec\.ts/,
    },
    {
      name: "pixel-7",
      use: { ...devices["Pixel 7"] },
      testMatch: /native-feel\.spec\.ts/,
    },
  ],
  webServer: [
    {
      command: `${path.join(repoRoot, ".venv/bin/python")} scripts/e2e_server.py`,
      cwd: repoRoot,
      port: 8000,
      timeout: 60_000,
      // Never reuse: a server already on :8000 belongs to another session and
      // points at whatever database it was started with, not `lemely_e2e`.
      reuseExistingServer: false,
      env: definedEnv({
        ...process.env,
        ...supabaseEnv,
        LEMELY_DATABASE__URL: databaseUrl,
        // The server refuses to start on any other database (scripts/e2e_server.py).
        LEMELY_E2E_EXPECT_DATABASE: E2E_DATABASE_NAME,
        // This server boots before global setup drops and recreates `lemely_e2e`. The
        // notification sweeper would sweep that database immediately, and log failures
        // while it is dropped and migrated underneath it. No spec depends on it.
        LEMELY_NOTIFICATIONS__SWEEPER_ENABLED: "false",
      }),
    },
    {
      // vite (v8) binds "localhost" to [::1] only by default, which Playwright's
      // 127.0.0.1 readiness probe (and baseURL) can't reach — force an IPv4 bind.
      command: "npm run dev -- --host 127.0.0.1",
      cwd: __dirname,
      url: "http://127.0.0.1:5173",
      timeout: 60_000,
      // Never reuse: a vite already on :5173 may serve another worktree's frontend,
      // so the run would silently test the wrong checkout.
      reuseExistingServer: false,
    },
  ],
})
