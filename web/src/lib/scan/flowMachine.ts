/* Which screen of the student "get a paper in" flow is showing. Marking itself lives on
 * its own route (/student/correct/:paperId), so this machine ends at "check". */

export type FlowStepName =
  | "camera"
  | "upload"
  | "pages"
  | "crop"
  | "shared"
  | "sending"
  | "saved_offline"
  | "send_failed"
  | "check"

export interface FlowState {
  step: FlowStepName
  entry: "camera" | "upload"
  /** Set when the pages list holds the paper (camera or picked photos). */
  hasPages: boolean
  /** The student has asked to add pages to this scan: the order step is then worth explaining once. */
  added?: boolean
  pageId?: string
  file?: File
  paperId?: string
  /**
   * The id of the copy of this scan that was already sent, once pages have changed since: the next send replaces
   * it, and when that send is saved the old copy is removed. It outlives a failed send, so a retry still knows it.
   */
  replaces?: string
  savedAt?: number
  error?: string
  returnTo?: FlowStepName
}

export type FlowEvent =
  | { type: "open_camera" }
  | { type: "open_upload" }
  | { type: "capture_done" }
  | { type: "photos_chosen" }
  | { type: "pdf_chosen"; file: File }
  | { type: "shared"; file: File }
  | { type: "edit_crop"; pageId: string }
  | { type: "crop_closed" }
  | { type: "add_page" }
  /** The student asked to add pages (before the camera or the picker opens). */
  | { type: "append" }
  /** Back to the check screen with the same pages: nothing changed, so nothing is sent again. */
  | { type: "recheck" }
  | { type: "send" }
  | { type: "sent"; paperId: string }
  | { type: "queued_offline"; savedAt: number }
  | { type: "send_failed"; message: string }
  | { type: "back" }
  | { type: "choose_file" }
  | { type: "camera_lost"; pages: number }
  | { type: "camera_back" }

export function initialFlow(entry: "camera" | "upload"): FlowState {
  return { step: entry, entry, hasPages: false }
}

function source(state: FlowState): FlowStepName {
  return state.hasPages ? "pages" : state.entry
}

/**
 * The sent copy a change to the pages leaves behind, and the next send replaces: only a scan made of pages has
 * one. The screen removes it once the new copy is saved.
 */
export function replacedCopy(state: FlowState): string | undefined {
  return state.hasPages ? (state.paperId ?? state.replaces) : undefined
}

export function flowReducer(state: FlowState, event: FlowEvent): FlowState {
  switch (event.type) {
    case "open_camera":
      return { ...state, step: "camera" }
    case "open_upload":
      return { ...state, step: "upload" }
    case "capture_done":
    case "photos_chosen":
      return { ...state, step: "pages", hasPages: true, file: undefined, paperId: undefined, replaces: replacedCopy(state) }
    case "pdf_chosen":
      return { ...state, step: "sending", hasPages: false, file: event.file, paperId: undefined }
    case "shared":
      return { ...state, step: "shared", hasPages: false, file: event.file, paperId: undefined }
    case "edit_crop":
      return state.step === "pages" ? { ...state, step: "crop", pageId: event.pageId } : state
    case "crop_closed":
      return state.step === "crop" ? { ...state, step: "pages", pageId: undefined } : state
    case "add_page":
      return { ...state, step: "camera" }
    case "append":
      return { ...state, added: true }
    case "recheck":
      return state.step === "pages" && state.paperId ? { ...state, step: "check" } : state
    // Pick again on the file route. The paper already sent is kept until
    // another file is chosen, so cancelling the picker can return to the check.
    case "choose_file":
      return { ...state, step: "upload", error: undefined }
    // The pointer is a touch one again and nothing was started on the file route: the camera is the entry.
    case "camera_back":
      return state.step === "upload" && !state.file && !state.paperId && !state.hasPages ? { ...state, step: "camera", entry: "camera" } : state
    // The pointer changed to one with no camera: keep what was captured, on the pages grid.
    case "camera_lost":
      return state.step === "camera"
        ? { ...state, step: event.pages > 0 ? "pages" : "upload", entry: "upload", hasPages: event.pages > 0 || state.hasPages }
        : { ...state, entry: "upload" }
    case "send":
      return state.step === "pages" || state.step === "shared" || state.step === "send_failed" || state.step === "check"
        ? { ...state, step: "sending", paperId: undefined, error: undefined, replaces: replacedCopy(state) }
        : state
    case "sent":
      return state.step === "sending" ? { ...state, step: "check", paperId: event.paperId, replaces: undefined } : state
    case "queued_offline":
      return state.step === "sending" ? { ...state, step: "saved_offline", savedAt: event.savedAt } : state
    case "send_failed":
      return state.step === "sending"
        ? { ...state, step: "send_failed", error: event.message, returnTo: source(state) }
        : state
    case "back":
      switch (state.step) {
        case "pages":
        case "shared":
          return { ...state, step: state.entry, file: undefined }
        case "crop":
          return { ...state, step: "pages", pageId: undefined }
        case "send_failed":
          return { ...state, step: state.returnTo ?? source(state) }
        // Pages go back to the order step with the paper kept, so a change to them can keep the paper too.
        case "check":
          return state.hasPages ? { ...state, step: "pages" } : { ...state, step: source(state), paperId: undefined }
        case "upload":
          return state.paperId ? { ...state, step: "check" } : state
        default:
          return state
      }
  }
}
