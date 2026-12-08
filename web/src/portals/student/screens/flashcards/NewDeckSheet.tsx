import { parseUsageBlock, usageBlockCopy } from "@/lib/usageBlock"
/* Hallmark · pre-emit critique: P4 H4 E3 S4 R4 V3 */
import { ERROR_ALERT } from "./parts/errorAlert"
import { PencilSimple, Sparkle, Target } from "@phosphor-icons/react"
import { useId, useRef, useState } from "react"
import { QueryState } from "@/components/ui/query-state"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { useToast } from "@/components/ui/toast"
import { usePracticeTopics } from "@/lib/hooks/usePracticeApi"
import { useOverview } from "@/lib/hooks/useStudentApi"
import { useCreateDeck, useDiscardFailedGeneration, useGenerateDeck, useRetryGeneration, useRetryingDeckIds, useWeakTopics } from "@/lib/hooks/useFlashcardApi"
import { Input } from "@/components/ui/input"
import { CountStepper } from "./parts/CountStepper"
import { FIELD_CONTROL, FIELD_LABEL, FIELD_WRAPPER } from "./parts/fieldStyles"
import { FcSheet } from "./parts/FcSheet"
import {
  COUNT_DEFAULT, COUNT_MAX, COUNT_MIN, GENERATION_FAILED_TEXT, buildNewDeckRequest, clampCount, failedDeckToDiscard, finishGeneration,
  newDeckErrorMessage, newDeckOptions, resolveMode, selectChip, selectKind, selectSubject,
  submitLabel, topicChips, topicInForce, weaknessChips, type DeckSelection, type NewDeckMode,
} from "./newDeckView"
import { FOCUS, PRIMARY_BTN } from "./parts/buttonStyles"
import { SKELETON_FILL } from "./parts/skeletonStyles"

export interface NewDeckSeed {
  mode: NewDeckMode | null
  subjectCode: string
  topic: string | null
  failedDeckId?: string
}

const ICONS = { weakness: Target, topic: Sparkle, manual: PencilSimple } as const
const TONES = {
  weakness: "bg-error-container text-on-error-container",
  topic: "bg-secondary-container text-on-secondary-container",
  manual: "bg-primary-container text-primary",
} as const

/** Three chip-shaped blocks, so the topics keep their place while they load. */
function TopicsSkeleton() {
  return (
    <div className="flex flex-wrap gap-1.5" role="status" aria-label="Loading topics">
      {["w-24", "w-32", "w-20"].map((w) => <SkeletonBlock key={w} announce={false} className={`h-11 rounded-xl ${w} ${SKELETON_FILL}`} />)}
    </div>
  )
}

/**
 * With no subject in hand every kind of deck is a dead end, so the form gives way to the reason:
 * the subjects are still loading, could not load, or the student has none yet.
 */
function NoSubjects({ overview }: { overview: ReturnType<typeof useOverview> }) {
  return (
    <QueryState
      query={overview}
      skeleton={<div className="grid gap-2" role="status" aria-label="Loading subjects">
        {[0, 1, 2].map((i) => <SkeletonBlock key={i} announce={false} className={`h-[60px] rounded-2xl ${SKELETON_FILL}`} />)}
      </div>}
      error={{ heading: "Couldn’t load your subjects", retryLabel: "Try again", compact: true }}
      isEmpty={(data) => data.subjects.length === 0}
      empty={<p className="text-[14px] leading-[1.4] text-on-surface-variant">No subjects yet.</p>}
    >
      {() => null}
    </QueryState>
  )
}

export function NewDeckSheet({ seed, onClose, onStarted, onDiscarded }: {
  seed: NewDeckSeed | null
  onClose: () => void
  onStarted: (deckId: string) => void
  /** A failed deck was deleted because its sheet closed without a retry. */
  onDiscarded?: (deckId: string) => void
}) {
  return seed ? <NewDeckForm seed={seed} onClose={onClose} onStarted={onStarted} onDiscarded={onDiscarded} /> : null
}

