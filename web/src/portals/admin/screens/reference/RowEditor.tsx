/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useRef, useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Radio, RadioGroup } from "@/components/ui/radio"
import { ListSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import { EmptyState } from "@/components/ui/state-views"
import { Switch } from "@/components/ui/switch"
import { useToast } from "@/components/ui/toast"
import { activeEnv, type AdminEnv } from "@/lib/adminEnv"
import { adminLoadFailureMessage, adminMutationFailureMessage } from "@/lib/adminOutcome"
import { getReferenceRow, listReferenceRows, saveDraft, type DatasetId, type ReferenceRow, type RowQuery, type SaveDraftBody } from "@/lib/adminReference"
import { cn } from "@/lib/utils"
import { ArmButton } from "./ArmButton"
import { ConflictNotice } from "./ConflictNotice"
import {
  conflictFrom,
  discardIn,
  EnvironmentMovedError,
  fieldErrors,
  isDirty,
  leaveQuestion,
  leftSaveToast,
  openSession,
  outcomeOf,
  refreshed,
  restart,
  savedEarlier,
  saveRequest,
  typed,
  type EditorField,
  type LostSave,
  type EditSession,
} from "./draftModel"
import { DATASET_LABEL, keyLabel, referenceKeys } from "./referenceModel"
import { UnsavedConfirm } from "./UnsavedConfirm"
import { useUnsaved } from "./useUnsaved"
import { SheetFrame } from "./SheetFrame"

interface FormProps {
  session: EditSession
  errors: Record<string, string>
  disabled: boolean
  onType: (name: string, value: string) => void
}

function Field({ field, session, errors, disabled, onType }: FormProps & { field: EditorField }) {
  const value = session.values[field.name] ?? ""
  const earlier = session.earlier?.[field.name]
  const hint = earlier !== undefined && earlier !== value ? `You typed: ${earlier || "nothing"}` : undefined
  if (field.kind === "boolean") {
    return <Switch label={field.label} description={hint} checked={value === "true"} disabled={disabled} onCheckedChange={(on) => onType(field.name, on ? "true" : "false")} />
  }
  if (field.kind === "choice") {
    return (
      <RadioGroup label={field.label} name={field.name} value={value} hint={hint} disabled={disabled} orientation="horizontal" onValueChange={(next) => onType(field.name, next)}>
        {field.options?.map((option) => (
          <Radio key={option.value} value={option.value} label={option.label} />
        ))}
      </RadioGroup>
    )
  }
  return (
    <Input
      label={field.label}
      name={field.name}
      value={value}
      inputMode={field.kind === "number" ? "decimal" : undefined}
      autoComplete="off"
      spellCheck={false}
      disabled={disabled}
      error={errors[field.name]}
      hint={hint}
      className={cn(field.kind === "number" && "font-mono tabular-nums")}
      onChange={(event) => onType(field.name, event.target.value)}
    />
  )
}

/** The row's own fields; its key is what identifies it and is never offered. */
export function EditorForm(props: FormProps) {
  const { session } = props
  const grades = session.fields.filter(({ name }) => name.startsWith("thresholds."))
  const rest = session.fields.filter(({ name }) => !name.startsWith("thresholds."))
  return (
    <div className="flex flex-col gap-4">
      {session.liveMoved ? (
        <p role="status" className="m-0 rounded-inner bg-surface-container p-3 text-body-sm text-on-surface">
          This row changed in staging since you opened it. Saving will show you both versions first.
        </p>
      ) : null}
      {rest.map((field) => (
        <Field key={field.name} field={field} {...props} />
      ))}
      {grades.length > 0 ? (
        <fieldset className="m-0 min-w-0 border-0 p-0">
          <legend className="mb-2 text-label text-on-surface">Grade thresholds</legend>
          <div className="grid grid-cols-2 gap-3 shell-sm:grid-cols-4">
            {grades.map((field) => (
              <Field key={field.name} field={field} {...props} />
            ))}
          </div>
        </fieldset>
      ) : null}
    </div>
  )
}

interface EditorProps {
  dataset: DatasetId
  start: ReferenceRow
  latest: ReferenceRow | undefined
  env: AdminEnv
  onClose: () => void
  /** Reads the row again; the editor then opens afresh from it. */
  onReload: () => void
  origin: SaveDraftBody["origin"]
}

function Editor({ dataset, start, latest, env, onClose, onReload, origin }: EditorProps) {
  const client = useQueryClient()
  const { toast } = useToast()
  const [opened, setOpened] = useState(() => openSession(dataset, start, env, origin))
  // A refetch of the list never touches the typed values or the base; it only says the row moved.
  const session = refreshed(opened, latest)
  const dirty = isDirty(session)
  const errors = fieldErrors(session)
  // The last save that got no answer, and what it sent: a draft_exists holding exactly that means it landed.
  const lost = useRef<LostSave | null>(null)
  // What the save on its way sent.
  const sent = useRef<SaveDraftBody | null>(null)
  // Set once the admin left with a write still on its way: what it says then is a toast, never this sheet or another.
  const left = useRef(false)
  const save = useMutation({
    mutationFn: (op: "upsert" | "delete") => {
      const request = saveRequest(session, op)
      if (request === null) throw new EnvironmentMovedError()
      sent.current = request.body
      return saveDraft(request.dataset, request.body, request.options)
    },
    onSuccess: (_draft, op) => {
      void client.invalidateQueries({ queryKey: ["admin", "reference"] })
      if (left.current) return void toast(leftSaveToast(null))
      toast({ title: op === "delete" ? "Removal saved as a draft" : "Saved as a draft", description: "Nothing is live until it's reviewed and published." })
      onClose()
    },
    onError: (err) => {
      if (left.current) return void toast(leftSaveToast(savedEarlier(lost.current, err) ? null : err))
      if (savedEarlier(lost.current, err)) {
        toast({ title: "Your earlier save reached staging", description: "It's open here now, as the draft it saved." })
        onReload()
        return
      }
      lost.current = outcomeOf(err) === "uncertain" && sent.current !== null ? { err, body: sent.current } : null
      setOpened((current) => ({ ...current, conflict: conflictFrom(err) }))
    },
  })
  const discard = useMutation({
    mutationFn: (draft: { id: string; revision: number }) => discardIn(env, draft),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["admin", "reference"] })
      if (!left.current) onReload()
    },
  })
  const busy = save.isPending || discard.isPending
  const leave = () => {
    left.current = true
    onClose()
  }
  const guard = useUnsaved(dirty || busy, leave)
  const asked = leaveQuestion(save.isPending ? "save" : discard.isPending ? "discard" : null)

  const stale = session.staleDraft
  const blocked = stale !== null || (session.conflict !== null && ["row_changed", "draft_changed", "draft_exists", "protected_row"].includes(session.conflict.code))
  // Unsaved changes are never dropped by a key: closing asks first.
  const close = () => guard.leave(leave)

  return (
    <SheetFrame
      open
      onClose={close}
      closeLabel="Close the editor"
      note={DATASET_LABEL[dataset]}
      title={keyLabel(session.key)}
      description="Changes are saved as a draft in staging. Nothing is live until it's reviewed and published."
      footer={
        <>
          <UnsavedConfirm guard={guard} {...asked} />
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" loading={save.isPending && save.variables === "upsert"} disabled={!dirty || blocked || busy || Object.keys(errors).length > 0} onClick={() => save.mutate("upsert")}>
              Save draft
            </Button>
            <ArmButton
              variant="ghost"
              className="ms-auto"
              label="Remove row"
              armedLabel="Click again to remove this row"
              loading={save.isPending && save.variables === "delete"}
              disabled={blocked || busy}
              onConfirm={() => save.mutate("delete")}
            />
          </div>
        </>
      }
    >
      {stale ? (
        <div role="alert" className="flex flex-col gap-3 rounded-inner bg-surface-container-highest p-3.5 text-body-sm text-on-surface">
          <p className="m-0 font-semibold">This draft is out of date</p>
          <p className="m-0">The row changed in staging after this draft was made, so it can't be published. Discard it to start again from the row as it is now.</p>
          {discard.isError ? <p className="m-0 text-error">{adminMutationFailureMessage(discard.error)}</p> : null}
          <ArmButton
            size="sm"
            className="self-start"
            label="Discard draft"
            armedLabel="Click again to discard this draft"
            loading={discard.isPending}
            onConfirm={() => discard.mutate(stale)}
          />
        </div>
      ) : null}
      <ConflictNotice session={session} onRestart={() => setOpened((current) => (current.conflict?.code === "row_changed" && current.conflict.current ? restart(current, current.conflict.current) : current))} />
      <EditorForm
        session={session}
        errors={errors}
        disabled={busy || stale !== null}
        onType={(name, value) =>
          setOpened((current) => {
            const next = typed(current, name, value)
            // A refusal about the values goes once they change; one about the row stays.
            return current.conflict?.code === "invalid" || current.conflict?.code === "other" ? { ...next, conflict: null } : next
          })
        }
      />
    </SheetFrame>
  )
}

