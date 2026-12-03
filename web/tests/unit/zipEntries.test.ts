import { crc32, deflateRawSync } from "node:zlib"
import { describe, expect, it } from "vitest"
import { isArchive, readZipEntries, ZIP_LIMITS, ZipMember, ZipRefusedError, type ZipLimits, type ZipRefusal } from "@/lib/zipEntries"

const FLAG_ENCRYPTED = 1
const FLAG_DESCRIPTOR = 1 << 3
const FLAG_UTF8 = 1 << 11

interface Entry {
  name: string | Buffer
  data?: Buffer | string
  method?: number
  flags?: number
  /** Raw bytes between the headers, when they must not match `data`. */
  raw?: Buffer
  crc?: number
  size?: number
  compressedSize?: number
  /** Unix mode, stored in the high half of the external attributes. */
  mode?: number
  extra?: Buffer
  /** "signed" and "bare" descriptors are both in use. */
  descriptor?: "signed" | "bare"
  descriptorCrc?: number
  /** Local header values that disagree with the central directory. */
  local?: { name?: string; method?: number; flags?: number; crc?: number; size?: number; compressedSize?: number; extra?: Buffer }
  /** Points the central record at another entry's local header. */
  localOffsetOf?: number
  disk?: number
}

interface Archive {
  entries: Entry[]
  comment?: Buffer
  count?: number
  countOnDisk?: number
  directorySize?: number
  directoryOffset?: number
  disk?: number
  beforeEnd?: Buffer
  after?: Buffer
}

function header(signature: number, length: number): Buffer {
  const out = Buffer.alloc(length)
  out.writeUInt32LE(signature, 0)
  return out
}

function buildZip(archive: Archive | Entry[]): Buffer {
  const spec: Archive = Array.isArray(archive) ? { entries: archive } : archive
  const body: Buffer[] = []
  const directory: Buffer[] = []
  const offsets: number[] = []
  let offset = 0

  for (const entry of spec.entries) {
    const data = Buffer.from(entry.data ?? "")
    const method = entry.method ?? 8
    const raw = entry.raw ?? (method === 8 ? deflateRawSync(data) : data)
    const flags = (entry.flags ?? 0) | (entry.descriptor ? FLAG_DESCRIPTOR : 0)
    const name = Buffer.from(entry.name)
    const crc = entry.crc ?? crc32(data)
    const size = entry.size ?? data.length
    const compressedSize = entry.compressedSize ?? raw.length
    const extra = entry.extra ?? Buffer.alloc(0)
    const localName = Buffer.from(entry.local?.name ?? name)
    const localExtra = entry.local?.extra ?? extra
    const inLocal = (value: number) => (entry.descriptor ? 0 : value)

    const local = header(0x04034b50, 30)
    local.writeUInt16LE(20, 4)
    local.writeUInt16LE(entry.local?.flags ?? flags, 6)
    local.writeUInt16LE(entry.local?.method ?? method, 8)
    local.writeUInt32LE(entry.local?.crc ?? inLocal(crc), 14)
    local.writeUInt32LE(entry.local?.compressedSize ?? inLocal(compressedSize), 18)
    local.writeUInt32LE(entry.local?.size ?? inLocal(size), 22)
    local.writeUInt16LE(localName.length, 26)
    local.writeUInt16LE(localExtra.length, 28)

    const parts = [local, localName, localExtra, raw]
    if (entry.descriptor) {
      const tail = Buffer.alloc(12)
      tail.writeUInt32LE(entry.descriptorCrc ?? crc, 0)
      tail.writeUInt32LE(compressedSize, 4)
      tail.writeUInt32LE(size, 8)
      if (entry.descriptor === "signed") parts.push(header(0x08074b50, 4))
      parts.push(tail)
    }
    offsets.push(offset)

    const central = header(0x02014b50, 46)
    central.writeUInt16LE((3 << 8) | 20, 4)
    central.writeUInt16LE(20, 6)
    central.writeUInt16LE(flags, 8)
    central.writeUInt16LE(method, 10)
    central.writeUInt32LE(crc, 16)
    central.writeUInt32LE(compressedSize, 20)
    central.writeUInt32LE(size, 24)
    central.writeUInt16LE(name.length, 28)
    central.writeUInt16LE(extra.length, 30)
    central.writeUInt16LE(entry.disk ?? 0, 34)
    central.writeUInt32LE(((entry.mode ?? 0o100644) << 16) >>> 0, 38)
    central.writeUInt32LE(entry.localOffsetOf === undefined ? offset : offsets[entry.localOffsetOf], 42)
    directory.push(central, name, extra)

    const localBytes = Buffer.concat(parts)
    body.push(localBytes)
    offset += localBytes.length
  }

  const directoryBytes = Buffer.concat(directory)
  const end = header(0x06054b50, 22)
  end.writeUInt16LE(spec.disk ?? 0, 4)
  end.writeUInt16LE(spec.countOnDisk ?? spec.count ?? spec.entries.length, 8)
  end.writeUInt16LE(spec.count ?? spec.entries.length, 10)
  end.writeUInt32LE(spec.directorySize ?? directoryBytes.length, 12)
  end.writeUInt32LE(spec.directoryOffset ?? offset, 16)
  const comment = spec.comment ?? Buffer.alloc(0)
  end.writeUInt16LE(comment.length, 20)
  return Buffer.concat([
    ...body,
    directoryBytes,
    spec.beforeEnd ?? Buffer.alloc(0),
    end,
    comment,
    spec.after ?? Buffer.alloc(0),
  ])
}

