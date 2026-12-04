/* Hallmark · pre-emit critique: P5 H4 E4 S5 R4 V4 */
import { useState } from "react"
import { Warning } from "@phosphor-icons/react"
import { getAdminEnv } from "@/lib/adminEnv"
import "./admin-env.css"
import { useEnvSwitch } from "./useEnvSwitch"

/**
 * Says that what happens here reaches students. Always mounted, so it can open and close
 * with `--admin-p`; in staging it has no height and nothing in it can be reached.
 */
export function DangerBar({ className = "" }: { className?: string }) {
  // Fixed at mount: a switch remounts this.
  const [env] = useState(getAdminEnv)
  const switchEnv = useEnvSwitch()

  return (
    <div className={`lm-admin-bar ${className}`} inert={env !== "production"}>
      <div aria-hidden="true" className="lm-admin-stripe" />
      <div className="lm-admin-message flex flex-wrap items-center gap-x-2.5 gap-y-1.5 px-page-mobile py-2 text-body-sm font-bold md:px-page-desktop">
        <Warning size={16} weight="bold" aria-hidden="true" className="hidden shrink-0 sm:block" />
        <span>You are in production. What happens here reaches students.</span>
        <span className="text-data-sm">lemelyig.com</span>
        <button
          type="button"
          onClick={(event) => void switchEnv("staging", event.currentTarget)}
          className="lm-admin-back ms-auto rounded-pill px-3 py-1 text-body-sm font-bold whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 pointer-coarse:min-h-11"
        >
          Back to staging
        </button>
      </div>
    </div>
  )
}
