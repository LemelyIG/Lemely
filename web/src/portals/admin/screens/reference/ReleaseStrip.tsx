/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Link } from "react-router-dom"
import { ArrowRight } from "@phosphor-icons/react"
import type { AdminEnv } from "@/lib/adminEnv"
import type { LiveRelease } from "@/lib/adminRelease"
import { changesetWhen } from "./referenceModel"

/** Which release students see, and the way to the next one (plan Task 12). */
export function ReleaseStrip({ env, live }: { env: AdminEnv; live: LiveRelease | null }) {
  const production = env === "production"
  return (
    <div className="lm-ref-panel flex flex-wrap items-center gap-x-4 gap-y-2 rounded-card px-4 py-3">
      <p className="m-0 min-w-0 flex-1 text-body-sm text-on-surface">
        {!production ? (
          "Students see staging’s changes only after a release."
        ) : live ? (
          <>
            <span className="font-semibold">Live in production: {live.label}</span>
            <span className="text-on-surface-variant">
              {" "}
              · {changesetWhen({ createdAt: live.at })}
              {live.by ? ` by ${live.by}` : ""}
            </span>
          </>
        ) : (
          "Nothing released to production yet."
        )}
      </p>
      <Link
        to="/platform/releases"
        className="inline-flex min-h-9 items-center gap-1.5 rounded-button px-3 text-body-sm font-semibold text-primary transition-colors duration-[var(--dur-fast)] hover:bg-surface-container focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary pointer-coarse:min-h-11"
      >
        {production ? "New release from staging" : "Promote to production"}
        <ArrowRight size={15} weight="bold" aria-hidden />
      </Link>
    </div>
  )
}
