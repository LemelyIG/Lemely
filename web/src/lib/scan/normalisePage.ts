import { PAGE_BYTE_BUDGET, encodeWithinBudget, fitToPixelCap, type Size } from "./captureFrame"
import { decodeStill } from "./stillCapture"

/* The one step every page goes through on its way into the PDF, whether it was shot with the camera
 * or picked from the gallery: upright, within the pixel target, within its byte budget, and a JPEG or
 * a small PNG that pdf-lib can embed. A page that already is all of that is passed through byte for
 * byte (every camera page, so nothing is compressed twice); anything else is decoded, turned upright,
 * scaled down and re-encoded the way a camera capture is, with the same helpers. */

/** What a whole scan may weigh: the 25 MB upload cap less a megabyte for the PDF's own structure. */
export const SCAN_BYTE_BUDGET = 24 * 1024 * 1024

/** One page's byte budget in a scan of `pageCount` pages: PAGE_BYTE_BUDGET, or its share of
 * SCAN_BYTE_BUDGET when the paper is long enough that full-size pages would pass the upload cap. */
export function pageByteBudget(pageCount: number): number {
  return pageCount > 0 ? Math.min(PAGE_BYTE_BUDGET, Math.floor(SCAN_BYTE_BUDGET / pageCount)) : PAGE_BYTE_BUDGET
}

/** A decoded page, upright. `render` makes a JPEG of it at `size` (always the same size per page). */
export interface DecodedPage {
  width: number
  height: number
  render: (size: Size, quality: number) => Promise<Blob | null>
  close: () => void
}

/** What decoding may be told when the page is known to be bigger than it will be kept: `size` is the
 * upright size it is wanted at, `full` its upright size in full. A decoder that can decode that small
 * (it never builds the full-size bitmap, which is what runs a phone out of memory on a 50 Mpx photo)
 * may; one that cannot just decodes in full. */
export interface DecodeHint {
  size: Size
  full: Size
}

/** Turns picture bytes into pixels and JPEGs. The browser's is `browserRaster`; tests bring their own. */
export interface PageRaster {
  decode: (blob: Blob, hint?: DecodeHint) => Promise<DecodedPage | null>
}

export interface NormalPage {
  bytes: Uint8Array
  format: "jpeg" | "png"
}

interface Sniffed {
  format: "jpeg" | "png"
  width: number
  height: number
  /** An EXIF orientation other than "upright": pdf-lib ignores it, so the page would go in sideways. */
  turned: boolean
  /** The EXIF orientation, 1 to 8 (1 when there is none): from 5 on the stored sides are the other way round. */
  orientation: number
}

/** The browser's decoder: createImageBitmap, which applies the EXIF turn, and a canvas to re-encode.
 * Null where it does not exist (a Node test run, a very old browser). */
export function browserRaster(): PageRaster | null {
  if (typeof createImageBitmap !== "function" || typeof document === "undefined") return null
  return {
    async decode(blob, hint) {
      const bitmap = hint ? await decodeNear(blob, hint) : await decodeStill(blob)
      if (!bitmap) return null
      let canvas: HTMLCanvasElement | null = null
      return {
        width: bitmap.width,
        height: bitmap.height,
        render(size, quality) {
          canvas ??= drawn(bitmap, size)
          const target = canvas
          return new Promise((resolve) => (target ? target.toBlob(resolve, "image/jpeg", quality) : resolve(null)))
        },
        close: () => bitmap.close(),
      }
    },
  }
}

/** The page upright at `hint.size` where the browser can decode that small (createImageBitmap's resize
 * options). It is checked rather than trusted: a browser that ignores the options returns the full size,
 * which is accepted as a full decode, and one that resizes before it turns the page returns the wrong
 * shape, which is thrown away and decoded again in full, so the answer is never a sideways page. */
async function decodeNear(blob: Blob, hint: DecodeHint): Promise<ImageBitmap | null> {
  let reduced: ImageBitmap | null = null
  try {
    reduced = await createImageBitmap(blob, {
      imageOrientation: "from-image",
      resizeWidth: hint.size.width,
      resizeHeight: hint.size.height,
      resizeQuality: "high",
    })
  } catch {
    reduced = null
  }
  const near = (a: Size, b: Size): boolean => Math.abs(a.width - b.width) <= 1 && Math.abs(a.height - b.height) <= 1
  if (reduced && reduced.width > 0 && (near(reduced, hint.size) || near(reduced, hint.full))) return reduced
  reduced?.close()
  return decodeStill(blob)
}

function drawn(bitmap: ImageBitmap, size: Size): HTMLCanvasElement | null {
  const canvas = document.createElement("canvas")
  canvas.width = size.width
  canvas.height = size.height
  const ctx = canvas.getContext("2d")
  if (!ctx) return null
  // A JPEG has no transparency: a transparent PNG would come out black without a white ground.
  ctx.fillStyle = "white"
  ctx.fillRect(0, 0, size.width, size.height)
  ctx.drawImage(bitmap, 0, 0, size.width, size.height)
  return canvas
}

/** `blob` as a page ready to embed. Throws when it cannot be read as a picture (the callers show their
 * own neutral "could not assemble the pages" message). `raster: null` means no decoder: a JPEG or PNG
 * goes in as it is, and any other format is an error. */
