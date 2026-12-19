/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { FileDrop, formatFileSize } from "@/components/ui/file-drop"
import { Input } from "@/components/ui/input"
import { ProgressBar } from "@/components/ui/progress-bar"
import { useToast } from "@/components/ui/toast"
import { activeEnv } from "@/lib/adminEnv"
import type { JsonObject } from "@/lib/adminReference"
import { uploadCorpusFile } from "@/lib/corpusUpload"
import { addToPlan, closesAfterUpload, CORPUS_KINDS, EnvironmentMovedError, MOVED, needsChoice, parsePaperCode, planFiles, readyToUpload, sendable, notUploadedMessage, stoppedMessage, uploadFailureIssues, uploadFailureMessage, uploadPlanIn, uploadRetryable, typedPaper, withoutPaper, type PlanItem } from "./draftModel"
import { keyLabel } from "./referenceModel"
import { ReferenceMenu } from "./ReferenceMenu"
import { SheetFrame } from "./SheetFrame"
import { UnsavedConfirm } from "./UnsavedConfirm"
import { useUnsaved } from "./useUnsaved"

/** `failed` may go differently if sent again; `refused` would not, so it leaves the queue. */
export type ItemProgress =
  | { state: "sending"; sent: number; total: number }
  | { state: "done" }
  | { state: "failed"; message: string; issues?: readonly string[] }
  | { state: "refused"; message: string; issues?: readonly string[] }

const ACCEPT = ".pdf,.png,.jpg,.jpeg,.mp3,.csv,.zip"

function paperText(item: PlanItem): string {
  return item.paper === null ? "" : keyLabel(item.paper as unknown as JsonObject)
}

function PaperField({ item, disabled, onChange }: { item: PlanItem; disabled: boolean; onChange: (item: PlanItem) => void }) {
  const [editing, setEditing] = useState(needsChoice(item))
  const [text, setText] = useState("")
  const typedWrong = text.trim() !== "" && parsePaperCode(text) === null
  if (!editing) {
    return (
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-dense tabular-nums text-on-surface">{item.noPaper ? "No paper" : paperText(item)}</span>
        <Button variant="ghost" size="sm" disabled={disabled} onClick={() => setEditing(true)}>
          {item.noPaper ? "Add a paper" : "Change"}
          <span className="sr-only"> the paper for {item.label}</span>
        </Button>
      </div>
    )
  }
  return (
    <div className="flex flex-wrap items-start gap-2">
      <Input
        label={`Paper for ${item.label}`}
        aria-label={`Paper for ${item.label}`}
        labelClassName="sr-only"
        wrapperClassName="w-44 gap-0"
        className="min-h-9 py-1.5 font-mono pointer-coarse:min-h-11"
        placeholder="9702/42 s24"
        value={text}
        disabled={disabled}
        error={typedWrong ? "Type it like 9702/42 s24" : undefined}
        onChange={(event) => {
          setText(event.target.value)
          // Text that is not a paper leaves the file with none, so Confirm waits instead of sending the last good one.
          onChange(typedPaper(item, event.target.value))
        }}
        onBlur={() => {
          if (parsePaperCode(text) !== null) setEditing(false)
        }}
      />
      <Button
        variant="secondary"
        size="sm"
        aria-pressed={item.noPaper}
        disabled={disabled}
        onClick={() => {
          onChange(withoutPaper(item))
          setText("")
          setEditing(false)
        }}
      >
        No paper
      </Button>
    </div>
  )
}

function ProgressLine({ progress }: { progress: ItemProgress | undefined }) {
  if (progress === undefined) return null
  if (progress.state === "done") return <Chip tone="ok">Uploaded</Chip>
  if (progress.state === "failed" || progress.state === "refused") {
    return (
      <div role="alert" className="flex flex-wrap items-center gap-2">
        {progress.state === "refused" ? <Chip tone="err">Not saved</Chip> : null}
        <p className="m-0 text-body-sm text-error">{progress.message}</p>
        {progress.issues && progress.issues.length > 0 ? (
          <ul className="m-0 w-full list-disc ps-5 text-body-sm text-on-surface">
            {progress.issues.map((issue, index) => (
              <li key={index}>{issue}</li>
            ))}
          </ul>
        ) : null}
      </div>
    )
  }
  const pct = progress.total === 0 ? 0 : Math.floor((progress.sent / progress.total) * 100)
  return (
    <div className="flex items-center gap-2">
      <ProgressBar className="flex-1" value={pct} ariaLabel="Upload progress" />
      <span className="font-mono text-dense-sm tabular-nums text-on-surface-variant">{pct}%</span>
    </div>
  )
}

