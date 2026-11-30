/* The decisions of the scan flow that depend on the device or on what is already captured, kept
 * pure so tests can break them one by one. Components only wire what these answer. */

import { firstProblem } from "./captureModel"
import type { FlowStepName } from "./flowMachine"

/** Where "Add page" goes: the camera where there is one, otherwise a file picker. */
export type AddPageTarget = "camera" | "picker"
export function addPageTarget(camera: boolean): AddPageTarget {
  return camera ? "camera" : "picker"
}

/** The screen to draw. A device with no camera never draws the camera step: it shows the pages
 * already captured (a pointer that changed mid-scan must not hide them), else the file route. */
export function visibleStep(step: FlowStepName, camera: boolean, pageCount: number): FlowStepName {
  if (step !== "camera" || camera) return step
  return pageCount > 0 ? "pages" : "upload"
}

/** "Choose a complete file" (a PDF has no pages to add to) starts the file route again; with
 * photos, "Add missing pages" goes back to the pages grid. */
export type MissingPagesTarget = "choose_file" | "pages"
export function missingPagesTarget(hasFile: boolean): MissingPagesTarget {
  return hasFile ? "choose_file" : "pages"
}

/** What the alert on a page problem offers. A cut-off page is fixed with its crop. A blurry
 * page is retaken where there is a camera; without one it is removed and replaced by a file. */
export type ProblemAction = { label: string; kind: "edit" | "remove" }
export function problemAction(problem: NonNullable<ReturnType<typeof firstProblem>>, camera: boolean): ProblemAction {
  if (problem.action === "fix_crop") return { label: "Fix crop", kind: "edit" }
  return camera ? { label: "Retake", kind: "edit" } : { label: "Remove page", kind: "remove" }
}

/** The teacher screen to draw. Only the camera needs a camera: pages and crop are drawn on any
 * device, so pages captured before the pointer changed are never hidden. */
export type TeacherStep = "start" | "camera" | "pages" | "crop"
export function teacherStep(step: TeacherStep, camera: boolean, pageCount: number): TeacherStep {
  if (step !== "camera" || camera) return step
  return pageCount > 0 ? "pages" : "start"
}

/** What to tell the flow when the pointer loses its camera. With no pages captured there is
 * nothing to keep: `visibleStep` already draws the file route, and the camera must come back
 * untouched if the pointer returns, so no event is sent. */
export function cameraLostEvent(camera: boolean, pageCount: number): { type: "camera_lost"; pages: number } | null {
  return camera || pageCount === 0 ? null : { type: "camera_lost", pages: pageCount }
}