function asFile(bytes: Uint8Array): File {
  return new File([new Uint8Array(bytes)], "papers.zip")
}

async function readAll(archive: Archive | Entry[] | Buffer, limits: Partial<ZipLimits> = {}) {
  const bytes = Buffer.isBuffer(archive) ? archive : buildZip(archive)
  const out: [string, string][] = []
  for await (const file of readZipEntries(asFile(bytes), { ...ZIP_LIMITS, ...limits })) {
    out.push([file.name, await file.text()])
  }
  return out
}

async function refusal(archive: Archive | Entry[] | Buffer, limits: Partial<ZipLimits> = {}): Promise<ZipRefusal> {
  const error = await readAll(archive, limits).then(
    () => null,
    (caught: unknown) => caught,
  )
  expect(error).toBeInstanceOf(ZipRefusedError)
  return (error as ZipRefusedError).code
}

/** A File that records how far into it anything was read. */
class WatchedFile extends File {
  ranges: [number, number][] = []
  override slice(start?: number, end?: number, type?: string): Blob {
    this.ranges.push([start ?? 0, end ?? this.size])
    return super.slice(start, end, type)
  }
  bytesReadWithin(from: number, to: number): number {
    return this.ranges.reduce((sum, [a, b]) => sum + Math.max(0, Math.min(b, to) - Math.max(a, from)), 0)
  }
}

/** Bytes deflate cannot shrink, so compressed size tracks real size. */
function noise(length: number): Buffer {
  const out = Buffer.alloc(length)
  let state = 0x9e3779b9
  for (let i = 0; i < length; i++) {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0
    out[i] = state >>> 24
  }
  return out
}

