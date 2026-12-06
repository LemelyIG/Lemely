import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { stripComments } from "./support/jsxSource"

/*
 * MarkPapers is not mountable under this suite's DOM-less Node environment (`vitest.config.ts`, D3.20), so
 * the lines that connect the tested helpers to the screen are pinned as text. Removing one of them leaves
 * the helpers green and the screen broken, which is what these gates catch. The logic behind each line is
 * tested in `sendSession.test.ts`, `bulkUploadViewModel.test.ts`, `batchSheet.test.ts` and `releaseRefusal.test.ts`.
 */

const source = stripComments(
  readFileSync(join(import.meta.dirname, "..", "..", "src", "portals", "teacher", "screens", "upload", "MarkPapers.tsx"), "utf8"),
)
const flat = source.replace(/\s+/g, " ")

describe("MarkPapers: Release is held while files go up", () => {
  it("sends every upload through sendBatchFiles, which stamps the batch on the entries", () => {
    expect(flat).toContain("await sendBatchFiles({")
    expect(flat).not.toContain("runBulkUpload(")
    expect(flat).toContain("state: { setReceived, setFailedRows }")
  })

  it("derives the batches being sent from the received files", () => {
    expect(flat).toContain("const sending = useMemo(() => batchesBeingSent(received), [received])")
  })

  it("holds Release on the recent rows, in the batch sheet and on the confirm", () => {
    expect(flat).toContain("holdRelease(recentRowFromUpload(u), sending)")
    expect(flat).toContain("releaseHeld={isReleaseHeld(batchSheet, sending)}")
    expect(flat).toContain("blocked={confirmBatch.isPending || isReleaseHeld(confirmId, sending)}")
  })
})

describe("MarkPapers: leaving and double sends", () => {
  it("keeps reload protection while failed files wait for a retry", () => {
    expect(flat).toContain("const unsent = hasUnsentWork({ pages: capture.pages.length, received, failedRows })")
  })

  it("sends a scan once: a second tap while the first is assembling or uploading does nothing, and the review is locked", () => {
    expect(flat).toContain("if (sendingPagesRef.current) return")
    expect(flat).toMatch(/<PagesReview\b[^>]*pending=\{sendingPages\}/)
  })
})

describe("MarkPapers: release and its errors", () => {
  it("shows the release error line from the release mutation, so a 409 is not silent", () => {
    const sheet = flat.match(/<ReleaseConfirmSheet\b.*?\/>/)?.[0]
    expect(sheet).toContain("error={release.isError ? releaseErrorCopy(release.error) : null}")
    expect(flat).toContain("const release = useReleaseBatch()")
  })

  it("sends a released row's Try again (show_batch) to a release of its batch", () => {
    expect(flat).toContain('case "show_batch": return row.batchId ? tryShowBatchAgain(row.batchId) : undefined')
    expect(flat).toContain("const showBatch = useReleaseBatch()")
    expect(flat).toMatch(/function tryShowBatchAgain\(batchId: string\) \{ showBatch\.mutate\(batchId,/)
  })

  it("opens the confirm for a row's Release from the row's own batch", () => {
    expect(flat).toContain('case "release": return row.batchId ? setConfirmId(row.batchId) : undefined')
  })
})
