/**
 * Opens a bulk ZIP in the browser and hands out its files one at a time, so each
 * takes the same upload path as a file the admin picked.
 *
 * The whole directory and every local header are checked before the first file
 * is yielded. An archive that different readers could read differently is
 * refused, not repaired.
 *
 * Sizes: every declared size must be within the limits, and reading stops the
 * moment real output passes the declared size. So the limits hold for real
 * bytes, whatever the archive claims.
 */

export interface ZipLimits {
  maxEntries: number
  maxDirectoryBytes: number
  /** Uncompressed bytes of one entry. */
  maxEntryBytes: number
  /** Uncompressed bytes of all entries together. */
  maxTotalBytes: number
  /** Uncompressed to compressed, per entry. Entries cannot overlap. */
  maxRatio: number
}

const MIB = 1024 * 1024

/** Same figures as `lemely/reference_admin/limits.py`. */
export const ZIP_LIMITS: ZipLimits = {
  maxEntries: 2000,
  maxDirectoryBytes: 4 * MIB,
  maxEntryBytes: 100 * MIB,
  maxTotalBytes: 1024 * MIB,
  maxRatio: 100,
}

export type ZipRefusal =
  | "malformed"
  | "zip64"
  | "encrypted"
  | "unsupported"
  | "unsafe_name"
  | "duplicate_name"
  | "special_file"
  | "overlap"
  | "header_mismatch"
  | "corrupt"
  | "too_many_entries"
  | "directory_too_large"
  | "too_large"
  | "too_compressed"

/** A file out of a ZIP: named as the file itself, with the path it had in the archive beside it. */
export class ZipMember extends File {
  readonly path: string

  constructor(parts: BlobPart[], name: string, path: string) {
    super(parts, name)
    this.path = path
  }
}

export class ZipRefusedError extends Error {
  readonly code: ZipRefusal
  /** The entry at fault, when there is one and its name could be read. */
  readonly entry: string | null

  constructor(code: ZipRefusal, entry: string | null = null, options?: ErrorOptions) {
    super(`ZIP refused: ${code}`, options)
    this.name = "ZipRefusedError"
    this.code = code
    this.entry = entry
  }
}

interface ZipEntry {
  name: string
  rawName: Uint8Array
  flags: number
  method: number
  crc: number
  compressedSize: number
  size: number
  localOffset: number
  skip: boolean
}

const END_SIGNATURE = 0x06054b50
const END_LENGTH = 22
const MAX_COMMENT = 0xffff
const ZIP64_LOCATOR_SIGNATURE = 0x07064b50
const ZIP64_LOCATOR_LENGTH = 20
const ZIP64_EXTRA = 0x0001
/** Info-ZIP Unicode Path: some readers show its name instead of the entry's. */
const UNICODE_PATH_EXTRA = 0x7075
const CENTRAL_SIGNATURE = 0x02014b50
const CENTRAL_LENGTH = 46
const LOCAL_SIGNATURE = 0x04034b50
const LOCAL_LENGTH = 30
const DESCRIPTOR_SIGNATURE = 0x08074b50

const FLAGS_ENCRYPTED = (1 << 0) | (1 << 6) | (1 << 13)
const FLAG_DESCRIPTOR = 1 << 3
const FLAG_PATCH = 1 << 5

const STORED = 0
const DEFLATED = 8

const UNIX_TYPE = 0xf000
const UNIX_REGULAR = 0x8000
const UNIX_DIRECTORY = 0x4000
const DOS_DIRECTORY = 0x10

/** Small steps: one step of deflate data can inflate about a thousandfold in memory. */
const STEP_BYTES = 32 * 1024

const ARCHIVE_NAME = /\.(zip|zipx|jar|war|apk|7z|rar|tar|gz|tgz|bz2|tbz2?|xz|txz|zst|lz|lzma|z|cab|iso|arj|lzh)$/i

