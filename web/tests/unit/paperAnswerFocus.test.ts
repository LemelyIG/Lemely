import { createElement, useEffect, useRef, useState } from "react"
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest"
import type { PaperAnswer } from "@/portals/teacher/papers/paperAnswerView"
import { byLabel, byText, click, installFakeDom, find, mount, type FakeDom, type FakeNode } from "./support/fakeDom"

/*
 * Runs REAL effects (react-dom/client over an in-memory DOM, see
 * support/fakeDom.ts) because the bug lived in an effect's dependency list and
 * `renderToStaticMarkup` never runs effects. L5's panel is replaced by a stand-in
 * with working Previous/Next buttons: the focus contract belongs to
 * `PaperAnswerPanel`, and the real `AnswerPage` needs layout APIs a fake DOM
 * does not have.
 */
vi.mock("@/portals/teacher/screens/review", async () => {
  const { createElement: h } = await import("react")
  interface Nav { onPrev: () => void; onNext: () => void }
  const stand = ({ view, nav }: { view: { title: string }; nav: Nav }) =>
    h("div", null,
      h("p", { "data-testid": "title" }, view.title),
      h("button", { type: "button", "aria-label": "Previous answer", onClick: nav.onPrev }, "Previous"),
      h("button", { type: "button", "aria-label": "Next answer", onClick: nav.onNext }, "Next"))
  return {
    AnswerPage: stand,
    AnswerPanel: stand,
    useAnswerImages: () => ({ cropUrl: null, onCropError() {}, pageUrl: null, onPageError() {}, pageRequested: false, requestPage() {} }),
  }
})

import { PaperAnswerPanel } from "@/portals/teacher/papers/PaperAnswerPanel"

const make = (n: number): PaperAnswer => ({
  key: `q${n}`, reviewItemId: null, title: `Student · Q${n}`, subtitle: `Physics · ${n}/2`,
  studentHref: null, transcription: "An answer", expected: null,
  topic: null, feedback: null, awarded: n, maximum: 2,
})
const answers = [make(1), make(2), make(3)]

/** The same wiring the two screens use: a position, and Previous/Next that move it. */
function Host({ phone }: { phone: boolean }) {
  const [i, setI] = useState(0)
  return createElement(PaperAnswerPanel, {
    answer: answers[i], phone, pos: i + 1, total: answers.length, onBack: () => {},
    onPrev: () => setI((x) => Math.max(0, x - 1)),
    onNext: () => setI((x) => Math.min(answers.length - 1, x + 1)),
  })
}

let dom: FakeDom
beforeAll(() => { dom = installFakeDom() })
afterAll(() => dom.restore())

const title = (root: FakeNode) => find(root, (n) => n.getAttribute("data-testid") === "title")?.textContent
const control = (root: FakeNode, label: string) => {
  const node = find(root, byLabel(label))
  if (!node) throw new Error(`no control labelled ${label}`)
  return node
}

describe("PaperAnswerPanel focus", () => {
  it("lands on Back to answers once, when the phone panel opens", async () => {
    const view = await mount(dom, createElement(Host, { phone: true }))
    expect(dom.document.activeElement).toBe(find(view.container, byText("button", "Back to answers")))
    await view.unmount()
  })

  it("leaves focus on Next while stepping through answers on a phone", async () => {
    const view = await mount(dom, createElement(Host, { phone: true }))
    const next = control(view.container, "Next answer")
    next.focus()
    expect(dom.document.activeElement).toBe(next)

    await click(next)
    expect(title(view.container)).toBe("Student · Q2")
    expect(dom.document.activeElement).toBe(next)

    await click(next)
    expect(title(view.container)).toBe("Student · Q3")
    expect(dom.document.activeElement).toBe(next)

    const prev = control(view.container, "Previous answer")
    prev.focus()
    await click(prev)
    expect(title(view.container)).toBe("Student · Q2")
    expect(dom.document.activeElement).toBe(prev)
    await view.unmount()
  })

  it("never takes focus on desktop, where nothing unmounted to lose it", async () => {
    const view = await mount(dom, createElement(Host, { phone: false }))
    expect(dom.document.activeElement).toBe(dom.document.body)
    expect(find(view.container, byText("button", "Back to answers"))).toBeNull()
    const next = control(view.container, "Next answer")
    next.focus()
    await click(next)
    expect(dom.document.activeElement).toBe(next)
    await view.unmount()
  })
})

describe("the harness itself", () => {
  /* The pre-fix wiring, verbatim: with `answer.key` in the dependency list this
     probe steals focus on every step. If the harness could not see that, the
     assertions above would be vacuous. */
  function OldProbe({ phone, answerKey, onNext }: { phone: boolean; answerKey: string; onNext: () => void }) {
    const back = useRef<HTMLButtonElement>(null)
    useEffect(() => {
      if (phone) back.current?.focus()
    }, [phone, answerKey])
    return createElement("div", null,
      createElement("button", { ref: back, type: "button" }, "Back"),
      createElement("button", { type: "button", "aria-label": "Next answer", onClick: onNext }, "Next"))
  }
  function OldHost() {
    const [i, setI] = useState(0)
    return createElement(OldProbe, { phone: true, answerKey: `q${i}`, onNext: () => setI((x) => x + 1) })
  }

  it("goes red on the old [phone, answer.key] dependencies", async () => {
    const view = await mount(dom, createElement(OldHost))
    const next = control(view.container, "Next answer")
    next.focus()
    await click(next)
    expect(dom.document.activeElement).not.toBe(next)
    expect(dom.document.activeElement).toBe(find(view.container, byText("button", "Back")))
    await view.unmount()
  })

  it("drops focus to the body when the focused element is removed", async () => {
    const view = await mount(dom, createElement("button", { type: "button" }, "Gone"))
    const button = find(view.container, byText("button", "Gone"))
    button?.focus()
    expect(dom.document.activeElement).toBe(button)
    await view.render(createElement("span", null, "Replaced"))
    expect(dom.document.activeElement).toBe(dom.document.body)
    await view.unmount()
  })
})
