/* Hallmark · pre-emit critique: P3 H4 E4 S3 R5 V3 */
import type { Ref } from "react"
import { Export } from "@phosphor-icons/react"
import { PageHeading } from "@/components/ui/page-heading"

/* Mock `.top`: the title and the mono paper line, with the share control at the end. The back
   control belongs to the shell's top bar, so it is not drawn here. */
export function ResultTitleRow({ title, meta, onShare, headingRef }: { title: string; meta: string; onShare?: () => void; headingRef?: Ref<HTMLHeadingElement> }) {
  return (
    <div className="flex items-center gap-2.5">
      <div className="grid min-w-0 flex-1 gap-px">
        {/* The subject, not the shell's "Paper result" title, so it stays visible on the native frame too. */}
        <PageHeading ref={headingRef} tabIndex={-1} repeatsTitle={false} className="s1-title truncate text-on-surface">{title}</PageHeading>
        {meta ? <span className="s1-meta truncate text-on-surface-variant">{meta}</span> : null}
      </div>
      {onShare ? (
        <button type="button" data-print="hide" aria-label="Share result" onClick={onShare} className="s1-ic">
          <Export size={20} weight="bold" aria-hidden />
        </button>
      ) : null}
    </div>
  )
}
