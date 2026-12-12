/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useReducer, useRef, useState, type Dispatch, type RefObject } from "react"
import type * as Scanner from "@/lib/scanner"
import type { Quad } from "@/lib/scanner"
import { canFinishCapture, captureHint, countLabel, type CaptureAction, type CaptureState } from "@/lib/scan/captureModel"
import { assessPage } from "@/lib/scan/pageQuality"
import { openRearCamera, torchAfterProbe, watchTrackEnded } from "@/lib/scan/cameraStream"
import { cameraErrorKind, type CameraErrorKind } from "@/lib/scan/cameraErrors"
import { encodeWithinBudget, fitToPixelCap } from "@/lib/scan/captureFrame"
import { chooseSource, decodeStill, grabStill } from "@/lib/scan/stillCapture"
import { useWakeLock } from "@/lib/wakeLock"
import { randomUuid } from "@/lib/uuid"
import { CameraStateScreen } from "./CameraStateScreen"
import { PageStack } from "./PageStack"
import { OverlayPortal } from "./OverlayPortal"
import { Icon } from "./scanIcons"
import { iconDark, SAFE_BOTTOM_BAR, SAFE_TOP_BAR, STACK_IN_KEYFRAMES } from "./styles"

type Phase = "tap" | "starting" | "live" | { error: CameraErrorKind }

export interface ScannerCameraProps {
  capture: CaptureState
  dispatch: Dispatch<CaptureAction>
  /** True only after a deliberate tap (K2): the student chose the camera. */
  autoStart: boolean
  onDone: () => void
  onClose: () => void
  onOpenUploadSheet: () => void
  /** A shot-invalidation counter the owner can bump when it takes the camera away without Close (Back from the
   * file route), and when the owner itself unmounts. The owner outlives the camera, so a shot still encoding would
   * otherwise land in a live reducer; and once the owner is gone it would leave its image URLs alive. */
  shotGen?: RefObject<number>
}

function useLandscape(): boolean {
  const query = "(orientation: landscape) and (pointer: coarse)"
  const [on, setOn] = useState(() => window.matchMedia?.(query).matches ?? false)
  useEffect(() => {
    const mql = window.matchMedia?.(query)
    if (!mql) return
    const onChange = () => setOn(mql.matches)
    mql.addEventListener("change", onChange)
    return () => mql.removeEventListener("change", onChange)
  }, [])
  return on
}