const ARCHIVE_MAGIC: [offset: number, bytes: number[]][] = [
  [0, [0x50, 0x4b, 0x03, 0x04]], // ZIP
  [0, [0x50, 0x4b, 0x05, 0x06]], // empty ZIP
  [0, [0x50, 0x4b, 0x07, 0x08]], // spanned ZIP
  [0, [0x1f, 0x8b, 0x08]], // gzip
  [0, [0x37, 0x7a, 0xbc, 0xaf, 0x27, 0x1c]], // 7z
  [0, [0x52, 0x61, 0x72, 0x21, 0x1a, 0x07]], // RAR
  [0, [0xfd, 0x37, 0x7a, 0x58, 0x5a, 0x00]], // xz
  [0, [0x28, 0xb5, 0x2f, 0xfd]], // zstd
  [4, [0x31, 0x41, 0x59, 0x26, 0x53, 0x59]], // bzip2, after "BZh" and a level
  [0, [0x4d, 0x53, 0x43, 0x46, 0x00, 0x00, 0x00, 0x00]], // cabinet
  [257, [0x75, 0x73, 0x74, 0x61, 0x72]], // tar
]
const MAGIC_BYTES = 262

const CRC_TABLE = Uint32Array.from({ length: 256 }, (_, byte) => {
  let value = byte
  for (let bit = 0; bit < 8; bit++) value = value & 1 ? (value >>> 1) ^ 0xedb88320 : value >>> 1
  return value
})

/** Folds `bytes` into a running CRC-32 that starts at, and ends XORed with, -1. */
function crcStep(crc: number, bytes: Uint8Array): number {
  let value = crc
  for (let i = 0; i < bytes.length; i++) value = CRC_TABLE[(value ^ bytes[i]) & 0xff] ^ (value >>> 8)
  return value
}

async function bytesAt(file: Blob, start: number, end: number): Promise<DataView<ArrayBuffer>> {
  return new DataView(await file.slice(start, end).arrayBuffer())
}

function bytesOf(view: DataView<ArrayBuffer>, start: number, length: number): Uint8Array<ArrayBuffer> {
  return new Uint8Array(view.buffer, view.byteOffset + start, length)
}

function sameBytes(a: Uint8Array, b: Uint8Array): boolean {
  return a.length === b.length && a.every((byte, i) => byte === b[i])
}

async function findDirectory(file: Blob, limits: ZipLimits) {
  const tailStart = Math.max(0, file.size - END_LENGTH - MAX_COMMENT - ZIP64_LOCATOR_LENGTH)
  const tail = await bytesAt(file, tailStart, file.size)

  // Only a record whose comment ends the file counts, and only one may: a second
  // one hidden in a comment would give another reader another directory.
  let at = -1
  for (let i = tail.byteLength - END_LENGTH; i >= 0; i--) {
    if (tail.getUint32(i, true) !== END_SIGNATURE) continue
    if (i + END_LENGTH + tail.getUint16(i + 20, true) !== tail.byteLength) continue
    if (at !== -1) throw new ZipRefusedError("malformed")
    at = i
  }
  if (at === -1) throw new ZipRefusedError("malformed")

  const disk = tail.getUint16(at + 4, true)
  const directoryDisk = tail.getUint16(at + 6, true)
  const countOnDisk = tail.getUint16(at + 8, true)
  const count = tail.getUint16(at + 10, true)
  const size = tail.getUint32(at + 12, true)
  const offset = tail.getUint32(at + 16, true)
  if (
    disk === 0xffff ||
    directoryDisk === 0xffff ||
    countOnDisk === 0xffff ||
    count === 0xffff ||
    size === 0xffffffff ||
    offset === 0xffffffff ||
    (at >= ZIP64_LOCATOR_LENGTH && tail.getUint32(at - ZIP64_LOCATOR_LENGTH, true) === ZIP64_LOCATOR_SIGNATURE)
  ) {
    throw new ZipRefusedError("zip64")
  }
  if (disk !== 0 || directoryDisk !== 0 || countOnDisk !== count) throw new ZipRefusedError("malformed")
  if (offset + size !== tailStart + at) throw new ZipRefusedError("malformed")
  if (count > limits.maxEntries) throw new ZipRefusedError("too_many_entries")
  if (size > limits.maxDirectoryBytes) throw new ZipRefusedError("directory_too_large")
  return { count, offset, size }
}