describe("readZipEntries", () => {
  it("matches the plan's limits", () => {
    expect(ZIP_LIMITS).toEqual({
      maxEntries: 2000,
      maxDirectoryBytes: 4 * 1024 * 1024,
      maxEntryBytes: 100 * 1024 * 1024,
      maxTotalBytes: 1024 * 1024 * 1024,
      maxRatio: 100,
    })
  })

  it("reads deflated and stored entries in directory order", async () => {
    expect(
      await readAll([
        { name: "0580_s24_qp_22.pdf", data: "deflated" },
        { name: "maths/0580_s24_ms_22.pdf", data: "stored", method: 0 },
        { name: "empty.pdf", data: "" },
        { name: "empty-stored.pdf", data: "", method: 0 },
      ]),
    ).toEqual([
      ["0580_s24_qp_22.pdf", "deflated"],
      ["0580_s24_ms_22.pdf", "stored"],
      ["empty.pdf", ""],
      ["empty-stored.pdf", ""],
    ])
  })

  it("reads an entry larger than one read step, byte for byte", async () => {
    const data = noise(300_000)
    for (const method of [0, 8]) {
      const iterator = readZipEntries(asFile(buildZip([{ name: "a.pdf", data, method }])), ZIP_LIMITS)
      const { value } = await iterator.next()
      expect(Buffer.from(await (value as File).arrayBuffer()).equals(data)).toBe(true)
    }
  })

  it.each(["signed", "bare"] as const)("reads an entry with a %s data descriptor", async (descriptor) => {
    expect(await readAll([{ name: "a.pdf", data: "streamed", descriptor }, { name: "b.pdf", data: "next" }])).toEqual([
      ["a.pdf", "streamed"],
      ["b.pdf", "next"],
    ])
  })

  it("accepts an empty archive, an archive comment and UTF-8 names", async () => {
    expect(await readAll([])).toEqual([])
    expect(await readAll({ entries: [{ name: "a.pdf", data: "x" }], comment: Buffer.from("made by zip") })).toEqual([
      ["a.pdf", "x"],
    ])
    expect(await readAll([{ name: "français.pdf", data: "x", flags: FLAG_UTF8 }])).toEqual([["français.pdf", "x"]])
  })

  it("skips directories and __MACOSX", async () => {
    expect(
      await readAll([
        { name: "maths/", method: 0, mode: 0o40755 },
        { name: "maths/a.pdf", data: "x" },
        { name: "__MACOSX/", method: 0, mode: 0o40755 },
        { name: "__MACOSX/maths/._a.pdf", data: "resource fork" },
      ]),
    ).toEqual([["a.pdf", "x"]])
  })

  it.each([
    ["no end record", Buffer.from("not a zip at all, just some text")],
    ["an empty file", Buffer.alloc(0)],
    ["bytes after the end record", buildZip({ entries: [{ name: "a.pdf", data: "x" }], after: Buffer.from("tail") })],
    ["a directory that does not end at the end record", buildZip({ entries: [{ name: "a.pdf" }], beforeEnd: Buffer.from("gap") })],
    ["fewer records than counted", buildZip({ entries: [{ name: "a.pdf" }], count: 2 })],
    ["more records than counted", buildZip({ entries: [{ name: "a.pdf" }, { name: "b.pdf" }], count: 1 })],
    ["two different counts", buildZip({ entries: [{ name: "a.pdf" }], countOnDisk: 0 })],
    ["a directory offset past the file", buildZip({ entries: [{ name: "a.pdf" }], directoryOffset: 0x7fffffff })],
    ["more than one disk", buildZip({ entries: [{ name: "a.pdf" }], disk: 1 })],
    ["an entry on another disk", buildZip([{ name: "a.pdf", disk: 1 }])],
    ["a malformed extra field", buildZip([{ name: "a.pdf", extra: Buffer.from([0x55, 0x54, 0xff, 0x00, 1]) }])],
  ])("refuses %s", async (_label, bytes) => {
    expect(await refusal(bytes)).toBe("malformed")
  })

  it("refuses an end record hidden in the comment of another", async () => {
    const inner = buildZip([])
    expect(await refusal({ entries: [{ name: "a.pdf", data: "x" }], comment: inner })).toBe("malformed")
  })

  it.each([
    ["a counted sentinel", buildZip({ entries: [{ name: "a.pdf" }], count: 0xffff })],
    ["an offset sentinel", buildZip({ entries: [{ name: "a.pdf" }], directoryOffset: 0xffffffff })],
    ["an end locator", buildZip({ entries: [{ name: "a.pdf" }], beforeEnd: header(0x07064b50, 20) })],
    ["a size sentinel", buildZip([{ name: "a.pdf", size: 0xffffffff }])],
    ["a central extra field", buildZip([{ name: "a.pdf", extra: Buffer.from([1, 0, 0, 0]) }])],
    ["a local extra field", buildZip([{ name: "a.pdf", local: { extra: Buffer.from([1, 0, 0, 0]) } }])],
  ])("refuses ZIP64 shown by %s", async (_label, bytes) => {
    expect(await refusal(bytes)).toBe("zip64")
  })

  it("refuses encrypted entries, shown by any of the three flags", async () => {
    for (const flags of [FLAG_ENCRYPTED, 1 << 6, 1 << 13]) {
      expect(await refusal([{ name: "a.pdf", data: "x", flags }])).toBe("encrypted")
    }
  })

  it("refuses compression methods and flags it cannot read", async () => {
    for (const method of [9, 12, 14, 93, 99]) {
      expect(await refusal([{ name: "a.pdf", data: "x", method }])).toBe("unsupported")
    }
    expect(await refusal([{ name: "a.pdf", data: "x", flags: 1 << 5 }])).toBe("unsupported")
  })

  it.each([
    "/etc/passwd",
    "../a.pdf",
    "maths/../../a.pdf",
    "maths/..",
    "./a.pdf",
    "maths//a.pdf",
    "..\\a.pdf",
    "\\\\server\\a.pdf",
    "C:/a.pdf",
    "c:a.pdf",
    "a\0.pdf",
    "a\n.pdf",
    "__MACOSX/../a.pdf",
    "",
  ])("refuses the name %j", async (name) => {
    expect(await refusal([{ name, data: "x" }])).toBe("unsafe_name")
  })

  it("refuses a name that is not UTF-8", async () => {
    expect(await refusal([{ name: Buffer.from([0x61, 0xff, 0x2e]), data: "x" }])).toBe("unsafe_name")
  })

  it("refuses duplicate names, including a file that is also a directory", async () => {
    expect(await refusal([{ name: "a.pdf", data: "x" }, { name: "a.pdf", data: "y" }])).toBe("duplicate_name")
    expect(await refusal([{ name: "a/", method: 0 }, { name: "a", data: "y" }])).toBe("duplicate_name")
    expect(
      await refusal([
        { name: "é.pdf", data: "x", flags: FLAG_UTF8 },
        { name: "e\u0301.pdf", data: "y", flags: FLAG_UTF8 },
      ]),
    ).toBe("duplicate_name")
  })

  /** Info-ZIP Unicode Path (0x7075): readers that follow APPNOTE 4.6.9 show this name instead. */
  const unicodePath = (legacy: string, utf8: string) => {
    const name = Buffer.from(utf8, "utf8")
    const field = Buffer.alloc(4 + 5 + name.length)
    field.writeUInt16LE(0x7075, 0)
    field.writeUInt16LE(5 + name.length, 2)
    field.writeUInt8(1, 4)
    field.writeUInt32LE(crc32(Buffer.from(legacy, "utf8")), 5)
    name.copy(field, 9)
    return field
  }

  it("refuses a Unicode Path field that names another file than the entry's own name", async () => {
    expect(await refusal([{ name: "9001_s24_qp_12.pdf", data: "x", extra: unicodePath("9001_s24_qp_12.pdf", "9001_w24_qp_12.pdf") }])).toBe("malformed")
    expect(await refusal([{ name: "a.pdf", data: "x", local: { extra: unicodePath("a.pdf", "b.pdf") } }])).toBe("malformed")
    expect(await refusal([{ name: "a.pdf", data: "x", extra: Buffer.from([0x75, 0x70, 2, 0, 1, 0]) }])).toBe("malformed")
  })

  it("accepts a Unicode Path field that agrees with the name", async () => {
    expect(await readAll([{ name: "é.pdf", data: "x", flags: FLAG_UTF8, extra: unicodePath("é.pdf", "é.pdf") }])).toEqual([["é.pdf", "x"]])
  })

  it("hands each file out under its own name, keeping the path it had in the archive", async () => {
    const names: [string, string][] = []
    for await (const file of readZipEntries(asFile(buildZip([{ name: "original/notes.pdf", data: "a" }, { name: "corrected/notes.pdf", data: "b" }])), ZIP_LIMITS)) {
      expect(file).toBeInstanceOf(ZipMember)
      names.push([file.name, file.path])
    }
    expect(names).toEqual([["notes.pdf", "original/notes.pdf"], ["notes.pdf", "corrected/notes.pdf"]])
  })

  it("refuses symlinks, other special files and directories holding data", async () => {
    expect(await refusal([{ name: "a.pdf", data: "/etc/passwd", mode: 0o120777 }])).toBe("special_file")
    expect(await refusal([{ name: "a.pdf", mode: 0o10644 }])).toBe("special_file")
    expect(await refusal([{ name: "__MACOSX/a", data: "/etc", mode: 0o120777 }])).toBe("special_file")
    expect(await refusal([{ name: "maths/", data: "hidden" }])).toBe("special_file")
    expect(await refusal([{ name: "maths", data: "hidden", mode: 0o40755 }])).toBe("special_file")
  })

  // A nested archive is handed out like any file, never opened; the caller sees it is one and keeps it back.
  it.each(["a.zip", "a.ZIP", "a.7z", "a.rar", "a.tar", "a.tar.gz", "a.tgz", "a.jar"])(
    "hands out the nested archive %s unopened, beside the other files",
    async (name) => {
      const out = await readAll([{ name, data: "x" }, { name: "b.pdf", data: "y" }])
      expect(out).toEqual([[name, "x"], ["b.pdf", "y"]])
      expect(await isArchive(new File(["x"], name))).toBe(true)
    },
  )

  it.each([
    ["ZIP", buildZip([{ name: "x", data: "x" }])],
    ["empty ZIP", buildZip([])],
    ["gzip", Buffer.from([0x1f, 0x8b, 8, 0])],
    ["7z", Buffer.from([0x37, 0x7a, 0xbc, 0xaf, 0x27, 0x1c])],
    ["RAR", Buffer.from("Rar!\x1a\x07\x00", "latin1")],
    ["xz", Buffer.from([0xfd, 0x37, 0x7a, 0x58, 0x5a, 0])],
    ["zstd", Buffer.from([0x28, 0xb5, 0x2f, 0xfd])],
    ["bzip2", Buffer.from("BZh91AY&SY", "latin1")],
    ["tar", Buffer.concat([Buffer.alloc(257), Buffer.from("ustar")])],
  ])("hands out a nested %s renamed to .pdf, and knows it is an archive", async (_label, data) => {
    const files: File[] = []
    for await (const file of readZipEntries(asFile(buildZip([{ name: "a.pdf", data, method: 0 }])), ZIP_LIMITS)) files.push(file)
    expect(files.map((file) => file.name)).toEqual(["a.pdf"])
    expect(await isArchive(files[0])).toBe(true)
  })

  it("does not take a plain PDF for an archive", async () => {
    expect(await isArchive(new File(["%PDF-1.7 sample"], "a.pdf"))).toBe(false)
    expect(await isArchive(new File([], "a.pdf"))).toBe(false)
  })

  it("refuses two records sharing one local header before yielding any", async () => {
    const data = "shared"
    const seen: string[] = []
    const bytes = buildZip([
      { name: "a.pdf", data },
      { name: "a.pdf", data, localOffsetOf: 0 },
    ])
    // Duplicate names are refused earlier, so the second record takes another.
    const second = bytes.lastIndexOf("a.pdf")
    bytes.write("b.pdf", second)
    await expect(async () => {
      for await (const file of readZipEntries(asFile(bytes), ZIP_LIMITS)) seen.push(file.name)
    }).rejects.toMatchObject({ code: "header_mismatch" })
    expect(seen).toEqual([])
  })

  it("refuses an entry whose data runs into the next one", async () => {
    // A stored entry that claims the whole of the next local header as its body.
    const inner = buildZip([{ name: "b.pdf", data: "inner", method: 0 }])
    const innerLocal = inner.subarray(0, 30 + "b.pdf".length + "inner".length)
    const bytes = buildZip([
      { name: "a.pdf", data: innerLocal, method: 0 },
      { name: "b.pdf", data: "inner", method: 0 },
    ])
    const centralB = bytes.lastIndexOf("b.pdf") - 46
    bytes.writeUInt32LE(30 + "a.pdf".length, centralB + 42)
    expect(await refusal(bytes)).toBe("overlap")
  })

  it("refuses an entry that runs into the directory", async () => {
    expect(await refusal([{ name: "a.pdf", data: "x", method: 0, size: 60, compressedSize: 60 }])).toBe("overlap")
  })

  it.each([
    ["name", { name: "b.pdf" }],
    ["method", { method: 0 }],
    ["flags", { flags: FLAG_UTF8 }],
    ["CRC", { crc: 1 }],
    ["size", { size: 2 }],
    ["compressed size", { compressedSize: 2 }],
  ])("refuses a local header with another %s", async (_label, local) => {
    expect(await refusal([{ name: "a.pdf", data: "hello", local }])).toBe("header_mismatch")
  })

  it("refuses a missing local header and a lying data descriptor", async () => {
    const bytes = buildZip([{ name: "a.pdf", data: "hello" }])
    bytes.writeUInt32LE(0, 0)
    expect(await refusal(bytes)).toBe("header_mismatch")
    for (const descriptor of ["signed", "bare"] as const) {
      expect(await refusal([{ name: "a.pdf", data: "hello", descriptor, descriptorCrc: 1 }])).toBe("header_mismatch")
    }
    expect(
      await refusal([{ name: "a.pdf", data: "hello", descriptor: "signed", local: { size: 4 } }]),
    ).toBe("header_mismatch")
  })

  it("refuses a CRC mismatch, stored or deflated", async () => {
    for (const method of [0, 8]) {
      expect(await refusal([{ name: "a.pdf", data: "hello", method, crc: 1 }])).toBe("corrupt")
    }
  })

  it("refuses truncated, broken or padded deflate data", async () => {
    const whole = deflateRawSync(noise(1000))
    const data = noise(1000)
    expect(await refusal([{ name: "a.pdf", data, raw: whole.subarray(0, 500) }])).toBe("corrupt")
    expect(await refusal([{ name: "a.pdf", data, raw: Buffer.alloc(50, 0xff) }])).toBe("corrupt")
    expect(await refusal([{ name: "a.pdf", data, raw: Buffer.concat([whole, Buffer.from("tail")]) }])).toBe("corrupt")
  })

  it("refuses real output that differs from the declared size", async () => {
    expect(await refusal([{ name: "a.pdf", data: "hello", size: 4 }])).toBe("corrupt")
    expect(await refusal([{ name: "a.pdf", data: "hello", size: 6 }])).toBe("corrupt")
    expect(await refusal([{ name: "a.pdf", data: "hello", method: 0, size: 4 }])).toBe("corrupt")
  })

  it("stops a lying entry at the limit instead of inflating it", async () => {
    const data = noise(4_000_000)
    const bytes = buildZip([{ name: "a.pdf", data, size: 10 }])
    const file = new WatchedFile([new Uint8Array(bytes)], "papers.zip")
    const run = readZipEntries(file, ZIP_LIMITS).next()
    await expect(run).rejects.toMatchObject({ code: "corrupt" })
    expect(file.bytesReadWithin(35, 35 + deflateRawSync(data).length)).toBeLessThan(400_000)
  })

  it("stops a bomb with an honest size at the ratio, before inflating all of it", async () => {
    const data = Buffer.alloc(50_000_000)
    const bytes = buildZip([{ name: "a.pdf", data }])
    expect(await refusal(bytes)).toBe("too_compressed")
    // The same bytes with a small declared size are caught by the real output.
    expect(await refusal([{ name: "a.pdf", data, size: 1000 }])).toBe("corrupt")
  })

  it("counts the ratio on real output", async () => {
    const data = Buffer.alloc(5000)
    const ratio = data.length / deflateRawSync(data).length
    expect(await readAll([{ name: "a.pdf", data }], { maxRatio: Math.ceil(ratio) })).toHaveLength(1)
    expect(await refusal([{ name: "a.pdf", data }], { maxRatio: Math.floor(ratio) - 1 })).toBe("too_compressed")
  })

  it("limits entries, counting the skipped ones", async () => {
    const entries = ["a.pdf", "b/", "__MACOSX/c"].map((name) => ({ name, method: 0 }))
    expect(await readAll(entries, { maxEntries: 3 })).toHaveLength(1)
    expect(await refusal(entries, { maxEntries: 2 })).toBe("too_many_entries")
  })

  it("limits the directory before reading it", async () => {
    const bytes = buildZip([{ name: "a.pdf", data: "x" }])
    const size = 46 + "a.pdf".length
    expect(await readAll(bytes, { maxDirectoryBytes: size })).toHaveLength(1)
    expect(await refusal(bytes, { maxDirectoryBytes: size - 1 })).toBe("directory_too_large")
  })

  it("limits one entry", async () => {
    expect(await readAll([{ name: "a.pdf", data: "12345" }], { maxEntryBytes: 5 })).toHaveLength(1)
    expect(await refusal([{ name: "a.pdf", data: "123456" }], { maxEntryBytes: 5 })).toBe("too_large")
  })

  it("limits all entries together", async () => {
    const entries = [
      { name: "a.pdf", data: "12345" },
      { name: "b.pdf", data: "12345" },
    ]
    expect(await readAll(entries, { maxTotalBytes: 10 })).toHaveLength(2)
    expect(await refusal(entries, { maxTotalBytes: 9 })).toBe("too_large")
  })

  it("reads no further entry once the consumer stops", async () => {
    const bytes = buildZip([
      { name: "a.pdf", data: "first", method: 0 },
      { name: "b.pdf", data: noise(300_000), method: 0 },
    ])
    const file = new WatchedFile([new Uint8Array(bytes)], "papers.zip")
    for await (const entry of readZipEntries(file, ZIP_LIMITS)) {
      expect(entry.name).toBe("a.pdf")
      break
    }
    const bodyB = bytes.indexOf("b.pdf") + "b.pdf".length
    // The end record is searched for in the last 64 KiB, so look before that.
    expect(file.bytesReadWithin(bodyB, bodyB + 200_000)).toBe(0)
  })

  it("reads nothing until the consumer asks", () => {
    const file = new WatchedFile([new Uint8Array(buildZip([{ name: "a.pdf" }]))], "papers.zip")
    readZipEntries(file, ZIP_LIMITS)
    expect(file.ranges).toEqual([])
  })
})
