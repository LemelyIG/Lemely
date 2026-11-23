/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { DeviceMobile, FileArrowUp } from "@phosphor-icons/react"
import { useNavigate } from "react-router-dom"
import { Walkthrough } from "@/components/redesign"
import { Button } from "@/components/ui/button"
import { initials } from "../../papers/papersViewModel"

/** A student with no marked paper yet (frame Z_student_empty): what appears once one is marked, and two ways to get one. */
export function StudentFirstRun({ name }: { name: string }) {
  const navigate = useNavigate()
  const first = name.split(/\s+/)[0] ?? name
  return (
    <section
      aria-labelledby="student-first-run"
      className="grid max-w-[820px] gap-[22px] rounded-[28px] bg-surface-container-lowest p-7 shadow-[inset_0_0_0_1px_var(--color-outline-variant)] max-md:gap-4 max-md:p-5"
    >
      <div className="flex items-center gap-4">
        <span aria-hidden="true" className="grid size-14 flex-none place-items-center rounded-full bg-primary-container text-[20px] font-extrabold text-primary">
          {initials(name)}
        </span>
        <div>
          <h2 id="student-first-run" className="font-display text-[28px] leading-[1.15] font-extrabold tracking-[-0.03em] text-balance text-primary max-md:text-[22px]">
            No marked papers for {first} yet
          </h2>
          <p className="mt-1 max-w-[46ch] text-on-surface-variant">Their grade, trend and weak topics appear here once a paper is marked.</p>
        </div>
      </div>
      <Walkthrough
        steps={[
          { icon: FileArrowUp, title: `Mark a paper ${first} sat`, body: "From a class set, or upload their paper on its own." },
          { icon: DeviceMobile, title: `Or let ${first} upload their own`, body: "Students can scan practice papers from their phone." },
        ]}
      />
      <div className="flex gap-2.5">
        <Button variant="primary" onClick={() => navigate("/teacher/grading")}>
          Mark papers
        </Button>
      </div>
    </section>
  )
}