function checkExtra(view: DataView<ArrayBuffer>, start: number, length: number, name: string): void {
  const end = start + length
  let at = start
  while (at < end) {
    if (at + 4 > end) throw new ZipRefusedError("malformed", name)
    const id = view.getUint16(at, true)
    const fieldLength = view.getUint16(at + 2, true)
    if (id === ZIP64_EXTRA) throw new ZipRefusedError("zip64", name)
    if (id === UNICODE_PATH_EXTRA) checkUnicodePath(view, at + 4, fieldLength, name)
    at += 4 + fieldLength
    if (at > end) throw new ZipRefusedError("malformed", name)
  }
}

/** A Unicode Path field may only repeat the entry's own name, or two readers would name the file differently. */
function checkUnicodePath(view: DataView<ArrayBuffer>, start: number, length: number, name: string): void {
  // One version byte (1), the old name's CRC-32, then the name in UTF-8.
  if (length < 5 || start + length > view.byteLength || view.getUint8(start) !== 1) throw new ZipRefusedError("malformed", name)
  let unicode: string
  try {
    unicode = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(new Uint8Array(view.buffer, view.byteOffset + start + 5, length - 5))
  } catch {
    throw new ZipRefusedError("malformed", name)
  }
  if (unicode !== name) throw new ZipRefusedError("malformed", name)
}

function decodeName(raw: Uint8Array): string {
  try {
    // Many tools write UTF-8 without setting its flag; nothing else is accepted.
    return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(raw)
  } catch {
    throw new ZipRefusedError("unsafe_name")
  }
}

function checkName(name: string): void {
  // A backslash is a separator to some readers and a letter to others.
  // oxlint-disable-next-line no-control-regex
  const unsafe = /[\u0000-\u001f\u007f\\]/.test(name) || /^[a-z]:/i.test(name)
  // Covers absolute ("" first), "a//b", "." and "..". One trailing slash is a directory.
  const segments = name.replace(/\/$/, "").split("/")
  if (unsafe || segments.some((segment) => segment === "" || segment === "." || segment === "..")) {
    throw new ZipRefusedError("unsafe_name", name)
  }
}

function readCentral(view: DataView<ArrayBuffer>, at: number): { entry: ZipEntry; next: number } {
  if (at + CENTRAL_LENGTH > view.byteLength || view.getUint32(at, true) !== CENTRAL_SIGNATURE) {
    throw new ZipRefusedError("malformed")
  }
  const flags = view.getUint16(at + 8, true)
  const method = view.getUint16(at + 10, true)
  const crc = view.getUint32(at + 16, true)
  const compressedSize = view.getUint32(at + 20, true)
  const size = view.getUint32(at + 24, true)
  const nameLength = view.getUint16(at + 28, true)
  const extraLength = view.getUint16(at + 30, true)
  const commentLength = view.getUint16(at + 32, true)
  const disk = view.getUint16(at + 34, true)
  const attributes = view.getUint32(at + 38, true)
  const localOffset = view.getUint32(at + 42, true)
  const extraAt = at + CENTRAL_LENGTH + nameLength
  const next = extraAt + extraLength + commentLength
  if (next > view.byteLength) throw new ZipRefusedError("malformed")

  const rawName = bytesOf(view, at + CENTRAL_LENGTH, nameLength)
  const name = decodeName(rawName)
  checkName(name)
  if (compressedSize === 0xffffffff || size === 0xffffffff || localOffset === 0xffffffff || disk === 0xffff) {
    throw new ZipRefusedError("zip64", name)
  }
  checkExtra(view, extraAt, extraLength, name)
  if (disk !== 0) throw new ZipRefusedError("malformed", name)
  if (flags & FLAGS_ENCRYPTED) throw new ZipRefusedError("encrypted", name)
  if (flags & FLAG_PATCH || (method !== STORED && method !== DEFLATED)) {
    throw new ZipRefusedError("unsupported", name)
  }
  if (method === STORED && compressedSize !== size) throw new ZipRefusedError("corrupt", name)

  const unixType = (attributes >>> 16) & UNIX_TYPE
  if (unixType !== 0 && unixType !== UNIX_REGULAR && unixType !== UNIX_DIRECTORY) {
    throw new ZipRefusedError("special_file", name)
  }
  const directory = name.endsWith("/") || unixType === UNIX_DIRECTORY || (attributes & DOS_DIRECTORY) !== 0
  if (directory && size > 0) throw new ZipRefusedError("special_file", name)

  const skip = directory || name.startsWith("__MACOSX/")

  return { entry: { name, rawName, flags, method, crc, compressedSize, size, localOffset, skip }, next }
}

