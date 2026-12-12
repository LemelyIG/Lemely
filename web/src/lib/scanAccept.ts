/*
 * The `accept` list for every scan and mark-scheme upload picker.
 *
 * PDF plus exactly the image formats the server takes: it refuses every other
 * image format (`lemely/io/scan_limits.py` `SCAN_IMAGE_FORMATS`: JPEG, PNG,
 * TIFF, WebP, BMP), so offering `image/*` let a user pick a GIF or HEIC only
 * for the upload to be refused. Kept in step with that allowlist by
 * `tests/unit/scanAccept.test.ts`.
 */
export const SCAN_ACCEPT = "application/pdf,image/jpeg,image/png,image/tiff,image/webp,image/bmp"

/*
 * The `accept` list for the mark-scheme pickers: PDF only. The server parses a
 * scheme as a PDF and nothing else (`lemely/web/routers/teacher.py` scheme
 * upload, `DeterministicMarkSchemeParser`), so an image picked here would only
 * be refused. Checked by `tests/unit/scanAccept.test.ts`.
 */
export const SCHEME_ACCEPT = "application/pdf"

/** The scan list's image formats only: the "Photos" picker, where a PDF would be a mixed pick. */
export const IMAGE_ACCEPT = SCAN_ACCEPT.split(",").filter((type) => type.startsWith("image/")).join(",")

/*
 * Whether `file` is one an `<input type="file" accept={accept}>` picker would
 * offer, so a drop can be held to the same list (#298 item 6): the native
 * picker filters by `accept`, a drop does not. Each comma-separated token is a
 * MIME type (`application/pdf`), a wildcard (`image/*`) or an extension
 * (`.pdf`), compared without case. An empty or missing list takes anything.
 *
 * A file the browser gives no type is let through when the list names only
 * types: the server checks every upload anyway, and refusing an untyped PDF
 * here would block a real scan to save one round trip.
 */
export function matchesAccept(file: File, accept: string | undefined): boolean {
  const tokens = (accept ?? "")
    .split(",")
    .map((token) => token.trim().toLowerCase())
    .filter(Boolean)
  if (tokens.length === 0) return true
  const name = file.name.toLowerCase()
  const type = file.type.toLowerCase()
  if (tokens.some((token) => token.startsWith(".") && name.endsWith(token))) return true
  if (!type) return tokens.some((token) => !token.startsWith("."))
  return tokens.some((token) =>
    token.endsWith("/*") ? type.startsWith(token.slice(0, -1)) : token === type,
  )
}
