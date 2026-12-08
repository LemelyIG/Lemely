/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { RocketLaunch } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import type { ReleasePreview } from "@/lib/adminRelease"
import { ReleaseChecks } from "./ReleaseChecks"
import { canRelease, type ReleaseAction } from "./releaseModel"

interface ReleaseFooterProps {
  /** The preview on screen (possibly the one kept while a tick asks again). */
  preview: ReleasePreview
  /** What the current preview allows; null while it is being asked again. */
  action: ReleaseAction | null
  /** A confirmation is out here or elsewhere on the screen. */
  busy: boolean
  /** High-severity anomalies open in staging, once its summary has them. */
  highAnomalies?: number
  onRelease(): void
  onSwitch(pressed: HTMLElement): void
}

/** The checks, the impact and the one release control: in staging it only switches (R17). */
export function ReleaseFooter({ preview, action, busy, highAnomalies, onRelease, onSwitch }: ReleaseFooterProps) {
  const icon = <RocketLaunch size={18} weight="bold" aria-hidden />
  return (
    <footer className="flex flex-col gap-4 border-t border-outline-variant pt-4 shell-lg:flex-row shell-lg:items-end shell-lg:justify-between">
      <ReleaseChecks preview={preview} highAnomalies={highAnomalies} />
      <div className="flex flex-col items-start gap-2 shell-lg:items-end">
        {action?.kind === "switch" ? (
          <Button variant="primary" size="lg" icon={icon} onClick={(event) => onSwitch(event.currentTarget)}>
            {action.label}
          </Button>
        ) : (
          <Button
            variant="primary"
            size="lg"
            icon={icon}
            disabled={!canRelease(action, busy)}
            aria-describedby={action?.why ? "release-why" : undefined}
            onClick={onRelease}
          >
            {action?.label ?? `Release ${preview.label} to production`}
          </Button>
        )}
        {action?.why ? (
          <p id="release-why" className="m-0 max-w-sm text-body-sm text-on-surface-variant shell-lg:text-right">
            {action.why}
          </p>
        ) : null}
      </div>
    </footer>
  )
}
