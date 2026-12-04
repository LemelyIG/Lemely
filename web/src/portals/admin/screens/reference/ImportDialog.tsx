/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { FileDrop } from "@/components/ui/file-drop"
import { useToast } from "@/components/ui/toast"
import { activeEnv } from "@/lib/adminEnv"
import { referenceErrorCode, type DatasetId, type ImportFile, type ImportPreview, type Issue } from "@/lib/adminReference"
import { importIn, importProblem } from "./draftModel"
import { DATASET_LABEL, EXPORT_FORMATS } from "./referenceModel"
import { SheetFrame } from "./SheetFrame"

const SHOWN_ISSUES = 50

function issueText({ row, field, message }: Issue): string {
  return [row === null ? null : `Row ${row}`, field, message].filter(Boolean).join(": ")
}

/** A file the console exported, read back in: checked first, then made into drafts. */
export function ImportDialog({ dataset, onClose }: { dataset: DatasetId; onClose: () => void }) {
  const client = useQueryClient()
  const { toast } = useToast()
  const [env] = useState(activeEnv)
  const [file, setFile] = useState<File | null>(null)
  const [checked, setChecked] = useState<{ body: ImportFile; preview: ImportPreview } | null>(null)
  const formats = EXPORT_FORMATS[dataset]
  const check = useMutation({
    mutationFn: async (chosen: File) => {
      const format = chosen.name.toLowerCase().endsWith(".csv") ? "csv" : "json"
      if (!formats.includes(format)) throw new Error("format")
      const body: ImportFile = { format, content: await chosen.text() }
      return { body, preview: await importIn(env, dataset, body) }
    },
    onSuccess: setChecked,
  })
  const commit = useMutation({
    mutationFn: (done: { body: ImportFile; preview: ImportPreview }) => importIn(env, dataset, done.body, done.preview.previewSha256),
    onSuccess: ({ created }) => {
      void client.invalidateQueries({ queryKey: ["admin", "reference"] })
      toast({ title: created === 1 ? "1 draft made" : `${created} drafts made`, description: "Nothing is live until they're reviewed and published." })
      onClose()
    },
    onError: (err) => {
      if (referenceErrorCode(err) === "preview_stale") setChecked(null)
    },
  })

  const preview = checked?.preview
  const errors = preview?.issues.filter((issue) => issue.level === "error") ?? []
  const changes = preview ? preview.counts.added + preview.counts.changed : 0
  const refused = check.isError
    ? check.error instanceof Error && check.error.message === "format"
      ? { message: `Choose a ${formats.map((format) => format.toUpperCase()).join(" or ")} file.`, issues: [] }
      : importProblem(check.error)
    : commit.isError
      ? importProblem(commit.error)
      : null
  const busy = check.isPending || commit.isPending

  return (
    <SheetFrame
      open
      onClose={() => !busy && onClose()}
      closeLabel="Close the import"
      note={DATASET_LABEL[dataset]}
      title="Import file"
      description={`Read a ${formats.map((format) => format.toUpperCase()).join(" or ")} file exported from this dataset back into staging as drafts. It's checked before anything is made.`}
      footer={
        file ? (
          // One next step at a time: check the file, then make its drafts.
          <Button
            variant="primary"
            className="self-start"
            loading={preview ? commit.isPending : check.isPending}
            disabled={preview ? errors.length > 0 || changes === 0 || check.isPending : false}
            onClick={() => (checked ? commit.mutate(checked) : check.mutate(file))}
          >
            {!preview ? "Check the file" : changes === 1 ? "Make 1 draft" : `Make ${changes} drafts`}
          </Button>
        ) : undefined
      }
    >
      <FileDrop
        label="File to import"
        accept={formats.map((format) => (format === "csv" ? ".csv,text/csv" : ".json,application/json")).join(",")}
        file={file}
        onFileChange={(next) => {
          setFile(next)
          setChecked(null)
          check.reset()
          commit.reset()
        }}
        busy={busy}
        error={refused?.message ?? null}
      />
      {refused && refused.issues.length > 0 ? (
        <div role="alert">
          <ul className="m-0 flex list-disc flex-col gap-1 ps-5 text-body-sm text-error">
            {refused.issues.slice(0, SHOWN_ISSUES).map((issue, index) => (
              <li key={index}>{issue}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {preview ? (
        <section aria-label="What the file would change" className="flex flex-col gap-3">
          <dl className="m-0 grid grid-cols-3 gap-2">
            {(
              [
                ["Added", preview.counts.added],
                ["Changed", preview.counts.changed],
                ["Unchanged", preview.counts.unchanged],
              ] as const
            ).map(([label, value]) => (
              <div key={label} className="flex flex-col-reverse rounded-inner bg-surface-container px-3.5 py-3">
                <dt className="text-dense-sm text-on-surface-variant">{label}</dt>
                <dd className="m-0 font-mono text-[20px] font-extrabold tabular-nums text-on-surface">{value}</dd>
              </div>
            ))}
          </dl>
          {preview.issues.length > 0 ? (
            <div role={errors.length > 0 ? "alert" : "status"} className="flex flex-col gap-2 text-body-sm">
              <p className="m-0 font-semibold text-on-surface">
                {errors.length > 0 ? "Fix these in the file, then choose it again:" : "Worth a look before you go on:"}
              </p>
              <ul className="m-0 flex list-disc flex-col gap-1 ps-5 text-on-surface-variant">
                {preview.issues.slice(0, SHOWN_ISSUES).map((issue, index) => (
                  <li key={index} className={issue.level === "error" ? "text-error" : undefined}>
                    {issueText(issue)}
                  </li>
                ))}
              </ul>
              {preview.issues.length > SHOWN_ISSUES ? <p className="m-0 text-on-surface-variant">And {preview.issues.length - SHOWN_ISSUES} more.</p> : null}
            </div>
          ) : changes === 0 ? (
            <p className="m-0 text-body-sm text-on-surface-variant">This file matches staging already, so there's nothing to make.</p>
          ) : null}
        </section>
      ) : null}
    </SheetFrame>
  )
}