async function readDirectory(
  file: Blob,
  directory: { count: number; offset: number; size: number },
  limits: ZipLimits,
): Promise<ZipEntry[]> {
  const view = await bytesAt(file, directory.offset, directory.offset + directory.size)
  const entries: ZipEntry[] = []
  const names = new Set<string>()
  let total = 0
  let at = 0
  for (let i = 0; i < directory.count; i++) {
    const { entry, next } = readCentral(view, at)
    const key = entry.name.replace(/\/$/, "").normalize("NFC")
    if (names.has(key)) throw new ZipRefusedError("duplicate_name", entry.name)
    names.add(key)
    total += entry.size
    if (entry.size > limits.maxEntryBytes || total > limits.maxTotalBytes) {
      throw new ZipRefusedError("too_large", entry.name)
    }
    if (entry.size > entry.compressedSize * limits.maxRatio) throw new ZipRefusedError("too_compressed", entry.name)
    entries.push(entry)
    at = next
  }
  if (at !== view.byteLength) throw new ZipRefusedError("malformed")
  return entries
}

/** Checks one local header, and returns where the entry's data and the entry itself end. */
async function checkLocal(file: Blob, entry: ZipEntry, directoryOffset: number) {
  const mismatch = () => new ZipRefusedError("header_mismatch", entry.name)
  const nameAt = entry.localOffset + LOCAL_LENGTH
  if (nameAt + entry.rawName.length > directoryOffset) throw mismatch()
  const head = await bytesAt(file, entry.localOffset, nameAt + entry.rawName.length)
  const streamed = (entry.flags & FLAG_DESCRIPTOR) !== 0
  // A streamed entry's real values come after its data, so zeros are allowed here.
  const agrees = (value: number, expected: number) => value === expected || (streamed && value === 0)
  if (
    head.getUint32(0, true) !== LOCAL_SIGNATURE ||
    head.getUint16(6, true) !== entry.flags ||
    head.getUint16(8, true) !== entry.method ||
    !agrees(head.getUint32(14, true), entry.crc) ||
    !agrees(head.getUint32(18, true), entry.compressedSize) ||
    !agrees(head.getUint32(22, true), entry.size) ||
    !sameBytes(bytesOf(head, LOCAL_LENGTH, head.byteLength - LOCAL_LENGTH), entry.rawName) ||
    head.getUint16(26, true) !== entry.rawName.length
  ) {
    throw mismatch()
  }

  const extraAt = nameAt + entry.rawName.length
  const extraLength = head.getUint16(28, true)
  const dataStart = extraAt + extraLength
  const dataEnd = dataStart + entry.compressedSize
  if (dataEnd > directoryOffset) throw new ZipRefusedError("overlap", entry.name)
  if (extraLength > 0) checkExtra(await bytesAt(file, extraAt, dataStart), 0, extraLength, entry.name)
  if (!streamed) return { dataStart, end: dataEnd }

  const tail = await bytesAt(file, dataEnd, Math.min(dataEnd + 16, directoryOffset))
  const describes = (at: number) =>
    at + 12 <= tail.byteLength &&
    tail.getUint32(at, true) === entry.crc &&
    tail.getUint32(at + 4, true) === entry.compressedSize &&
    tail.getUint32(at + 8, true) === entry.size
  if (tail.byteLength >= 4 && tail.getUint32(0, true) === DESCRIPTOR_SIGNATURE && describes(4)) {
    return { dataStart, end: dataEnd + 16 }
  }
  if (describes(0)) return { dataStart, end: dataEnd + 12 }
  throw mismatch()
}

