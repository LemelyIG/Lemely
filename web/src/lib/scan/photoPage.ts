import { randomUuid } from "@/lib/uuid"
import type { CapturedPage } from "./captureModel"

/** A picked photo as a page of the scan, drawn once so its size is known. No quality check: a photo from the library was framed by the student. */
export async function photoToPage(file: File): Promise<CapturedPage> {
  const url = URL.createObjectURL(file)
  const img = new Image()
  img.src = url
  await img.decode().catch(() => undefined)
  return { id: randomUuid(), url, originalUrl: url, sourceWidth: img.naturalWidth, sourceHeight: img.naturalHeight, quad: null, issue: null, edge: null, crop: null }
}
