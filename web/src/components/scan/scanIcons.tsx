/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { SVGProps } from "react"

/* The scan mock's own drawn glyphs: same viewBox, stroke and paths as the mock, decorative only. */
type P = SVGProps<SVGSVGElement>
const base = { fill: "none", stroke: "currentColor", "aria-hidden": true } as const

export const Icon = {
  Close: (p: P) => (<svg width={20} height={20} viewBox="0 0 20 20" strokeWidth={1.8} strokeLinecap="round" {...base} {...p}><path d="M5 5l10 10M15 5 5 15" /></svg>),
  File: (p: P) => (<svg width={20} height={20} viewBox="0 0 20 20" strokeWidth={1.7} strokeLinejoin="round" {...base} {...p}><path d="M5 2.5h6.5l3.5 3.5v11.5H5z" /><path d="M11.5 2.5V6H15" /></svg>),
  Torch: (p: P) => (<svg width={20} height={20} viewBox="0 0 20 20" strokeWidth={1.7} strokeLinejoin="round" {...base} {...p}><path d="M11 2 5 11h4l-1 7 6-9h-4l1-7Z" /></svg>),
  Arrow: (p: P) => (<svg width={18} height={18} viewBox="0 0 18 18" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" {...base} {...p} className={`rtl:-scale-x-100 ${p.className ?? ""}`}><path d="M4 9h10M10 5l4 4-4 4" /></svg>),
  Back: (p: P) => (<svg width={20} height={20} viewBox="0 0 20 20" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><path d="M12.5 4 6.5 10l6 6" /></svg>),
  Download: (p: P) => (<svg width={20} height={20} viewBox="0 0 20 20" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><path d="M10 3v9M6.5 8.5 10 12l3.5-3.5M4 15h12" /></svg>),
  Pencil: (p: P) => (<svg width={14} height={14} viewBox="0 0 16 16" strokeWidth={1.7} strokeLinejoin="round" {...base} {...p}><path d="M3 13l1-3.5 7-7 2.5 2.5-7 7z" /></svg>),
  Plus: (p: P) => (<svg width={22} height={22} viewBox="0 0 22 22" strokeWidth={1.9} strokeLinecap="round" {...base} {...p}><path d="M11 5v12M5 11h12" /></svg>),
  Rotate: (p: P) => (<svg width={22} height={22} viewBox="0 0 22 22" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><path d="M5 11a6 6 0 1 0 2-4.5" /><path d="M5 3.5V7h3.5" /></svg>),
  Camera: ({ size = 22, ...p }: P & { size?: number }) => (<svg width={size} height={size} viewBox="0 0 22 22" strokeWidth={1.7} strokeLinejoin="round" {...base} {...p}><rect x={3} y={6} width={16} height={12} rx={3} /><circle cx={11} cy={12} r={3.2} /><path d="M8 6l1.5-2h3L14 6" /></svg>),
  CameraOff: (p: P) => (<svg width={34} height={34} viewBox="0 0 22 22" strokeWidth={1.6} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><rect x={3} y={6} width={16} height={12} rx={3} /><circle cx={11} cy={12} r={3.2} /><path d="M8 6l1.5-2h3L14 6M3 3l16 16" /></svg>),
  Trash: (p: P) => (<svg width={22} height={22} viewBox="0 0 22 22" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><path d="M4 6h14M9 6V4h4v2M6 6l1 12h8l1-12" /></svg>),
  Photos: (p: P) => (<svg width={22} height={22} viewBox="0 0 22 22" strokeWidth={1.7} strokeLinejoin="round" {...base} {...p}><rect x={3} y={4} width={16} height={14} rx={3} /><circle cx={8} cy={9} r={1.6} /><path d="m3.5 16 4.5-4.5 3.5 3.5 2.5-2.5 4.5 4.5" /></svg>),
  Pdf: (p: P) => (<svg width={22} height={22} viewBox="0 0 22 22" strokeWidth={1.7} strokeLinejoin="round" {...base} {...p}><path d="M5.5 2.5h7l4 4v13h-11z" /><path d="M12.5 2.5v4h4" /></svg>),
  PdfCheck: (p: P) => (<svg width={22} height={22} viewBox="0 0 22 22" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><path d="M5.5 2.5h7l4 4v13h-11z" /><path d="M12.5 2.5v4h4M8.5 13l2 2 3.5-4" /></svg>),
  Upload: (p: P) => (<svg width={28} height={28} viewBox="0 0 28 28" strokeWidth={2} strokeLinejoin="round" {...base} {...p}><path d="M7 3h10l6 6v16H7z" /><path d="M17 3v6h6M14 21v-8M10.5 16.5 14 13l3.5 3.5" /></svg>),
  Phone: (p: P) => (<svg width={20} height={20} viewBox="0 0 20 20" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><rect x={6} y={2.5} width={8} height={15} rx={2} /><path d="M2.5 7.5a6 6 0 0 1 2-3.5M2.5 4v3.5H6" /></svg>),
  WifiOff: (p: P) => (<svg width={30} height={30} viewBox="0 0 22 22" strokeWidth={1.7} strokeLinecap="round" {...base} {...p}><path d="M3 8.5a12 12 0 0 1 16 0M6 11.5a8 8 0 0 1 10 0M9 14.5a3.5 3.5 0 0 1 4 0M4 4l14 14" /><circle cx={11} cy={17.5} r={1} fill="currentColor" /></svg>),
  Tick: (p: P) => (<svg width={18} height={18} viewBox="0 0 16 16" strokeWidth={2.25} strokeLinecap="square" {...base} {...p}><path d="M3.5 8.5 6.5 11.5 12.5 4.5" /></svg>),
  /* The order list. A row's grip is six dots; Up and Down are the Move earlier and Move later arrows (the page order runs top to bottom, so they do not mirror under rtl). */
  Grip: (p: P) => (<svg width={18} height={18} viewBox="0 0 20 20" {...base} {...p} fill="currentColor" stroke="none"><circle cx={7} cy={5} r={1.6} /><circle cx={13} cy={5} r={1.6} /><circle cx={7} cy={10} r={1.6} /><circle cx={13} cy={10} r={1.6} /><circle cx={7} cy={15} r={1.6} /><circle cx={13} cy={15} r={1.6} /></svg>),
  Up: (p: P) => (<svg width={20} height={20} viewBox="0 0 20 20" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><path d="M5 12.5l5-5 5 5" /></svg>),
  Down: (p: P) => (<svg width={20} height={20} viewBox="0 0 20 20" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><path d="M5 7.5l5 5 5-5" /></svg>),
  Question: (p: P) => (<svg width={14} height={14} viewBox="0 0 20 20" strokeWidth={2.4} strokeLinecap="round" {...base} {...p}><path d="M7.6 7.4a2.6 2.6 0 1 1 3.7 2.4c-.8.4-1.3 1-1.3 1.9M10 15.2v.1" /></svg>),
  ArrowUp: (p: P) => (<svg width={12} height={12} viewBox="0 0 20 20" strokeWidth={2.6} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><path d="M10 16V4M5 9l5-5 5 5" /></svg>),
  ArrowDown: (p: P) => (<svg width={12} height={12} viewBox="0 0 20 20" strokeWidth={2.6} strokeLinecap="round" strokeLinejoin="round" {...base} {...p}><path d="M10 4v12M5 11l5 5 5-5" /></svg>),
}
