import { createElement as h } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { TopicList } from "@/portals/parent/screens/topics/TopicList"
import type { RankRowModel } from "@/portals/parent/screens/model/topicCopy"

const row = (rank: number, topic: string, subjectCode = "0625"): RankRowModel => ({
  key: `${subjectCode}:${topic}`,
  rank,
  title: topic,
  sub: "Practised twice",
  marksLost: 10 - rank,
  trend: "same",
  assigned: false,
  subjectCode,
  subjectName: "Physics",
  topic,
})

const render = (rows: RankRowModel[]) =>
  renderToStaticMarkup(h(TopicList, { rows, tones: {}, selectedKey: null, onSelect: () => {} }))

describe("ranked TopicList semantics (W2)", () => {
  it("is an ordered list, labelled, in the order it was given", () => {
    const out = render([row(1, "Vectors"), row(2, "Waves"), row(3, "Forces")])
    expect(out).toMatch(/^<ol class="rd-hairrows" role="list" aria-label="Topics to work on">/)
    expect(out).toMatch(/<\/ol>$/)
    expect(out).not.toContain("<ul")
    expect(out.match(/<li class="rd-hairrow-item">/g)).toHaveLength(3)
    expect(out.indexOf("Vectors")).toBeLessThan(out.indexOf("Waves"))
    expect(out.indexOf("Waves")).toBeLessThan(out.indexOf("Forces"))
  })

  it("includes rank in each actionable row's accessible name", () => {
    const out = render([row(1, "Vectors"), row(2, "Waves")])
    expect(out).toMatch(/<button[^>]*>\s*<span class="sr-only">Rank 1<\/span>/)
    expect(out).toMatch(/<button[^>]*>\s*<span class="sr-only">Rank 2<\/span>/)
  })

  it("hides every printed rank from assistive technology", () => {
    const out = render([row(1, "Vectors"), row(2, "Waves")])
    expect(out).toContain('<span class="rd-rank-n" aria-hidden="true">1</span>')
    expect(out).toContain('<span class="rd-rank-n" aria-hidden="true">2</span>')
    expect(out.match(/rd-rank-n/g)).toHaveLength(2)
  })
})