function NewDeckForm({ seed, onClose, onStarted, onDiscarded }: {
  seed: NewDeckSeed; onClose: () => void; onStarted: (deckId: string) => void; onDiscarded?: (deckId: string) => void
}) {
  const overview = useOverview()
  const subjects = overview.data?.subjects ?? []
  const [sel, setSel] = useState<DeckSelection>({ subject: seed.subjectCode, chosenMode: seed.mode, topic: seed.topic })
  const subjectCode = sel.subject || subjects[0]?.code || ""
  const [count, setCount] = useState(COUNT_DEFAULT)
  const [title, setTitle] = useState("")
  const weak = useWeakTopics()
  const topics = usePracticeTopics(subjectCode)
  const create = useCreateDeck()
  const generate = useGenerateDeck()
  const discard = useDiscardFailedGeneration()
  const kindGroup = useId()
  const { toast } = useToast()
  const retry = useRetryGeneration((error) => {
    const block = parseUsageBlock(error)
    toast({ variant: "error", title: "Couldn’t retry that deck", description: block ? usageBlockCopy(block.reason, "student").body : "Try again in a moment." })
  })
  const retrying = useRetryingDeckIds()
  const retryStarted = useRef(false)
  const options = newDeckOptions(weak.data ?? [], subjectCode)
  const mode = resolveMode(sel.chosenMode, options)
  const subjectName = subjects.find((s) => s.code === subjectCode)?.name ?? subjectCode
  const topic = topicInForce(sel.topic, mode, weak.data ?? [], subjectCode)
  const chips = mode === "weakness" ? weaknessChips(weak.data ?? [], subjectCode)
    : mode === "topic" ? topicChips((topics.data?.topics ?? []).map((t) => t.topic)) : []
  const req = buildNewDeckRequest({ mode, subjectCode, subjectName, topic, count, title,
    weakTopics: weaknessChips(weak.data ?? [], subjectCode).map((chip) => chip.topic) })
  const pending = create.isPending || generate.isPending
  // ApiError carries `status` and `detail`; newDeckErrorMessage reads them structurally.
  const requestError = (create.error ?? generate.error) as { status?: number; detail?: unknown } | null
  const usageBlock = parseUsageBlock(requestError)
  const failedDeckId = seed.failedDeckId
  const chipGroup = (
    <div className="flex flex-wrap gap-1.5" role="group" aria-label="Topic">
      {chips.map((c) => <button key={c.topic} type="button" aria-pressed={c.topic === topic}
        onClick={() => setSel((s) => selectChip(s, mode, c.topic))}
        className={`inline-flex min-h-11 items-center gap-2 rounded-xl px-3 text-[13.5px] font-semibold ${FOCUS} ${mode === "weakness" ? "bg-error-container text-on-error-container" : "bg-surface-container-low text-on-surface"} ${c.topic === topic ? mode === "weakness" ? "shadow-[inset_0_0_0_2px_var(--color-on-error-container)]" : "shadow-[inset_0_0_0_2px_var(--color-primary)]" : ""}`}>
        <span>{c.label}</span>{c.badge ? <b className="font-mono text-xs">{c.badge}</b> : null}
      </button>)}
    </div>
  )

  function close() {
    if (pending) return
    const discardId = failedDeckToDiscard({
      failedDeckId, retryStarted: retryStarted.current, retrying: !!failedDeckId && retrying.has(failedDeckId),
    })
    // The promise, not `mutate`'s callback: `onClose` unmounts this form, and a callback passed to
    // `mutate` does not fire once its component is gone. The screen behind it must hear the deck left.
    if (discardId) void discard.mutateAsync(discardId).then(
      ({ discarded }) => { if (discarded) onDiscarded?.(discardId) },
      () => toast({ variant: "error", title: "Couldn’t remove the failed deck", description: "Refresh your decks to check." }),
    )
    onClose()
  }

  async function submit() {
    if (failedDeckId) {
      retryStarted.current = true
      retry.mutate(failedDeckId)
      onClose()
      return
    }
    try {
      if (req.kind === "generate") {
        finishGeneration(await generate.mutateAsync(req.body), toast, onStarted)
      } else if (req.kind === "create") onStarted((await create.mutateAsync(req.body)).id)
    } catch {
      // Mutation errors are rendered below the form.
    }
  }

  return (
    <FcSheet open onOpenChange={(open) => { if (!open) close() }} title="New deck" dismissible={!pending}>
      {failedDeckId ? <div role="alert" className={ERROR_ALERT}>{GENERATION_FAILED_TEXT}</div> : null}
      {!failedDeckId && subjects.length > 1 ? (
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Subject">
          {subjects.map((s) => <button key={s.code} type="button" aria-pressed={s.code === subjectCode}
            onClick={() => setSel((cur) => selectSubject(cur, s.code, subjectCode))}
            className={`min-h-11 rounded-xl px-3 text-[13.5px] font-semibold ${FOCUS} ${s.code === subjectCode ? "bg-primary-container text-primary shadow-[inset_0_0_0_2px_var(--color-primary)]" : "bg-surface-container-low text-on-surface shadow-[inset_0_0_0_1px_var(--color-outline-variant)]"}`}>
            {s.name}
          </button>)}
        </div>
      ) : null}
      {!failedDeckId && !subjectCode ? <NoSubjects overview={overview} /> : null}
      {!failedDeckId && subjectCode ? <>
        <div className="grid gap-2" role="radiogroup" aria-label="Kind of deck">
          {options.map((o) => {
            const Icon = ICONS[o.mode]
            const selected = o.mode === mode
            return <label key={o.mode} className="relative">
              <input type="radio" name={kindGroup} value={o.mode} checked={selected} disabled={o.disabled}
                onChange={() => setSel((s) => selectKind(s, o.mode))}
                aria-label={o.title} aria-describedby={`${kindGroup}-${o.mode}`} className="peer sr-only" />
              <span className={`grid !min-h-[60px] cursor-pointer grid-cols-[40px_minmax(0,1fr)] items-center gap-3 rounded-2xl px-3 py-2.5 text-start text-on-surface peer-disabled:cursor-not-allowed peer-disabled:opacity-60 peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-primary ${selected ? "bg-primary-container shadow-[inset_0_0_0_2px_var(--color-primary)]" : "bg-surface-container-lowest shadow-[inset_0_0_0_1.5px_var(--color-outline-variant)]"}`}>
                <span className={`grid size-10 place-items-center rounded-xl ${TONES[o.mode]}`}><Icon size={14} weight="bold" aria-hidden /></span>
                <span className="grid leading-tight"><b className="text-[15px] font-bold">{o.title}</b><span id={`${kindGroup}-${o.mode}`} className="text-[13px] text-on-surface-variant">{o.sub}</span></span>
              </span>
            </label>
          })}
        </div>
        {mode === "manual" ? (
          <Input label="Title" value={title} onChange={(e) => setTitle(e.target.value)} placeholder={`${subjectName} deck`}
            wrapperClassName={FIELD_WRAPPER} labelClassName={FIELD_LABEL} className={FIELD_CONTROL} />
        ) : <>
          {mode === "topic" ? (
            <QueryState
              query={topics}
              skeleton={<TopicsSkeleton />}
              error={{ heading: "Couldn’t load topics", retryLabel: "Try again", compact: true }}
              isEmpty={(data) => data.topics.length === 0}
              empty={<p className="text-[14px] leading-[1.4] text-on-surface-variant">No topics for this subject yet.</p>}
            >
              {() => chipGroup}
            </QueryState>
          ) : chipGroup}
          <CountStepper label="Cards" value={count} min={COUNT_MIN} max={COUNT_MAX} onChange={(n) => setCount(clampCount(n))} />
        </>}
      </> : null}
      {requestError ? <div role="alert" className={ERROR_ALERT}>{usageBlock ? usageBlockCopy(usageBlock.reason, "student").body : newDeckErrorMessage(requestError)}</div> : null}
      <button type="button" onClick={() => void submit()} disabled={pending || (!failedDeckId && (!subjectCode || req.kind === "invalid")) || (!!failedDeckId && retrying.has(failedDeckId))}
        className={PRIMARY_BTN}>
        {failedDeckId ? "Try again" : submitLabel(mode, count, pending)}
      </button>
    </FcSheet>
  )
}
