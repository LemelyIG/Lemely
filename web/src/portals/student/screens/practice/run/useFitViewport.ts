import { useCallback, useRef } from "react"

/** Height the fixed bottom tab bar takes from the viewport right now (0 when it is hidden or not at the bottom). */
function bottomNavHeight(): number {
  let h = 0
  for (const nav of document.querySelectorAll<HTMLElement>('nav[aria-label="Primary"]')) {
    const s = getComputedStyle(nav)
    if (s.display === "none" || s.position !== "fixed") continue
    const r = nav.getBoundingClientRect()
    if (r.bottom >= window.innerHeight - 1 && r.height < window.innerHeight / 2) h = Math.max(h, r.height)
  }
  return h
}

/**
 * The run and its start screen are one-screen layouts (question above, action below). Inside the shell the
 * page header sits above them and the tab bar covers the bottom, so a plain `100dvh` overflows and pushes the
 * action under the bar. This sizes the column to exactly the space between the two, and re-measures on resize.
 */
export function useFitViewport<T extends HTMLElement>() {
  const stop = useRef<(() => void) | null>(null)
  // A callback ref, so a screen that mounts its column after a loading state still gets measured.
  return useCallback((el: T | null) => {
    stop.current?.()
    stop.current = null
    if (!el) return
    const fit = () => {
      const top = el.getBoundingClientRect().top + window.scrollY
      el.style.minHeight = `${Math.max(0, Math.round(window.innerHeight - top - bottomNavHeight()))}px`
    }
    fit()
    window.addEventListener("resize", fit)
    stop.current = () => window.removeEventListener("resize", fit)
  }, [])
}
