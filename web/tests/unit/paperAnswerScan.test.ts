import { createElement, useState } from "react"
import { MemoryRouter } from "react-router-dom"
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import type { PaperAnswer } from "@/portals/teacher/papers/paperAnswerView"
import { byText, click, find, fire, installFakeDom, mount, type FakeDom, type FakeNode } from "./support/fakeDom"

/*
 * A scan that loads. Everything from the answer panel down is real: L5's
 * `AnswerPanel`, `useAnswerImages` and `useReviewItemImage`, run by real React
 * effects over an in-memory DOM (support/fakeDom.ts). Only the network call is
 * replaced, so the paths the panel asks for are the assertion.
 */
const fetchBlobUrl = vi.hoisted(() => vi.fn())
vi.mock("@/lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/api")>()), fetchBlobUrl }))

import { PaperAnswerPanel } from "@/portals/teacher/papers/PaperAnswerPanel"

const answer: PaperAnswer = {
  key: "q1", reviewItemId: "review-1", title: "Student · Q1", subtitle: "Physics · 1/2",
  studentHref: "/teacher/students/s1", transcription: "An answer", expected: null,
  topic: null, feedback: null, awarded: 1, maximum: 2,
}
const CROP_ALT = "The region of the student's scan this question's answer was read from"
const PAGE_ALT = "The whole page this answer is on"

let dom: FakeDom
beforeAll(() => { dom = installFakeDom() })
afterAll(() => dom.restore())
beforeEach(() => {
  fetchBlobUrl.mockReset()
  fetchBlobUrl.mockImplementation(async (path: string) => `blob:test${path}`)
})

/** Lets the hook's fetch promise resolve and React commit what it set. */
async function settle() {
  const { act } = await import("react")
  await act(async () => { await Promise.resolve(); await Promise.resolve() })
}

async function open() {
  const view = await mount(dom, createElement(MemoryRouter, null, createElement(PaperAnswerPanel, {
    answer, phone: false, pos: 1, total: 1, onPrev: () => {}, onNext: () => {},
  })))
  await settle()
  return view
}
const img = (root: FakeNode, alt: string) => find(root, (n) => n.nodeName === "IMG" && n.getAttribute("alt") === alt)
const requested = () => fetchBlobUrl.mock.calls.map((c) => c[0])

describe("a paper answer with a scan", () => {
  it("shows the crop of the student's scan and does not ask for the whole page yet", async () => {
    const view = await open()
    expect(img(view.container, CROP_ALT)?.getAttribute("src")).toBe("blob:test/teacher/review/review-1/crop")
    expect(view.container.textContent).toContain("From the student's scan")
    expect(view.container.textContent).not.toContain("Lemely's reading of the answer")
    expect(requested()).toEqual(["/teacher/review/review-1/crop"])
    await view.unmount()
  })

  it("asks for the whole page only when its tab is chosen, then shows it", async () => {
    const view = await open()
    const tab = find(view.container, byText("button", "Whole page"))
    expect(tab?.getAttribute("role")).toBe("tab")
    await click(tab as FakeNode)
    await settle()
    expect(requested()).toEqual(["/teacher/review/review-1/crop", "/teacher/review/review-1/page"])
    expect(img(view.container, PAGE_ALT)?.getAttribute("src")).toBe("blob:test/teacher/review/review-1/page")
    expect(img(view.container, CROP_ALT)).toBeNull()
    await view.unmount()
  })

  it("returns to the new answer crop after stepping from a whole page, preserving navigation focus", async () => {
    function Host() {
      const [index, setIndex] = useState(0)
      const current = index === 0 ? answer : { ...answer, key: "q2", title: "Student · Q2", reviewItemId: "review-2" }
      return createElement(PaperAnswerPanel, {
        answer: current, phone: false, pos: index + 1, total: 3,
        onPrev: () => setIndex(0), onNext: () => setIndex(1),
      })
    }
    const view = await mount(dom, createElement(MemoryRouter, null, createElement(Host)))
    await settle()
    await click(find(view.container, byText("button", "Whole page")) as FakeNode)
    await settle()
    const next = find(view.container, (n) => n.getAttribute("aria-label") === "Next answer") as FakeNode
    next.focus()
    await click(next)
    await settle()
    expect(dom.document.activeElement).toBe(next)
    expect(img(view.container, CROP_ALT)?.getAttribute("src")).toBe("blob:test/teacher/review/review-2/crop")
    expect(find(view.container, byText("button", "Answer"))?.getAttribute("aria-selected")).toBe("true")
    expect(view.container.textContent).not.toContain("Couldn't show the page.")
    expect(requested()).not.toContain("/teacher/review/review-2/page")
    await click(find(view.container, byText("button", "Whole page")) as FakeNode)
    await settle()
    expect(requested()).toContain("/teacher/review/review-2/page")
    expect(img(view.container, PAGE_ALT)?.getAttribute("src")).toBe("blob:test/teacher/review/review-2/page")
    await view.unmount()
  })

  it("falls back to the transcription when the crop will not decode", async () => {
    const view = await open()
    await fire(img(view.container, CROP_ALT) as FakeNode, "error")
    expect(img(view.container, CROP_ALT)).toBeNull()
    expect(view.container.textContent).toContain("Lemely's reading of the answer")
    expect(view.container.textContent).toContain("An answer")
    await view.unmount()
  })

  it("falls back to the transcription when the scan cannot be fetched", async () => {
    fetchBlobUrl.mockRejectedValue(new Error("404"))
    const view = await open()
    expect(find(view.container, (n) => n.nodeName === "IMG")).toBeNull()
    expect(view.container.textContent).toContain("Lemely's reading of the answer")
    expect(view.container.textContent).toContain("An answer")
    await view.unmount()
  })
})