interface RowEditorProps {
  dataset: DatasetId
  row: Pick<ReferenceRow, "key" | "keyId">
  /** The list the row was picked from, if one is available to track changes. */
  rows?: RowQuery
  onClose: () => void
  /** `anomaly_fix` when opened from an anomaly's Fix; the draft says so. */
  origin?: SaveDraftBody["origin"]
}

function OpenEditor({ dataset, row, rows, env, onClose, origin = "admin" }: RowEditorProps & { env: AdminEnv }) {
  const fresh = useQuery({
    queryKey: ["admin", "reference", "row", dataset, row.keyId],
    queryFn: ({ signal }) => getReferenceRow(dataset, row.key, { signal }),
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
  })
  // Watches the list without fetching it: the screen's own list query does that.
  const list = useQuery({ queryKey: referenceKeys.rows(dataset, rows ?? {}), queryFn: ({ signal }) => listReferenceRows(dataset, rows ?? {}, { signal }), enabled: false })
  const listed = rows && list.data?.rows.find(({ keyId }) => keyId === row.keyId)
  const data = fresh.data
  if (data !== undefined && data.row !== null && data.rowSha256 !== null) {
    return (
      <Editor
        // A new read (after a discard, or an earlier save landing) opens a new session.
        key={`${data.rowSha256} ${data.draft?.id ?? ""} ${data.draft?.revision ?? ""}`}
        dataset={dataset}
        start={data}
        // Only a list refetch after opening says anything new about the row.
        latest={listed === row ? undefined : listed}
        env={env}
        origin={origin}
        onClose={onClose}
        onReload={() => void fresh.refetch()}
      />
    )
  }
  return (
    <SheetFrame open onClose={onClose} closeLabel="Close the editor" note={DATASET_LABEL[dataset]} title={keyLabel(row.key)} description="The row as it is now in staging.">
      <QueryState
        query={fresh}
        skeleton={<ListSkeleton rows={4} />}
        error={{ heading: "We couldn't open this row", body: adminLoadFailureMessage, compact: true }}
      >
        {() => <EmptyState compact kicker={null} heading="This row was removed" body="It was removed from staging since the page loaded. Close this and refresh the list." />}
      </QueryState>
    </SheetFrame>
  )
}

/**
 * Edits one row of staging into a draft. Opens from a fresh read of the row,
 * so a mark scheme keeps its marking and the base is the row as it is now.
 * Only in staging: anywhere else it renders and reads nothing.
 */
export function RowEditor(props: RowEditorProps) {
  const [env] = useState(activeEnv)
  if (env !== "staging") return null
  return <OpenEditor {...props} env={env} />
}
