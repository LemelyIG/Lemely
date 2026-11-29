/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CAMERA_ERROR_COPY, type CameraErrorKind } from "@/lib/scan/entryMode"
import { Icon } from "./scanIcons"
import { btnTide, display30, iconDark, linkTide, SAFE_CLOSE_TOP } from "./styles"

export type CameraScreenKind = "tap" | "starting" | CameraErrorKind

export function CameraStateScreen({ kind, onPrimary, onUpload, onClose, embedded = false }: {
  kind: CameraScreenKind
  onPrimary: () => void
  onUpload: () => void
  onClose?: () => void
  embedded?: boolean
}) {
  const error = kind !== "tap" && kind !== "starting"
  const copy =
    kind === "tap"
      ? { title: "Scan your paper", body: "Lemely needs your camera to photograph each page." }
      : kind === "starting"
        ? { title: "Starting camera…", body: "" }
        : CAMERA_ERROR_COPY[kind]
  const frame = embedded
    ? "relative rounded-sheet px-6 py-9"
    : "absolute inset-0 p-8"
  return (
    <div className={`photo-stage ${frame} grid content-center justify-items-center gap-3.5 bg-inverse-surface text-center text-inverse-on-surface`} role={error ? "alert" : undefined}>
      {onClose && !embedded ? (
        <button type="button" aria-label="Close" onClick={onClose} className={`${iconDark} absolute left-4 ${SAFE_CLOSE_TOP}`}>
          <Icon.Close />
        </button>
      ) : null}
      <span className={error ? "text-error" : "text-inverse-primary"}>{error ? <Icon.CameraOff /> : <Icon.Camera size={34} />}</span>
      <h2 className={`${display30} max-w-[12em]`}>{copy.title}</h2>
      {copy.body && !embedded ? <p className="max-w-[30ch] text-pretty text-inverse-on-surface/80">{copy.body}</p> : null}
      {kind !== "starting" ? (
        <div className="mt-2.5 grid w-full max-w-[22rem] gap-1.5">
          <button type="button" className={btnTide} onClick={onPrimary}>
            {kind === "tap" ? (embedded ? "Open camera" : "Turn on camera") : "Try again"}
          </button>
          <button type="button" className={linkTide} onClick={onUpload}>Upload a file instead</button>
        </div>
      ) : null}
    </div>
  )
}
