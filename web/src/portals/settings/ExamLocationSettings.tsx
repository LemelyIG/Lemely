/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react"
import { Check, MagnifyingGlass } from "@phosphor-icons/react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { PanelSkeleton } from "@/components/ui/loading-shapes"
import { QueryState } from "@/components/ui/query-state"
import { examLocationLabel, examZoneLabel, filterExamLocations } from "@/lib/examLocations"
import { usePatchStudentProfile, useStudentProfile } from "@/lib/hooks/useMeApi"
import { useReference } from "@/lib/hooks/useReferenceApi"
import type { ExamLocation } from "@/lib/referenceTypes"
import { settingsLoadFailureMessage } from "@/lib/settingsOutcome"
import { cn } from "@/lib/utils"
import { SettingsCard, SettingsRow, SettingsSection, SettingsStatus } from "./SettingsRows"

/*
 * Where the student sits Cambridge exams (student Settings, "Exam location"
 * tab, `/student/settings/exam-location`). The student picks a country, or a
 * city for a country Cambridge splits across zones; the server maps it to the
 * administrative zone whose timetable the exam calendar shows. Everyone starts
 * on Egypt. The list and the mapping come from `GET /api/reference`.
 */

export function ExamLocationSettingsSection() {
  const profile = useStudentProfile()
  const reference = useReference()
  const error = { heading: "We couldn't load your exam location", body: settingsLoadFailureMessage }

  return (
    <SettingsSection
      title="Where you sit your exams"
      description="Cambridge sets exam dates by region, so your exam calendar follows the country you sit them in. If you are not sure, check with your exam centre."
    >
      <QueryState query={profile} skeleton={<PanelSkeleton />} error={error}>
        {(profileData) => (
          <QueryState query={reference} skeleton={<PanelSkeleton />} error={error}>
            {(referenceData) => (
              <ExamLocationCard
                current={profileData.profile.examLocation}
                locations={referenceData.examLocations}
                defaultValue={referenceData.defaultExamLocation}
              />
            )}
          </QueryState>
        )}
      </QueryState>
    </SettingsSection>
  )
}

function ExamLocationCard({
  current,
  locations,
  defaultValue,
}: {
  current: string
  locations: readonly ExamLocation[]
  defaultValue: string
}) {
  const patch = usePatchStudentProfile()
  const [open, setOpen] = useState(false)
  const [saved, setSaved] = useState<string | null>(null)
  const changeButton = useRef<HTMLButtonElement>(null)
  const pickerId = useId()
  // A key the list no longer holds falls back to the default rather than
  // showing nothing; the server rejects unknown keys, so this is a stale cache.
  const currentLocation =
    locations.find((location) => location.value === current) ??
    locations.find((location) => location.value === defaultValue)

  function close() {
    setOpen(false)
    changeButton.current?.focus()
  }

  function choose(location: ExamLocation) {
    close()
    if (location.value === current) return
    setSaved(null)
    patch.mutate(
      { examLocation: location.value },
      { onSuccess: () => setSaved(examLocationLabel(location)) },
    )
  }

  return (
    <SettingsCard>
      <SettingsRow
        label={currentLocation ? examLocationLabel(currentLocation) : current}
        description={currentLocation ? examZoneLabel(currentLocation.zone) : undefined}
        control={
          <Button
            ref={changeButton}
            type="button"
            size="sm"
            aria-expanded={open}
            aria-controls={open ? pickerId : undefined}
            disabled={patch.isPending}
            onClick={() => (open ? close() : setOpen(true))}
          >
            {open ? "Cancel" : "Change"}
          </Button>
        }
        status={
          patch.isPending ? (
            <SettingsStatus>Saving…</SettingsStatus>
          ) : patch.isError ? (
            <SettingsStatus tone="error">
              Your exam location could not be saved, so it is still as it was. Try again.
            </SettingsStatus>
          ) : saved ? (
            <SettingsStatus>Saved. Your exam calendar now shows dates for {saved}.</SettingsStatus>
          ) : null
        }
      />
      {open ? (
        <div id={pickerId} className="px-4 py-4 sm:px-5">
          <ExamLocationPicker
            locations={locations}
            selected={current}
            defaultValue={defaultValue}
            onChoose={choose}
            onClose={close}
          />
        </div>
      ) : null}
    </SettingsCard>
  )
}

/**
 * Searchable single-select over every exam location: the ARIA combobox
 * pattern, with focus kept in the input and the highlighted option named by
 * `aria-activedescendant`. Arrow keys, Home/End and Enter work from the input;
 * Escape closes the picker without closing the Settings dialog around it.
 */
