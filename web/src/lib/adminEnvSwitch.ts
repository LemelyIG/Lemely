import { getAdminEnv, setAdminEnv, type AdminEnv } from "@/lib/adminEnv"
import { dropSnapshotsFrom } from "@/lib/nav/pageSnapshotCapture"
import { queryClientFor } from "@/lib/queryClient"

let switching = false

/**
 * Move this tab to the other environment.
 *
 * - `"busy"`: a save is in flight, so nothing changed. Its result must be seen
 *   in the environment it was made in. Checked again after every wait, because
 *   a save can start during the fade.
 * - `"same"`: already there, or already on the way there.
 *
 * Cancelling the old client's queries stops a scheduled retry from firing
 * after the switch, when its fetch would go to the new environment.
 */
export async function switchAdminEnv(
  next: AdminEnv,
  fadeOut?: () => Promise<void>,
): Promise<"switched" | "same" | "busy"> {
  const from = getAdminEnv()
  if (next === from || switching) return "same"
  // Looked up each time: the session can end during a wait, which replaces the client.
  const busy = () => queryClientFor(from).isMutating() > 0
  if (busy()) return "busy"
  switching = true
  try {
    await fadeOut?.()
    if (busy()) return "busy"
    await queryClientFor(from).cancelQueries()
    if (busy()) return "busy"
    // Copies of the old environment's pages, kept for the swipe-back underlay.
    dropSnapshotsFrom(0)
    setAdminEnv(next)
    return "switched"
  } finally {
    switching = false
  }
}
