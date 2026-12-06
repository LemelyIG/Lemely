/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useState } from "react"

export function PageStack({ count, error, flash, onOpen, disabled = false }: { count: number; error: boolean; flash: number; onOpen: () => void; disabled?: boolean }) {
  const [bump, setBump] = useState(false)
  useEffect(() => {
    if (flash === 0) return
    setBump(true)
    const t = window.setTimeout(() => setBump(false), 200)
    return () => window.clearTimeout(t)
  }, [flash])
  return (
    <button type="button" onClick={onOpen} disabled={count === 0 || disabled} aria-label={`Your pages, ${count}`} className="relative h-[68px] w-[52px] justify-self-start disabled:opacity-40">
      <span className="absolute inset-0 -rotate-[7deg] rounded-md bg-surface-container-lowest shadow-[0_0_0_1px_oklch(0_0_0/.08)]" />
      <span className="absolute inset-0 rotate-[4deg] rounded-md bg-surface-container-lowest shadow-[0_0_0_1px_oklch(0_0_0/.08)]" />
      <span
        key={flash}
        className="absolute inset-0 rounded-md bg-surface-container-lowest bg-clip-content px-1.5 py-2 shadow-[0_0_0_1px_oklch(0_0_0/.08)] [background-image:repeating-linear-gradient(transparent_0_7px,var(--color-primary-container)_7px_8px)] motion-safe:animate-[stack-in_280ms_var(--ease-out)]"
      />
      {count > 0 ? (
        <b
          className={`absolute -right-2.5 -top-2 z-base grid h-6 min-w-6 place-items-center rounded-xl px-1.5 font-mono text-xs font-bold transition-transform duration-200 ease-spring ${error ? "bg-error text-on-error" : "bg-inverse-primary text-primary"} ${bump ? "motion-safe:scale-[1.15]" : ""}`}
        >
          {count}
        </b>
      ) : null}
    </button>
  )
}
