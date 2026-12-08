import sharp from "sharp"

import type { PageRaster } from "@/lib/scan/normalisePage"

/* A real image decoder for the page-normalising tests, standing in for the browser's
 * createImageBitmap + canvas: it decodes the actual bytes (WebP, TIFF, JPEG with an EXIF turn),
 * applies the EXIF orientation the way `imageOrientation: "from-image"` does, and re-encodes as
 * JPEG at the quality it is asked for. The fixtures are genuine images, not size-only headers. */
export const sharpRaster: PageRaster = {
  async decode(blob) {
    try {
      const { data, info } = await sharp(Buffer.from(await blob.arrayBuffer()))
        .rotate()
        .raw()
        .toBuffer({ resolveWithObject: true })
      return {
        width: info.width,
        height: info.height,
        async render(size, quality) {
          const out = await sharp(data, { raw: { width: info.width, height: info.height, channels: info.channels } })
            .resize(size.width, size.height)
            .flatten({ background: "#ffffff" })
            .jpeg({ quality: Math.round(quality * 100) })
            .toBuffer()
          return new Blob([new Uint8Array(out)], { type: "image/jpeg" })
        },
        close() {},
      }
    } catch {
      return null
    }
  },
}

export const toBlob = (bytes: Buffer, type: string): Blob => new Blob([new Uint8Array(bytes)], { type })
