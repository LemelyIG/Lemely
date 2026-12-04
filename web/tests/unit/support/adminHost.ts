import { vi } from "vitest"

export interface StubbedHost {
  local: Map<string, string>
  session: Map<string, string>
}

function storageOver(store: Map<string, string>, throws: boolean) {
  const guard = (): void => {
    if (throws) throw new Error("storage is disabled")
  }
  return {
    getItem: (key: string) => {
      guard()
      return store.get(key) ?? null
    },
    setItem: (key: string, value: string) => {
      guard()
      store.set(key, value)
    },
    removeItem: (key: string) => {
      guard()
      store.delete(key)
    },
  }
}

/**
 * Pretend the page is on `hostname`, with empty storages, and forget every
 * already-imported module so the next dynamic import starts fresh.
 */
export function stubHost(hostname: string, opts: { throws?: boolean } = {}): StubbedHost {
  const local = new Map<string, string>()
  const session = new Map<string, string>()
  const throws = opts.throws ?? false
  vi.stubGlobal("location", { hostname, pathname: "/platform", search: "" })
  vi.stubGlobal("localStorage", storageOver(local, throws))
  vi.stubGlobal("sessionStorage", storageOver(session, throws))
  vi.resetModules()
  return { local, session }
}
