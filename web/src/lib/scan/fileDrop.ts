/* A touch screen has no drop target, but a file can still be dragged in from another app (split
 * view). Cancel it so the browser does not navigate away from a scan in progress. */
export function blockFileNavigation(): () => void {
  const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes("Files")
  const block = (e: DragEvent) => { if (hasFiles(e)) e.preventDefault() }
  window.addEventListener("dragover", block)
  window.addEventListener("drop", block)
  return () => {
    window.removeEventListener("dragover", block)
    window.removeEventListener("drop", block)
  }
}
