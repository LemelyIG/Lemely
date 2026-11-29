import type { ExamLocation, ExamZone } from "./referenceTypes"

/*
 * Display and search helpers for the exam-location picker. The locations
 * themselves, and the zone each maps to, come from `GET /api/reference`
 * (backend `lemely/db/exam_zones.py`); nothing here holds a copy of them.
 */

/** How a location reads in the UI: `"Egypt"`, or `"United States · Chicago (Central time)"`. */
export function examLocationLabel(location: Pick<ExamLocation, "country" | "city">): string {
  return location.city ? `${location.country} · ${location.city}` : location.country
}

/** The secondary line under a location: which Cambridge timetable it follows. */
export function examZoneLabel(zone: ExamZone): string {
  return zone === "uk" ? "UK timetable" : `Cambridge zone ${zone}`
}

/** The timetable a zone's dates come from, for prose: "Cambridge zone 3 timetable". */
export function examTimetableLabel(zone: ExamZone): string {
  return zone === "uk" ? "Cambridge UK timetable" : `Cambridge zone ${zone} timetable`
}

/** Case- and accent-insensitive form, so "cote" finds "Côte d'Ivoire". */
function fold(text: string): string {
  return text
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .trim()
}

function words(text: string): string[] {
  return text.split(/[^a-z0-9]+/).filter(Boolean)
}

/** 0 = best. `null` = no match. */
function rank(location: ExamLocation, query: string): number | null {
  const country = fold(location.country)
  const city = fold(location.city ?? "")
  const countryWords = words(country)
  // "uk", "uae": initials of a multi-word country name.
  if (countryWords.length > 1 && countryWords.map((w) => w[0]).join("") === query) return 0
  if (country.startsWith(query)) return 0
  const all = `${country} ${city}`
  if (words(all).some((w) => w.startsWith(query)) || city.startsWith(query)) return 1
  if (all.includes(query)) return 2
  return null
}

/**
 * The locations matching what the student typed, best first: a country that
 * starts with the text (or whose initials it is), then any word that starts
 * with it, then any substring. Ties keep the server's country/city order. An
 * empty query returns every location unchanged.
 */
export function filterExamLocations(
  locations: readonly ExamLocation[],
  query: string,
): ExamLocation[] {
  const q = fold(query)
  if (!q) return [...locations]
  return locations
    .map((location, index) => ({ location, index, rank: rank(location, q) }))
    .filter((hit): hit is { location: ExamLocation; index: number; rank: number } => hit.rank !== null)
    .sort((a, b) => a.rank - b.rank || a.index - b.index)
    .map((hit) => hit.location)
}