async function locateEntries(file: Blob, entries: ZipEntry[], directoryOffset: number): Promise<number[]> {
  const spans: { start: number; end: number; name: string }[] = []
  const dataStarts: number[] = []
  for (const entry of entries) {
    const { dataStart, end } = await checkLocal(file, entry, directoryOffset)
    spans.push({ start: entry.localOffset, end, name: entry.name })
    dataStarts.push(dataStart)
  }
  spans.sort((a, b) => a.start - b.start)
  for (let i = 1; i < spans.length; i++) {
    if (spans[i].start < spans[i - 1].end) throw new ZipRefusedError("overlap", spans[i].name)
  }
  return dataStarts
}

/** Reads a range in small steps, each only when the last has been used. */
function rangeStream(file: Blob, start: number, end: number): ReadableStream<Uint8Array<ArrayBuffer>> {
  let at = start
  return new ReadableStream<Uint8Array<ArrayBuffer>>(
    {
      async pull(controller) {
        if (at >= end) {
          controller.close()
          return
        }
        const next = Math.min(at + STEP_BYTES, end)
        controller.enqueue(new Uint8Array(await file.slice(at, next).arrayBuffer()))
        at = next
      },
    },
    { highWaterMark: 0 },
  )
}

async function readEntry(file: Blob, entry: ZipEntry, dataStart: number): Promise<ZipMember> {
  const source = rangeStream(file, dataStart, dataStart + entry.compressedSize)
  const stream = entry.method === DEFLATED ? source.pipeThrough(new DecompressionStream("deflate-raw")) : source
  const reader = stream.getReader()
  const parts: Uint8Array<ArrayBuffer>[] = []
  let produced = 0
  let crc = -1
  try {
    for (;;) {
      const { done, value } = await reader.read().catch((cause: unknown) => {
        // The decompressor reports bad data as a TypeError. Anything else is the
        // file itself failing to read, which is not the archive's fault.
        if (cause instanceof TypeError) throw new ZipRefusedError("corrupt", entry.name, { cause })
        throw cause
      })
      if (done) break
      produced += value.length
      if (produced > entry.size) throw new ZipRefusedError("corrupt", entry.name)
      crc = crcStep(crc, value)
      parts.push(value)
    }
  } finally {
    // Stops the reads and the inflating after a refusal; a no-op once finished.
    await reader.cancel().catch(() => undefined)
  }
  if (produced !== entry.size || (crc ^ -1) >>> 0 !== entry.crc) throw new ZipRefusedError("corrupt", entry.name)

  return new ZipMember(parts, entry.name.slice(entry.name.lastIndexOf("/") + 1), entry.name)
}

/**
 * Whether `file` is an archive, by its name or by its first bytes. An archive
 * inside a ZIP is handed out like any file and never opened here; whoever takes
 * it keeps it back.
 */
export async function isArchive(file: File): Promise<boolean> {
  if (ARCHIVE_NAME.test(file.name)) return true
  const head = new Uint8Array(await file.slice(0, MAGIC_BYTES).arrayBuffer())
  return ARCHIVE_MAGIC.some(([offset, magic]) => magic.every((byte, i) => head[offset + i] === byte))
}

/**
 * Yields the archive's files in directory order, named without their folder.
 * Reads nothing until asked, and nothing more once the consumer stops.
 *
 * @throws {ZipRefusedError} before the first file for anything the headers show;
 * at the file itself for bad data, so earlier files may already be out.
 */
export async function* readZipEntries(file: File, limits: ZipLimits): AsyncGenerator<ZipMember> {
  const directory = await findDirectory(file, limits)
  const entries = await readDirectory(file, directory, limits)
  const dataStarts = await locateEntries(file, entries, directory.offset)
  for (const [i, entry] of entries.entries()) {
    if (!entry.skip) yield await readEntry(file, entry, dataStarts[i])
  }
}
