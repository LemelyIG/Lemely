/* The "Adding pages? Here's how it works" tip shows once per device: the first time a scan gets pages added. */

const KEY = "lemely.scan.addPagesTip"

export function addPagesTipDone(): boolean {
  try {
    return localStorage.getItem(KEY) === "1"
  } catch {
    // Storage can be off (private mode): the tip then shows each time rather than never.
    return false
  }
}

export function markAddPagesTipDone(): void {
  try {
    localStorage.setItem(KEY, "1")
  } catch {
    // Nothing to keep it in: the tip shows again next time.
  }
}
