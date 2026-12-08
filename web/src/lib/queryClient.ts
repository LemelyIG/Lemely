import { QueryClient } from "@tanstack/react-query"
import type { AdminEnv } from "@/lib/adminEnv"
import { actingQueryHash, looksLikeTeamRefusal } from "./actingTeacher"

/*
 * Shared react-query client. `retry: 1` avoids hammering the backend (and the
 * Gemini-backed endpoints) on transient failures without masking real errors
 * behind an unbounded retry loop; `refetchOnWindowFocus: false` keeps portal
 * tab-switching from firing surprise network calls.
 *
 * `queryKeyHashFn` partitions the cache by who the caller is acting for (an assistant working
 * as their lead teacher). It is the default hash while nobody is being acted for. See
 * `lib/actingTeacher.ts`.
 */
function createClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        // One retry for any failure, except an assistant's refusal ("your role does not allow that",
        // "this lead is not available"): neither will change on a second ask, and asking again is what a loop looks like.
        retry: (failureCount, error) => failureCount < 1 && !looksLikeTeamRefusal(error),
        refetchOnWindowFocus: false,
        queryKeyHashFn: actingQueryHash,
      },
    },
  })
}

const clients = new Map<AdminEnv | null, QueryClient>()

/** One client per admin environment, so neither can render the other's data. `null` is every other host. */
export function queryClientFor(env: AdminEnv | null): QueryClient {
  let client = clients.get(env)
  if (!client) {
    client = createClient()
    clients.set(env, client)
  }
  return client
}

const epochs = new Map<AdminEnv, number>()
const listeners = new Set<() => void>()

/** How many times `env`'s client has been replaced. */
export function queryClientEpoch(env: AdminEnv): number {
  return epochs.get(env) ?? 0
}

/**
 * Give `env` a new client, for the next account. Emptying the old one is not
 * enough: a save the last account left in flight still holds it, and its
 * callbacks would write their results into the next account's cache.
 */
export function replaceQueryClient(env: AdminEnv): void {
  clients.set(env, createClient())
  epochs.set(env, queryClientEpoch(env) + 1)
  for (const listener of listeners) listener()
}

export function subscribeQueryClients(fn: () => void): () => void {
  listeners.add(fn)
  return () => {
    listeners.delete(fn)
  }
}

export const queryClient = queryClientFor(null)
