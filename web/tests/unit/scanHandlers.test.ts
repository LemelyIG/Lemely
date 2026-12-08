import { createElement, isValidElement, type ReactElement, type ReactNode } from "react"
import { describe, expect, it, vi } from "vitest"
import { CameraStateScreen } from "@/components/scan/CameraStateScreen"

/* Calls a component that has no hooks and reads the tree it returns, so a test can press a button
 * and see which handler runs. (There is no jsdom here; the repo covers clicks end to end in Playwright.) */
type Props = { children?: ReactNode; onClick?: () => void; role?: string; type?: string }
function walk(node: ReactNode, visit: (el: ReactElement<Props>) => void): void {
  if (Array.isArray(node)) return node.forEach((n) => walk(n, visit))
  if (!isValidElement<Props>(node)) return
  visit(node)
  walk(node.props.children, visit)
}
const text = (node: ReactNode): string => (Array.isArray(node) ? node.map(text).join("") : isValidElement<Props>(node) ? text(node.props.children) : typeof node === "string" || typeof node === "number" ? String(node) : "")
function button(tree: ReactNode, label: string): ReactElement<Props> {
  let found: ReactElement<Props> | undefined
  walk(tree, (el) => { if (el.type === "button" && text(el.props.children) === label) found = el })
  if (!found) throw new Error(`no button "${label}"`)
  return found
}
function press(tree: ReactNode, label: string): void {
  button(tree, label).props.onClick?.()
}

describe("camera state screen buttons", () => {
  const screen = (kind: Parameters<typeof CameraStateScreen>[0]["kind"], embedded = false) => {
    const onPrimary = vi.fn(); const onUpload = vi.fn(); const onClose = vi.fn()
    return { onPrimary, onUpload, onClose, tree: CameraStateScreen({ kind, onPrimary, onUpload, onClose, embedded }) }
  }

  it.each(["none", "insecure"] as const)("%s: the main action chooses a file, it does not retry", (kind) => {
    const s = screen(kind)
    press(s.tree, "Choose a file or photos")
    expect(s.onUpload).toHaveBeenCalledTimes(1)
    expect(s.onPrimary).not.toHaveBeenCalled()
  })

  it.each(["blocked", "in_use", "interrupted", "other"] as const)("%s: Try again retries and the link uploads", (kind) => {
    const s = screen(kind)
    press(s.tree, "Try again")
    expect(s.onPrimary).toHaveBeenCalledTimes(1)
    expect(s.onUpload).not.toHaveBeenCalled()
    press(s.tree, "Upload a file instead")
    expect(s.onUpload).toHaveBeenCalledTimes(1)
  })

  it("the request screen turns the camera on, and its link uploads", () => {
    const s = screen("tap")
    press(s.tree, "Turn on camera")
    expect(s.onPrimary).toHaveBeenCalledTimes(1)
    press(s.tree, "Upload a file instead")
    expect(s.onUpload).toHaveBeenCalledTimes(1)
  })

  it("the alert wraps the words only, never a button, and the main action takes focus on an error", () => {
    const tree = screen("none").tree
    let alertHasButton = false
    walk(tree, (el) => { if (el.props.role === "alert") walk(el.props.children, (c) => { if (c.type === "button") alertHasButton = true }) })
    expect(alertHasButton).toBe(false)
    let alerts = 0
    walk(tree, (el) => { if (el.props.role === "alert") alerts += 1 })
    expect(alerts).toBe(1)
    expect((button(tree, "Choose a file or photos").props as { autoFocus?: boolean }).autoFocus).toBe(true)
    expect((button(screen("tap").tree, "Turn on camera").props as { autoFocus?: boolean }).autoFocus).toBe(false)
  })
})

void createElement
