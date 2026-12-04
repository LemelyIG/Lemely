/* Hallmark · pre-emit critique: P4 H4 E5 S5 R4 V4 */
import { useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react"
import { useQuery } from "@tanstack/react-query"
import { usePrefersReducedMotion } from "@/components/redesign/motion"
import { MAIN_CONTENT_ID } from "@/components/ui/skip-link"
import { ADMIN_ENVS, getAdminEnv, type AdminEnv } from "@/lib/adminEnv"
import { request } from "@/lib/api"
import { cn } from "@/lib/utils"
import "./admin-env.css"
import { fadeContent, marchStripe, takeArrival } from "./envMotion"
import { useEnvSwitch } from "./useEnvSwitch"

const OPTIONS: Record<AdminEnv, { name: string; host: string }> = {
  staging: { name: "Staging", host: "staging.lemelyig.com" },
  production: { name: "Production", host: "lemelyig.com" },
}

/**
 * Which environment this tab edits. The arrow keys only move focus between the
 * two options, unlike a plain radio group: arrowing must never enter production.
 */
export function EnvSwitch() {
  const labelId = useId()
  const groupRef = useRef<HTMLDivElement>(null)
  // Fixed at mount: a switch remounts this.
  const [env] = useState(getAdminEnv)
  const reduced = usePrefersReducedMotion()
  const switchEnv = useEnvSwitch()

  // The remount after a switch drops focus, so put it back on the option now in
  // force. Below the sidebar width that option sits in the closed drawer, and
  // focus goes to the page instead.
  useLayoutEffect(() => {
    if (!takeArrival()) return
    const checked = groupRef.current?.querySelector<HTMLElement>('[aria-checked="true"]')
    const visible = checked && checked.getClientRects().length > 0
    ;(visible ? checked : document.getElementById(MAIN_CONTENT_ID))?.focus({ preventScroll: true })
    fadeContent("in", reduced)
    marchStripe(reduced)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, on mount
  }, [])

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (!["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(event.key)) return
    event.preventDefault()
    const radios = [...event.currentTarget.querySelectorAll<HTMLElement>('[role="radio"]')]
    // Two options, so every arrow leads to the other one.
    radios.find((radio) => radio !== document.activeElement)?.focus()
  }

  return (
    <div>
      <span id={labelId} className="block px-2 pb-2 text-eyebrow text-on-surface-variant">
        Environment
      </span>
      <div
        ref={groupRef}
        role="radiogroup"
        aria-labelledby={labelId}
        onKeyDown={onKeyDown}
        className="lm-admin-track"
      >
        <span
          aria-hidden="true"
          className="lm-admin-thumb bg-surface-container-lowest dark:bg-surface-container-highest"
        />
        {ADMIN_ENVS.map((option) => {
          const checked = option === env
          return (
            <button
              key={option}
              type="button"
              role="radio"
              aria-checked={checked}
              tabIndex={checked ? 0 : -1}
              onClick={(event) => void switchEnv(option, event.currentTarget)}
              className={cn(
                "lm-admin-option flex items-center gap-2.5 px-3 text-start transition-colors",
                "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                checked
                  ? "text-on-surface"
                  : "text-on-surface-variant hover:bg-surface-container-highest/60 hover:text-on-surface",
              )}
            >
              <span aria-hidden="true" data-env={option} className="lm-admin-led" />
              <span className="min-w-0">
                <span className="block text-body-sm font-bold">{OPTIONS[option].name}</span>
                <span className="block truncate text-data-sm text-on-surface-variant">{OPTIONS[option].host}</span>
              </span>
            </button>
          )
        })}
      </div>
      <ApiHealth env={env} />
    </div>
  )
}

/** How long this environment's API takes to answer, measured from this browser. */
function ApiHealth({ env }: { env: AdminEnv }) {
  const { data, isError } = useQuery({
    queryKey: ["admin", "health", env],
    queryFn: async ({ signal }) => {
      const startedAt = performance.now()
      await request<unknown>("/health", { env, signal, cache: "no-store" })
      return Math.round(performance.now() - startedAt)
    },
    refetchInterval: 60_000,
    retry: false,
  })
  const text = isError ? "API unavailable" : data === undefined ? "Checking API" : `API ${data} ms`

  return (
    <p className="mt-2 flex items-center gap-1.5 px-2 text-data-sm text-on-surface-variant">
      <span
        aria-hidden="true"
        className={cn(
          "size-2 shrink-0 rounded-full",
          isError ? "bg-error" : data === undefined ? "bg-outline" : "bg-success",
        )}
      />
      {text}
    </p>
  )
}
