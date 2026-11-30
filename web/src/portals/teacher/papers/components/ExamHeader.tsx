/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CaretLeft, DownloadSimple } from "@phosphor-icons/react"
import { useId, useState } from "react"
import { Link } from "react-router-dom"
import { Button } from "@/components/ui/button"
import { PageHeading } from "@/components/ui/page-heading"
import { useToast } from "@/components/ui/toast"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { downloadExamMarks, marksFileName } from "@/lib/classExamApi"
import type { ClassExam } from "@/lib/classExamTypes"

const SEG_ITEM =
  "rounded-row px-3 py-1.5 text-dense font-bold text-on-surface-variant min-h-11 md:min-h-0 data-[state=on]:bg-surface-container-lowest data-[state=on]:text-primary data-[state=on]:shadow-xs motion-safe:transition-colors disabled:opacity-45 disabled:cursor-not-allowed"

/**
 * The exam screen's header (mock HDX): the way back to the class, the paper's name, a mono line of
 * code, session and counts, the Summary and Heatmap switch, and Download marks. The way back is a link
 * at md and up; below md it is the app bar's back (the trail resolves `classes/:id/papers/:key`, so it
 * leads to the class's papers) and the link hides here. The switch gives way to a Questions and Students
 * tab on the phone, so it hides there too, and Download marks becomes a labelled icon.
 *
 * The Summary and Heatmap switch draws only when `viewSwitch` is given; ExamScreen passes it, driven by the
 * `view` param. Heatmap is disabled, with the reason in visible text, until the exam has enough papers.
 */
export function ExamHeader({
  exam,
  viewSwitch,
}: {
  exam: ClassExam
  viewSwitch?: { view: "summary" | "heatmap"; onView: (v: "summary" | "heatmap") => void }
}) {
  const { toast } = useToast()
  const heatmapHintId = useId()
  const [busy, setBusy] = useState(false)
  const download = async () => {
    setBusy(true)
    try {
      await downloadExamMarks(exam.classId, exam.examKey, marksFileName(exam.className, exam.code, exam.session))
    } catch {
      toast({ variant: "error", title: "Couldn’t download the marks", description: "Try again." })
    } finally {
      setBusy(false)
    }
  }
  const sub = [exam.code, exam.session, `${exam.paperCount} ${exam.paperCount === 1 ? "paper" : "papers"}`, exam.unsharedCount ? `${exam.unsharedCount} unshared` : null]
    .filter(Boolean)
    .join(" · ")
  return (
    <header className="flex flex-wrap items-end gap-4 pb-2.5">
      <div className="min-w-0 flex-1">
        <Link
          to={`/teacher/classes/${exam.classId}/papers`}
          className="mb-1.5 inline-flex min-h-11 items-center gap-1.5 text-dense font-semibold text-primary pointer-coarse:min-w-11 max-md:hidden"
        >
          <CaretLeft aria-hidden /> {exam.className}
        </Link>
        <PageHeading
          repeatsTitle={false}
          className="text-xl leading-[1.2] font-extrabold md:text-3xl md:leading-[1.1] md:tracking-[-0.02em]"
        >
          {exam.title}
        </PageHeading>
        <div className="mt-1 font-mono text-xs font-semibold text-on-surface-variant md:text-dense-sm">{sub}</div>
      </div>
      {viewSwitch ? (
        <div className="grid justify-items-end gap-1 max-md:hidden">
          <ToggleGroup
            type="single"
            value={viewSwitch.view}
            onValueChange={(v) => v && viewSwitch.onView(v as "summary" | "heatmap")}
            aria-label="Exam view"
            className="inline-flex rounded-xl bg-surface-container p-[3px]"
          >
            <ToggleGroupItem value="summary" className={SEG_ITEM}>
              Summary
            </ToggleGroupItem>
            <ToggleGroupItem
              value="heatmap"
              className={SEG_ITEM}
              disabled={!exam.heatmapReady}
              aria-describedby={exam.heatmapReady ? undefined : heatmapHintId}
            >
              Heatmap
            </ToggleGroupItem>
          </ToggleGroup>
          {exam.heatmapReady ? null : (
            <p id={heatmapHintId} className="text-xs font-semibold text-on-surface-variant">
              {`Heatmap shows once ${exam.heatmapMinPapers} papers are marked`}
            </p>
          )}
        </div>
      ) : null}
      <Button
        variant="secondary"
        className="border-0 bg-primary-container text-on-primary-container max-md:hidden"
        loading={busy}
        onClick={() => void download()}
      >
        Download marks
      </Button>
      <button
        type="button"
        aria-label="Download marks"
        disabled={busy}
        onClick={() => void download()}
        className="grid size-11 place-items-center rounded-button bg-primary-container text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-45 md:hidden"
      >
        <DownloadSimple aria-hidden />
      </button>
    </header>
  )
}
