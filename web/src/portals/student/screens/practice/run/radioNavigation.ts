import type { KeyboardEvent } from "react"

export function navigateRadioGroup(event: KeyboardEvent<HTMLDivElement>) {
  const { key, currentTarget, target } = event
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  if (key !== "ArrowLeft" && key !== "ArrowRight" && key !== "ArrowUp" && key !== "ArrowDown") return
  const radios = [...currentTarget.querySelectorAll<HTMLButtonElement>('button[role="radio"]')].filter((radio) => !radio.disabled)
  const index = radios.findIndex((radio) => radio === target)
  if (index < 0) return
  event.preventDefault()
  const direction = key === "ArrowRight" || key === "ArrowDown" ? 1 : -1
  const next = radios[(index + direction + radios.length) % radios.length]
  next.focus()
  next.click()
}
