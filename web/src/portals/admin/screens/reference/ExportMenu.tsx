/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState } from "react"
import { DownloadSimple } from "@phosphor-icons/react"
import { exportReference, type DatasetId } from "@/lib/adminReference"
import { adminLoadFailureMessage } from "@/lib/adminOutcome"
import { ReferenceMenu } from "./ReferenceMenu"
import { DATASET_LABEL, EXPORT_FORMATS } from "./referenceModel"

const FORMAT_LABEL = { csv: "Spreadsheet (CSV)", json: "JSON" } as const

export function ExportMenu({ dataset }: { dataset: DatasetId }) {
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const download = async (format: "csv" | "json") => {
    setBusy(true)
    setFailure(null)
    try {
      const file = await exportReference(dataset, format)
      if (file === null) return
      if (mounted.current) {
        const anchor = document.createElement("a")
        anchor.href = file.url
        anchor.download = file.filename
        anchor.click()
      }
      setTimeout(() => URL.revokeObjectURL(file.url), 60_000)
    } catch (error) {
      if (mounted.current) setFailure(adminLoadFailureMessage(error))
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  const detail = `Every live row of ${DATASET_LABEL[dataset].toLowerCase()}`
  return (
    <div className="flex flex-col items-start gap-1.5">
      <ReferenceMenu
        label="Export"
        value={busy ? "Exporting…" : undefined}
        busy={busy}
        icon={<DownloadSimple size={16} aria-hidden className="flex-none" />}
        groups={[EXPORT_FORMATS[dataset].map((format) => ({ id: format, label: FORMAT_LABEL[format], detail, onSelect: () => void download(format) }))]}
      />
      <p role="alert" className="max-w-64 text-dense-sm text-error empty:hidden">
        {failure}
      </p>
    </div>
  )
}
