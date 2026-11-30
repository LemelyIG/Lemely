/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useRef } from "react"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import { useCameraAllowed } from "@/lib/scan/entryMode"
import { IMAGE_ACCEPT, SCAN_ACCEPT, SCHEME_ACCEPT } from "@/lib/scanAccept"
import { InlineAlert } from "./InlineAlert"
import { Icon } from "./scanIcons"

const OPTION = "grid min-h-16 w-full grid-cols-[44px_1fr] items-center gap-3 rounded-2xl px-2 py-2.5 text-start text-on-surface transition-colors hover:bg-surface-container-low active:bg-surface-container"
const HINT = "text-dense-lg text-on-surface-variant"

/** The sheet title: a phone is named, a desktop is not told it is one. */
export function uploadSheetTitle(touch: boolean): string {
  return touch ? "Add from your phone" : "Add pages"
}

/** "Add from your phone": photos, one PDF, or a mark scheme. The parent owns the mixed-files refusal. */
export function UploadSheet({ open, onOpenChange, role, onPhotos, onPdf, onScheme, schemeName, error }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  role: "student" | "teacher"
  onPhotos: (files: File[]) => void
  onPdf: (file: File) => void
  onScheme: (file: File) => void
  schemeName: string | null
  error: string | null
}) {
  const photos = useRef<HTMLInputElement>(null)
  const pdf = useRef<HTMLInputElement>(null)
  const scheme = useRef<HTMLInputElement>(null)
  const touch = useCameraAllowed()
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="bottom" className="mx-auto rounded-t-sheet sm:max-w-[520px] px-3 pb-[calc(28px+env(safe-area-inset-bottom))] pt-2.5">
        <SheetTitle className="px-2 pb-1.5 text-xl font-extrabold">{uploadSheetTitle(touch)}</SheetTitle>
        <SheetDescription className="sr-only">Choose photos, a PDF file or your own mark scheme.</SheetDescription>
        <button type="button" className={OPTION} onClick={() => photos.current?.click()}>
          <span className="grid size-11 place-items-center rounded-button bg-primary-container text-primary"><Icon.Photos /></span>
          <span><b className="block text-base font-bold">Photos</b><span className={HINT}>Pick every page in order. We join them into one PDF.</span></span>
        </button>
        <button type="button" className={OPTION} onClick={() => pdf.current?.click()}>
          <span className="grid size-11 place-items-center rounded-button bg-primary-container text-primary"><Icon.Pdf /></span>
          <span><b className="block text-base font-bold">PDF file</b><span className={HINT}>One paper per file.</span></span>
        </button>
        <button type="button" className={OPTION} onClick={() => scheme.current?.click()}>
          <span className={`grid size-11 place-items-center rounded-button ${schemeName ? "bg-primary-container text-primary" : "bg-surface-container text-on-surface-variant"}`}><Icon.PdfCheck /></span>
          <span>
            <b className="block text-base font-bold">Your own mark scheme</b>
            <span className={HINT}>
              {schemeName ?? (role === "student" ? "Optional. Without it we use the official one." : "Add one when Lemely has none for this paper.")}
            </span>
          </span>
        </button>
        {error ? <div className="mx-1 mt-2"><InlineAlert>{error}</InlineAlert></div> : null}
        <input ref={photos} type="file" accept={IMAGE_ACCEPT} multiple hidden onChange={(e) => { const f = [...(e.target.files ?? [])]; e.target.value = ""; if (f.length) onPhotos(f) }} />
        <input ref={pdf} type="file" accept={SCAN_ACCEPT} hidden onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) onPdf(f) }} />
        <input ref={scheme} type="file" accept={SCHEME_ACCEPT} hidden onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) onScheme(f) }} />
      </SheetContent>
    </Sheet>
  )
}