export function ScannerCamera({ capture, dispatch, autoStart, onDone, onClose, onOpenUploadSheet, shotGen }: ScannerCameraProps) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const polygonRef = useRef<SVGPolygonElement>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const scannerRef = useRef<typeof Scanner | null>(null)
  const quadRef = useRef<Quad | null>(null)
  const analysisRef = useRef({ width: 0, height: 0, luma: null as Float32Array | null })
  const deltasRef = useRef<number[]>([])
  const armedRef = useRef(true)
  const stopWatchRef = useRef<(() => void) | null>(null)
  const capturingRef = useRef(false)
  // After a capture, auto-capture waits for the scene to change (motion, or the page lost) before it re-arms.
  const awaitingChangeRef = useRef(false)
  const probedStreamRef = useRef<MediaStream | null>(null)
  const dismissTimerRef = useRef(0)
  const [phase, setPhase] = useState<Phase>(autoStart ? "starting" : "tap")
  const [retry, bumpRetry] = useReducer((n: number) => n + 1, 0)
  const [auto, setAuto] = useState(true)
  const [torch, setTorch] = useState<{ available: boolean; on: boolean }>({ available: false, on: false })
  const [live, setLive] = useState({ quadFound: false, stable: false })
  const [justCaptured, setJustCaptured] = useState(false)
  // Render state for the photo in the making, so Done and the page stack cannot open the review before it lands.
  const [capturing, setCapturing] = useState(false)
  const landscape = useLandscape()

  useWakeLock(phase === "live")

  // K6: acquire the rear camera only after a tap; stop tracks on leave.
  useEffect(() => {
    if (phase !== "starting") return
    if (!navigator.mediaDevices?.getUserMedia) {
      setPhase({ error: cameraErrorKind("no-getusermedia") })
      return
    }
    let cancelled = false
    openRearCamera(navigator.mediaDevices)
      .then((stream) => {
        if (cancelled) return stream.getTracks().forEach((t) => t.stop())
        streamRef.current = stream
        stopWatchRef.current = watchTrackEnded(stream, () => {
          streamRef.current = null
          setPhase({ error: "interrupted" })
        })
        setPhase("live")
      })
      .catch((err: unknown) => {
        if (!cancelled) setPhase({ error: cameraErrorKind(err) })
      })
    return () => {
      cancelled = true
    }
  }, [phase, retry])

  // A capture still encoding when the student closes the camera must not add a page nobody asked for. Only a
  // real close counts: the camera unmounting because the pointer changed keeps the page (the pages grid shows it).
  // A generation counter, not a flag: Close invalidates only the shots taken before it, so a camera that
  // stays mounted (nothing to go back to) still keeps the next photo. The owner may hold the counter, to
  // invalidate on Back too: the camera is gone by then and cannot see it.
  const ownGen = useRef(0)
  const closeGen = shotGen ?? ownGen
  const close = (): void => {
    closeGen.current += 1
    onClose()
  }

  useEffect(
    () => () => {
      stopWatchRef.current?.()
      streamRef.current?.getTracks().forEach((t) => t.stop())
      window.clearTimeout(dismissTimerRef.current)
    },
    [],
  )

  // The <video> only exists once live, so attach the stream then.
  useEffect(() => {
    if (phase === "live" && videoRef.current && streamRef.current) videoRef.current.srcObject = streamRef.current
  }, [phase])

  // A new page starts the stability count again (K9). Re-arming waits for the scene to change, in the analysis loop.
  useEffect(() => {
    deltasRef.current = []
  }, [capture.flash])

  const endCapture = (): void => {
    capturingRef.current = false
    setCapturing(false)
  }

  // The page, from the browser's full-resolution still where it has one and from the video frame where it
  // does not, held to the pixel cap and the page's byte budget. It is scaled down, never refused for size or shape.
  // `shotAt` is the close counter at the tap: a still that arrives after a real close is dropped, not built into a page.
  const buildPage = async (video: HTMLVideoElement, shotAt: number): Promise<void> => {
    const scanner = scannerRef.current
    // What the student saw at the tap: the live analysis of the video frame, used if no still is taken.
    const live = analysisRef.current
    const liveQuad = quadRef.current
    const videoSize = { width: video.videoWidth, height: video.videoHeight }
    const still = await grabStill(streamRef.current?.getVideoTracks()[0])
    const bitmap = still ? await decodeStill(still) : null
    const useStill = bitmap !== null && chooseSource(videoSize, bitmap) === "still"
    if (shotAt !== closeGen.current) {
      bitmap?.close()
      endCapture()
      return
    }
    const natural = useStill && bitmap ? bitmap : videoSize
    const size = fitToPixelCap(natural.width, natural.height)
    const canvas = document.createElement("canvas")
    const ctx = size ? canvas.getContext("2d") : null
    if (!size || !ctx) {
      bitmap?.close()
      endCapture()
      return
    }
    canvas.width = size.width
    canvas.height = size.height
    ctx.drawImage(useStill && bitmap ? bitmap : video, 0, 0, size.width, size.height)
    bitmap?.close()
    // A still can have another shape than the preview, so the page is found again in it; the video frame keeps the live result.
    const analysis = useStill ? (scanner ? analyseStill(scanner, canvas) : null) : { quad: liveQuad, width: live.width, height: live.height, luma: live.luma }
    const a = analysis ?? { quad: null, width: 0, height: 0, luma: null }
    const quad = a.quad && a.width ? (a.quad.map((p) => ({ x: (p.x * canvas.width) / a.width, y: (p.y * canvas.height) / a.height })) as Quad) : null
    const lumaWidth = scanner ? Math.min(scanner.ANALYSIS_WIDTH, a.width) : 0
    const quality = assessPage({
      luma: a.luma ?? new Float32Array(),
      lumaWidth,
      lumaHeight: a.luma && lumaWidth ? a.luma.length / lumaWidth : 0,
      quad: a.quad,
      frameWidth: a.width,
      frameHeight: a.height,
    })
    const encode = (q: number): Promise<Blob | null> => new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", q))
    const rawBlob = await encodeWithinBudget(encode)
    if (!rawBlob) {
      endCapture()
      return
    }
    const originalUrl = URL.createObjectURL(rawBlob)
    let corrected = false
    if (scanner && quad) {
      try {
        ctx.putImageData(scanner.correctPerspective(ctx, canvas.width, canvas.height, quad), 0, 0)
        corrected = true
      } catch {
        // K11: keep the raw frame when the warp fails.
      }
    }
    const blob = corrected ? await encodeWithinBudget(encode) : rawBlob
    if (!blob || shotAt !== closeGen.current) {
      URL.revokeObjectURL(originalUrl)
      endCapture()
      return
    }
    dispatch({
      type: "captured",
      page: {
        id: randomUuid(),
        url: URL.createObjectURL(blob),
        originalUrl,
        sourceWidth: canvas.width,
        sourceHeight: canvas.height,
        quad,
        issue: quality.issue,
        edge: quality.edge,
        crop: null,
      },
    })
    endCapture()
    setJustCaptured(true)
    window.clearTimeout(dismissTimerRef.current)
    dismissTimerRef.current = window.setTimeout(() => setJustCaptured(false), 900)
  }

  const takePage = (): void => {
    const video = videoRef.current
    if (!video?.videoWidth || capturingRef.current) return
    capturingRef.current = true
    setCapturing(true)
    armedRef.current = false
    awaitingChangeRef.current = true
    void buildPage(video, closeGen.current).catch(() => endCapture())
  }

  const takeRef = useRef(takePage)
  takeRef.current = takePage

  // Analysis loop (K8, K9): every third frame, find the quad, decide stability.
  useEffect(() => {
    if (phase !== "live") return
    const video = videoRef.current
    if (!video) return
    let cancelled = false
    let raf = 0
    let prev: Float32Array | null = null
    const canvas = document.createElement("canvas")
    void import("@/lib/scanner").then((scanner) => {
      if (cancelled) return
      scannerRef.current = scanner
      const track = streamRef.current?.getVideoTracks()[0]
      const available = Boolean(track && scanner.torchSupported(track))
      const fresh = probedStreamRef.current !== streamRef.current
      probedStreamRef.current = streamRef.current
      setTorch((t) => torchAfterProbe(t, available, fresh))
      const ctx = canvas.getContext("2d", { willReadFrequently: true })
      if (!ctx) return
      let frame = 0
      const tick = () => {
        if (cancelled) return
        raf = requestAnimationFrame(tick)
        if (++frame % 3 !== 0 || !video.videoWidth) return
        const w = Math.min(scanner.ANALYSIS_WIDTH, video.videoWidth)
        const h = Math.max(1, Math.round((video.videoHeight * w) / video.videoWidth))
        if (canvas.width !== w) { canvas.width = w; canvas.height = h }
        ctx.drawImage(video, 0, 0, w, h)
        const result = scanner.analyseFrame(ctx, w, h, prev)
        prev = result.luma
        quadRef.current = result.quad
        analysisRef.current = { width: w, height: h, luma: result.luma }
        drawQuad(polygonRef.current, video, result.quad, w, h)
        deltasRef.current = [...deltasRef.current, result.delta].slice(-8)
        const decision = scanner.stabilityDecision(deltasRef.current, result.quad !== null)
        setLive((s) => (s.quadFound === (result.quad !== null) && s.stable === (decision === "capture") ? s : { quadFound: result.quad !== null, stable: decision === "capture" }))
        if (awaitingChangeRef.current && !capturingRef.current && scanner.sceneChanged(result.delta, result.quad !== null)) {
          awaitingChangeRef.current = false
          armedRef.current = true
        }
        if (auto && !landscape && armedRef.current && decision === "capture") {
          takeRef.current()
        }
      }
      raf = requestAnimationFrame(tick)
    })
    return () => {
      cancelled = true
      cancelAnimationFrame(raf)
    }
  }, [phase, auto, landscape])

  if (phase === "tap" || phase === "starting" || typeof phase === "object") {
    const kind = typeof phase === "object" ? phase.error : phase
    return (
      <OverlayPortal>
        <div className="fixed inset-0 z-scrim">
          <CameraStateScreen
            kind={kind}
            onPrimary={() => { setPhase("starting"); bumpRetry() }}
            onUpload={onOpenUploadSheet}
            onClose={close}
          />
        </div>
      </OverlayPortal>
    )
  }

  const hint = landscape ? null : captureHint(capture, { ...live, justCaptured, auto })
  const blocked = !canFinishCapture(capture)
  const retaking = hint?.tone === "error"

  return (
    <OverlayPortal>
    <div className="photo-stage fixed inset-0 z-scrim overflow-hidden bg-inverse-surface text-inverse-on-surface">
      <style>{STACK_IN_KEYFRAMES}</style>
      <video ref={videoRef} autoPlay playsInline muted className="absolute inset-0 h-full w-full object-cover" />
      <svg className="pointer-events-none absolute inset-0 z-base h-full w-full" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden>
        <polygon
          key={capture.flash}
          ref={polygonRef}
          points=""
          className={`fill-inverse-primary stroke-inverse-primary motion-safe:[animation:quad-flash_320ms_var(--ease-out)] ${retaking ? "[stroke-dasharray:10_8]" : ""}`}
          fillOpacity={0.1}
          strokeWidth={3}
          strokeLinejoin="round"
          vectorEffect="non-scaling-stroke"
        />
      </svg>

      <div className={`absolute inset-x-0 top-0 z-sticky flex items-center gap-2.5 px-4 ${SAFE_TOP_BAR}`}>
        <button type="button" className={iconDark} aria-label="Close" onClick={close}><Icon.Close /></button>
        <span className="flex-1" />
        <button type="button" aria-pressed={auto} onClick={() => setAuto((a) => !a)} className="flex h-9 items-center gap-1.5 rounded-chip bg-inverse-surface/60 px-3 text-dense font-bold">
          <span className={`size-2 rounded-full ${auto ? "bg-inverse-primary" : "bg-white/40"}`} />Auto
        </button>
        <button type="button" className={iconDark} aria-label="Upload a file" onClick={onOpenUploadSheet}><Icon.File /></button>
        {torch.available ? (
          <button
            type="button"
            className={`${iconDark} ${torch.on ? "bg-inverse-primary text-(--md-stage-on-tide)" : ""}`}
            aria-label="Torch"
            aria-pressed={torch.on}
            onClick={async () => {
              const track = streamRef.current?.getVideoTracks()[0]
              if (track && scannerRef.current && (await scannerRef.current.setTorch(track, !torch.on))) setTorch((t) => ({ ...t, on: !t.on }))
            }}
          >
            <Icon.Torch />
          </button>
        ) : null}
      </div>

      {/* Mounted before it has text, so a screen reader announces each change. */}
      <p className="sr-only" role="status" aria-live="polite">{landscape ? "Turn your phone upright" : hint?.text ?? ""}</p>
      {landscape ? (
        <div aria-hidden className="absolute inset-0 z-sticky m-auto flex h-fit w-fit items-center gap-2 whitespace-nowrap rounded-pill bg-inverse-surface/[.78] px-5 py-3 text-lg font-semibold">
          <Icon.Phone />Turn your phone upright
        </div>
      ) : hint ? (
        <div aria-hidden className={`absolute inset-x-0 top-[calc(74px+env(safe-area-inset-top))] z-sticky mx-auto flex w-fit items-center gap-2 whitespace-nowrap rounded-pill px-4 py-[9px] text-md font-semibold ${hint.tone === "error" ? "bg-error" : "bg-inverse-surface/[.78]"}`}>
          {hint.tone === "busy" ? <span className="size-3.5 rounded-full border-2 border-white/35 border-t-white motion-safe:animate-spin motion-safe:[animation-duration:.8s]" /> : null}
          {hint.text}
        </div>
      ) : null}

      {!landscape ? (
        <>
          <div className="absolute inset-x-0 bottom-[calc(128px+env(safe-area-inset-bottom))] z-sticky text-center font-mono text-dense font-semibold text-inverse-on-surface/80" aria-live="polite">
            {countLabel(capture.pages.length)}
          </div>
          <div className={`absolute inset-x-0 bottom-0 z-sticky grid grid-cols-[1fr_auto_1fr] items-center bg-inverse-surface/[.92] px-[22px] pt-4 ${SAFE_BOTTOM_BAR}`}>
            <PageStack count={capture.pages.length} error={retaking} flash={capture.flash} onOpen={onDone} disabled={capturing} />
            <button type="button" aria-label="Take photo" onClick={takePage} className="grid size-[76px] place-items-center rounded-full border-4 border-white after:size-[60px] after:rounded-full after:bg-white after:content-[''] transition-transform motion-safe:active:scale-[.97]" />
            <button type="button" onClick={onDone} disabled={blocked || capturing} className="flex h-[52px] min-w-[52px] items-center gap-1.5 justify-self-end rounded-2xl bg-inverse-primary px-4 text-md font-bold text-(--md-stage-on-tide) disabled:opacity-50">
              Done<Icon.Arrow />
            </button>
          </div>
        </>
      ) : null}
    </div>
    </OverlayPortal>
  )
}

