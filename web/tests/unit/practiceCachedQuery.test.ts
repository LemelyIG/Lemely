import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import { QueryState, type QueryStateQuery } from "@/components/ui/query-state"
import { keepCachedContent } from "@/portals/student/screens/practice/cachedQuery"

const refetch = vi.fn()

function query<T>(over: Partial<QueryStateQuery<T>>): QueryStateQuery<T> {
  return { status: "success", data: undefined, error: null, refetch, ...over }
}

describe("keepCachedContent", () => {
  it("reports success when a background refetch failed but data is cached", () => {
    const kept = keepCachedContent(query({ status: "error", data: { n: 1 }, error: new ApiError(500, "x") }))
    expect(kept.status).toBe("success")
    expect(kept.data).toEqual({ n: 1 })
  })

  it("keeps a first-load failure an error, because there is nothing cached to show", () => {
    const kept = keepCachedContent(query<{ n: number }>({ status: "error", error: new ApiError(500, "x") }))
    expect(kept.status).toBe("error")
    expect(kept.data).toBeUndefined()
  })

  it("passes pending, success, fetchStatus and refetch through untouched", () => {
    expect(keepCachedContent(query({ status: "pending", fetchStatus: "idle" }))).toMatchObject({ status: "pending", fetchStatus: "idle", refetch })
    expect(keepCachedContent(query({ status: "success", data: 7 }))).toMatchObject({ status: "success", data: 7, refetch })
  })
})

describe("QueryState over a failed background refetch", () => {
  const props = { skeleton: null, error: { heading: "Couldn't load this set" } }
  const stale = query({ status: "error", data: "cached content", error: new ApiError(500, "x") })

  it("blanks cached content when handed the raw query (the bug this guards)", () => {
    const html = renderToStaticMarkup(createElement(QueryState<string>, { ...props, query: stale, children: (d: string) => createElement("p", null, d) }))
    expect(html).toContain("Couldn&#x27;t load this set")
    expect(html).not.toContain("cached content")
  })

  it("keeps cached content on screen through keepCachedContent", () => {
    const html = renderToStaticMarkup(createElement(QueryState<string>, { ...props, query: keepCachedContent(stale), children: (d: string) => createElement("p", null, d) }))
    expect(html).toContain("cached content")
    expect(html).not.toContain("Couldn&#x27;t load this set")
  })
})
