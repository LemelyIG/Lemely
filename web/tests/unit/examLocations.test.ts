import { describe, expect, it } from "vitest"
import {
  examLocationLabel,
  examTimetableLabel,
  examZoneLabel,
  filterExamLocations,
} from "@/lib/examLocations"
import type { ExamLocation } from "@/lib/referenceTypes"

/*
 * The exam-location picker's search and labels. The list itself is served by
 * `GET /api/reference`; these fixtures stand in for a slice of it, in the
 * server's country-then-city order.
 */

const LOCATIONS: ExamLocation[] = [
  { value: "CI", country: "Côte d'Ivoire", city: null, zone: "3" },
  { value: "EG", country: "Egypt", city: null, zone: "3" },
  { value: "PK", country: "Pakistan", city: null, zone: "4" },
  { value: "AE", country: "United Arab Emirates", city: null, zone: "4" },
  { value: "GB", country: "United Kingdom", city: null, zone: "uk" },
  { value: "US-chicago", country: "United States", city: "Chicago (Central time)", zone: "1" },
  { value: "US-new-york", country: "United States", city: "New York (Eastern time)", zone: "2" },
  { value: "PE", country: "Peru", city: null, zone: "2" },
]

const values = (query: string) => filterExamLocations(LOCATIONS, query).map((l) => l.value)

describe("filterExamLocations", () => {
  it("returns every location, in server order, for an empty or blank query", () => {
    expect(values("")).toEqual(LOCATIONS.map((l) => l.value))
    expect(values("   ")).toEqual(LOCATIONS.map((l) => l.value))
  })

  it("ignores case and surrounding space", () => {
    expect(values("  EGY ")).toEqual(["EG"])
  })

  it("ignores accents, so 'cote' finds Côte d'Ivoire", () => {
    expect(values("cote")).toEqual(["CI"])
    expect(values("ivoire")).toEqual(["CI"])
  })

  it("puts countries that start with the text before word and substring matches", () => {
    // "un": all four "United ..." start with it, kept in server order.
    expect(values("un")).toEqual(["AE", "GB", "US-chicago", "US-new-york"])
    // "e": Egypt starts with it; "Emirates" and "Eastern" are words that do;
    // the rest only contain it. Each tier keeps server order.
    expect(values("e")).toEqual(["EG", "AE", "US-new-york", "CI", "GB", "US-chicago", "PE"])
  })

  it("finds a split country's city by name", () => {
    expect(values("chicago")).toEqual(["US-chicago"])
    expect(values("new york")).toEqual(["US-new-york"])
    expect(values("eastern")).toEqual(["US-new-york"])
  })

  it("matches a country's initials, so UK and UAE work", () => {
    expect(values("uk")[0]).toBe("GB")
    expect(values("uae")).toEqual(["AE"])
  })

  it("returns nothing when nothing matches", () => {
    expect(values("atlantis")).toEqual([])
  })
})

describe("labels", () => {
  it("names a country alone, and a split country with its city", () => {
    expect(examLocationLabel(LOCATIONS[1])).toBe("Egypt")
    expect(examLocationLabel(LOCATIONS[5])).toBe("United States · Chicago (Central time)")
  })

  it("shows the zone as secondary text, and the UK as its own timetable", () => {
    expect(examZoneLabel("3")).toBe("Cambridge zone 3")
    expect(examZoneLabel("uk")).toBe("UK timetable")
    expect(examTimetableLabel("4")).toBe("Cambridge zone 4 timetable")
    expect(examTimetableLabel("uk")).toBe("Cambridge UK timetable")
  })
})
