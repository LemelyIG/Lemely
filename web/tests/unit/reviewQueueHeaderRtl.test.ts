import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { expect, it } from "vitest"
import { QueueHeader } from "@/portals/teacher/screens/review/QueueHeader"

it("keeps the queue count and its label in reading order in RTL", () => {
  const html = renderToStaticMarkup(createElement(QueueHeader, { left: 6, done: 2 }))
  expect(html).toContain('<div dir="ltr" class="flex items-baseline gap-2.5">')
})
