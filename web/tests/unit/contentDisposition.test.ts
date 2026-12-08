import { describe, expect, it } from "vitest"
import { filenameFromDisposition } from "@/lib/contentDisposition"

describe("filenameFromDisposition", () => {
  it("reads a quoted name, as the marking PDF route sends it", () => {
    expect(filenameFromDisposition('attachment; filename="0580-42-scan.pdf"')).toBe("0580-42-scan.pdf")
  })

  it("reads an unquoted name and ignores case and spacing", () => {
    expect(filenameFromDisposition("attachment;FileName=scan.pdf")).toBe("scan.pdf")
    expect(filenameFromDisposition("attachment ;  filename =  scan.pdf ; size=4")).toBe("scan.pdf")
  })

  it("prefers the encoded name over the plain one", () => {
    expect(filenameFromDisposition("attachment; filename=\"scan.pdf\"; filename*=UTF-8''pap%C3%A9r.pdf")).toBe("papér.pdf")
  })

  it("falls back to the plain name when the encoded one cannot be read", () => {
    expect(filenameFromDisposition("attachment; filename=\"scan.pdf\"; filename*=UTF-8''%E0%A4%A")).toBe("scan.pdf")
    expect(filenameFromDisposition("attachment; filename=\"scan.pdf\"; filename*=KOI8-R''x.pdf")).toBe("scan.pdf")
  })

  it("never returns a path", () => {
    expect(filenameFromDisposition('attachment; filename="../../etc/passwd"')).toBe("passwd")
    expect(filenameFromDisposition('attachment; filename="C:\\\\scans\\\\a.pdf"')).toBe("a.pdf")
    expect(filenameFromDisposition("attachment; filename*=UTF-8''..%2F..%2Fx.pdf")).toBe("x.pdf")
  })

  it("returns null when there is no usable name", () => {
    expect(filenameFromDisposition(null)).toBeNull()
    expect(filenameFromDisposition(undefined)).toBeNull()
    expect(filenameFromDisposition("")).toBeNull()
    expect(filenameFromDisposition("inline")).toBeNull()
    expect(filenameFromDisposition('attachment; filename=""')).toBeNull()
    expect(filenameFromDisposition('attachment; filename=".."')).toBeNull()
    expect(filenameFromDisposition('attachment; filename="a/"')).toBeNull()
  })

  it("drops control characters", () => {
    expect(filenameFromDisposition('attachment; filename="a\u0000b.pdf"')).toBe("ab.pdf")
  })
})
