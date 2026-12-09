/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CAMERA_ERROR_COPY, cameraRetryable, type CameraErrorKind } from "@/lib/scan/cameraErrors"
import { Icon } from "./scanIcons"
import { btnTide, display30, iconDark, linkTide, SAFE_CLOSE_TOP } from "./styles"

export type CameraScreenKind = "tap" | "starting" | CameraErrorKind

/** The copy and the buttons for each state. A tap is a request, a failure is an alert; when a
 * retry cannot help (no camera, no secure page) choosing a file is the one main action. */
function stateOf(kind: CameraScreenKind, embedded: boolean): { title: string; body: string; primary: string | null; link: string | null; retry: boolean } {
  if (kind === "starting") return { title: "Starting camera…", body: "", primary: null, link: null, retry: false }
  if (kind === "tap") {
    return {
      title: "Scan your paper",
      body: "Lemely will ask to use your camera to photograph each page.",
      primary: embedded ? "Open camera" : "Turn on camera",
      link: "Upload a file instead",
      retry: true,
    }
  }
  const retry = cameraRetryable(kind)
  return { ...CAMERA_ERROR_COPY[kind], primary: retry ? "Try again" : "Choose a file or photos", link: retry ? "Upload a file instead" : null, retry }
}

export function CameraStateScreen({ kind, onPrimary, onUpload, onClose, embedded = false }: {
  kind: CameraScreenKind
  onPrimary: () => void
  onUpload: () => void
  onClose?: () => void
  embedded?: boolean
}) {
  const error = kind !== "tap" && kind !== "starting"
  const state = stateOf(kind, embedded)
  const frame = embedded ? "relative rounded-sheet" : "absolute inset-0"
  // Close sits above the scroller, so it stays put when a short screen scrolls.
  const inner = embedded
    ? "px-6 py-9"
    : "min-h-full px-6 pb-[max(32px,env(safe-area-inset-bottom))] pt-[calc(max(14px,env(safe-area-inset-top))+64px)]"
  return (
    <div className={`photo-stage ${frame} bg-inverse-surface text-inverse-on-surface`}>
      {onClose && !embedded ? (
        <button type="button" aria-label="Close" onClick={onClose} className={`${iconDark} absolute start-4 z-sticky ${SAFE_CLOSE_TOP}`}>
          <Icon.Close />
        </button>
      ) : null}
      <div className={`${embedded ? "" : "h-full overflow-y-auto overscroll-contain"}`}>
        <div className={`grid ${inner} content-center justify-items-center gap-3.5 text-center`}>
          {/* Only the words are announced: the buttons keep their own roles, and the focus is set on the main one. */}
          <div className="grid justify-items-center gap-3.5" role={error ? "alert" : undefined}>
            <span className={`grid size-16 place-items-center rounded-full ${error ? "bg-error/15 text-error" : "bg-inverse-primary/15 text-inverse-primary"}`}>
              {error ? <Icon.CameraOff /> : <Icon.Camera size={30} />}
            </span>
            <h2 className={`${display30} max-w-[12em]`}>{state.title}</h2>
            {state.body && !embedded ? <p className="max-w-[30ch] text-pretty text-inverse-on-surface/80">{state.body}</p> : null}
          </div>
          {state.primary ? (
            <div className="mt-2.5 grid w-full max-w-[22rem] gap-1.5">
              <button type="button" className={btnTide} autoFocus={error} onClick={state.retry ? onPrimary : onUpload}>{state.primary}</button>
              {state.link ? <button type="button" className={linkTide} onClick={onUpload}>{state.link}</button> : null}
            </div>
          ) : null}
        </div>
      </div>
    </div>
  )
}
