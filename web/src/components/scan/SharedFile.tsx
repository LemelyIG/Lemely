/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { formatFileSize } from "@/components/ui/file-drop"
import { AppBar } from "./AppBar"
import { Icon } from "./scanIcons"
import { PAGE_HEIGHT, btnPrimary, btnTonal } from "./styles"

/** "Mark this paper?": a PDF shared into Lemely from another app, before the first page is checked. */
export function SharedFile({ file, onCheck, onCancel }: { file: File; onCheck: () => void; onCancel: () => void }) {
  return (
    <div className={`flex flex-col bg-surface tablet:mx-auto tablet:w-140 tablet:py-9 ${PAGE_HEIGHT}`}>
      <AppBar title="Mark this paper?" sub="Shared from Files" onBack={onCancel} backLabel="Close" closeIcon />
      <div className="flex flex-1 flex-col gap-4 px-4 pb-5 pt-1">
        <div className="grid min-w-0 grid-cols-[auto_1fr] items-center gap-3 rounded-tile bg-surface-container-lowest p-3.5 ring-1 ring-inset ring-outline-variant">
          <span className="grid size-11 place-items-center rounded-button bg-primary-container text-primary"><Icon.Pdf /></span>
          <div className="min-w-0">
            <b className="block truncate text-md font-bold">{file.name}</b>
            <span className="font-mono text-xs font-semibold text-on-surface-variant">{formatFileSize(file.size)}</span>
          </div>
        </div>
        <p className="text-md text-on-surface-variant">Pick the pages, then we find the paper and mark it.</p>
        <div className="mt-auto grid gap-2">
          <button type="button" className={btnPrimary} onClick={onCheck}>Check pages</button>
          <button type="button" className={btnTonal} onClick={onCancel}>Cancel</button>
        </div>
      </div>
    </div>
  )
}
