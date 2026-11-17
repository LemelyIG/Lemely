import { cn } from "@/lib/utils"

/** A small coloured dot; `tone` is a background utility class such as `bg-grade-a`. Decorative: the name always follows it. */
export function SubjectDot({ tone, className }: { tone: string; className?: string }) {
  return <i aria-hidden="true" className={cn("inline-block size-2 flex-none rounded-full", tone, className)} />
}
