import { usePrefersReducedMotion } from "@/components/redesign/motion"
import { useToast } from "@/components/ui/toast"
import type { AdminEnv } from "@/lib/adminEnv"
import { switchAdminEnv } from "@/lib/adminEnvSwitch"
import { fadeContent, markArrival, playWave } from "./envMotion"

/** Switch environment from a pressed control, with the wave centred on it. */
export function useEnvSwitch(): (next: AdminEnv, pressed: Element) => Promise<void> {
  const reduced = usePrefersReducedMotion()
  const { toast } = useToast()

  return async (next, pressed) => {
    let fade: Animation | null = null
    const result = await switchAdminEnv(next, async () => {
      // Only reached once the switch is allowed, so a refused one shows nothing.
      markArrival(true)
      playWave(pressed.getBoundingClientRect(), next, reduced)
      fade = fadeContent("out", reduced)
      // A cancelled fade rejects; the switch goes ahead either way.
      await fade?.finished.catch(() => undefined)
    })
    if (result === "busy" || result === "unsaved") {
      markArrival(false)
      ;(fade as Animation | null)?.cancel()
      toast({
        title:
          result === "unsaved"
            ? "Save or discard your changes, then switch."
            : "Wait for the current save to finish, then switch.",
      })
    }
  }
}
