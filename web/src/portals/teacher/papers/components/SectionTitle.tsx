/* Hallmark · pre-emit critique: P4 H4 E3 S3 R4 V4 */

/** Section heading (mock .h3): 800 18px with an optional Mono hint beside it, never above it. */
export function SectionTitle({ title, hint, as: Tag = "h2" }: { title: string; hint?: string; as?: "h2" | "h3" }) {
  return (
    <Tag className="flex flex-wrap items-baseline gap-x-2.5 text-[18px] font-extrabold tracking-[-0.01em] text-on-surface">
      {title}
      {hint ? <small className="font-mono text-[12px] font-semibold tabular-nums text-on-surface-variant">{hint}</small> : null}
    </Tag>
  )
}
