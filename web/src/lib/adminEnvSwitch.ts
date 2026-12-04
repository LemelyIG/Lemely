import { getAdminEnv, setAdminEnv, type AdminEnv } from "@/lib/adminEnv"
import { dropSnapshotsFrom } from "@/lib/nav/pageSnapshotCapture"
import { queryClientFor } from "@/lib/queryClient"

let switching = false
const unsavedChecks = new Set<() => boolean>()

/**
 * Hold the tab in this environment while `check` says there is work here that
 * would be lost or sent to the wrong place: an open edit, a running upload.
 * Returns the release.
 */
export function registerUnsaved(check: () => boolean): () => void {
  const entry = () => check()
  unsavedChecks.add(entry)
  return () => void unsavedChecks.delete(entry)
}

function hasUnsaved(): boolean {
  for (const check of unsavedChecks) if (check()) return true
  return false
}

/**
 * Move this tab to the other environment.
 *
 * - `"unsaved"`: an edit or upload is open here (see `registerUnsaved`), so
 *   nothing changed. Checked before the fade starts, so a refused switch shows
 *   no motion, and again after every wait.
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
): Promise<"switched" | "same" | "busy" | "unsaved"> {
  const from = getAdminEnv()
  if (next === from || switching) return "same"
  // Looked up each time: the session can end during a wait, which replaces the client.
  const busy = () => queryClientFor(from).isMutating() > 0
  if (hasUnsaved()) return "unsaved"
  if (busy()) return "busy"
  switching = true
  try {
    await fadeOut?.()
    if (hasUnsaved()) return "unsaved"
    if (busy()) return "busy"
    await queryClientFor(from).cancelQueries()
    if (hasUnsaved()) return "unsaved"
    if (busy()) return "busy"
    // Copies of the old environment's pages, kept for the swipe-back underlay.
    dropSnapshotsFrom(0)
    setAdminEnv(next)
    return "switched"
  } finally {
    switching = false
  }
}
