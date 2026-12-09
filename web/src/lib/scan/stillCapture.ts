import type { Size } from "./captureFrame"

/* A full-resolution still from `ImageCapture.takePhoto()` (Chrome on Android) where the browser has
 * it. The video stream is whatever the camera negotiated for a live preview; the still is what the
 * camera app itself would save. Every way it can be missing or fail is a null, which the scanner
 * reads as "take the video frame instead", so this can only add resolution, never lose a page. */

interface ImageCaptureLike {
  takePhoto: () => Promise<Blob>
}
type ImageCaptureCtor = new (track: MediaStreamTrack) => ImageCaptureLike

/** Past this a takePhoto that has not answered is dropped and the video frame is used. */
const STILL_TIMEOUT_MS = 4000

function platformCtor(): ImageCaptureCtor | null {
  return (globalThis as { ImageCapture?: ImageCaptureCtor }).ImageCapture ?? null
}

export async function grabStill(
  track: MediaStreamTrack | null | undefined,
  options: { ctor?: ImageCaptureCtor | null; timeoutMs?: number } = {},
): Promise<Blob | null> {
  const ctor = options.ctor === undefined ? platformCtor() : options.ctor
  if (!ctor || !track || track.readyState !== "live") return null
  let timer: ReturnType<typeof setTimeout> | undefined
  try {
    const taking = new ctor(track).takePhoto()
    const expiry = new Promise<null>((resolve) => {
      timer = setTimeout(() => resolve(null), options.timeoutMs ?? STILL_TIMEOUT_MS)
    })
    const blob = await Promise.race([taking, expiry])
    return blob && blob.size > 0 ? blob : null
  } catch {
    return null
  } finally {
    clearTimeout(timer)
  }
}

type CreateBitmap = (blob: Blob, options?: ImageBitmapOptions) => Promise<ImageBitmap>

/** The still as pixels, upright. A phone writes its sensor's sideways frame and an EXIF turn, so the
 * turn is asked for by name; a browser that rejects the option is asked again without it. */
export async function decodeStill(blob: Blob, create: CreateBitmap = (b, o) => createImageBitmap(b, o)): Promise<ImageBitmap | null> {
  let bitmap: ImageBitmap | null = null
  try {
    bitmap = await create(blob, { imageOrientation: "from-image" })
  } catch {
    try {
      bitmap = await create(blob)
    } catch {
      return null
    }
  }
  if (bitmap.width > 0 && bitmap.height > 0) return bitmap
  bitmap.close()
  return null
}

/** Which picture the page is made from. The still, when it is the same way up as the preview and has
 * at least its pixels; the page is looked for again in it, so a different shape (a 3:4 still beside
 * a 9:16 stream) is fine. A still turned the other way is the one failure that would hand the marker
 * a sideways page, so the video frame is used instead. */
export function chooseSource(video: Size, still: Size | null): "still" | "video" {
  if (!still) return "video"
  const sameWayUp = video.width >= video.height === still.width >= still.height
  return sameWayUp && still.width * still.height >= video.width * video.height ? "still" : "video"
}
