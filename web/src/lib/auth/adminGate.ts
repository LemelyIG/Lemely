import type { Session } from "./storage"

const ADMIN_ROLE = "platform_admin"

/**
 * What a guarded route shows on the admin host, which has one portal and one role.
 *
 * - `"elsewhere"`: a route no platform admin may use. It belongs to another host,
 *   whoever is asking.
 * - `"wrong-role"`: someone is signed in here with an account that is not an admin's.
 */
export function adminGate({
  session,
  stranded,
  allowedRoles,
}: {
  session: Session | null
  stranded: boolean
  allowedRoles: readonly string[]
}): "sign-in" | "wrong-role" | "elsewhere" | "allow" {
  if (!allowedRoles.includes(ADMIN_ROLE)) return "elsewhere"
  if (session === null || stranded) return "sign-in"
  return session.role === ADMIN_ROLE ? "allow" : "wrong-role"
}
