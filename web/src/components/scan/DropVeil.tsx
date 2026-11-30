/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useState } from "react"
import { blockFileNavigation } from "@/lib/scan/fileDrop"
import { useCameraAllowed } from "@/lib/scan/entryMode"
import { OverlayPortal } from "./OverlayPortal"

/** True while files are dragged anywhere over the window. Fine pointers only: a phone or
 * tablet has no drop target, so it never listens. */
export function useFileDragOver(enabled: boolean): boolean {
  const [over, setOver] = useState(false)
  const touch = useCameraAllowed()
  const active = enabled && !touch
  // No target on a touch screen, but a file dragged in from another app must not navigate away.
  useEffect(() => (touch ? blockFileNavigation() : undefined), [touch])
  useEffect(() => {
    if (!active) return
    let depth = 0
    const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes("Files")
    const enter = (e: DragEvent) => { if (hasFiles(e)) { depth += 1; setOver(true) } }
    const leave = () => { depth = Math.max(0, depth - 1); if (depth === 0) setOver(false) }
    const end = () => { depth = 0; setOver(false) }
    // A file dropped outside the veil (margins, sidebar) must not make the browser open it.
    const drop = (e: DragEvent) => { if (hasFiles(e)) e.preventDefault(); end() }
    const hover = (e: DragEvent) => { if (hasFiles(e)) e.preventDefault() }
    window.addEventListener("dragenter", enter)
    window.addEventListener("dragleave", leave)
    window.addEventListener("dragover", hover)
    window.addEventListener("drop", drop)
    return () => {
      window.removeEventListener("dragenter", enter)
      window.removeEventListener("dragleave", leave)
      window.removeEventListener("dragover", hover)
      window.removeEventListener("drop", drop)
    }
  }, [active])
  return over && active
}

/** The veil over a dimmed page (mock `.veil`). `inShell` clears the portal sidebar column. */
export function DropVeil({ show, onDropFiles, inShell = false }: { show: boolean; onDropFiles: (files: File[]) => void; inShell?: boolean }) {
  const touch = useCameraAllowed()
  if (!show || touch) return null
  return (
    <OverlayPortal>
    <div
      className={`fixed inset-3.5 z-modal grid place-content-center justify-items-center gap-2.5 p-10 text-center rounded-card bg-primary/95 text-on-primary outline-3 -outline-offset-14 outline-dashed outline-inverse-primary motion-safe:animate-in motion-safe:fade-in motion-safe:duration-150 ${inShell ? "shell-lg:start-[calc(var(--shell-sidebar-width)+14px)]" : ""}`}
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => { e.preventDefault(); onDropFiles([...e.dataTransfer.files]) }}
      aria-hidden
    >
      <b className="text-display-lg">Drop to start marking</b>
      <span className="text-md text-on-primary/85">Anywhere on this page · PDF, JPG or PNG</span>
    </div>
    </OverlayPortal>
  )
}