/** Map an analysis-space quad onto the cover-fitted video, in 0..100 viewBox units (K8). */
function drawQuad(polygon: SVGPolygonElement | null, video: HTMLVideoElement, quad: Quad | null, aw: number, ah: number): void {
  if (!polygon) return
  if (!quad || !video.videoWidth || !video.clientWidth) {
    polygon.setAttribute("points", "")
    return
  }
  const scale = Math.max(video.clientWidth / video.videoWidth, video.clientHeight / video.videoHeight)
  const ox = (video.videoWidth * scale - video.clientWidth) / 2
  const oy = (video.videoHeight * scale - video.clientHeight) / 2
  polygon.setAttribute(
    "points",
    quad
      .map((p) => {
        const vx = (p.x * video.videoWidth) / aw
        const vy = (p.y * video.videoHeight) / ah
        return `${((vx * scale - ox) / video.clientWidth) * 100},${((vy * scale - oy) / video.clientHeight) * 100}`
      })
      .join(" "),
  )
}

/** The page found in a captured still: the picture is drawn down to the analysis width, as the live loop does for the preview. */
function analyseStill(scanner: typeof Scanner, image: HTMLCanvasElement): { quad: Quad | null; width: number; height: number; luma: Float32Array } | null {
  const w = Math.min(scanner.ANALYSIS_WIDTH, image.width)
  const h = Math.max(1, Math.round((image.height * w) / image.width))
  const small = document.createElement("canvas")
  small.width = w
  small.height = h
  const ctx = small.getContext("2d", { willReadFrequently: true })
  if (!ctx) return null
  ctx.drawImage(image, 0, 0, w, h)
  const result = scanner.analyseFrame(ctx, w, h, null)
  return { quad: result.quad, width: w, height: h, luma: result.luma }
}