interface PlanListProps {
  items: readonly PlanItem[]
  progress: Readonly<Record<string, ItemProgress>>
  disabled: boolean
  onChange: (item: PlanItem) => void
}

/** What each file will be filed as. A file whose name says no paper needs one, or an explicit "No paper". */
export function PlanList({ items, progress, disabled, onChange }: PlanListProps) {
  return (
    <ul className="m-0 flex list-none flex-col gap-2.5 p-0">
      {items.map((item) => {
        const kind = CORPUS_KINDS.find((option) => option.value === item.kind)?.label ?? item.kind
        return (
          <li key={item.id} className="flex flex-col gap-2 rounded-inner bg-surface-container p-3.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="min-w-0 flex-1 break-all font-mono text-dense-lg font-bold text-on-surface">{item.label}</span>
              <span className="font-mono text-dense-sm tabular-nums text-on-surface-variant">{formatFileSize(item.file.size)}</span>
            </div>
            {item.from !== null ? <p className="m-0 text-dense-sm text-on-surface-variant">From {item.from}</p> : null}
            {item.refusal !== null ? (
              // Kept back in the browser: never sent, so nothing to choose for it.
              <div className="flex flex-wrap items-center gap-2">
                <Chip tone="neutral">Not uploaded</Chip>
                <p className="m-0 text-body-sm text-on-surface-variant">{notUploadedMessage(item)}</p>
              </div>
            ) : (
            <div className="flex flex-wrap items-start gap-2">
              <ReferenceMenu
                label="Kind"
                value={kind}
                disabled={disabled}
                groups={[
                  CORPUS_KINDS.map((option) => ({
                    id: option.value,
                    label: option.label,
                    checked: option.value === item.kind,
                    onSelect: () => onChange({ ...item, kind: option.value }),
                  })),
                ]}
              />
              <PaperField item={item} disabled={disabled} onChange={onChange} />
            </div>
            )}
            {needsChoice(item) ? <p className="m-0 text-dense-sm text-on-surface-variant">The name doesn't say which paper this is. Type it, or choose No paper.</p> : null}
            <ProgressLine progress={progress[item.id]} />
          </li>
        )
      })}
    </ul>
  )
}

/**
 * Files into staging's source files. A bulk ZIP is opened here and nothing is
 * sent until every file in it has a paper or an explicit "No paper" and the
 * admin confirms. Each upload stops if the environment or the session changes.
 */
export function UploadPanel({ onClose }: { onClose: () => void }) {
  const client = useQueryClient()
  const { toast } = useToast()
  const [env] = useState(activeEnv)
  const [items, setItems] = useState<PlanItem[]>([])
  const [reading, setReading] = useState(false)
  const [readError, setReadError] = useState<string | null>(null)
  const [progress, setProgress] = useState<Record<string, ItemProgress>>({})
  const [sending, setSending] = useState(false)
  const stop = useRef<AbortController | null>(null)
  // Files whose every byte reached storage: stopping one of these may still save it.
  const arrived = useRef(new Set<string>())
  const status = useRef<HTMLParagraphElement>(null)
  const pending = sendable(items).filter((item) => progress[item.id]?.state !== "done" && progress[item.id]?.state !== "refused")
  const keptBack = items.length - sendable(items).length

  /** Stops what is sending; says so if a file had already arrived. */
  const stopSending = () => {
    const controller = stop.current
    if (controller === null || controller.signal.aborted) return
    controller.abort()
    if (arrived.current.size > 0) toast({ title: "Uploads stopped", description: stoppedMessage(true) })
  }
  const guard = useUnsaved(sending || reading || pending.length > 0, stopSending)
  useEffect(() => () => stop.current?.abort(), [])

  // A second choice joins the files already waiting; a cancelled picker changes nothing.
  const choose = async (files: File[]) => {
    if (files.length === 0) return
    setReadError(null)
    setReading(true)
    try {
      const added = await planFiles(files)
      setItems((now) => addToPlan(now, added))
    } catch (err) {
      setReadError(uploadFailureMessage(err))
    } finally {
      setReading(false)
    }
  }

  const send = async () => {
    const controller = new AbortController()
    stop.current = controller
    arrived.current = new Set()
    const queue = pending
    setReadError(null)
    setSending(true)
    setProgress((now) => Object.fromEntries(Object.entries(now).filter(([, value]) => value.state === "done" || value.state === "refused")))
    let results: PromiseSettledResult<void>[] = []
    try {
      results = await uploadPlanIn(env, queue, async (item) => {
        try {
          await uploadCorpusFile(item.file, {
            kind: item.kind,
            paper: item.paper,
            sourceUrl: null,
            signal: controller.signal,
            onProgress: (sent, total) => {
              if (sent >= total) arrived.current.add(item.id)
              setProgress((now) => ({ ...now, [item.id]: { state: "sending", sent, total } }))
            },
          })
          setProgress((now) => ({ ...now, [item.id]: { state: "done" } }))
        } catch (err) {
          const stopped = controller.signal.aborted
          const message = stopped ? stoppedMessage(arrived.current.has(item.id)) : uploadFailureMessage(err)
          setProgress((now) => ({ ...now, [item.id]: { state: stopped || uploadRetryable(err) ? "failed" : "refused", message, issues: stopped ? [] : uploadFailureIssues(err) } }))
          throw err
        }
      })
    } catch (err) {
      setReadError(err instanceof EnvironmentMovedError ? MOVED : uploadFailureMessage(err))
    }
    stop.current = null
    setSending(false)
    const done = results.filter((result) => result.status === "fulfilled").length
    if (done > 0) {
      void client.invalidateQueries({ queryKey: ["admin", "reference"] })
      toast({ title: done === 1 ? "1 file uploaded as a draft" : `${done} files uploaded as drafts`, description: "Nothing is live until they're reviewed and published." })
    }
    if (closesAfterUpload(items, done, queue.length)) onClose()
    // What happened is the next thing to read: the confirm button may now be gone or renamed.
    else requestAnimationFrame(() => status.current?.focus())
  }

  const close = () => guard.leave(() => {
    stopSending()
    onClose()
  })
  const failed = Object.values(progress).some((value) => value.state === "failed")
  const refused = Object.values(progress).some((value) => value.state === "refused")
  const count = pending.length === 1 ? "1 file" : `${pending.length} files`

  return (
    <SheetFrame
      open
      onClose={close}
      closeLabel="Close the upload"
      note="Source files"
      title="Upload files"
      description="Files are checked, then saved as drafts in staging. A ZIP of papers is opened so you can check each file first."
      footer={
        pending.length > 0 || guard.asking ? (
          <>
            <UnsavedConfirm
              guard={guard}
              question={sending ? "Stop the uploads? Files not finished aren't saved." : "These files haven't been uploaded. Drop them?"}
              stayLabel={sending ? "Keep uploading" : "Keep them"}
              leaveLabel={sending ? "Stop and close" : "Drop them"}
            />
            {!readyToUpload(pending) && pending.length > 0 ? (
              <p className="m-0 text-body-sm text-on-surface-variant">Give every file a paper, or choose No paper, before uploading.</p>
            ) : null}
            {pending.length > 0 ? (
              <Button variant="primary" className="self-start" loading={sending} disabled={sending || reading || !readyToUpload(pending)} onClick={() => void send()}>
                {failed ? `Try the ${count} again` : `Confirm and upload ${count}`}
              </Button>
            ) : null}
          </>
        ) : undefined
      }
    >
      <FileDrop
        label="Files to upload"
        accept={ACCEPT}
        filterDrop={false}
        multiple
        file={null}
        onFileChange={() => {}}
        onFilesChange={(files) => void choose(files)}
        hint="PDF, PNG, JPEG, MP3 or CSV, up to 100 MB each. A ZIP is opened here and its files uploaded one by one."
        busy={reading || sending}
        error={readError}
      />
      {items.length > 0 ? (
        <section aria-label="Files to upload" className="flex flex-col gap-3">
          <p ref={status} tabIndex={-1} role="status" className="m-0 text-body-sm text-on-surface-variant focus-visible:outline-2 focus-visible:outline-primary">
            {sending
              ? `Uploading ${count}…`
              : failed || refused
                ? "Some files didn't upload. Their reasons are beside them."
                : pending.length === 0
                  ? "None of these files can be uploaded. The reasons are beside them."
                  : `${count} ready to check. Nothing is uploaded until you confirm.${keptBack > 0 ? ` ${keptBack === 1 ? "1 file isn't" : `${keptBack} files aren't`} uploaded; the reasons are beside them.` : ""}`}
          </p>
          <PlanList items={items} progress={progress} disabled={sending} onChange={(next) => setItems((now) => now.map((item) => (item.id === next.id ? next : item)))} />
        </section>
      ) : null}
    </SheetFrame>
  )
}