function ExamLocationPicker({
  locations,
  selected,
  defaultValue,
  onChoose,
  onClose,
}: {
  locations: readonly ExamLocation[]
  selected: string
  defaultValue: string
  onChoose: (location: ExamLocation) => void
  onClose: () => void
}) {
  const uid = useId()
  const listId = `${uid}-list`
  const input = useRef<HTMLInputElement>(null)
  const [query, setQuery] = useState("")
  const matches = useMemo(() => filterExamLocations(locations, query), [locations, query])
  const [active, setActive] = useState(() =>
    Math.max(
      0,
      locations.findIndex((location) => location.value === selected),
    ),
  )
  const at = Math.min(active, Math.max(matches.length - 1, 0))
  const optionId = (index: number) => `${uid}-opt-${index}`

  useEffect(() => {
    input.current?.focus()
  }, [])

  useEffect(() => {
    document.getElementById(optionId(at))?.scrollIntoView?.({ block: "nearest" })
  }, [at]) // eslint-disable-line react-hooks/exhaustive-deps

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    const last = Math.max(matches.length - 1, 0)
    if (event.key === "ArrowDown") {
      event.preventDefault()
      setActive(Math.min(last, at + 1))
    } else if (event.key === "ArrowUp") {
      event.preventDefault()
      setActive(Math.max(0, at - 1))
    } else if (event.key === "Home") {
      event.preventDefault()
      setActive(0)
    } else if (event.key === "End") {
      event.preventDefault()
      setActive(last)
    } else if (event.key === "PageDown") {
      event.preventDefault()
      setActive(Math.min(last, at + 8))
    } else if (event.key === "PageUp") {
      event.preventDefault()
      setActive(Math.max(0, at - 8))
    } else if (event.key === "Enter") {
      event.preventDefault()
      if (matches[at]) onChoose(matches[at])
    } else if (event.key === "Escape") {
      // The Settings dialog closes on Escape too; this one is the picker's.
      event.preventDefault()
      event.stopPropagation()
      onClose()
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <Input
        ref={input}
        label="Search for your country or city"
        leadingIcon={<MagnifyingGlass size={18} aria-hidden />}
        className="min-h-11"
        role="combobox"
        aria-expanded="true"
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={matches.length ? optionId(at) : undefined}
        autoComplete="off"
        spellCheck={false}
        type="text"
        value={query}
        onChange={(event) => {
          setQuery(event.target.value)
          setActive(0)
        }}
        onKeyDown={onKeyDown}
      />
      <p className="sr-only" aria-live="polite">
        {matches.length === 1 ? "1 location" : `${matches.length} locations`}
      </p>
      <ul
        id={listId}
        role="listbox"
        aria-label="Exam locations"
        className="m-0 flex max-h-[296px] list-none flex-col gap-0.5 overflow-y-auto overscroll-contain p-0"
      >
        {matches.map((location, index) => {
          const isSelected = location.value === selected
          return (
            <li
              key={location.value}
              id={optionId(index)}
              role="option"
              aria-selected={isSelected}
              data-active={index === at}
              tabIndex={-1}
              onMouseDown={(event) => event.preventDefault()}
              onMouseMove={() => index !== at && setActive(index)}
              onClick={() => onChoose(location)}
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault()
                  onChoose(location)
                }
              }}
              className={cn(
                "flex min-h-11 shrink-0 cursor-pointer items-center gap-3 rounded-[10px] px-3 py-2",
                "data-[active=true]:bg-surface-container data-[active=true]:outline data-[active=true]:outline-2 data-[active=true]:-outline-offset-2 data-[active=true]:outline-primary",
              )}
            >
              <span className="flex min-w-0 flex-1 flex-col">
                <span className="text-label text-on-surface">{examLocationLabel(location)}</span>
                <span className="text-body-sm text-on-surface-variant">{examZoneLabel(location.zone)}</span>
              </span>
              {location.value === defaultValue ? <Badge tone="info">Default</Badge> : null}
              <span className="flex size-5 shrink-0 items-center justify-center text-primary" aria-hidden>
                {isSelected ? <Check size={18} weight="bold" /> : null}
              </span>
            </li>
          )
        })}
        {matches.length === 0 ? (
          <li role="presentation" className="px-3 py-3 text-body-sm text-on-surface-variant">
            No country or city matches “{query.trim()}”.
          </li>
        ) : null}
      </ul>
    </div>
  )
}
