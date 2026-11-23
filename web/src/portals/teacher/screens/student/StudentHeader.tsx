/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Link } from "react-router-dom"
import { buttonVariants } from "@/components/ui/button"
import { PageHeading } from "@/components/ui/page-heading"
import { cn } from "@/lib/utils"
import { initials } from "../../papers/papersViewModel"

/** Avatar, the student's name as the page's h1, subjects and last activity, and Assign practice (frame SDH). */
export function StudentHeader({ name, sub, showAssign }: { name: string; sub: string; showAssign: boolean }) {
  return (
    <header className="flex items-center gap-4 pb-3">
      <span
        aria-hidden="true"
        className="grid size-14 flex-none place-items-center rounded-full bg-primary-container text-[20px] font-extrabold text-primary max-md:size-11 max-md:text-[16px]"
      >
        {initials(name)}
      </span>
      <div className="min-w-0 flex-1">
        <PageHeading
          repeatsTitle={false}
          className="text-[21px] leading-[1.2] font-extrabold md:text-[32px] md:leading-[1.1] md:tracking-[-0.02em]"
        >
          {name}
        </PageHeading>
        <div className="mt-1 font-mono text-[12px] font-semibold text-on-surface-variant md:text-[12.5px]">{sub}</div>
      </div>
      {showAssign ? (
        <Link to="/teacher/quizzes?new=1" className={cn(buttonVariants({ variant: "primary" }), "max-md:hidden")}>
          Assign practice
        </Link>
      ) : null}
    </header>
  )
}
