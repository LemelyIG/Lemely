/*
 * Which backend the admin console is talking to. One value, read by every
 * request, session key and query client. Off the admin host it is inert:
 * `activeEnv()` is `null` and `apiBase()` is plain `/api`.
 */

export type AdminEnv = "staging" | "production"

export const ADMIN_ENVS: readonly AdminEnv[] = ["staging", "production"]

const STORAGE_KEY = "lemely.admin.env"
const ADMIN_HOST = "admin.lemelyig.com"
const DEV_ADMIN_HOST = "admin.localhost"

export function isAdminHost(): boolean {
  if (typeof location === "undefined") return false
  return location.hostname === ADMIN_HOST || (import.meta.env.DEV && location.hostname === DEV_ADMIN_HOST)
}

/** Anything but the exact string "production" means staging, the safe default. */
function readStored(): AdminEnv {
  try {
    return sessionStorage.getItem(STORAGE_KEY) === "production" ? "production" : "staging"
  } catch {
    return "staging"
  }
}

/** Memory is the truth once read: editing storage by hand must not move a live tab. */
let current: AdminEnv | null = null
const listeners = new Set<() => void>()

export function getAdminEnv(): AdminEnv {
  current ??= readStored()
  return current
}

/** Per tab (sessionStorage), never localStorage: one tab's switch must not move another's. */
export function setAdminEnv(env: AdminEnv): void {
  if (!isAdminHost()) return
  current = env
  try {
    sessionStorage.setItem(STORAGE_KEY, env)
  } catch {
    // Memory still holds the choice; it just will not survive a reload.
  }
  if (typeof document !== "undefined") document.documentElement.dataset.adminEnv = env
  for (const listener of listeners) listener()
}

export function subscribeAdminEnv(fn: () => void): () => void {
  listeners.add(fn)
  return () => {
    listeners.delete(fn)
  }
}

/** The environment in force, or `null` off the admin host. */
export function activeEnv(): AdminEnv | null {
  return isAdminHost() ? getAdminEnv() : null
}

/** `env` if one was asked for, else the active one; always `null` off the admin host. */
export function resolveEnv(env?: AdminEnv | null): AdminEnv | null {
  return isAdminHost() ? (env ?? getAdminEnv()) : null
}

/** The API prefix for `env`. Off the admin host always `/api`, whatever was asked for. */
export function apiBase(env?: AdminEnv | null): string {
  const resolved = resolveEnv(env)
  return resolved === null ? "/api" : `/api/${resolved}`
}