export async function normalisePage(
  blob: Blob,
  options: { raster?: PageRaster | null; budget?: number; signal?: AbortSignal } = {},
): Promise<NormalPage> {
  const bytes = new Uint8Array(await blob.arrayBuffer())
  const budget = options.budget ?? PAGE_BYTE_BUDGET
  const raster = options.raster === undefined ? browserRaster() : options.raster
  const seen = sniff(bytes)
  const asIs: NormalPage | null = seen && { bytes, format: seen.format }
  const fitted = seen && fitToPixelCap(seen.width, seen.height)
  const shapeOk = Boolean(seen && fitted && !seen.turned && fitted.width === seen.width && fitted.height === seen.height)

  if (asIs && shapeOk && bytes.byteLength <= budget) return asIs
  if (!raster) {
    if (asIs) return asIs
    throw new Error("This page's format cannot be read without an image decoder")
  }

  // The upright size and the size it is wanted at are known from the header, so a big photo need not be
  // decoded in full first: the decoder is asked for it at the size it will be kept.
  const upright = seen && (seen.orientation >= 5 ? { width: seen.height, height: seen.width } : seen)
  const wanted = upright && fitToPixelCap(upright.width, upright.height)
  const hint: DecodeHint | undefined =
    upright && wanted && (wanted.width < upright.width || wanted.height < upright.height)
      ? { size: wanted, full: { width: upright.width, height: upright.height } }
      : undefined
  options.signal?.throwIfAborted()
  const decoded = await raster.decode(blob, hint)
  if (!decoded) throw new Error("This page could not be decoded")
  try {
    options.signal?.throwIfAborted()
    const size = fitToPixelCap(decoded.width, decoded.height)
    const out = size
      ? await encodeWithinBudget((quality) => {
          options.signal?.throwIfAborted()
          return decoded.render(size, quality)
        }, budget)
      : null
    if (!out) throw new Error("This page could not be re-encoded")
    // Already upright and small enough in pixels, only heavy: a re-encode that does not shrink it is no gain.
    if (asIs && shapeOk && out.size >= bytes.byteLength) return asIs
    return { bytes: new Uint8Array(await out.arrayBuffer()), format: "jpeg" }
  } finally {
    decoded.close()
  }
}

/** Format, pixel size and EXIF turn read from the file's own headers, no decoding. Null for anything
 * but a JPEG or PNG whose header can be read. */
function sniff(b: Uint8Array): Sniffed | null {
  if (b[0] === 0xff && b[1] === 0xd8) return sniffJpeg(b)
  if (b.length >= 24 && [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a].every((byte, i) => b[i] === byte)) {
    const u32 = (o: number): number => ((b[o] << 24) | (b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]) >>> 0
    const [width, height] = [u32(16), u32(20)]
    return width > 0 && height > 0 ? { format: "png", width, height, turned: false, orientation: 1 } : null
  }
  return null
}

function sniffJpeg(b: Uint8Array): Sniffed | null {
  let orientation = 1
  let i = 2
  while (i + 4 <= b.length) {
    if (b[i] !== 0xff) return null
    const marker = b[i + 1]
    if (marker === 0xff) {
      i += 1 // fill byte
      continue
    }
    if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd8)) {
      i += 2 // a marker with no length
      continue
    }
    const length = (b[i + 2] << 8) | b[i + 3]
    if (length < 2 || marker === 0xda) return null // no frame header before the pixels
    const isFrame = marker >= 0xc0 && marker <= 0xcf && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc
    if (isFrame) {
      if (i + 9 > b.length) return null
      const height = (b[i + 5] << 8) | b[i + 6]
      const width = (b[i + 7] << 8) | b[i + 8]
      return width > 0 && height > 0 ? { format: "jpeg", width, height, turned: orientation !== 1, orientation } : null
    }
    if (marker === 0xe1) orientation = exifOrientation(b, i + 4, i + 2 + length) ?? orientation
    i += 2 + length
  }
  return null
}

/** The EXIF orientation (1-8) in an APP1 segment's payload `b[start, end)`, or null. */
function exifOrientation(b: Uint8Array, start: number, end: number): number | null {
  if (end - start < 14 || end > b.length || ![0x45, 0x78, 0x69, 0x66, 0, 0].every((byte, k) => b[start + k] === byte)) return null
  const tiff = start + 6
  const little = b[tiff] === 0x49 && b[tiff + 1] === 0x49
  if (!little && !(b[tiff] === 0x4d && b[tiff + 1] === 0x4d)) return null
  const u16 = (o: number): number => (little ? b[o] | (b[o + 1] << 8) : (b[o] << 8) | b[o + 1])
  const u32 = (o: number): number =>
    (little ? b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24) : (b[o] << 24) | (b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]) >>> 0
  const ifd = tiff + u32(tiff + 4)
  if (ifd + 2 > end) return null
  const entries = u16(ifd)
  for (let n = 0; n < entries; n++) {
    const entry = ifd + 2 + n * 12
    if (entry + 12 > end) return null
    if (u16(entry) === 0x0112) {
      const value = u16(entry + 8)
      return value >= 1 && value <= 8 ? value : null
    }
  }
  return null
}
