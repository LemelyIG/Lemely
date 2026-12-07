/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Link } from "react-router-dom"
import { Binny } from "@/components/redesign"
import { buttonVariants } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { links } from "./subjectModel"
import "./subject.css"

/** An enrolled subject Lemely no longer offers: papers stay readable elsewhere, nothing new can start here. */
export function SubjectRetired({ name, code, hasPapers = false }: { name: string; code?: string; hasPapers?: boolean }) {
  return (
    <div className="sj-err">
      <Binny mood="sad" size={96} motion="idle" aria-hidden={true} />
      <h2>No longer offered</h2>
      <p>{name} is not available on Lemely any more, so new work cannot be started here.</p>
      {hasPapers && code ? (
        <Link to={`/student/subject/${encodeURIComponent(code)}/papers`} className={cn(buttonVariants({ variant: "secondary", size: "lg" }), "sj-go")}>
          See your past papers
        </Link>
      ) : null}
      <Link to={links.home} className={cn(buttonVariants({ variant: "primary", size: "lg" }), "sj-go")}>
        Back to Home
      </Link>
    </div>
  )
}
