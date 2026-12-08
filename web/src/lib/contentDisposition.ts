/** Control characters, which a file name never needs and a download must not carry. */
// eslint-disable-next-line no-control-regex
const CONTROL = /[\u0000-\u001f\u007f]/g

/** The last path segment of `name`, or null when nothing usable is left. A name from a header is never trusted as a path. */
function leafName(name: string): string | null {
  const leaf = name.replace(CONTROL, "").split(/[\\/]/).pop()?.trim() ?? ""
  return leaf === "" || leaf === "." || leaf === ".." ? null : leaf
}

/** `UTF-8''pap%C3%A9r.pdf` (RFC 5987), or null for any other charset or a broken escape. */
function decodeExtended(value: string): string | null {
  const parts = /^([^']*)'[^']*'(.*)$/.exec(value)
  if (!parts || parts[1].toLowerCase() !== "utf-8") return null
  try {
    return decodeURIComponent(parts[2])
  } catch {
    return null
  }
}

function unquote(value: string): string {
  return value.startsWith('"') ? value.slice(1, -1).replace(/\\(.)/g, "$1") : value
}

/**
 * The file name a `Content-Disposition` header proposes, or null when it proposes none worth using.
 *
 * The encoded `filename*` wins over the plain `filename`, and a name that cannot be read falls back to the
 * other. Only the last path segment is returned, so a hostile header cannot choose a directory.
 */
export function filenameFromDisposition(header: string | null | undefined): string | null {
  if (!header) return null
  const params = new Map<string, string>()
  for (const [, key, value] of header.matchAll(/;\s*([^=;\s]+)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)/g)) {
    const name = key.toLowerCase()
    if (!params.has(name)) params.set(name, value.trim())
  }
  const extended = params.get("filename*")
  const fromExtended = extended === undefined ? null : decodeExtended(unquote(extended))
  const named = fromExtended === null ? null : leafName(fromExtended)
  if (named !== null) return named
  const plain = params.get("filename")
  return plain === undefined ? null : leafName(unquote(plain))
}
