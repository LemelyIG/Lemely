/* Hallmark · pre-emit critique: P4 H3 E4 S5 R5 V3 — providers plus one visually hidden status line; H3 and V3 because it draws nothing to rank or vary. */
import { useSyncExternalStore, type ReactNode } from "react"
import { QueryClientProvider } from "@tanstack/react-query"
import { getAdminEnv, subscribeAdminEnv } from "@/lib/adminEnv"
import { queryClientEpoch, queryClientFor, subscribeQueryClients } from "@/lib/queryClient"

/**
 * The admin host's provider root. Its key remounts the whole app on a switch, and
 * when the account in force ends, so no observer, form or session state from one
 * environment or account is ever on screen in the next. The status line sits
 * outside the key, so it changes in place and is announced.
 */
export function AdminRoot({ children }: { children?: ReactNode }) {
  const env = useSyncExternalStore(subscribeAdminEnv, getAdminEnv, getAdminEnv)
  const epochNow = () => queryClientEpoch(env)
  const epoch = useSyncExternalStore(subscribeQueryClients, epochNow, epochNow)
  return (
    <>
      <div role="status" className="sr-only">
        {env === "production" ? "Production environment" : "Staging environment"}
      </div>
      <QueryClientProvider key={`${env}:${epoch}`} client={queryClientFor(env)}>
        {children}
      </QueryClientProvider>
    </>
  )
}
