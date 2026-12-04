/* Hallmark · pre-emit critique: P3 H4 E3 S4 R4 V4 */
/*
 * L11 · Parent "Topics to work on" (SB frames WA, WS, TZ, TE, TDK). One ranked
 * list across subjects, in backend order (W1), filtered by subject chips. Tap
 * a row: a sheet below 1280px, the side panel at 1280px and above.
 */
import { useMemo, useRef } from "react"
import { useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom"
import { GhostRows } from "@/components/redesign"
import { QueryState } from "@/components/ui/query-state"
import { parentLoadFailureMessage } from "@/lib/parentOutcome"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import { useChildWeaknesses } from "@/lib/hooks/useParentApi"
import type { ParentTopic } from "@/lib/parentTypes"
import { rankRows, topicKey } from "./model/topicCopy"
import {
  TOPICS_BASIS,
  type SheetModel,
  applyFilter,
  initialFilter,
  sheetModel,
  subjectFilters,
  topicsState,
  topicsSub,
} from "./model/topicsModel"
import { ParentPageHead } from "./shared/ParentPageHead"
import { SubjectFilter } from "./topics/SubjectFilter"
import { TopicDetail } from "./topics/TopicDetail"
import { TopicList } from "./topics/TopicList"
import { TopicsFirstRun, TopicsNothingWeak } from "./topics/TopicsStates"
import { useWideLayout } from "./topics/useWideLayout"

export function Weaknesses() {
  const { childId = "" } = useParams<{ childId: string }>()
  const query = useChildWeaknesses(childId)
  const [params] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  const wide = useWideLayout()
  const state = topicsState(query)
  const now = useMemo(() => new Date(), [])

  const topics = state.kind === "ready" ? state.data.topics : []
  const childName = state.kind === "ready" ? state.data.displayName : ""
  // Chips come from the unfiltered list so their colours never shift with the filter.
  const chips = subjectFilters(topics)
  const tones = Object.fromEntries(chips.filter((c) => c.tone).map((c) => [c.code, c.tone as string]))
  // The shell remounts a screen whenever pathname or search changes, which would drop focus from the
  // chip or row and cut the sheet's close short. So changes after load ride in history state (same URL,
  // back still closes the sheet); ?subject and ?topic only seed a deep link such as the Subject screen's.
  type TopicNavigation = { subject?: string; topic?: string | null; subjectCode?: string }
  const nav = (location.state ?? {}) as TopicNavigation
  const filter = initialFilter(nav.subject ?? params.get("subject"), topics)
  const visible = applyFilter(topics, filter)
  const rows = rankRows(visible, { withSubject: true, withBar: false, now })
  const requested = nav.topic === undefined ? params.get("topic") : nav.topic
  const openTopic = visible.find((t) => t.topic === requested && (!nav.subjectCode || t.subjectCode === nav.subjectCode))
    ?? (wide ? visible[0] : undefined)
  const shown = useRef<{ topic: ParentTopic; detail: SheetModel } | null>(null)
  const detail = openTopic ? sheetModel(openTopic, childName, now) : null

  // Keep the last open topic while the sheet animates out.
  if (openTopic && detail) shown.current = { topic: openTopic, detail }
  const sheet = shown.current

  const go = (next: TopicNavigation, replace: boolean) =>
    navigate(`${location.pathname}${location.search}`, { replace, state: { ...nav, ...next } })
  const setFilter = (code: string) => go({ subject: code, topic: null, subjectCode: undefined }, true)
  const select = (topic: string | null, subjectCode?: string) => go({ topic, subjectCode }, wide || topic === null)

  const filterRow = <SubjectFilter chips={chips} value={filter} onChange={setFilter} />

  return (
    <div className="mx-auto flex w-full max-w-[640px] flex-col gap-6 xl:max-w-none">
      <ParentPageHead
        title="Topics to work on"
        sub={state.kind === "ready" ? topicsSub(childName, topics) : undefined}
        trailing={wide && state.kind === "ready" ? <div className="ms-auto">{filterRow}</div> : undefined}
        repeatsTitle
      />
      {state.kind === "error" ? <h2 className="sr-only">{state.heading}</h2> : null}
      <QueryState
        query={query}
        skeleton={<div aria-busy="true" aria-label="Loading topics"><GhostRows rows={5} withLeading /></div>}
        error={{ heading: "We couldn’t load this", body: parentLoadFailureMessage }}
      >
        {() => <>
      {state.kind === "first-run" ? <TopicsFirstRun childName={state.childName} /> : null}
      {state.kind === "nothing-weak" ? <TopicsNothingWeak /> : null}
      {state.kind === "ready" ? (
        <div className="flex flex-col gap-6 xl:grid xl:grid-cols-[minmax(0,1fr)_320px] xl:items-start xl:gap-6">
          <div className="flex min-h-0 flex-col gap-5">
            {wide ? null : filterRow}
            <p className="m-0 text-dense-lg leading-[1.4] font-medium text-on-surface-variant">{TOPICS_BASIS}</p>
            <TopicList
              rows={rows}
              selectedKey={wide && openTopic ? topicKey(openTopic) : null}
              tones={tones}
              onSelect={(row) => select(row.topic, row.subjectCode)}
            />
          </div>
          {wide && openTopic && detail ? (
            <aside
              aria-label={openTopic.topic}
              className="flex flex-col gap-3.5 rounded-card bg-surface-container-lowest p-5 shadow-[0_1px_3px_oklch(0.3_0.05_240/0.1)]"
            >
              <TopicDetail model={detail} tone={tones[openTopic.subjectCode]} />
            </aside>
          ) : null}
        </div>
      ) : null}
      {!wide && state.kind === "ready" ? (
        /* Stays mounted so the kit sheet can run its close and return focus to the row. */
        <Sheet open={detail !== null} onOpenChange={(open) => (open ? undefined : select(null))}>
          <SheetContent side="adaptive" className="rounded-t-card px-5 pt-[22px] pb-[26px]">
            {sheet ? (
              <>
                <SheetTitle className="sr-only">{sheet.topic.topic}</SheetTitle>
                <SheetDescription className="sr-only">{sheet.detail.sub}</SheetDescription>
                <TopicDetail model={sheet.detail} tone={tones[sheet.topic.subjectCode]} titleAs="span" />
              </>
            ) : null}
          </SheetContent>
        </Sheet>
      ) : null}
        </>}
      </QueryState>
    </div>
  )
}
